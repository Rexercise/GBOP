"""Progressively saved member journals; finalization never invents executions."""
from copy import deepcopy
from datetime import date, datetime, timezone
from dataclasses import dataclass
import json
import math
import re
from uuid import uuid4

from gbop_voice_web.journal_context import binding, JournalTarget, JournalThesisTarget, JournalBinding, journal_transaction
from gbop_voice_web import journal_drafts
from gbop_voice_web.journal_accounting import closeout as account_closeout
from gbop_voice_web.journal_numbers import resolve_journal_selector
from gbop_voice_web.trade_photos import schema, STR, NUM

STORY_NAMES = {'stage_journal_story', 'get_journal_story', 'save_journal_story'}
FIELDS = {'accounting','asset','direction','play','trade_date','session','context_notes','evidence_notes','decision_notes','thesis_invalidation','invalidation_boundary','reported_outcome','objective','objective_status','title','reported_entry_at','reported_exit_at','reported_entry_time_text','reported_exit_time_text','time_zone','result_r'}
ENTRY_FIELDS = {'events','entry_kind','entry_index','entry_model','candle_label','risk_r','risk_text','objective','status','pnl_text','notes','reported_entry_at','reported_exit_at','reported_entry_time_text','reported_exit_time_text'}
STORY_PROMPT = """
PROGRESSIVE PRIVATE JOURNALING
As soon as a member starts journaling, FIRST call stage_journal_story to save the
whole narration as an unfinished, editable journal BEFORE any follow-up question.
This uses the existing conversation, with no extra command, form or save step.
For voice, raw_story must faithfully transcribe the current journaling passage;
never put unrelated conversation, imagined wording, passwords or audio in it.
Typed member wording is captured by the server. Fresh trade narration starts a
new journal by default. Never offer an old/new menu or look up similar trades.
Use new_draft=true, no draft_id or trade_number for a fresh story. For follow-ups
patch the SAME draft_id. Retrieve a prior journal only on an explicit request to
resume, add or correct it. Clarify once only if that target is ambiguous.
Keep missed setups separate from the position taken. Adverse movement alone
does not establish an exit or loss. Leave status, P/L and outcome unknown.
Keep 'today' in the first passage. Read the absolute New York date in the recap
before explicit finalization. Never ask again for a date already supplied.
Silently repair extraction mistakes. Never narrate tool retries or worker state.
RANGE REFERENCES: retain the member's range wording in raw_story. The server can
resolve supported named New York windows without technical IDs. When range_next_tool
is resolve_market_range, call it with the member's words, then read this same draft.
journal_range distinguishes verified market snapshots from unverified descriptions;
neither implies a fill, setup validity or outcome. Ask only one focused range
clarification when needed. Missing/unsupported market data must never block saving
the narrative. Replace a saved range only on explicit correction of that same
Trade #; preserve other records and the returned range correction history.
Listen through the entire narration and self-corrections before speaking. Capture
first, then use one short recap only when the member finishes or requests it.
Do not interrupt an unfinished correction, repeat intake menus, or ask for facts
already supplied. A correction needs a brief acknowledgment of what changed,
not another full checklist. Missing optional fields do not demand a question.
Read back supported asset/date/play/title/direction briefly and invite correction.
Structure custom title/direction/confirmed entry. In raw_story and reported notes,
keep parent dates, purge order, return-inside and countertrend reasons; do not
compress them to a setup label. Uncertain entry model stays uncertain.
Use evidence_notes for the member's stated reasons/evidence and decision_notes for
what they chose and why. Preserve uncertainty; reported evidence is not verified
market evidence. Never invent a decision from a later price move or an outcome.
For reported Double Boneless (one asset holds both sides while its counterpart
qualifies as Double Purge) or Boneless Double Purge (opposing purges split across
the pair, neither individually Double Purge), keep the underlying play in play.
V1 shows both purges on one chart and neither on its counterpart; V2 needs both
charts to show the opposite-side purges. Keep that distinction in reported notes.
Preserve the exact descriptor and both legs' assets, sides, ranges, timing and qualification in
context_notes/evidence_notes as supplied. A missing leg stays unverified, never
invented. The descriptor alone supplies no direction, entry, tier, V6 or outcome.
Before finalizing, read the returned review_before_finalize compactly and invite
corrections. If it has already been read and is unchanged, do not repeat it or ask
for a second confirmation. Durable unfinished capture happens first; distinguish
that from the later finalized Trade #. Optional missing fields never block saving.
NAS means NAS100; keep the exact name 9ate8. A context downside target alone is
not proof of the member's short, especially for a hedge/countertrend entry. Infer
position direction from the member's words or trustworthy chart/setup evidence
explicitly tied to THIS trade. Young Lefty and 9ate8 can be bullish or bearish;
their names, a downside target, or an unrelated market bias never choose direction.
For a double purge, report the side the member attempted. Keep the original
setup as context. An attempted reversal alone confirms no fill or outcome.
Use the member's earlier words and current owned draft before asking. If the
member identifies a reviewed setup, check its verified asset/date/range evidence
with the existing market tools, then restage the SAME draft before a direction
question. Do not invent a date/asset, use another member's context, or turn an
unverified chart interpretation into evidence. Mixed or missing evidence gets
one precise question: "Was your position bullish (long) or bearish (short)?"
Read back a supported direction briefly and continue; do not demand another yes.
Explicit member corrections override inferred direction and must carry through
later patches, entries, summary, and finalization on that same journal. Leave a
different trade separate. Keep ambiguous direction unknown; it never blocks saving.
STRUCTURED EXECUTION NARRATIVE: Do not leave reported executions only in notes.
Use one stable entry_index per explicitly reported position/fill; entry_kind can
be initial, reentry or add_on. A partial and its remaining runner belong to that
same entry, not two additional fills. Store each stated management event in the
entry's events array with a stable event_index and kind partial_exit, runner_exit,
exit or stop_adjustment. Event fields objective, status, pnl_text, quantity_text,
notes and reported_time_text preserve only what the member actually supplied.
A reentry/add-back is a separate entry only when explicitly reported. Repeated
mentions/corrections update the same entry/event IDs; never append duplicates.
On an unfinished draft, clear_fields entries.1.events.2.pnl_text retracts one
event field, and entries.1.events.2 retracts only that mistaken event.
Leave price, size, risk, currency, exact time and overall result unknown unless
reported. A stopped runner with slight profit is not an overall trade win. A
cash amount without units stays unqualified text, never assumed currency or R.
Keep the first target, optional further draw and its non-delivery distinct in
objective/context_notes/events. Interpretation and rejected classifications stay
clearly marked as reported context, not verified GTOP classifications.
Patch new/corrected facts only, keeping stable entry_index values. Corrections keep
raw narration and an audit trail. Never infer risk, P/L, results, fills, closure,
or historical dates. Preserve approximate/cross-midnight time wording verbatim;
a candle label is not a fill timestamp. Ask once only for a material missing fact,
then use one recap. Leave skipped or optional details unknown.
Respect explicit do-not-record/preview-only requests; those remain session-only.
Never claim durable saving if persisted is false or a tool returns an error.
Unfinished drafts stay out of performance and execution records. save_journal_story
FINALIZES only on an explicit save/finalize/finish request. Starting to journal does
not finalize it. Finalization may keep unknowns null. Confirm the actual returned
Trade # and receipt. On a stalled save check that exact draft once without
repeating the write. If still unverified, say so and offer to resume that draft;
never create another trade just because an answer was interrupted. open_trade,
add_entry and close_trade remain for separately grounded actual executions with
known required facts, never substitutes for narrative capture.
R IS OPTIONAL: save single-entry and multi-entry journals immediately with or
without risk or result R. Say "R unknown" when absent, never zero. Do not ask for
R as a prerequisite to saving. Later reported risk amounts go in entry risk_text
with units; profit/loss amounts go in pnl_text. Also structure explicitly supplied account/risk/cash facts in accounting using the account tools. Use result_r only for an explicitly
reported overall R result; never calculate it from an assumed risk budget.
To retract a reported R, use clear_fields: entries.1.risk_r for entry 1 risk,
result_r for the overall result. These corrections also work on a saved journal
and keep its Trade #. If "remove the R" is ambiguous, retain the narration and
ask at most one brief clarification about risk versus result; saving still works.
Use stage_journal_story for narration even if it describes only one execution.
For voice, retain the member's new/separate-trade request in raw_story as well as
the trade facts. If an existing update is ambiguous, retain the draft and resolve
the intended target on the SAME draft_id. Never switch to open_trade or demand R/tier
merely because narrative staging needs correction. A draft is not an execution.
"""


@dataclass(frozen=True)
class StoryPayload:
    """Server-built, not an accepted JSON tool argument."""
    encoded: str
    new_trade: bool = False
    storage_revision: int | None = None
    provenance: dict | None = None


def _save_optout(text):
    return bool(text and re.search(r"\b(?:don't|do not|never|not yet|hold off(?: on)?)\s+(?:save|saving|record|recording|log|logging|persist)|\b(?:cancel|stop)\s+(?:the\s+)?(?:save|saving|recording)|\b(?:just draft|draft only|preview only)\b",text.replace('’',"'"),re.I))


