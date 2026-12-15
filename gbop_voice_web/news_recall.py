"""Private owner calendar recall. No sends, subscriptions, or trading actions."""
from datetime import datetime, timedelta
import re

from gbop_voice_web.calendar_snapshot import NY, week_start
from gbop_voice_web.forex_news import get_calendar_snapshot

NEWS_NAME = 'get_economic_news'
PERIODS = ('this_week', 'next_week', 'remaining_week', 'today', 'tomorrow')
CURRENCIES = frozenset('USD EUR GBP JPY CAD AUD NZD CHF CNY'.split())
ALIASES = {'US DOLLAR': 'USD', 'U.S. DOLLAR': 'USD', 'DOLLAR': 'USD',
           'JAPANESE YEN': 'JPY', 'YEN': 'JPY', 'EURO': 'EUR',
           'BRITISH POUND': 'GBP', 'POUND': 'GBP', 'STERLING': 'GBP',
           'CANADIAN DOLLAR': 'CAD', 'AUSTRALIAN DOLLAR': 'AUD',
           'NEW ZEALAND DOLLAR': 'NZD', 'SWISS FRANC': 'CHF',
           'YUAN': 'CNY', 'RENMINBI': 'CNY', 'CNH': 'CNY'}

NEWS_PROMPT = ("Owner-private economic calendar: call get_economic_news for news, red-folder, "
    "week-ahead or currency/pair questions (e.g. 'Do we have news this week?' or 'Anything for USD/JPY?'). "
    "Also look up follow-ups like 'broader US' (USD, all economic impact levels, retain the requested week). "
    "Pass the actual request. Use returned NY dates, time status, freshness and coverage; "
    "failure/partial/next-week unavailable never means no news. Don't substitute today for a week. "
    "On Sunday, next week means the upcoming trading week starting that Sunday; state the returned dates. "
    "Use pages for more events. No subscription or member send is created.")
NEWS_TOOLS = [{
    'type': 'function', 'name': NEWS_NAME, 'strict': True,
    'description': NEWS_PROMPT,
    'parameters': {'type': 'object', 'properties': {
        'request': {'type': 'string', 'description': 'Faithful current news question, including pair and period.'},
        'period': {'type': ['string', 'null'], 'enum': [*PERIODS, None],
                   'description': 'Explicit period or null; unqualified questions default to remaining week.'},
        'currencies': {'type': ['string', 'null'], 'description': 'Explicit currency or FX pair, e.g. USD/JPY; null means use request.'},
        'offset': {'type': ['integer', 'null'], 'description': 'Zero or returned next_offset.'},
    }, 'required': ['request', 'period', 'currencies', 'offset'], 'additionalProperties': False},
}]


def owner_news_tools(tools, user_id, owner_id):
    return [tool for tool in tools if tool.get('name') != NEWS_NAME or user_id == owner_id]


def _normalize_us(value):
    # Capital US, dotted abbreviations and a country after 'for'/'broader' are
    # distinct from the pronoun in 'show us the news'.
    text = re.sub(r'\bUS\b|\b(?i:usa|u\.s(?:\.a)?|united states(?: of america)?)\b\.?', 'USD', str(value or ''))
    text = re.sub(r'\b(for|broader|the|any|on|about) us\b', r'\1 USD', text, flags=re.I)
    return re.sub(r'^(?:and )?us(?=[?.! ]*$|\s+(?:news|calendar|releases)\b)', 'USD', text, flags=re.I)


def _broader(text):
    return bool(re.search(r'\b(?:broader|all impacts?|all impact levels|full calendar)\b', text, re.I)
                and not re.search(r'\b(?:red.folder|high.impact)\b', text, re.I))


