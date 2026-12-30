"""Read-only member help for the verified GTOP Glasses publication.

Keep this independent of chart feeds, journal data and unpublished builds.
See docs/glasses-support.md for the release check.
"""

REVISION = 145
DISPLAY = '1 · Quick Display'
RANGES = '1 · Quick Display · Ranges and evidence'
EVENTS = '4 · Event alerts'
SNAPSHOT = (
    'Existing alerts keep their original script, inputs, symbol and interval. '
    'For display changes alone, keep your existing alerts. '
    'For the corrected H4 logic or new inputs, save your preferences and replace the affected alert from the updated chart. '
    'Avoid duplicates.'
)

GUIDE = {
    'install': (
        'Sign in to TradingView, open the existing GTOP Glasses link supplied by your group '
        'and select Use on chart. Keep one instance per chart. Use standard candles at 1 minute or higher.'
    ),
    'update': (
        'Check the release notes on the same listing. Record your inputs, then use the update icon next '
        'to the indicator name if offered. Verify the version and inputs before removing anything. '
        + SNAPSHOT
    ),
    'access': (
        'Private means unlisted. Protected hides the source. People with the link can use the published '
        'indicator and can forward the link. It is different from the editable owner copy. '
        'Invite-only scripts require author approval. Ask the group organizer for the correct link or access.'
    ),
    'display': (
        f'In {DISPLAY} → View, choose GTOP for ranges, candle markers, narration and hover details. '
        'Study adds the evidence table and available history. Watermark only shows title and chart details. '
        f'Use {RANGES} for filters and Candle evidence.'
    ),
    'ribbon': (
        f'Use {DISPLAY} → Time ribbon → Shifts to show New York sessions. Off is the default. '
        'Use GTOP or Study on standard 1–60 minute charts. H4, Watermark only and the visual-free '
        'Alert engine hide the strip. For hours, colors and labels, open 4 · Time ribbon. '
        'If the strip is below the visible chart, reduce Calendar days of session ribbons from 7. '
        'Isolate shift filters ranges.'
    ),
    'isolate': (
        f'Under {RANGES}, turn on Range isolation and choose Isolate range. '
        'Also isolate and Also isolate a third are optional. For a date, turn off Isolate shift, '
        'choose Specific date · Daily and enter Daily trading date (YYYY-MM-DD). '
        'To restore other ranges, clear both isolation controls and check Reference boxes and '
        'Advanced · Gray higher-timeframe context → Gray context range. '
        'Isolated ranges use 14% opacity by default. A lighter custom fill stays lighter.'
    ),
    'shift': (
        f'Use {RANGES} → Isolate shift → Shift. Day selects the 9, 10 and 11 AM hourly ranges, '
        'Night the corresponding PM ranges, and Entire day both. It uses the latest New York chart day, '
        'including Replay. A day without a match stays empty.'
    ),
    'titles': (
        'Check 3 · Automatic ranges → Name GTOP ranges and Advanced · Scheduled boxes → Range names '
        'and Show range width in price units. Set the ones you need to On. Zoom in or hover for detail. '
        'Narrow boxes can shorten 11 O’Clock Bus to 11 Bus or omit the width. '
        'Monthly boxes show the source month and year, such as Nov 2026. Hist marks a historical range. '
        'The date follows the end of the source candle, even in Replay.'
    ),
    'smt': (
        f'{DISPLAY} → SMT line color and SMT line thickness (1–5 px, default gray 1 px). Use GTOP or Study. '
        f'{RANGES} → Candle evidence must include SMT. In 2 · Evidence → SMT evidence use Automatic pairs '
        'from the same provider (NAS/SPX, gold/silver, BTC/ETH, GBP/USD–EUR/USD) or Custom comparison → SMT comparison symbol. '
        'Check matching range times. SMT marks the observation candle. The line tracks the first divergence. Developing SMT can change.'
    ),
    'evidence': (
        f'Check {RANGES} → Candle evidence → All and 2 · Evidence → Evidence focus → Chart parent detail. '
        'Post-CISD Souper Soups is a separate display switch, off by default. Candle evidence Off hides both. '
        'Different source candles keep separate labels, even inside one larger bar. Only the same source candle '
        'and side can share a label. Hover for the Model 1 close and linked CISD time.'
    ),
    'timeframes': (
        'Confirmation by parent is H1 → M5, H4 → M15, D1 → H1, W1 → H4, monthly → D1, '
        'annual → monthly and CBDR → M30. The 3M confirmation timeframe and 6M confirmation timeframe '
        f'under {EVENTS} default to Unassigned. Check continuous data and the parent range.'
    ),
    'missing': (
        f'First check {DISPLAY} → View → GTOP and Calculation coverage → Full history on standard candles. '
        f'Under {RANGES}, check Objective filter, Variant filter, Double Purge and isolation. Reference boxes with '
        'Reference box behavior set to Isolate can hide other ranges. Check the required close and confirmation data. '
        'For NY PM, check 3 · Automatic ranges → H4 source. On OANDA NAS/SPX, the regular 5–6 PM New York break can preserve a valid H4 range. Other gaps can still matter.'
    ),
    'alerts': (
        f'On the intended provider’s 5m chart, check {DISPLAY} → Event alerts → All events and '
        f'Runtime → Chart + alerts. Keep {DISPLAY} → Calculation coverage → Full history. '
        'Adding the indicator alone creates no subscription. Check for duplicates, then use Alert → Condition → '
        'GTOP Glasses → Any alert() function call. Check symbol, session, interval, expiry and Notifications. '
        'Choose Create once per symbol and verify the row in Alerts.'
    ),
    'alert_events': (
        'All events includes eligible body Model 1, DOL reached, live Souper Soup purge, confirmed CISD '
        'and confirmed Soup. Live purges can precede confirmation. Shift observations have separate conditions. '
        'A visible marker alone does not imply an alert.'
    ),
    'runtime': (
        f'Use {DISPLAY} → Runtime → Chart + alerts for both. Chart display disables new event and shift alerts. '
        'Alert engine skips visuals and paired SMT unless evidence export is enabled. For ordinary notifications leave '
        'Advanced · Evidence capture → Export chart evidence in alert messages off. '
        'Existing alerts keep their saved settings.'
    ),
    'alert_trouble': (
        'Check the Alerts row status, expiration, log and Notifications. Match provider, session and interval. '
        'Alerts run on live data. If stopped, read the exact error before retrying. ' + SNAPSHOT
    ),
    'alert_limits': (
        'Budget one technical alert per symbol. Gold and NAS together use two. Check current TradingView plan '
        'limits and data access. Watchlist alerts require Premium or higher. Equivalent sessions, repeat triggers '
        'and event coverage across CFDs are unverified. A burst of 15 triggers in three minutes can stop '
        'a symbol’s alert. Check the actual error before assuming that was the cause.'
    ),
}