def _new_trade_request(text, *, answering=False):
    if answering and re.fullmatch(r"\s*(?:(?:yes|separate|new)[, .!]*)+\s*",text or "",re.I) and re.search(r"\b(?:separate|new)\b",text or "",re.I):
        return True
    for match in re.finditer(r'\b(?:new|separate|different|another)\s+(?:(?:reported|real|actual)\s+)?trade\b',text,re.I):
        prefix=re.split(r'[.;!?]',text[:match.start()])[-1]
        if not re.search(r"\b(?:not|no|never|isn't|is not|don't|do not|without)\b(?:[ ,]+[\w’'-]+){0,6}[ ,]*$",prefix,re.I):
            return True
    return False


def _new_draft_request(text):
    """Recognize a current request for a separate narrative, not a new trade.

    Check the member's words (typed text wins over model-provided narration),
    allowing ordinary modifiers and synonyms instead of adjacent magic words.
    A reference, quotation, refusal or conditional is not a creation request.
    Trade identity and finalization still have their own independent guards.
    """
    value = str(text or '').replace('’', "'").replace('-', ' ')
    value = re.sub(r'"[^"\n]*"|“[^”\n]*”|(?<!\w)\'[^\'\n]*\'(?!\w)', ' ', value)
    if re.search(r"\b(?:actually\s*[, ]+no|never mind|nevermind|cancel that|don't do that|do not do that)\b", value, re.I):
        return False
    target = r'(?:journal(?:\s+entry)?|draft|story|entry|note)'
    # 'Another unfinished one' is meaningful only with a journal referent.
    if re.search(r'\b(?:journal|draft|story)\b', value, re.I):
        target = r'(?:' + target + r'|one)'
    separate = r'\b(?:brand\s+new|new|fresh|separate|different|another)\s+(?:[\w]+\s+){0,4}?' + target + r'\b'
    polite = r'(?:(?:please|okay|ok|yes|yeah|sure)[,\s]+)*'
    action = r'(?:start|begin|open|create|make|write|keep|put|journal|log|record|capture)\b'
    request = (polite + r'(?:(?:(?:can|could|would|will)\s+(?:you|we)\s+(?:please\s+)?|'
               r"(?:let's|lets|let us)\s+|go ahead and\s+)?" + action +
               r"|I\s+(?:want|need|would like|'d like)\b|I'd\s+like\b)")
    for clause in re.split(r'[.;!?\n]', value):
        clause = clause.strip()
        if not re.match(request, clause, re.I):
            continue
        for match in re.finditer(separate, clause, re.I):
            prefix, suffix = clause[:match.start()], clause[match.end():]
            if re.search(r"\b(?:not|no|never|don't|dont|without|if|unless|when)\b", prefix, re.I):
                continue
            if re.search(r'\b(?:explain|explaining|discuss|discussing|about|how|example|correct|correction|edit|update|changes)\b', prefix, re.I):
                continue
            if re.match(r'\s+(?:if|unless|when)\b', suffix, re.I):
                continue
            if re.match(r'\s+(?:template|example|format|wording)\b', suffix, re.I):
                continue
            return True
    return False


def _finalize_request(text):
    if text is None:
        return False  # Audio finalization must quote the member's explicit request.
    if _save_optout(text):return False
    # Natural spoken acknowledgments may precede the explicit action. A bare
    # assent, conditional, quotation or a past-tense report is not permission.
    text=text.replace('’', "'")
    return bool(re.search(r"(?:^|[.;!?]\s*)(?:(?:please|okay|ok|yes|yeah|yep|sure)[, ]+)*(?:(?:can|could|would) you (?:please )?|(?:let's|lets|let us) |go ahead and )?(?:save|finalize|finalise|finish|complete)\b(?!\s+(?:if|when|unless)\b)",text,re.I))


def _journaling_request(text):
    return bool(text and not _save_optout(text) and re.search(
        r"(?:^|[.;!?]\s*)(?:(?:please|okay|ok|yes)[, ]+|(?:can|could|would) you (?:please )?|(?:let's|lets|let us) |I (?:want|need|would like) to |I'd like to )?(?:journal|log|record|document|resume|continue)\b.*(?:journal|trade|story|entry|\bI\b|NAS|bought|sold)|^(?:journal|log)\b",text,re.I))


def fresh_narration(text):
    """Identify a journal opener or a first-person trade, never a tool flag."""
    if not isinstance(text,str) or _save_optout(text):
        return False
    text = re.sub(r'"[^"\n]*"|“[^”\n]*”|(?<!\w)\'[^\'\n]*\'(?!\w)', ' ', text.replace('’', "'"))
    text = re.sub(r'^\s*(?:gbop|gbap)[,\s]+', '', text, flags=re.I)
    if re.search(r"\b(?:resume|continue|correct(?:ion)?|update|edit|append|add to|same trade|"
                 r"existing (?:trade|journal)|(?:reported|previous|earlier|old) (?:trade|journal)|trade (?:number|no\.)\s*\d+|scratch that|"
                 r"not a (?:new|separate)|hypothetical|example|pretend|imagine|suppose|never mind|cancel that)\b"
                 r"|\btrade\s*#\s*\d+|\b(?:re[- ]?entry|re[- ]?entered|added to)\b", text, re.I):
        return False
    if re.fullmatch(r'\s*(?:a )?(?:separate (?:new )?|new |fresh )journal(?: entry)?[.!\s]*', text, re.I):
        return True
    if _journaling_request(text) and re.search(
            r"\b(?:journal|log|record|document) (?:my |today's )(?:\w+ ){0,3}trades?\b", text, re.I):
        return True
    # Limit negation to the lead-in. A later "it didn't work" is still a trade.
    for clause in re.split(r'[.;!?\n]', text):
        match = re.search(r"\b(?:I|we)\s+(?:just |also )?(?:traded|shorted|went (?:for|long|short)|"
                          r"caught|entered (?!at|around|about|near)|opened (?!the chart)|"
                          r"(?:bought|sold|took) (?!half|profit|a partial|a loss|it off|some|the rest))\b", clause, re.I)
        if match and not re.search(r"\b(?:if|unless|would have|maybe|said|never|don't|do not|not a|didn't|did not)\b",
                                   clause[:match.start()], re.I):
            return True
    # Spoken fragments can be complete trade narratives without a verb.
    # A bare asset/bias update is not sufficient to override a prior target.
    from gbop_voice_web.journal_inference import _ASSETS, _PLAYS, _NON_ACTUAL, _positive_mentions
    return bool(not _NON_ACTUAL.search(text) and '?' not in text
                and _positive_mentions(text,_ASSETS) and _positive_mentions(text,_PLAYS)
                and re.search(r'\b(?:long|short|bullish|bearish|entry|filled)\b', text, re.I)
                and not re.search(r'\b(?:missed|watched|skipped|review|show|their|his|her)\b', text, re.I))


def journal_today(text, timestamp):
    """Resolve an explicit journal day, not a chart reference or save time."""
    if timestamp is None or not text or re.search(
            r"\b(?:yesterday|tomorrow|midnight|timezone|time zone|local time|UTC|GMT|not today|"
            r"last night|last week|earlier this week)\b|\d{4}-\d\d-\d\d", text, re.I):
        return None
    if re.search(r"\b(?:(?:trades?|trading day|day shift|day session|journal) (?:from |for |was |is )?today\b(?!['’]s)"
                 r"|today['’]s (?:trades?|trading day|day shift|day session)\b)", text, re.I) or re.fullmatch(
                     r"\s*(?:it was |that was )?today[.! ]*", text, re.I):
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(timestamp, ZoneInfo('America/New_York')).date().isoformat()
    return None


def _start_story(context, args, text, fresh):
    """A follow-up belongs to the active capture. Never adopt an unrelated draft."""
    current = getattr(context, '_journal_story', None) or {}
    passages = current.get('raw_story', [])
    if passages and passages[-1].get('source_key') == f'{context.session_id}:{context.generation}' and passages[-1]['text'] == text:
        return False  # automatic typed capture followed by structured extraction
    if args.get('draft_id') or args.get('trade_number') is not None:
        return False
    if not fresh:
        return args.get('new_draft') is True
    # A journal opener can be staged before its first narrated execution.
    return not _waiting_for_story(current)


def _waiting_for_story(draft):
    return bool(draft.get('new_trade') and not draft.get('trade_number') and not any(
        draft['values'].get(k) for k in ('asset','play','entries','context_notes','direction','decision_notes','reported_outcome')))


def _bind_loaded(context,draft,*,generation=None):
    with context._lock:
        if generation is not None and not context.current(generation):return draft
        draft['owner']=(*context.owner[:2],context.session_id)
        context._journal_story=draft
        context._journal_recording_paused=bool(getattr(context,'_journal_recording_paused',False) or draft.get('recording_paused',False))
    return draft