def is_news_request(text):
    """Keep a news question replied to a shift prompt out of the journal."""
    text = _normalize_us(text).strip()
    text = re.sub(r'^(?:(?:hey|gbop|please)[,\s]+)+', '', text, flags=re.I)
    if re.fullmatch(r'(?:the )?broader (?:USD|US)(?: (?:calendar|news|releases))?(?: (?:this week|next week|today|tomorrow))?[?.! ]*', text, re.I):
        return True
    text = text.lower()
    if re.search(r'\b(?:journal|save|edit|delete|send|post|subscribe|alert me|price|entry|stop loss|my trade|my risk|'
                 r'charts?|ranges?|candles?|setups?|positions?|trade history|watch|signals?|bias|technical analysis)\b', text):
        return False
    if re.match(r'^(?:usd|eur|gbp|jpy|cad|aud|nzd|chf|cny)(?:[ /-]?[a-z]{3})? (?:economic )?(?:news|calendar|releases)\b', text):
        return True
    starts_request = bool(re.match(r'^(?:do we|do i|any|anything|what|when|is there|are there|'
                                  r'can you|this week|next week|today|tomorrow|pull|show|check|tell|give|list|news|economic calendar|red.folder)\b', text))
    if not starts_request:
        return False
    if re.search(r'\b(?:news|economic calendar|red.folder|economic releases|high.impact events|usd (?:economic )?calendar)\b', text):
        return True
    if not re.match(r'^(?:any|anything)\b', text):
        return False
    short = re.sub(r'^(?:any|anything)\s+(?:(?:for|on|about)\s+)?', '', text)
    short = re.sub(r'\s+(?:this week|next week|today|tomorrow|remaining this week)$', '', short.rstrip('?.! '))
    try:
        if not parse_currencies(short):
            return False
        parse_currencies(short, explicit=True)
        return True
    except ValueError:
        return bool(re.fullmatch(r'[a-z]{3}\s*[/\-]?\s*[a-z]{3}', short))


def parse_currencies(value, *, explicit=False):
    text = _normalize_us(value).upper()
    # Longest names first prevents "Canadian dollar" from becoming USD.
    for name in sorted(ALIASES, key=len, reverse=True):
        text = re.sub(r'\b' + re.escape(name) + r'\b', ALIASES[name], text)
    codes = '|'.join(sorted(CURRENCIES))
    pair = re.compile(rf'\b({codes})\s*[/\-]?\s*({codes})\b')
    text = pair.sub(r'\1 \2', text)
    found = tuple(sorted(set(re.findall(rf'\b({codes})\b', text))))
    # An unsupported pair must not silently broaden to all currencies or only
    # one half of the pair. Do not treat ordinary three-letter prose as codes.
    for left, right in re.findall(r'\b([A-Z]{3})\s*[/\-]\s*([A-Z]{3})\b',
                                  str(value or '').upper()):
        if left not in CURRENCIES or right not in CURRENCIES:
            raise ValueError('Unsupported currency/pair. Use USD, EUR, GBP, JPY, CAD, AUD, NZD, CHF or CNY.')
    if re.search(rf'\b(?:(?:{codes})[A-Z]{{3}}|[A-Z]{{3}}(?:{codes}))\b', text):
        raise ValueError('Unsupported currency/pair. Specify supported currencies such as USD/JPY.')
    if explicit:
        remainder = re.sub(rf'\b({codes})\b|[\s,;/&+\-]+', '', text)
        if remainder or not found:
            raise ValueError('Specify supported currency codes or a pair such as USD/JPY.')
    return found


def _period(text):
    text = text.lower()
    return ('next_week' if re.search(r'\bnext week\b', text) else
                 'remaining_week' if re.search(r'\b(rest of|remaining|left this)\b.*\bweek\b', text) else
                 'this_week' if re.search(r'\b(this week|week ahead|week-ahead)\b', text) else
                 'tomorrow' if re.search(r'\btomorrow\b', text) else
                 'today' if re.search(r'\b(today|tonight)\b', text) else None)


