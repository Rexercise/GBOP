"""Lossless fallback for explicit narrative assertions, never execution records.

The model still extracts complex stories. These narrow fallbacks prevent clear
member titles and confirmed entry narration from disappearing when it omits keys.
"""
from copy import deepcopy
import re


def explicit_title(raw):
    source = raw or ''
    patterns = (r'(?:^|[.;!?\n]\s*)Title:\s*([^.;!?\n]{1,160})(?=[.;!?\n]|$)',
                r'\b(?:title|name)\s+(?:this|that|it|the journal)\s+["“]?([^.;!?\n]{1,160})(?=[.;!?\n]|$)',
                r'\b(?:change|set|update)\s+(?:the\s+)?title\s+to\s+["“]?([^.;!?\n]{1,160})(?=[.;!?\n]|$)')
    found = []
    for pattern in patterns:
        for match in re.finditer(pattern, source, re.I):
            prefix = '' if match[0][:1] in '.;!?\n' else re.split(r'[.;!?\n]',source[:match.start()])[-1]
            if re.search(r"\b(?:don't|do not|not|never|maybe|could|should|might|would|if)\b", prefix, re.I):
                continue
            value = match[1].strip(' \t"“”')
            if not re.search(r'\b(?:maybe|unknown|unsure|or)\b', value, re.I):
                found.append((match.start(), value))
    return max(found)[1] if found else None



def retain_reported_facts(raw, values, draft, before, prior_provenance):
    """Run after extraction; current explicit wording wins over stale model keys."""
    source = raw or ''
    proof = prior_provenance.get('title') or {}
    title = explicit_title(source)
    if title:
        values['title'] = title
        draft['provenance']['title'] = {'kind':'explicit', 'source':'member_title', 'evidence':title}
        draft['suppressed_fields'] = [k for k in draft['suppressed_fields'] if k != 'title']
    elif before.get('title') and proof.get('source') == 'member_title' and 'title' not in draft['suppressed_fields']:
        values['title'] = before['title']
        draft['provenance']['title'] = deepcopy(proof)
    # One reported entry is not a priced/risked execution. Never add another entry
    # from a repeated assertion or resolve a hypothetical/rejected entry model.
    confirmed = re.search(r'(?:^|[.;!?\n]\s*)Entry confirmed:\s*there was an entry\s*[.!]?(?:\s|$)', source, re.I)
    if confirmed and not values.get('entries') and not before.get('entries'):
        values['entries'] = [{'entry_index':1, 'notes':source}]
        draft['provenance']['entries'] = {'kind':'explicit', 'source':'member_entry_confirmation', 'evidence':confirmed[0].strip()}
    # Preserve labeled lessons as reported context if extraction left it empty.
    # This is not independent verification of any setup, price action or result.
    lessons = re.search(r'(?:^|[.;!?\n]\s*)Lessons:\s*([^\n]+)', source, re.I)
    if lessons and not values.get('context_notes') and 'context_notes' not in draft['suppressed_fields']:
        values['context_notes'] = lessons[1].strip()
        draft['provenance']['context_notes'] = {'kind':'explicit', 'source':'member_reported_lessons', 'evidence':lessons[0].strip()}


def guard_adverse_move(patch, words):
    """Drop unsupported terminal claims before merging, never erase prior facts."""
    text = (words or '').replace('’', "'")
    if not re.search(r'\b(?:dumped on|(?:went|moved|turned|ran|pushed|going|moving) against (?:me|us)|'
                     r'(?:in|into) drawdown|underwater)\b', text, re.I):
        return patch
    if not isinstance(patch,dict) or not isinstance(patch.get('entries',[]),list):
        return patch
    if any(not isinstance(e,dict) or not isinstance(e.get('events',[]),list)
           or any(not isinstance(event,dict) for event in e.get('events',[])) for e in patch.get('entries',[])):
        return patch  # let normal schema validation retain the raw passage
    patch = deepcopy(patch)
    positive = re.sub(r"\b(?:didn't|did not|haven't|have not|never|not|no|without|if|almost|might|could)"
                      r"[^.;!?,\n]*", '', text, flags=re.I)
    positive = re.sub(r'\b(?:stop[- ]loss|take[- ]profit|unrealized (?:profit|loss)|floating loss)\b', '', positive, flags=re.I)
    result = re.search(r'\b(?:lost|won|loss|winner|loser|win|profitable|profit|breakeven|break even|'
                       r'stopped (?:me |us )?out|hit (?:my |our )?stop|stop (?:got )?hit|realized)\b|'
                       r'(?:exited|closed|out|finished|netted|made|down|up) (?:for |at )?[-+$]?\s*\d+(?:\.\d+)?\s*(?:r|usd|dollars)\b', positive, re.I)
    exit_report = re.search(r'\b(?:closed|exited|sold|got out|took off|flattened|out of the trade)\b', positive, re.I)
    if not result:
        if patch.get('reported_outcome') not in (None, 'open', 'unknown'):
            patch.pop('reported_outcome')
        patch.pop('result_r', None)
        if isinstance(patch.get('accounting'), dict):
            patch['accounting'].pop('realizations', None)
            patch['accounting'].pop('realized_complete', None)
            if not exit_report and patch['accounting'].get('position_status') in ('closed','partially_closed'):
                patch['accounting'].pop('position_status')
            if not patch['accounting']:
                patch.pop('accounting')
        for entry in patch.get('entries', []):
            entry.pop('pnl_text', None)
        if not exit_report:
            for item in [patch, *patch.get('entries', [])]:
                if item.get('status') in ('closed', 'partially_closed', 'loss', 'stopped_out'):
                    item.pop('status')
                item.pop('reported_exit_at', None)
                item.pop('reported_exit_time_text', None)
                if item.get('events'):
                    item['events'] = [e for e in item['events'] if e.get('kind') == 'stop_adjustment']
    return patch