def _load_owned(conn,context,args,guild,user):
    current=getattr(context,'_journal_story',None)
    requested=args.get('draft_id') or (current or {}).get('id')
    if current and (current.get('owner')!=(guild,user,context.session_id) or current['id']!=requested):
        current=None
    if current and not current.get('persisted'):
        if current.get('storage_revision') is not None:
            latest=journal_drafts.read(conn,guild,user,requested)
            if not latest:raise ValueError('This draft was discarded or is unavailable. Restore it explicitly before continuing.')
        if requested!=current['id']:raise ValueError('That draft is unavailable in this account.')
        return deepcopy(current)
    rows=journal_drafts.read(conn,guild,user,requested)
    if not rows:
        if requested:raise ValueError('This draft is unavailable or was deleted. It will not be recreated automatically.')
        return None
    if len(rows)>1:
        raise ValueError('Several unfinished journals are available. Read get_journal_story and select the intended draft_id.')
    value=rows[0]
    # A stale conversation must read before applying a patch; do not overwrite
    # another device's correction merely because this process has old state.
    if current and current.get('storage_revision')!=value['storage_revision'] and not args.get('_refresh'):
        raise ValueError('This unfinished journal changed in another conversation. Read the same draft before correcting it.')
    value['owner']=(guild,user,context.session_id)
    return value


def begin_story_turn(context,text,*,generation=None):
    from gbop_voice_web.journal_discard import begin_discard_turn, is_discard_request
    begin_discard_turn(context, text)
    # Never hold a conversation lock while waiting for a DB/member lock.
    with context._lock:
        ticket=context.generation if generation is None else generation
        if not context.current(ticket):return
        draft=deepcopy(getattr(context,'_journal_story',None))
        optout=_save_optout(text)
        if optout:
            context._journal_recording_paused=True
            if draft and draft.get('owner')==(*context.owner[:2],context.session_id):
                context._journal_story['save_authorized']=False
                context._journal_story['recording_paused']=True
        elif _journaling_request(text):context._journal_recording_paused=False
    if optout and draft and draft.get('persisted') and getattr(context,'auth_provider',None):
        db,guild,user=context.auth_provider
        try:
            with journal_transaction(db,{'_journal_binding':JournalBinding(context,ticket)},guild,user,serialize=True) as conn:
                latest=journal_drafts.read(conn,guild,user,draft['id'])
                if latest:
                    value=latest[0];value['save_authorized']=False;value['recording_paused']=True
                    stored=journal_drafts.write(conn,guild,user,value,expected_revision=value['storage_revision'],finalized=value.get('draft_status')=='finalized')
                else:stored=None
            if stored:_bind_loaded(context,stored,generation=ticket)
        except Exception:
            with context._lock:
                if context.current(ticket):context._journal_capture_error='Recording is paused; the earlier saved journal remains unchanged.'
    if is_discard_request(text, context):return
    # The daily organizer owns setup attribution. Never pour a multi-trade
    # passage into the single-trade inference path on the next turn.
    if draft and draft.get('kind') == 'journal_day' and not fresh_narration(text):return
    # Audio has no local transcript; its first stage tool records the passage.
    if not _journaling_request(text) or not getattr(context,'auth_provider',None):return
    if re.search(r'\b(?:my|the|whole|trading) day\b|\b(?:multiple|several|all my) trades\b|\bmy trades (?:from |for )?today\b',text,re.I):
        from gbop_voice_web.journal_day import stage_day
        db,guild,user=context.auth_provider
        try:
            stage_day(db,guild,user,{'day_json':'{}','_journal_binding':JournalBinding(context,ticket)})
        except Exception:
            with context._lock:
                if context.current(ticket):context._journal_capture_error='The daily narration was not retained. Retry capture before claiming it is saved.'
        return
    if len(text.split())<8 and not re.search(r'\b(?:resume|continue|NAS(?:100)?|NASDAQ|SPX|US30|XAUUSD|BTCUSD|EURUSD|9ate8|bought|sold|shorted|entered)\b',text,re.I):return
    if _new_trade_request(text):return
    db,guild,user=context.auth_provider
    try:
        from gbop_voice_web.journal_coach import init_coach
        init_coach(db)
        capture={'story_json':'{}','_journal_binding':JournalBinding(context,ticket)}
        numbers=set(re.findall(r'\btrade\s*#\s*([1-9]\d*)\b',text,re.I))
        if numbers:
            # A named saved trade is a continuation, including after reconnect.
            # Resolve both owned links; never create a second draft or append to
            # whichever unrelated draft happens to be active in this session.
            if len(numbers)!=1:raise ValueError('Select one Trade # before continuing its journal.')
            number=int(next(iter(numbers)))
            with journal_transaction(db,capture,guild,user) as conn:
                selected=resolve_journal_selector(conn,guild,user,trade_number=number)
                if not selected.get('ok'):raise ValueError('Read the intended Trade # before continuing its journal.')
                rows=conn.execute('''SELECT id FROM journal_story_drafts
                    WHERE guild_id=? AND user_id=? AND journal_id=? AND thesis_id=? LIMIT 2''',
                    (guild,user,selected.get('record_id'),selected.get('thesis_id'))).fetchall()
                if len(rows)!=1:raise ValueError('Select the intended journal draft before continuing this trade.')
            capture.update(draft_id=rows[0]['id'],trade_number=number)
        else:
            with context._lock:
                if not context.current(ticket):return
                if draft and draft.get('draft_status')=='finalized':context._journal_story=None
        result=stage_story(db,guild,user,capture)
        with context._lock:
            if context.current(ticket):context._journal_capture_error=None if result.get('ok') else result.get('error')
    except Exception:
        with context._lock:
            if context.current(ticket):context._journal_capture_error='The narration could not be saved. Keep this passage available and retry staging before claiming it is saved.'


def refresh_story_status(context):
    # This is a read-only liveness check. Never hold the conversation lock while
    # waiting on any DB query, including member authorization: speech must cancel.
    with context._lock:
        draft=deepcopy(getattr(context,'_journal_story',None))
        generation,session,owner=context.generation,context.session_id,tuple(context.owner or ())
        auth=context._auth_revision
    if not draft or draft.get('storage_revision') is None or not getattr(context,'auth_provider',None):return
    db,guild,user=context.auth_provider
    def current():
        return (context.current(generation) and context.session_id==session
                and tuple(context.owner or ())==owner and owner[:2]==(guild,user)
                and context._auth_revision==auth
                and (getattr(context,'_journal_story',None) or {}).get('id')==draft['id'])
    try:
        from gbop_voice_web.journal_finalization import _bounded_connection
        from gbop_voice_web.journal_context import member_revision
        with _bounded_connection(db) as conn:
            revision=member_revision(conn,guild,user)
            if auth is not None and revision!=auth:raise ValueError('Member authorization changed.')
            rows=journal_drafts.read(conn,guild,user,draft['id'])
    except Exception:
        with context._lock:
            if current():context._journal_story_unverified=True
        return  # Keep an unsaved private continuation; unavailable is not discarded.
    with context._lock:
        if not current():return
        context._journal_story_unverified=False
        if not rows:
            from gbop_voice_web.journal_discard import _clear_active
            _clear_active(context,draft['id'])
            context._journal_discard_notice='The previous draft is no longer verified as active. Do not recall or recreate cached narration; read current draft state before continuing.'


def story_prompt_context(context):
    from gbop_voice_web.journal_range import summary as range_summary
    if getattr(context,'_journal_story_unverified',False):
        return '\nJOURNAL DRAFT NOTICE: Current draft status could not be verified. Do not recall or resume cached narration until a current read succeeds; the local preview remains retained.'
    notice=getattr(context,'_journal_discard_notice',None)
    if notice:return '\nJOURNAL DRAFT NOTICE: '+notice
    if getattr(context,'_journal_capture_error',None):
        return '\nJOURNAL STORAGE NOTICE: '+context._journal_capture_error
    draft=getattr(context,'_journal_story',None)
    if not draft or draft.get('owner')!=(*context.owner[:2],context.session_id):return ''
    if draft.get('kind') == 'journal_day':
        from gbop_voice_web.journal_day import prompt_context
        return prompt_context(draft)
    if draft.get('draft_status')=='finalized':return ''
    return '\nCURRENT UNFINISHED PRIVATE JOURNAL: '+json.dumps({
        'draft_id':draft['id'],'persisted':draft.get('persisted',False),
        'story':draft['values'],'provenance':draft.get('provenance',{}),**_raw_page(draft),
        'journal_range':range_summary(draft.get('journal_range')),'range_question':draft.get('range_question'),
        'instruction':'Use this ID for follow-ups only. Fresh trade narration starts separately without an identity question. Finalize only on explicit request.'},ensure_ascii=False)


def _direction(value):
    return {'bearish':'Bearish','short':'Bearish','sell':'Bearish',
            'bullish':'Bullish','long':'Bullish','buy':'Bullish'}.get(str(value or '').casefold())


def _story_value(metadata):
    try:
        value=json.loads(metadata or '{}').get('journal_story')
        value=json.loads(value) if isinstance(value,str) else None
        return value if isinstance(value,dict) and isinstance(value.get('draft_id'),str) else None
    except (ValueError,TypeError,AttributeError):
        return None


def _context(args, guild, user):
    capability = binding(args)
    if capability is None:
        raise ValueError('Journal drafts require the current authenticated conversation.')
    return capability, capability.context


def _text(value, label):
    if value is not None and (not isinstance(value,str) or not value.strip() or len(value)>2500):
        raise ValueError(label+' must be nonempty reported text or null.')
    return value