def request_scope(args, now):
    text = str(args.get('request') or '')
    requested = _period(text)
    selected = args.get('period')
    if selected is not None and selected not in PERIODS:
        raise ValueError('Unsupported calendar period.')
    if selected and requested and selected != requested:
        raise ValueError('The requested period and tool period disagree; keep the user’s actual period.')
    period = requested or selected or ('this_week' if _broader(text) else 'remaining_week')
    now = now.astimezone(NY)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start, end = week_start(now), week_start(now) + timedelta(days=7)
    if period == 'next_week' and now.weekday() != 6:
        start, end = end, end + timedelta(days=7)
    elif period == 'remaining_week':
        start = now
    elif period in ('today', 'tomorrow'):
        start = midnight + timedelta(days=int(period == 'tomorrow'))
        end = start + timedelta(days=1)
    inferred = parse_currencies(text)
    explicit = args.get('currencies')
    currencies = parse_currencies(explicit, explicit=True) if explicit else inferred
    if inferred and currencies != inferred:
        raise ValueError('Keep both currencies from the requested pair.')
    return period, start, end, currencies


def calendar_result(snapshot, *, now, period, start, end, currencies=(), offset=0, page_size=12, broader=False):
    freshness = snapshot.freshness(now)
    covers = bool(snapshot.start and snapshot.start <= start and snapshot.end >= end)
    overlaps = bool(snapshot.start and snapshot.start < end and snapshot.end > start)
    coverage = 'complete' if covers and not snapshot.issues else 'partial' if overlaps else 'unavailable'
    entries = [e for e in snapshot.events
        if (start.timestamp() <= e.when.timestamp() < end.timestamp() or (e.time_status != 'scheduled'
            and start.date() == e.when.date() and e.when < end))
        and (broader or e.impact == 'High') and (not currencies or e.currency in currencies)]
    entries.sort(key=lambda e: (e.when.timestamp(), e.currency, ('High', 'Medium', 'Low').index(e.impact), e.title))
    rows = []
    for event in entries[offset:offset + page_size]:
        display = event.when.strftime('%a %b %-d, %Y') + ' · '
        if event.time_status == 'scheduled':
            display += event.when.strftime('%-I:%M %p %Z') + ' (New York)'
        else:
            display += {'tentative': 'Tentative — time not fixed', 'all_day': 'All day',
                        'time_unavailable': 'Time unavailable'}[event.time_status] + ' (New York)'
        rows.append({'title': event.title, 'currency': event.currency, 'impact': event.impact,
                     'date_ny': event.when.date().isoformat(),
                     'scheduled_at_ny': event.when.isoformat() if event.time_status == 'scheduled' else None,
                     'time_status': event.time_status, 'display_time': display})
    verified_empty = freshness == 'fresh' and coverage == 'complete' and not entries
    warnings = []
    if freshness != 'fresh':
        warnings.append('Calendar freshness is ' + freshness + '; do not conclude there is no news.')
    if coverage != 'complete':
        warnings.append('Requested window coverage is ' + coverage + '; missing events are not a verified empty schedule.')
    if snapshot.issues:
        warnings.append('Calendar validation: ' + ', '.join(snapshot.issues) + '.')
    return {'ok': True, 'period': period, 'timezone': 'America/New_York',
        'week_convention': 'Sunday–Saturday, New York; on Sunday, this week and next week both mean the upcoming trading week. Always state the date window.',
        'window_start_ny': start.isoformat(), 'window_end_exclusive_ny': end.isoformat(),
        'currencies': list(currencies), 'impact': 'High, Medium, Low' if broader else 'High / red-folder only',
        'freshness': freshness, 'coverage': coverage, 'source': snapshot.source,
        'retrieved_at': snapshot.retrieved_at.isoformat() if snapshot.retrieved_at else None,
        'source_at': snapshot.source_at.isoformat() if snapshot.source_at else None,
        'source_window_start_ny': snapshot.start.isoformat() if snapshot.start else None,
        'source_window_end_exclusive_ny': snapshot.end.isoformat() if snapshot.end else None,
        'verified_no_matching_events': verified_empty, 'warnings': warnings,
        'events': rows, 'matching_count': len(entries),
        'has_more': offset + len(rows) < len(entries),
        'next_offset': offset + len(rows) if offset + len(rows) < len(entries) else None}