GLASSES_TOOL = {
    'type': 'function', 'name': 'get_glasses_help', 'strict': True,
    'description': (
        'Use for GTOP Glasses indicator troubleshooting, menu paths, access or TradingView alerts. '
        'Answer only the relevant step using the supported revision. Never guess controls or an installed version. '
        'Only if needed, ask for revision, provider:symbol, timeframe or a cropped, redacted screenshot. '
        'Do not use for market analysis, journals or GBOP watches.'
    ),
    'parameters': {
        'type': 'object', 'additionalProperties': False, 'required': ['topic', 'revision'],
        'properties': {
            'topic': {'type': 'string', 'enum': list(GUIDE)},
            'revision': {'type': ['integer', 'null'], 'description': 'Member-reported script revision, null if unknown.'},
        },
    },
}


def get_glasses_help(args):
    """Return one bounded answer. Never infer an installed revision or echo user data."""
    result = {
        'supported_revision': REVISION,
        'scope': ('I cannot inspect or monitor your TradingView chart, settings, access or alert status, '
                  'change them or grant access.'),
    }
    if not isinstance(args, dict):
        return {**result, 'ok': False, 'error': 'Choose a Glasses help topic.'}
    revision = args.get('revision')
    if revision is not None and (type(revision) is not int or revision != REVISION):
        return {**result, 'ok': False, 'error': (
            f'I only have verified guidance for revision {REVISION}. Check your version and the release notes '
            'on the existing listing. Do not assume the same controls or change a working setup.'
        )}
    topic = args.get('topic')
    if not isinstance(topic, str) or topic not in GUIDE:
        return {**result, 'ok': False, 'error': 'Which Glasses feature are you trying to use?'}
    return {**result, 'ok': True, 'topic': topic, 'guide': GUIDE[topic],
            'menu_root': 'GTOP Glasses → Settings → Inputs',
            'revision_reported': revision is not None}