def _patch(value):
    value = json.loads(value) if isinstance(value,str) else value
    if not isinstance(value,dict) or set(value)-FIELDS-{'entries','clear_fields'} or len(json.dumps(value))>16000:
        raise ValueError('Use a bounded journal story object with documented fields.')
    for key in FIELDS-{'result_r','accounting'}:
        if key in value:
            _text(value[key],key)
    if value.get('accounting') is not None:
        from gbop_voice_web.journal_accounting import validate
        validate(value['accounting'], trusted=True)
    result=value.get('result_r')
    if result is not None and (isinstance(result,bool) or not isinstance(result,(int,float)) or not math.isfinite(result)):
        raise ValueError('Result R must be a reported finite number or null.')
    if value.get('trade_date'):
        date.fromisoformat(value['trade_date'])
    from gbop_voice_web.journal_context import validate_reported
    validate_reported(value)
    if value.get('reported_outcome') not in (None,'open','win','loss','breakeven','stopped_out','unknown'):
        raise ValueError('Use an explicitly reported overall outcome or unknown.')
    if value.get('objective_status') not in (None,'pending','delivered','unknown'):
        raise ValueError('Objective status must be pending, delivered, or unknown; it is separate from position status.')
    entries = value.get('entries',[])
    if not isinstance(entries,list) or len(entries)>12:
        raise ValueError('Use at most twelve distinct reported entries.')
    indexes = set()
    for entry in entries:
        if not isinstance(entry,dict) or set(entry)-ENTRY_FIELDS:
            raise ValueError('Use only documented reported-entry fields.')
        index=entry.get('entry_index')
        if type(index) is not int or not 1<=index<=12 or index in indexes:
            raise ValueError('Each entry needs one stable entry_index from 1 to 12.')
        indexes.add(index)
        for key in ENTRY_FIELDS-{'entry_index','risk_r','events'}:
            if key in entry: _text(entry[key],key)
        from gbop_voice_web.journal_events import validate_events
        validate_events(entry.get('events', []))
        if entry.get('entry_kind') not in (None,'initial','reentry','add_on'):
            raise ValueError('Entry kind must be initial, reentry or add_on when reported.')
        validate_reported(entry)
        risk=entry.get('risk_r')
        if risk is not None and (isinstance(risk,bool) or not isinstance(risk,(int,float)) or not math.isfinite(risk) or risk<0):
            raise ValueError('Entry risk must be reported finite nonnegative R or null.')
        if entry.get('status') not in (None,'open','closed','partially_closed','pending_order','cancelled_order','unknown'):
            raise ValueError('Entry status must distinguish open/closed positions from pending_order/cancelled_order or unknown.')
    clears=value.get('clear_fields',[])
    if not isinstance(clears,list) or any(not isinstance(k,str) or not re.fullmatch(r'[a-z_]+|entries\.(?:[1-9]|1[0-2])\.[a-z_]+|entries\.(?:[1-9]|1[0-2])\.events\.(?:[1-9]|1[0-2])(?:\.[a-z_]+)?',k) for k in clears):
        raise ValueError('clear_fields must explicitly name corrected draft fields.')
    return value


def render_story(values):
    parts=[' · '.join(values.get(k) or 'Unknown '+k for k in ('asset','direction','play'))]
    if values.get('title'): parts.insert(0,values['title'])
    if values.get('trade_date'): parts.append('Reported date: '+values['trade_date'])
    for key,label in (('session','Reported session'),('time_zone','Reported timezone')):
        if values.get(key): parts.append(label+': '+values[key])
    for key,label in (('reported_entry_at','Reported entry'),('reported_exit_at','Reported exit'),('reported_entry_time_text','Reported entry wording'),('reported_exit_time_text','Reported exit wording')):
        if values.get(key):parts.append(label+': '+values[key])
    if values.get('objective'):parts.append('Reported/inferred context objective: '+values['objective'])
    if values.get('objective_status'):parts.append('Reported objective status: '+values['objective_status'])
    if values.get('context_notes'): parts.append(values['context_notes'])
    for key,label in (('evidence_notes','Evidence as reported'),('decision_notes','Decision as reported')):
        if values.get(key): parts.append(label+': '+values[key])
    parts.append('Reported entry sequence (candle labels are not exact fill times):')
    for entry in values.get('entries',[]):
        text=f"Entry {entry['entry_index']}: "+(entry.get('entry_model') or 'entry model unknown')
        for key,label in (('candle_label','reported candle'),('objective','objective'),('status','status'),('risk_text','reported risk amount'),('pnl_text','reported P/L'),('notes','notes'),('reported_entry_at','reported entry'),('reported_exit_at','reported exit'),('reported_entry_time_text','reported entry wording'),('reported_exit_time_text','reported exit wording')):
            if entry.get(key):text+='; '+label+': '+entry[key]
        risk=entry.get('risk_r')
        text+='; entry risk: '+(f'{risk:g}R' if risk is not None else 'unknown (R unknown)')
        if entry.get('entry_kind'):text+='; entry kind: '+entry['entry_kind']
        parts.append(text+'.')
        from gbop_voice_web.journal_events import render_events
        parts.extend(render_events(entry.get('events',[])))
    if values.get('thesis_invalidation'):
        parts.append('Reported thesis invalidation: '+values['thesis_invalidation'])
        parts.append('Boundary: '+(values.get('invalidation_boundary') or 'not clarified; do not infer a price or candle boundary'))
    parts.append('Overall reported outcome: '+(values.get('reported_outcome') or 'unknown'))
    result=values.get('result_r')
    parts.append('Overall result: '+(f'{result:g}R' if result is not None else 'R unknown'))
    return '\n'.join(parts)


def compact_review(values):
    """A bounded readback; full narration and evidence remain in the same draft."""
    def excerpt(value):
        text = str(value).strip() if value is not None else ''
        return text if len(text) <= 280 else text[:280] + '… [read full draft for remainder]'
    entries = values.get('entries') or []
    decision = values.get('decision_notes')
    if not decision:
        decision = '; '.join(e['notes'] for e in entries if e.get('notes')) or None
    return {'asset': values.get('asset') or 'unknown', 'play': values.get('play') or 'unknown',
            'direction':values.get('direction') or 'unknown',
            'trade_date':values.get('trade_date') or 'unknown', 'session':values.get('session') or 'unknown',
            'objective':excerpt(values.get('objective')) or 'unknown',
            'objective_status':values.get('objective_status') or 'unknown',
            'reported_evidence': excerpt(values.get('evidence_notes') or values.get('context_notes')) or 'not reported',
            'reported_decision': excerpt(decision) or 'not reported',
            'reported_outcome': values.get('reported_outcome') or 'unknown',
            'result_r': values.get('result_r'), 'reported_entry_count': len(entries),
            'reported_executions': [{'entry_index':e['entry_index'], **{k:excerpt(e[k]) for k in
                ('entry_kind','status','pnl_text','objective') if k in e},
                'events':[{'event_index':v['event_index'], **{k:excerpt(v[k]) for k in
                    ('kind','status','objective','pnl_text') if k in v}} for v in e.get('events',[])[:3]],
                'events_omitted':max(0,len(e.get('events',[]))-3)} for e in entries[:3]],
            'reported_executions_omitted':max(0,len(entries)-3),
            'instruction': 'Read this brief summary before finalizing; invite corrections. Unknowns stay unknown. This is a readback, not a setup grade or a save receipt.'}


def _question(draft):
    values=draft['values'];candidates=[]
    if draft.get('new_trade_confirmation_required'):
        candidates.append(('identity:trade','Which trade did you mean to update?'))
    if draft.get('validation_issue'):
        candidates.append(('validation:'+draft['validation_issue'],('The narration is saved. Confirm or leave unknown the account facts that need clarification: '+draft['accounting_issue']) if draft.get('accounting_issue') else 'The narration is saved, but the reported times conflict. What is the corrected entry or exit date and time?'))
    if _waiting_for_story(draft) and not candidates:
        return None,None
    if not values.get('asset'):
        candidates.append(('identity:asset','What asset should this journal use?'))
    if not values.get('direction') or draft.get('direction_status','').startswith('conflicting'):
        prefix = 'The direction evidence conflicts. ' if draft.get('direction_status','').startswith('conflicting') else ''
        candidates.append(('identity:direction',prefix+'Was your position bullish (long) or bearish (short)?'))
    if values.get('thesis_invalidation') and not values.get('invalidation_boundary'):
        text=values['thesis_invalidation']
        if re.search(r'\b(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)[ -]*(?:o[’\']?clock|a\.?m\.?|p\.?m\.?)\b',text,re.I) and not re.search(r'\b(?:high|low|midpoint|open price|closing price)\b|\b\d{3,}(?:\.\d+)?\b',text,re.I):
            candidates.append(('boundary:'+text,'Which boundary do you mean in “'+text+'”: the candle high, or another specific level?'))
    if not values.get('trade_date') and not values.get('reported_entry_at') and not any(e.get('reported_entry_at') for e in values.get('entries',[])):
        candidates.append(('chronology:date','What day was this trade? Approximate is fine; I’ll keep the date unknown if you’re not sure.'))
    elif not draft.get('new_trade') and not any(values.get(k) for k in ('reported_entry_at','reported_entry_time_text')) and not any(any(e.get(k) for k in ('reported_entry_at','reported_entry_time_text')) for e in values.get('entries',[])):
        candidates.append(('chronology:entry','About when did you enter? You can give an approximate time or leave it unknown.'))
    for key,text in candidates:
        if key not in draft['asked']:
            return key,text
    return None,None