def economic_news_tool(user_id, owner_id, args, *, now=None, snapshot=None):
    if not owner_id or user_id != owner_id:
        return {'ok': False, 'error': 'Economic-news recall is currently enabled only for the owner’s private conversation.'}
    now = now or datetime.now(NY)
    try:
        period, start, end, currencies = request_scope(args, now)
        offset = args.get('offset') or 0
        if type(offset) is not int or not 0 <= offset <= 500:
            raise ValueError('Invalid calendar page offset.')
    except (ValueError, TypeError) as exc:
        return {'ok': False, 'error': str(exc)}
    return calendar_result(snapshot if snapshot is not None else get_calendar_snapshot(),
        now=now, period=period, start=start, end=end, currencies=currencies, offset=offset,
        broader=_broader(str(args.get('request') or '')))


def _direct_request(text, history):
    """Only use consecutive calendar turns. Never use generated dates as instructions."""
    text = str(text or '').strip()
    prior = next((item.get('content') or item.get('text') or ''
                  for item in reversed(history) if item.get('role') == 'user'), '')
    previous_news = is_news_request(prior)
    followup = previous_news and re.fullmatch(
        r'(?:(?:and|what about|how about|just|for) )?(?:us|usd|eur|jpy|gbp|aud|cad|chf|cny|nzd|'
        r'today|tomorrow|next week|this week|rest of the week)[?.! ]*', _normalize_us(text), re.I)
    if not followup and not is_news_request(text):
        return None
    if re.search(r'\b(?:headlines?|breaking|politics|earnings|crypto news|sports|weather|sentiment|'
                 r'why|explain|journal|what happened|analy[sz]e|yesterday|last week)\b', text, re.I):
        return None
    args = {'request': text}
    if previous_news and (followup or _broader(text) or re.match(r'^(?:any|anything) for\b', text, re.I)):
        if not _period(text):
            args['period'] = _period(prior)
        if followup and _period(text):
            args['currencies'] = ' '.join(parse_currencies(prior)) or None
            if _broader(prior):
                args['request'] = 'broader ' + text
    return args


def _safe_title(title):
    # Calendar titles are external text. Keep them on one line and inert in Discord.
    return ' '.join(title.split()).translate(str.maketrans('@<>', '＠‹›'))[:150]


