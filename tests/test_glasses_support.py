"""Use the actual tool dispatchers without starting a bot, server or database."""
import ast
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from gbop_voice_web.glasses_support import GLASSES_TOOL, GUIDE, REVISION, get_glasses_help
from gbop_voice_web.market_conversation import contextual_tools
from gbop_voice_web.news_recall import owner_news_tools
from gbop_voice_web.voice_runtime import READ_ONLY_RECOVERY_NAMES, compact_voice_tool_result


ROOT = Path(__file__).resolve().parents[1]


class GlassesGuide(unittest.TestCase):
    def answer(self, topic, *parts):
        result = get_glasses_help({'topic': topic, 'revision': 145})
        self.assertTrue(result['ok'])
        self.assertTrue(result['revision_reported'])
        self.assertEqual(result['supported_revision'], 145)
        self.assertEqual(result['menu_root'], 'GTOP Glasses → Settings → Inputs')
        for part in parts:
            self.assertIn(part, result['guide'])
        return result['guide']

    def test_release_and_update(self):
        self.answer('install', 'Use on chart', 'standard candles')
        self.answer('access', 'Private means unlisted', 'Protected hides the source',
                    'forward the link', 'Invite-only scripts require author approval')
        self.answer('update', 'same listing', 'update icon', 'original script, inputs, symbol and interval',
                    'replace the affected alert')

    def test_display_paths_do_not_promise_unreleased_controls(self):
        self.answer('display', '1 · Quick Display → View', 'GTOP', 'Study', 'Watermark only')
        self.answer('isolate', 'Range isolation', 'Isolate range', 'Also isolate a third',
                    'Specific date · Daily', 'Daily trading date (YYYY-MM-DD)',
                    'Advanced · Gray higher-timeframe context → Gray context range')
        self.answer('shift', 'Isolate shift → Shift', 'New York', 'Replay')
        self.answer('titles', '3 · Automatic ranges → Name GTOP ranges',
                    'Advanced · Scheduled boxes → Range names', 'Show range width in price units', '11 Bus')
        for topic in ('display', 'isolate', 'shift', 'evidence', 'smt', 'missing'):
            self.answer(topic, '1 · Quick Display · Ranges and evidence')
        self.assertNotIn('1 · Display', str(GUIDE))

    def test_monthly_titles_and_alert_scope(self):
        self.answer('titles', 'source month and year', 'Nov 2026', 'Hist', 'end of the source candle', 'Replay')
        self.answer('update', 'display changes', 'keep your existing alerts', 'original script')

    def test_revision_145_smt_and_ny_pm(self):
        self.answer('smt', '1 · Quick Display → SMT line color', 'SMT line thickness', '1–5 px', 'gray 1 px', 'GTOP or Study')
        self.answer('missing', '3 · Automatic ranges → H4 source', 'NY PM', 'OANDA NAS/SPX', '5–6 PM New York')
        self.answer('update', 'corrected H4 logic', 'replace the affected alert')

    def test_revision_142_display(self):
        self.answer('isolate', '14% opacity', 'lighter custom fill')
        self.answer('smt', 'observation candle', 'first divergence', 'Developing SMT')
        self.answer('evidence', 'same source candle and side', 'larger bar', 'Model 1 close', 'linked CISD time')

    def test_time_ribbon_switch_and_appearance_are_distinct(self):
        self.answer('ribbon', '1 · Quick Display → Time ribbon → Shifts', 'Off is the default',
                    'GTOP or Study', 'standard 1–60 minute', 'H4', 'Watermark only', 'Alert engine',
                    '4 · Time ribbon', 'Calendar days of session ribbons', 'Isolate shift filters ranges')
        self.assertNotIn('Ribbon layout switch is disabled', str(GUIDE))

    def test_visibility_and_qualification(self):
        self.answer('smt', 'Candle evidence', '2 · Evidence → SMT evidence', 'Automatic pairs',
                    'Custom comparison', 'SMT comparison symbol', 'same provider', 'matching range times')
        self.answer('evidence', 'Candle evidence → All', '2 · Evidence → Evidence focus → Chart parent detail',
                    'Post-CISD Souper Soups', 'off by default', 'separate labels')
        self.answer('timeframes', 'H1 → M5', 'H4 → M15', 'D1 → H1', 'W1 → H4',
                    'monthly → D1', 'annual → monthly', 'CBDR → M30', 'Unassigned', '4 · Event alerts')
        self.answer('missing', 'Objective filter', 'Variant filter', 'Reference box behavior',
                    'required close', 'confirmation data')

    def test_alert_setup_and_snapshot(self):
        self.answer('alerts', '1 · Quick Display → Event alerts → All events', 'Runtime → Chart + alerts',
                    '1 · Quick Display → Calculation coverage → Full history', '5m', 'creates no subscription',
                    'Alert → Condition → GTOP Glasses → Any alert() function call', 'Notifications',
                    'Create once per symbol')
        self.answer('alert_trouble', 'status', 'original script, inputs, symbol and interval',
                    'replace the affected alert', 'Avoid duplicates')
        self.answer('alert_limits', 'one technical alert per symbol', 'Premium', 'unverified', '15 triggers')
        self.answer('runtime', '1 · Quick Display → Runtime → Chart + alerts', 'Chart display', 'Alert engine',
                    'Advanced · Evidence capture → Export chart evidence in alert messages off')
        self.answer('alert_events', 'Model 1', 'DOL reached', 'live Souper Soup purge',
                    'confirmed CISD', 'confirmed Soup', 'separate conditions')

    def test_unknown_and_unsupported_versions(self):
        unknown = get_glasses_help({'topic': 'alerts', 'revision': None})
        self.assertTrue(unknown['ok'])
        self.assertFalse(unknown['revision_reported'])
        self.assertEqual(unknown['supported_revision'], REVISION)
        for rev in (138, 139, 140, 141, 142, 143, 144, 146, 145.0, True, '145', [], 'sensitive input'):
            result = get_glasses_help({'topic': 'alerts', 'revision': rev})
            self.assertFalse(result['ok'])
            self.assertIn('release notes', result['error'])
            self.assertNotIn('guide', result)
            self.assertNotIn('sensitive input', str(result))
        for args in (None, {}, {'topic': []}, {'topic': 'grant access'}):
            self.assertFalse(get_glasses_help(args)['ok'])

    def test_read_only_compact_member_tool(self):
        self.assertIn(GLASSES_TOOL['name'], READ_ONLY_RECOVERY_NAMES)
        tools = owner_news_tools(contextual_tools([GLASSES_TOOL]), 9, 1)
        self.assertEqual([t for t in tools if t['name'] == 'get_glasses_help'], [GLASSES_TOOL])
        params = GLASSES_TOOL['parameters']
        self.assertFalse(params['additionalProperties'])
        self.assertEqual(set(params['required']), {'topic', 'revision'})
        self.assertEqual(set(params['properties']['topic']['enum']), set(GUIDE))
        for topic in GUIDE:
            result = get_glasses_help({'topic': topic, 'revision': None, 'private': 'SECRET'})
            self.assertEqual(compact_voice_tool_result('get_glasses_help', result), result)
            self.assertIn('cannot inspect or monitor', result['scope'])
            self.assertLess(len(result['guide']), 540)
            self.assertNotRegex(json.dumps(result), r'SECRET|https?://|Money Printer|OANDA:|//@version|input\.')

    def test_member_access_checked_on_discord_and_browser(self):
        for file, name, tool_list in [('bot.py', 'ai_execute_tool', 'GBOP_AI_TOOLS'),
                                      ('gbop_voice_web/server.py', 'run_tool', 'TOOLS')]:
            source = (ROOT / file).read_text()
            self.assertIn(tool_list + '.append(GLASSES_TOOL)', source)
            self.assertIn('For GTOP Glasses indicator support', source)
            if file.endswith('server.py'):
                self.assertIn('TradingView alert help, delegate to the backend', source)
            tree = ast.parse(source)
            dispatch = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
            access = Mock(side_effect=[None, 'Access revoked'])
            ns = dict(member_access_error=access, db=object(), GTOP_GUILD_ID=10,
                      OWNER_USER_ID=1, GTOP_OWNER_USER_ID=1, get_glasses_help=get_glasses_help)
            exec(compile(ast.Module(body=[dispatch], type_ignores=[]), file, 'exec'), ns)
            args = {'topic': 'alerts', 'revision': 145}
            self.assertEqual(ns[name](9, 'get_glasses_help', args), get_glasses_help(args))
            self.assertEqual(ns[name](9, 'get_glasses_help', args), {'ok': False, 'error': 'Access revoked'})
            self.assertEqual(access.call_count, 2)