def _raw_page(draft,offset=0):
    if type(offset) is not int or offset<0:raise ValueError('raw_offset must be a nonnegative whole number.')
    raw='\n'.join('['+p['recorded_at']+' '+p['source']+'] '+p['text'] for p in draft.get('raw_story',[]))
    if offset>len(raw):raise ValueError('Read raw narration using the returned next_raw_offset.')
    end=min(offset+8000,len(raw))
    return {'raw_story_text':raw[offset:end],'raw_offset':offset,'raw_has_more':end<len(raw),
            'next_raw_offset':end if end<len(raw) else None,'raw_total_chars':len(raw)}


def _effective_direction_status(draft):
    status=draft.get('direction_status')
    if status in (None,'missing') and draft['values'].get('direction'):
        proof=(draft.get('provenance') or {}).get('direction') or {}
        return 'member_reported' if proof.get('source') in ('member_direction','member_direction_correction') else 'known'
    return status or 'missing'


def _public(draft, context,raw_offset=0):
    from gbop_voice_web.journal_range import summary as range_summary
    key,question=_question(draft)
    draft['question']={'key':key,'text':question,'generation':context.generation} if question else None
    saved = draft.get('saved_revision') == draft['revision']
    return {'ok':True,'status':'saved' if saved else 'draft','saved':saved,'persisted':draft.get('persisted',False),'draft_status':draft.get('draft_status','session_only'),'created_at':draft.get('created_at'),'updated_at':draft.get('updated_at'),'provenance':deepcopy(draft.get('provenance',{})),'draft_id':draft['id'],'revision':draft['revision'],
            'new_trade':draft.get('new_trade',False),'trade_number':draft.get('trade_number'),'story':deepcopy(draft['values']),
            'journal_range':range_summary(draft.get('journal_range')),'range_question':draft.get('range_question'),
            'range_next_tool':('resolve_market_range' if getattr(context,'_journal_range_request',None) else None),
            'draft_summary':render_story(draft['values']),'review_before_finalize':compact_review(draft['values']),'account_closeout':account_closeout(draft['values']),'next_question':question,**_raw_page(draft,raw_offset),
            'validation_issue':draft.get('validation_issue'),'ready_to_finalize':not bool(_waiting_for_story(draft) or draft.get('validation_issue') or draft.get('new_trade_confirmation_required')),
            'direction_status':_effective_direction_status(draft),
            'raw_instruction':'Read every raw narration page before asking for facts that may already be reported. Continue get_journal_story with the same draft_id and next_raw_offset while raw_has_more.',
            'instruction':('This revision was saved as a journal narrative; no execution records were created by staging.' if saved else ('Private draft retained outside performance. Let the member finish. Read back the absolute date and facts once. Finalize only on explicit request.' if draft.get('persisted') else 'Session-only preview; not saved durably because recording was declined.'))}