def direct_calendar_reply(user_id, owner_id, text, history=(), *, now=None, snapshot=None):
    """Answer plain private calendar questions without relying on model tool selection."""
    if not owner_id or user_id != owner_id:
        return None
    now = now or datetime.now(NY)
    try:
        args = _direct_request(text, history)
        if args is None:
            return None
        period, start, end, currencies = request_scope(args, now)
    except ValueError as exc:
        return str(exc)
    data = snapshot if snapshot is not None else get_calendar_snapshot()
    result = calendar_result(data, now=now, period=period, start=start, end=end,
        currencies=currencies, broader=_broader(args['request']), page_size=len(data.events))
    last = end - timedelta(days=1)
    window = start.strftime('%b %-d')
    if period == 'remaining_week':
        window += start.strftime(' from %-I:%M %p')
    if start.date() != last.date():
        window += last.strftime(' – %b %-d')
    scope = ', '.join(currencies) or 'All currencies'
    counts = f"{result['matching_count']} listed"
    if _broader(args['request']) and result['events']:
        high = sum(r['impact'] == 'High' for r in result['events'])
        counts += f" ({high} high)"
    # A failed or incomplete lookup is never a zero-event finding.
    if not result['events'] and not result['verified_no_matching_events']:
        counts = 'schedule unverified'
    lines = [f"**{scope} · {window}, {last.year} · New York**",
             f"Forex Factory · {result['impact']} · {counts}"]
    if data.source_at:
        label = 'Mirror' if data.source.startswith('github') else 'Retrieved'
        lines.append(label + data.source_at.astimezone(NY).strftime(' %b %-d at %-I:%M %p %Z'))
    if result['freshness'] != 'fresh':
        lines.append(f"Calendar data is {result['freshness']}. I can’t verify the current schedule.")
    if result['coverage'] != 'complete':
        lines.append(f"Coverage is {result['coverage']} for these dates. Releases may be missing.")
    if result['verified_no_matching_events']:
        lines.append('No matching events in this verified calendar window.')
    day = None
    for row in result['events']:
        if row['date_ny'] != day:
            day = row['date_ny']
            lines.append('\n**' + datetime.fromisoformat(day).strftime('%a %b %-d') + '**')
        at = datetime.fromisoformat(row['scheduled_at_ny']).astimezone(NY) if row['scheduled_at_ny'] else None
        stamp = (at.strftime('%-I:%M %p %Z') if at
                 else row['display_time'].split(' · ')[-1].replace(' (New York)', ''))
        label = '**High**' if row['impact'] == 'High' else row['impact']
        market = '' if len(currencies) == 1 else row['currency'] + ' · '
        lines.append(f"• {stamp} · {market}{label} · {_safe_title(row['title'])}")
    return '\n'.join(lines)


def owner_shift_calendar(snapshot, now, *, phase, shift):
    """One compact field inside an existing owner DM; never another delivery.

    Post-night reports include the previous evening's calendar day. A week
    rollover can lack that earlier coverage and is explicitly qualified.
    """
    now = now.astimezone(NY)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if phase == 'post' and shift == 'night':
        start -= timedelta(days=1)
    end = week_start(now) + timedelta(days=7)
    result = calendar_result(snapshot, now=now, period='shift_and_week', start=start, end=end, page_size=500)
    lines = [f"Red-folder calendar · {start:%b %d}–{end - timedelta(days=1):%b %d} · New York"]
    if result['freshness'] != 'fresh' or result['coverage'] != 'complete':
        lines.append(f"{result['freshness'].capitalize()} / {result['coverage']} coverage; no empty-schedule conclusion.")
    elif result['verified_no_matching_events']:
        lines.append('No matching high-impact events in this verified calendar window.')
    if snapshot.source_at:
        lines.append('Calendar as of ' + snapshot.source_at.astimezone(NY).strftime('%b %d %-I:%M %p %Z'))
    # Keep a useful past-day recap and upcoming heads-up without repeating rows.
    past = [r for r in result['events'] if r['scheduled_at_ny'] and
            datetime.fromisoformat(r['scheduled_at_ny']) < now]
    future = [r for r in result['events'] if r not in past]
    selected = (past[-2:] if phase == 'post' else []) + future[:4]
    shown = 0
    for row in selected:
        line = f"• {row['display_time']} · {row['currency']} · {_safe_title(row['title'])}"
        if sum(len(x) + 1 for x in lines) + len(line) > 820:
            break
        lines.append(line)
        shown += 1
    omitted = result['matching_count'] - shown
    if omitted:
        lines.append(f"{omitted} other listed events; ask for this week’s news for the full calendar.")
    if not result['matching_count'] and not result['verified_no_matching_events']:
        lines.append('No matching rows available; the schedule is not verified empty.')
    return '\n'.join(lines)


def calendar_excerpt(text, limit):
    """Never rewrite a truncated week as today or lose a coverage warning."""
    if len(text) <= limit:
        return text
    notice = "More calendar details: ask for this week’s news."
    lines = []
    for line in text.splitlines():
        if len('\n'.join(lines + [line, notice])) > limit:
            break
        lines.append(line)
    if len(lines) < 3:
        return "Calendar details need more space; ask for this week’s news."
    return '\n'.join(lines + [notice])