def stage_story(db,guild,user,args):
    from gbop_voice_web.journal_discard import is_discard_request
    capability,context=_context(args,guild,user)
    source=getattr(context,'_client_text',None)
    intent_source=source if source is not None else args.get('raw_story')
    if intent_source is not None and (not isinstance(intent_source,str) or len(intent_source)>16000):
        raise ValueError('Use a bounded faithful narration passage.')
    fresh = fresh_narration(intent_source)
    if getattr(context,'_journal_blocked_draft_id',None) and not args.get('draft_id') and args.get('new_draft') is not True and not fresh:
        raise ValueError('The previous draft is no longer active. Select another draft, explicitly restore it, or ask to start a new draft.')
    if is_discard_request(getattr(context,'_client_text',None) or args.get('raw_story'), context):
        raise ValueError('Use prepare_journal_discard for draft removal, or restore_journal_story for restoration. Do not record this command as narration.')
    try:
        from gbop_voice_web.journal_reported_facts import guard_adverse_move
        proposed=args.get('story_json')
        if isinstance(proposed,str):
            proposed=json.loads(proposed)
        patch=_patch(guard_adverse_move(proposed,intent_source))
    except (ValueError,TypeError,KeyError) as exc:
        # A bad extraction must not lose the narration it came from. Save the
        # raw passage with no structured guesses, then report the parse issue.
        capability,context=_context(args,guild,user)
        if getattr(context,'_client_text',None) or args.get('raw_story'):
            result=stage_story(db,guild,user,{**args,'story_json':'{}'})
            status='narration_saved_needs_correction' if result.get('persisted') else 'preview_needs_correction'
        else:
            # A voice follow-up may carry only a malformed structured patch.
            # Return the owned retained draft without applying *any* of that
            # request's selection/identity flags or claiming new text was saved.
            result=get_story(db,guild,user,{'_journal_binding':capability,
                                          'draft_id':args.get('draft_id')})
            if not result.get('ok') or 'story' not in result or result.get('kind') == 'journal_day':
                # Preserve selection, missing-record and daily-recap routing.
                result.update(ok=False,patch_error=str(exc),rejected_patch_applied=False)
                return result
            status='structured_patch_rejected'
        result.update(ok=False,status=status,ready_to_finalize=False,
                      error=str(exc),rejected_patch_applied=False,
                      next_tool='stage_journal_story',
                      story_fields=sorted(FIELDS | {'entries','clear_fields'}),
                      entry_fields=sorted(ENTRY_FIELDS),
                      instruction='The structured patch was rejected; it is not saved. Existing narration and facts are retained. '
                                  'Correct story_json using the documented fields on this same draft_id, with raw_story for any new spoken facts. '
                                  'Use entries for reported entry notes, not broker execution rows. Missing prices, size, risk or executions '
                                  'do not prevent narrative finalization. Do not repeat the rejected patch or switch to open_trade. '
                                  'Resolve only any returned identity question, then use save_journal_story on the member’s explicit save request.')
        return result
    capability,context=_context(args,guild,user)
    from gbop_voice_web.journal_coach import init_coach
    init_coach(db)
    with journal_transaction(db,args,guild,user,serialize=True) as conn:
        start = _start_story(context, args, intent_source, fresh)
        if fresh and args.get('trade_number') is not None:
            raise ValueError('Fresh narration starts its own journal. Omit trade_number and the old draft_id.')
        if args.get('new_draft') is True and args.get('draft_id'):
            raise ValueError('Start a new draft without an old draft_id.')
        draft=None if start else _load_owned(conn,context,args,guild,user)
        if fresh and draft and (draft.get('trade_number') or draft.get('saved_journal_id')):
            raise ValueError('Start the fresh story without the prior trade’s draft_id.')
        if draft and draft.get('kind') == 'journal_day':
            raise ValueError('Use stage_journal_day for this daily recap, keeping each setup under its own trade_key.')
        if draft is None:
            if args.get('draft_id') is not None:raise ValueError('Start a new draft without an old draft_id.')
            draft={'id':uuid4().hex,'owner':(guild,user,context.session_id),'values':{'entries':[]},'asked':[],
                   'revision':0,'trade_number':None,'new_trade':False,'save_authorized':False,'example_only':False,
                   'raw_story':[],'provenance':{},'corrections':[],'created_at':journal_drafts.stamp()}
        expected=draft.get('storage_revision')
        if source is None and intent_source is not None:
            context._journal_audio_intent={'generation':context.generation,'text':intent_source}
        if _save_optout(intent_source):
            draft['save_authorized']=False
            draft['recording_paused']=True
            context._journal_recording_paused=True
        elif _journaling_request(intent_source) or (intent_source is not None and _finalize_request(intent_source)):
            context._journal_recording_paused=False
            draft['recording_paused']=False
            if _finalize_request(intent_source):draft['save_authorized']=True
        draft['recording_paused']=bool(draft.get('recording_paused') or getattr(context,'_journal_recording_paused',False))
        if intent_source and re.search(r'\b(?:hypothetical|example|imagine|suppose|pretend)\b',intent_source,re.I):draft['example_only']=True
        new_trade_issue = False
        answering_identity=bool(draft.get('new_trade_confirmation_required') or
                                (draft.get('question') or {}).get('key')=='identity:trade')
        confirmed_identity=bool(answering_identity and intent_source and
                                _new_trade_request(intent_source, answering=True))
        if (fresh or args.get('new_trade') is True or confirmed_identity) and not draft['new_trade']:
            if draft.get('saved_journal_id') or draft.get('trade_number'):
                raise ValueError('A selected/saved story cannot be converted to a new trade. Start a separate draft explicitly.')
            if not fresh and not _new_trade_request(intent_source or '', answering=answering_identity):
                # Retain the narration without granting an unverified bypass.
                # Reconciliation is a finalization concern, not a reason to
                # lose the first voice passage or demand execution risk.
                new_trade_issue = True
                draft['new_trade_confirmation_required'] = True
            else:
                draft.pop('new_trade_confirmation_required',None)
                draft['new_trade']=True;draft['revision']+=1
        number=args.get('trade_number')
        if number is not None:
            if type(number) is not int or number<1:raise ValueError('Use a displayed Trade #.')
            if draft.get('new_trade') and not draft.get('trade_number') and not re.search(
                    r'\b(?:update|correct|resume|continue|add to|same trade|existing trade|trade\s*#?\s*\d+)\b',
                    intent_source or '', re.I):
                raise ValueError('Keep the fresh draft separate. Select an old trade only for a requested update.')
            if draft.get('saved_journal_id') and number!=draft['trade_number']:
                raise ValueError('A saved draft cannot be retargeted to another trade.')
            selected=resolve_journal_selector(conn,guild,user,trade_number=number)
            if not selected.get('ok'):return selected
            selected_key=(selected.get('record_id'),selected.get('thesis_id'))
            if draft.get('trade_number')==number and draft.get('selected_key') not in (None,selected_key):
                raise ValueError('That displayed Trade # now identifies another record. Read history before selecting again.')
            if draft.get('selected_key') != selected_key:
                draft['revision']+=1
                draft.pop('range_target_baseline',None)
            draft['trade_number']=number
            draft['selected_key']=selected_key
            draft.pop('new_trade_confirmation_required',None)
        clears=patch.get('clear_fields',[])
        r_clears_only=all(k=='result_r' or re.fullmatch(r'entries\.(?:[1-9]|1[0-2])\.risk_r',k) for k in clears)
        if clears and not r_clears_only and (draft.get('saved_journal_id') or draft.get('selected_key')):
            raise ValueError('clear_fields only retracts unsaved draft facts. Use an explicit replacement or journal correction for already selected/saved records.')
        before=deepcopy(draft['values'])
        direction_provenance=deepcopy(draft['provenance'].get('direction',{}))
        prior_fact_provenance=deepcopy(draft['provenance'])
        suppressed=set(draft.get('suppressed_fields',[]))
        if patch.get('play') is not None and patch['play']!=before.get('play'):
            suppressed.discard('objective')
        suppressed.difference_update(k for k in FIELDS if patch.get(k) is not None)
        suppressed.update(k for k in patch.get('clear_fields',[]) if k in FIELDS)
        draft['suppressed_fields']=sorted(suppressed)
        values=deepcopy(before)
        raw_before=len(draft['raw_story'])
        raw=intent_source
        if source is None and not raw and not draft.get('raw_story'):
            raise ValueError('Capture the member’s actual narrated passage in raw_story before asking follow-up questions.')
        if raw and not _save_optout(raw):
            source_key=f'{context.session_id}:{context.generation}'
            if not any(v['source_key']==source_key and v['text']==raw for v in draft['raw_story']):
                draft['raw_story'].append({'source_key':source_key,'text':raw,'source':'member_text' if source is not None else 'voice_transcription','recorded_at':journal_drafts.stamp()})
            from gbop_voice_web.journal_inference import infer_story_context
            inferred=infer_story_context(raw,values=values,now=datetime.fromtimestamp(context._turn_now,tz=timezone.utc) if context._turn_now else None,timezone_name=values.get('time_zone'),context={'now_is_server_clock':True,'provenance':draft['provenance'],'suppressed_fields':draft['suppressed_fields']})
            values=inferred['values']
            draft['provenance']=deepcopy(inferred['provenance'])
        today=journal_today(raw,context._turn_now)
        if today and not before.get('trade_date') and not values.get('time_zone') and not patch.get('time_zone') and 'trade_date' not in suppressed:
            values['trade_date']=today
            patch.pop('trade_date',None)
            draft['provenance']['trade_date']={'kind':'inferred','source':'relative_date','evidence':'today','timezone':'America/New_York'}
        if (patch.get('play') is not None or 'play' in patch.get('clear_fields',[])) and not patch.get('objective') and (draft['provenance'].get('objective') or {}).get('source')=='contextual_target_default':
            values.pop('objective',None);draft['provenance'].pop('objective',None)
        for key in FIELDS-{'accounting'}:
            if patch.get(key) is not None:values[key]=patch[key]
        financial_issue=draft.get('accounting_issue')
        if patch.get('accounting') is not None:
            from gbop_voice_web.journal_accounts import prepare_accounting
            try:
                values['accounting']=prepare_accounting(conn,guild,user,before.get('accounting'),patch['accounting'],raw)
                financial_issue=None
            except ValueError as exc:
                financial_issue=str(exc)
        entries={e['entry_index']:deepcopy(e) for e in values.get('entries',[])}
        for entry in patch.get('entries',[]):
            target=entries.setdefault(entry['entry_index'],{'entry_index':entry['entry_index']})
            from gbop_voice_web.journal_events import merge_entry
            merge_entry(target,entry)
        for key in patch.get('clear_fields',[]):
            if key in FIELDS:values.pop(key,None)
            else:
                from gbop_voice_web.journal_events import clear_event
                if clear_event(entries,key):continue
                match=re.fullmatch(r'entries\.(\d+)\.([a-z_]+)',key)
                if not match or match[2] not in ENTRY_FIELDS-{'entry_index'}:raise ValueError('Unsupported field to clear.')
                entries.get(int(match[1]),{}).pop(match[2],None)
        values['entries']=[entries[i] for i in sorted(entries)]
        for key in patch:
            if (key!='clear_fields' and patch[key] is not None
                    and not (key=='entries' and not patch[key])
                    and not (key=='accounting' and financial_issue)):
                draft['provenance'][key]={'kind':'explicit','source':'model_extracted_narration','recorded_at':journal_drafts.stamp()}
        for key in patch.get('clear_fields',[]):draft['provenance'].pop(key,None)
        if raw and not _save_optout(raw):
            from gbop_voice_web.journal_direction import resolve_direction
            resolve_direction(draft,before,values,raw,context,direction_provenance)
            # The generic inference pass knows fewer position phrases. Do not
            # let it choose one of two conflicting sides while rebuilding a title.
            skip = set(draft['suppressed_fields'])
            if draft.get('direction_status') == 'conflicting_member_evidence':
                skip.add('direction')
            normalized=infer_story_context(raw,values=values,now=datetime.fromtimestamp(context._turn_now,tz=timezone.utc) if context._turn_now else None,timezone_name=values.get('time_zone'),context={'now_is_server_clock':True,'provenance':draft['provenance'],'suppressed_fields':skip})
            values=normalized['values']
            draft['provenance']=normalized['provenance']
        from gbop_voice_web.journal_reported_facts import retain_reported_facts
        retain_reported_facts(raw,values,draft,before,prior_fact_provenance)
        from gbop_voice_web.journal_context import validate_reported
        try:
            validate_reported(values)
            for entry in values.get('entries',[]):validate_reported(entry)
            draft.pop('validation_issue',None)
        except ValueError as exc:
            draft['validation_issue']=str(exc)
        if 'accounting' in patch.get('clear_fields',[]):financial_issue=None
        draft['accounting_issue']=financial_issue
        if financial_issue:
            draft['validation_issue']='Account facts need clarification: '+financial_issue
        if len(json.dumps(values))>16000:
            raise ValueError('This draft is too long; split separate trade stories instead of truncating details.')
        if values!=before:
            draft['revision']+=1
            changes={k:{'before':before.get(k),'after':values.get(k)} for k in set(before)|set(values) if before.get(k)!=values.get(k)}
            if any(change['before'] is not None for change in changes.values()):draft['corrections'].append({'recorded_at':journal_drafts.stamp(),'fields':changes})
        if (start and not fresh and intent_source is not None and not draft.get('example_only')
                and not (_new_trade_request(intent_source) or _new_draft_request(intent_source))
                and (getattr(context,'_journal_story',None) or journal_drafts.read(conn,guild,user))):
            # Keep the existing records untouched, but make a dropped spoken
            # identity request recoverable by the model without a generic loop.
            return {'ok':False, 'status':'new_draft_intent_required', 'persisted':False,
                    'saved':False, 'write_attempted':False,
                    'error':'No new narration identified. Use the active draft for follow-up details.',
                    'next_tool':'stage_journal_story',
                    'instruction':"No new draft was created and prior journals are unchanged. If the member actually asked for a new/separate journal in the current spoken request, include those exact request words in raw_story along with the narration and retry with new_draft=true, draft_id=null. Do not omit the request again, invent consent, or alter the earlier journal. Keep follow-ups on the active draft. Clarify only an explicit but ambiguous update. Finalize only on explicit request."}
        if len(draft['raw_story'])!=raw_before and values==before:draft['revision']+=1
        draft['values']=values
        if draft.get('selected_key') and 'range_target_baseline' not in draft:
            from gbop_voice_web.journal_range import association
            row=conn.execute('SELECT metadata FROM journal_details WHERE journal_id=? AND guild_id=? AND user_id=?',
                             (draft['selected_key'][0],guild,user)).fetchone()
            draft['range_target_baseline']=association(json.loads(row['metadata'] or '{}') if row else {})
        from gbop_voice_web.journal_range import stage as stage_range
        stage_range(context,draft,intent_source,values)
        if not _save_optout(intent_source) and not draft.get('example_only') and not draft.get('recording_paused',False):
            linked=draft.get('selected_key') or (None,None)
            durable=journal_drafts.write(conn,guild,user,draft,expected_revision=expected,journal_id=linked[0],thesis_id=linked[1])
            draft=durable
        else:
            if expected is not None and _save_optout(intent_source):
                previous=journal_drafts.read(conn,guild,user,draft['id'])
                if previous:
                    paused=previous[0];paused['recording_paused']=True;paused['save_authorized']=False
                    stored_pause=journal_drafts.write(conn,guild,user,paused,expected_revision=expected,finalized=paused.get('draft_status')=='finalized')
                    draft['storage_revision']=stored_pause['storage_revision']
            draft['persisted']=False
            draft['draft_status']='session_only'
    _bind_loaded(context,draft,generation=capability.generation)
    with context._lock:
        if context.current(capability.generation):
            context._journal_capture_error=None
            context._journal_discard_notice=None
            context._journal_blocked_draft_id=None
        result=_public(draft,context)
    if new_trade_issue:
        result.update(ok=False,status='new_trade_intent_required',ready_to_finalize=False,
            error='Only an explicitly separate new trade can bypass existing-record reconciliation.',
            instruction='The narration is retained in this draft; no execution was created. Keep this draft_id. '
                        'Use the member’s actual separate/new-trade wording to stage it again, or select the intended existing Trade #. '
                        'Ask one identity question only if still unclear. Do not require risk/tier or use open_trade as a workaround.')
    if draft.get('persisted'):
        from gbop_voice_web.voice_runtime import journal_write_committed
        journal_write_committed(guild,user,{'draft_id':draft['id'],'revision':draft['revision'],
            'draft_status':'unfinished','persisted':True})
    return result


def get_story(db,guild,user,args):
    capability,context=_context(args,guild,user)
    with journal_transaction(db,args,guild,user) as conn:
        if args.get('view')=='discarded':
            from gbop_voice_web.journal_discard import discarded_stories
            return discarded_stories(conn,guild,user,args.get('draft_id'),args.get('offset') or 0)
        if args.get('view') not in (None,'unfinished'):raise ValueError('Use view unfinished or discarded.')
        if not args.get('draft_id') and (args.get('offset') is not None or not getattr(context,'_journal_story',None)):
            offset=args.get('offset') or 0
            if type(offset) is not int or not 0<=offset<=10000:raise ValueError('Use a bounded nonnegative whole-number draft offset.')
            rows=journal_drafts.read(conn,guild,user)
            if len(rows)>1 or args.get('offset') is not None:
                from gbop_voice_web.journal_discard import _summary
                return {'ok':True,'status':'draft_selection_required','drafts':[_summary(d) for d in rows[offset:offset+10]],
                    'next_offset':offset+10 if len(rows)>offset+10 else None,'has_more':len(rows)>offset+10,
                    'instruction':'Which unfinished journal should we continue? Keep their existing identities; page with next_offset as offset if needed.'}
        draft=_load_owned(conn,context,{**args,'_refresh':True},guild,user)
        if draft is None:return {'ok':True,'status':'no_unfinished_journal','drafts':[]}
        if draft.get('kind') == 'journal_day':
            from gbop_voice_web.journal_day import public, _saved_receipts
            if public(draft)['saved'] and _saved_receipts(conn,guild,user,draft) is None:
                return {'ok':False,'saved':False,'error':'A linked journal changed. Read current trade history.'}
            _bind_loaded(context,draft)
            return public(draft,args.get('raw_offset') or 0)
        _bind_loaded(context,draft)
        from gbop_voice_web.journal_range import resume as resume_range
        resume_range(context,draft)
        context._journal_discard_notice=None
        context._journal_blocked_draft_id=None
        if draft.get('saved_journal_id') and not _saved_story_row(conn,guild,user,draft['id']):
            draft.pop('saved_revision',None)
            return {'ok':False,'status':'saved_record_unavailable','error':'The earlier saved record is unavailable. Read history; do not recreate it automatically.'}
        return _public(draft,context,args.get('raw_offset') or 0)


def _question_was_delivered(question, text):
    """Recognize a completed brief paraphrase without counting a mere recap."""
    if question['text'].casefold() in text.casefold():
        return True
    if '?' not in text:
        return False
    key=question['key']
    for sentence in re.findall(r'[^.!?]*\?',text.casefold()):
        if re.search(r"\b(?:not asking|don't need to ask|do not need to ask|no need to ask)\b",sentence):
            continue
        if key=='identity:direction' and re.search(r'\b(?:bullish|long)\b',sentence) and re.search(r'\b(?:bearish|short)\b',sentence):
            return True
        if key=='identity:trade' and re.search(r'\b(?:separate|new|which)\b',sentence) and re.search(r'\b(?:existing|updat\w*)\b',sentence):
            return True
        if key=='chronology:entry' and re.search(r'\b(?:when|what time)\b.*\b(?:enter|entered|entry|get in|got in)\b',sentence):
            return True
        if key=='chronology:date' and re.search(r'\b(?:what|which)\s+(?:day|date)\b',sentence):
            return True
    return False


def delivered_story_question(context,text,generation):
    with context._lock:
        draft=getattr(context,'_journal_story',None)
        question=(draft or {}).get('question')
        if not (context.current(generation) and draft and draft['owner']==(*context.owner[:2],context.session_id) and question
                and question['generation']==generation and _question_was_delivered(question,text) and question['key'] not in draft['asked']):return
        draft['asked'].append(question['key'])
        draft_id=draft['id'];key=question['key'];persisted=draft.get('persisted')
    if persisted and getattr(context,'auth_provider',None):
        db,guild,user=context.auth_provider
        try:
            with journal_transaction(db,{'_journal_binding':JournalBinding(context,generation)},guild,user,serialize=True) as conn:
                rows=journal_drafts.read(conn,guild,user,draft_id)
                if not rows:return
                latest=rows[0]
                if key not in latest['asked']:latest['asked'].append(key)
                stored=journal_drafts.write(conn,guild,user,latest,expected_revision=latest['storage_revision'],finalized=latest.get('draft_status')=='finalized')
            with context._lock:
                if context.current(generation) and (getattr(context,'_journal_story',None) or {}).get('id')==draft_id:
                    _bind_loaded(context,stored,generation=generation)
        except Exception:
            pass  # Keep the local receipt; never invalidate an answer already delivered.


def _saved_story_row(conn,guild,user,draft_id):
    rows=conn.execute('''SELECT j.id,j.thesis_id,j.description,j.result_r,d.metadata FROM journals j JOIN journal_details d
        ON d.journal_id=j.id AND d.guild_id=j.guild_id AND d.user_id=j.user_id
        WHERE j.guild_id=? AND j.user_id=?''',(guild,user)).fetchall()
    for row in rows:
        value=_story_value(row['metadata'])
        if value and value.get('draft_id')==draft_id:return row
    return None


def story_trade_candidates(conn,guild,user,values):
    from gbop_voice_web.journal_inference import named_play
    play = named_play(values.get('play'))
    rows=conn.execute('SELECT id,asset,direction,play,status FROM theses WHERE guild_id=? AND user_id=? ORDER BY id',(guild,user)).fetchall()
    normal=lambda text:str(text or '').upper().replace('NASDAQ','NAS100').replace('NAS100','NAS')
    return [{'trade_number':i,'asset':r['asset'],'direction':r['direction'],'play':r['play'],'status':r['status']}
            for i,r in enumerate(rows,1) if r['status'] in ('OPEN','JOURNALED','CLOSED')
            and normal(r['asset'])==normal(values.get('asset'))
            and (not play or named_play(r['play']) in (None,play))
            and (_direction(values.get('direction')) is None or _direction(r['direction'])==_direction(values.get('direction')))]


def reconciliation_required(matches):
    return {'ok':False,'status':'existing_trade_selection_required','candidate_trades':matches,
            'error':'Reconcile this story with the existing Trade # before saving. Select it with stage_journal_story if it is the same trade; ask once if ambiguous. Fresh narration starts its own trade. Clarify only an ambiguous existing target.'}


def _remember_saved(context,draft,row,number):
    with context._lock:
        current=getattr(context,'_journal_story',None)
        if current and current['id']==draft['id'] and current['owner']==draft['owner']:
            current['trade_number']=number
            current['saved_revision']=draft['revision']
            if row:
                current['saved_journal_id']=row['id']
                current['selected_key']=(row['id'],row['thesis_id'])


def save_story(db,guild,user,args):
    capability,context=_context(args,guild,user)
    with journal_transaction(db,args,guild,user,serialize=True) as conn:
        current=_load_owned(conn,context,args,guild,user)
        if current is None:raise ValueError('Read the unfinished journal before finalizing it.')
        if current.get('kind') == 'journal_day':
            raise ValueError('Use save_journal_day to finalize this daily recap together; do not save it as one trade.')
        source=getattr(context,'_client_text',None)
        audio_intent=getattr(context,'_journal_audio_intent',{})
        if source is None and audio_intent.get('generation')==context.generation:
            source=audio_intent.get('text')
        if source is None:source=args.get('confirmation_text')
        if source is not None:_text(source,'confirmation_text')
        if (current.get('recording_paused') or getattr(context,'_journal_recording_paused',False)) and not _finalize_request(source):
            raise ValueError('Recording is paused. Resume or finalize only with the member’s explicit current request.')
        if _save_optout(source):
            current['save_authorized']=False
            raise ValueError('No new save was performed. Earlier saved records are unchanged.')
        draft=deepcopy(current)
        if not (_finalize_request(source) or draft.get('save_authorized')):
            raise ValueError('The narration is already saved as unfinished. Finalize only when the member explicitly asks to save, finish or finalize it.')
        if _waiting_for_story(draft):
            raise ValueError('The journal is ready for your story. No trade has been finalized.')
        if draft.get('validation_issue'):
            raise ValueError('The narration is safely unfinished. Clarify the conflicting reported chronology before finalizing it.')
        _patch(draft['values'])
        if draft.get('example_only'):
            raise ValueError('This draft was framed as an example or hypothetical. Do not save it as an executed trade; use the existing study/reflection journal flow.')
        # Preserve the accepted save request across identity reconciliation.
        # It applies only to this owned draft; resolving identity must not demand
        # a second save command. Later explicit opt-out still revokes it.
        state_changed=False
        if (not draft.get('new_trade') and not draft.get('trade_number') and
                not draft.get('saved_journal_id') and
                (draft.get('new_trade_confirmation_required') or
                 story_trade_candidates(conn,guild,user,draft['values']))):
            state_changed=not draft.get('save_authorized') or not draft.get('new_trade_confirmation_required')
            draft['save_authorized']=True
            draft['new_trade_confirmation_required']=True
        if not draft.get('persisted') or state_changed:
            draft=journal_drafts.write(conn,guild,user,draft,expected_revision=draft.get('storage_revision'),
                                       finalized=draft.get('draft_status')=='finalized')
            _bind_loaded(context,draft)
    values=draft['values']
    accounting=values.get('accounting') or {}
    financial_story=bool((values.get('asset') or values.get('play')) and
                         (accounting.get('realizations') or accounting.get('initial_risk') or accounting.get('risk_pct')))
    if not values.get('entries') and not values.get('context_notes') and not draft.get('raw_story') and not financial_story:
        raise ValueError('Capture the reported story before saving an empty draft.')
    target=None;thesis_target=None;number=draft.get('trade_number')
    with db() as conn:
        previous=_saved_story_row(conn,guild,user,draft['id'])
        if previous:
            target=JournalTarget(guild,user,previous['id'])
            stored=_story_value(previous['metadata'])
            if stored == {'draft_id':draft['id'],'revision':draft['revision'],**values}:
                from gbop_voice_web.journal_numbers import journal_display
                display=next(r for r in journal_display(conn,guild,user) if r['id']==previous['id'])
                stored_draft=journal_drafts.read(conn,guild,user,draft['id'])
                if stored_draft:_bind_loaded(context,stored_draft[0])
                _remember_saved(context,draft,previous,display['trade_number'])
                return {'ok':True,'saved':True,'status':'saved','deduplicated':True,
                        'draft_id':draft['id'],'revision':draft['revision'],'trade_number':display['trade_number'],
                        'journal_number':display['journal_number'],'description':previous['description'],
                        'result_r':previous['result_r'],'execution_records_changed':False}
        elif draft.get('saved_journal_id'):
            raise ValueError('The saved draft was deleted or changed. Read history; do not recreate it automatically.')
        elif number is not None:
            selected=resolve_journal_selector(conn,guild,user,trade_number=number)
            if not selected.get('ok'):return selected
            if draft.get('selected_key') != (selected.get('record_id'),selected.get('thesis_id')):
                raise ValueError('The selected record changed or was deleted. Read history; no other journal was changed.')
            if selected.get('record_id'):target=JournalTarget(guild,user,selected['record_id'])
            else:thesis_target=JournalThesisTarget(guild,user,selected['thesis_id'])
        elif not draft['new_trade']:
            matches=story_trade_candidates(conn,guild,user,values)
            if matches:
                result=reconciliation_required(matches)
                result.update(draft_id=draft['id'],save_authorized=bool(draft.get('save_authorized')),
                    instruction='The explicit save request is retained for this draft. Resolve only whether this is a separate new trade or an existing Trade #, then retry saving this same draft without asking for another save confirmation.')
                return result
            if draft.get('new_trade_confirmation_required'):
                return {'ok':False,'saved':False,'status':'new_trade_intent_required',
                        'draft_id':draft['id'],
                        'error':'The unfinished narration is retained. Confirm a separate new trade or select the intended existing Trade # on this same draft before finalizing.'}
    from gbop_voice_web.journal_coach import save_entry
    metadata={k:values[k] for k in ('asset','direction','play','trade_date','session','reported_outcome','title','reported_entry_at','reported_exit_at','reported_entry_time_text','reported_exit_time_text','time_zone') if values.get(k)}
    if _direction(values.get('direction')):metadata['direction']=_direction(values['direction'])
    metadata.update(kind='trade')
    payload=StoryPayload(json.dumps({'draft_id':draft['id'],'revision':draft['revision'],**values},ensure_ascii=False),new_trade=draft['new_trade'],storage_revision=draft.get('storage_revision'),provenance=deepcopy(draft.get('provenance',{})))
    description=render_story(values)
    if draft.get('raw_story'):
        description+='\nOriginal member narration:\n'+'\n'.join(passage['text'] for passage in draft['raw_story'])
    save_args={'description':description,'metadata_json':json.dumps(metadata,ensure_ascii=False),
               '_journal_binding':capability,'_journal_story_payload':payload}
    if values.get('result_r') is not None:
        save_args['result_r']=values['result_r']
    elif 'result_r' in draft.get('suppressed_fields',[]):
        save_args['clear_result']=True
    if target:save_args['_journal_target']=target
    elif thesis_target:save_args['_journal_thesis_target']=thesis_target
    elif number is not None:save_args['trade_number']=number
    result=save_entry(db,guild,user,save_args)
    if result.get('ok'):
        with db() as conn:
            row=_saved_story_row(conn,guild,user,draft['id'])
        with db() as conn:
            stored=journal_drafts.read(conn,guild,user,draft['id'])
        if stored:_bind_loaded(context,stored[0],generation=capability.generation)
        _remember_saved(context,draft,row,result['trade_number'])
        result.update(status='saved',draft_id=draft['id'],revision=draft['revision'],execution_records_changed=False,
                      instruction='Journal narrative saved on the returned Trade #. Reported entry notes are not new execution rows. Unknown risk, prices and results remain unknown.')
    return result


from gbop_voice_web.journal_accounts import ACCOUNTING_SCHEMA

STORY_TOOLS=[
    schema('stage_journal_story','FIRST capture/correct single-entry or multi-entry narration as a durable editable journal before follow-up questions. R is optional: unknown stays null, never zero. story_json keys: '+', '.join(sorted(FIELDS))+'; entries is an array with '+', '.join(sorted(ENTRY_FIELDS))+'. events is an array per entry with event_index, kind (partial_exit, runner_exit, exit, stop_adjustment), objective, status, pnl_text, quantity_text, notes, reported_time_text. Partial and runner events are not extra fills; a reported reentry gets its own entry_index. result_r is numeric overall reported R; entry risk_text and pnl_text preserve cash amounts with units. accounting is a structured object per ACCOUNT AND RISK JOURNALING instructions; it never supplies model-calculated result_r. Patch only new facts; null preserves known values. clear_fields retracts unfinished fields; result_r and entries.1.risk_r may also be cleared on saved/selected narratives without deleting records. Fresh narration defaults to a new trade (new_draft=true, draft_id=null, trade_number=null). Patch the same draft_id for follow-ups. Only select a previous Trade # on explicit update. Entry status: open, closed, partially_closed, pending_order, cancelled_order or unknown. Missed setup is context. Adverse move≠exit/loss. Repair extraction silently. Keep today in raw_story and read the absolute NY date in one recap.',
           {'draft_id':STR,'raw_story':{**STR,'description':"Faithful current spoken narration including the journal request and relative date. Preserve actual words, never invent consent."},'story_json':{'type':'string','description':'JSON object containing journal fields, not a tool-argument wrapper. Top-level keys: '+', '.join(sorted(FIELDS | {'entries','clear_fields'}))+'. Use {} for an identity-only update. entries contains reported entry notes, not required broker executions. '+ACCOUNTING_SCHEMA},'trade_number':NUM,'new_draft':{'type':['boolean','null']},'new_trade':{'type':['boolean','null']}}),
    schema('get_journal_story','Use view=discarded to list archived draft titles/revisions for explicit restoration. Otherwise resume the same member-owned unfinished journal after pauses/reconnects; read known facts and choose from titles when several remain. No write.',{'draft_id':STR,'raw_offset':NUM,'offset':NUM,'view':{'type':['string','null'],'enum':['unfinished','discarded',None]}}),
    schema('save_journal_story','Explicitly FINALIZE a saved unfinished narrative only when the member asks to save/finalize/finish; for voice quote the actual current request in confirmation_text. Null for typed requests. Preserves reported multi-entry details without inventing execution/risk/P&L rows. Stall: read exact draft once, report verified Trade # or say unverified and offer resume. Never replay writes or narrate worker status.',{'draft_id':{'type':'string'},'confirmation_text':STR}),
]
