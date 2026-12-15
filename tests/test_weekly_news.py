"""Synthetic calendars and real dispatch functions; no accounts or network."""
import ast
import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from gbop_voice_web import forex_news as feed
from gbop_voice_web.calendar_snapshot import NY, CalendarSnapshot, normalize_snapshot, week_start
from gbop_voice_web.news_recall import (
    NEWS_NAME, NEWS_TOOLS, NEWS_PROMPT, economic_news_tool, request_scope,
    owner_news_tools, owner_shift_calendar, calendar_excerpt,
    is_news_request, direct_calendar_reply,
)
from gbop_voice_web.voice_runtime import READ_ONLY_RECOVERY_NAMES, guarded_voice_tool
from gbop_voice_web.voice_policy import build_voice_instructions

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 2, 8, 55, tzinfo=NY)


def row(title='Jobs', currency='USD', when='2026-12-04T08:30:00-05:00', impact='High', **extra):
    return dict(title=title, country=currency, date=when, impact=impact, **extra)


def snapshot(rows=None, now=NOW, source='forex_factory', source_at=NOW):
    return normalize_snapshot(rows if rows is not None else [row()],
        source=source, retrieved_at=now, source_at=source_at)


def query(text='Do we have news this week?', data=None, now=NOW, **args):
    return economic_news_tool(42, 42, dict(request=text, period=None, currencies=None,
                                         offset=None, **args), now=now, snapshot=data or snapshot())


def extract(file, name, namespace):
    node = next(n for n in ast.parse((ROOT / file).read_text()).body if getattr(n, 'name', '') == name)
    if hasattr(node, 'decorator_list'):
        node.decorator_list = []
    exec(compile(ast.Module(body=[node], type_ignores=[]), file, 'exec'), namespace)
    return namespace[name]


class WeeklyNewsTests(unittest.TestCase):
    def test_week_request_does_not_substitute_today(self):
        result = query()
        self.assertEqual(result['coverage'], 'complete')
        self.assertEqual(result['events'][0]['date_ny'], '2026-12-04')
        self.assertIn('Fri Dec 4, 2026', result['events'][0]['display_time'])
        self.assertIn('8:30 AM EST (New York)', result['events'][0]['display_time'])
        self.assertEqual(query('news today')['events'], [])
        self.assertTrue(query('news today')['verified_no_matching_events'])

    def test_pair_and_spoken_names_keep_both_currencies(self):
        data = snapshot([row(), row('Japan', 'JPY'), row('Euro', 'EUR')])
        for wording in ('Anything for USD/JPY?', 'USDJPY news', 'US dollar yen news', 'USD-JPY this week'):
            result = query(wording, data)
            self.assertEqual(result['currencies'], ['JPY', 'USD'])
            self.assertEqual({e['currency'] for e in result['events']}, {'JPY', 'USD'})
        self.assertEqual(query('Canadian dollar news', data)['currencies'], ['CAD'])

    def test_unknown_pair_or_mismatched_structured_filter_does_not_broaden(self):
        self.assertFalse(query('USD/XYZ news')['ok'])
        result = economic_news_tool(42, 42, {'request': 'USD/JPY news', 'currencies': 'USD'}, now=NOW)
        self.assertFalse(result['ok'])
        self.assertFalse(economic_news_tool(42, 42, {'period': 'banana'}, now=NOW)['ok'])
        self.assertFalse(economic_news_tool(42, 42, {'request': 'next week news', 'period': 'today'}, now=NOW)['ok'])

    def test_remaining_week_excludes_past_exact_times_but_keeps_today_tentative(self):
        data = snapshot([row('Past', when='2026-12-02T08:30:00-05:00'),
                         row('Tentative', when='2026-12-02', time='Tentative'), row()])
        result = query('Any news left this week?', data)
        self.assertEqual({e['title'] for e in result['events']}, {'Tentative', 'Jobs'})
        tentative = next(e for e in result['events'] if e['title'] == 'Tentative')
        self.assertIsNone(tentative['scheduled_at_ny'])
        self.assertIn('Tentative', tentative['display_time'])

    def test_no_high_events_can_be_verified_using_all_impact_week_coverage(self):
        data = snapshot([row(impact='Low')])
        self.assertTrue(query(data=data)['verified_no_matching_events'])
        self.assertEqual(query(data=data)['matching_count'], 0)

    def test_empty_malformed_mixed_and_undated_are_never_verified_empty(self):
        for rows in ([], [None], [row(when='Tentative')], [row(), row(when='2026-12-11T09:00:00-05:00')],
                     [row(impact='Low'), {'date': 'bad'}]):
            with self.subTest(rows=rows):
                result = query('GBP news this week', snapshot(rows))
                self.assertFalse(result['verified_no_matching_events'])
                self.assertTrue(result['warnings'])
        with self.assertRaises(ValueError):
            snapshot({'error': 'not events'})

    def test_stale_mirror_and_unknown_mirror_are_not_fresh_on_download(self):
        for source_at, status in ((NOW - timedelta(days=1), 'stale'), (None, 'unverified'),
                                  (NOW + timedelta(hours=1), 'stale')):
            result = query('GBP news this week', snapshot(source='github_cache', source_at=source_at))
            self.assertEqual(result['freshness'], status)
            self.assertFalse(result['verified_no_matching_events'])
        data = replace(snapshot(), refresh_failed=True)
        self.assertEqual(query(data=data)['freshness'], 'stale')
        self.assertEqual(query(data=CalendarSnapshot())['freshness'], 'unavailable')

    def test_next_week_does_not_reuse_current_week_events(self):
        result = query('News next week?')
        self.assertEqual(result['coverage'], 'unavailable')
        self.assertFalse(result['verified_no_matching_events'])
        self.assertEqual(result['events'], [])
        self.assertTrue(result['window_start_ny'].startswith('2026-12-06'))

    def test_sunday_planning_and_week_rollover(self):
        sunday = datetime(2026, 12, 6, 18, tzinfo=NY)
        new = snapshot([row(when='2026-12-07T10:00:00-05:00')], now=sunday, source_at=sunday)
        result = query('News this week?', new, sunday)
        self.assertEqual(result['coverage'], 'complete')
        self.assertEqual(result['events'][0]['date_ny'], '2026-12-07')
        next_week = query('News next week?', new, sunday)
        self.assertEqual(next_week['coverage'], 'complete')
        self.assertEqual(next_week['window_start_ny'], result['window_start_ny'])
        self.assertEqual(next_week['events'][0]['date_ny'], '2026-12-07')
        old = query('News this week?', snapshot(), sunday)
        self.assertEqual(old['coverage'], 'unavailable')
        self.assertFalse(old['verified_no_matching_events'])

    def test_source_week_mismatch_is_partial_not_trusted(self):
        data = snapshot([row(when='2026-12-11T09:00:00-05:00')])
        result = query('next week news', data)
        self.assertEqual(result['coverage'], 'partial')
        self.assertIn('source_week_mismatch', data.issues)

    def test_dst_local_day_and_week_lengths(self):
        for now, hours in ((datetime(2026, 3, 8, 10, tzinfo=NY), 23),
                           (datetime(2026, 11, 1, 10, tzinfo=NY), 25)):
            _, start, end, _ = request_scope({'request': 'news today'}, now)
            self.assertEqual((end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds(), hours * 3600)
            _, start, end, _ = request_scope({'request': 'this week news'}, now)
            self.assertEqual((end.astimezone(timezone.utc) - start.astimezone(timezone.utc)).total_seconds(), (hours + 6 * 24) * 3600)
        self.assertEqual(week_start(datetime(2026, 12, 6, 2, tzinfo=timezone.utc)).date().isoformat(), '2026-11-29')

    def test_paging_has_count_and_does_not_duplicate(self):
        data = snapshot([row(str(i)) for i in range(20)])
        one = query(data=data)
        two = economic_news_tool(42, 42, {'request': 'this week', 'offset': one['next_offset']}, now=NOW, snapshot=data)
        self.assertEqual(one['matching_count'], 20)
        self.assertTrue(one['has_more'])
        self.assertFalse(two['has_more'])
        self.assertEqual(len({r['title'] for r in one['events'] + two['events']}), 20)

    def test_repeated_dst_hour_preserves_distinct_instants_and_future_release(self):
        now = datetime(2026, 11, 1, 1, 45, tzinfo=NY, fold=0)
        data = snapshot([row(when='2026-11-01T01:30:00-04:00'),
                         row(when='2026-11-01T01:30:00-05:00')], now=now, source_at=now)
        self.assertEqual(len(data.events), 2)
        result = query('remaining week news', data, now)
        self.assertEqual(len(result['events']), 1)
        self.assertIn('-05:00', result['events'][0]['scheduled_at_ny'])

    def test_shift_reports_keep_dates_status_and_nonduplicate_rows(self):
        data = snapshot([row('Earlier', when='2026-12-02T08:30:00-05:00'), row(),
                         row('Japan', 'JPY', '2026-12-03', time='Tentative')])
        pre = owner_shift_calendar(data, NOW, phase='pre', shift='day')
        post = owner_shift_calendar(data, NOW, phase='post', shift='day')
        self.assertNotIn('Earlier', pre)
        self.assertEqual(post.count('Earlier'), 1)
        self.assertEqual(post.count('Jobs'), 1)
        self.assertIn('Tentative', pre)
        self.assertLessEqual(len(post), 1024)
        long = owner_shift_calendar(snapshot([row('x' * 2000)]), NOW, phase='pre', shift='day')
        self.assertLessEqual(len(long), 1024)
        stale = owner_shift_calendar(replace(data, refresh_failed=True), NOW, phase='pre', shift='day')
        self.assertIn('Stale', stale)
        excerpt = calendar_excerpt(stale, 300)
        self.assertTrue('Stale' in excerpt or 'need more space' in excerpt)
        self.assertLessEqual(len(excerpt), 300)
        self.assertLessEqual(len(calendar_excerpt(stale, 80)), 80)

    def test_post_night_rollover_does_not_invent_prior_day_coverage(self):
        sunday = datetime(2026, 12, 6, 0, tzinfo=NY)
        data = snapshot([row(when='2026-12-07T10:00:00-05:00')], now=sunday, source_at=sunday)
        self.assertIn('partial coverage', owner_shift_calendar(data, sunday, phase='post', shift='night'))

    def test_owner_guard_precedes_fetch_and_schemas_filtered(self):
        with patch('gbop_voice_web.news_recall.get_calendar_snapshot') as fetch:
            self.assertFalse(economic_news_tool(99, 42, {})['ok'])
            fetch.assert_not_called()
        self.assertEqual(owner_news_tools(NEWS_TOOLS, 99, 42), [])
        self.assertEqual(owner_news_tools(NEWS_TOOLS, 42, 42), NEWS_TOOLS)
        self.assertIn(NEWS_NAME, READ_ONLY_RECOVERY_NAMES)
        self.assertIn(NEWS_NAME, NEWS_TOOLS[0]['description'])

    def test_real_text_and_browser_dispatch_use_authenticated_owner(self):
        for file, function, owner_key in (('bot.py', 'ai_execute_tool', 'GTOP_OWNER_USER_ID'),
                                         ('gbop_voice_web/server.py', 'run_tool', 'OWNER_USER_ID')):
            dispatch = extract(file, function, {'member_access_error': lambda *_: None,
                'db': None, 'GTOP_GUILD_ID': 1, owner_key: 42, 'NEWS_NAME': NEWS_NAME,
                'economic_news_tool': lambda user, owner, args: economic_news_tool(user, owner, args, now=NOW, snapshot=snapshot())})
            self.assertEqual(dispatch(42, NEWS_NAME, {'request': 'this week news'})['matching_count'], 1)
            self.assertFalse(dispatch(99, NEWS_NAME, {'request': 'this week news'})['ok'])
            blocked = extract(file, function, {'member_access_error': lambda *_: 'revoked',
                'db': None, 'GTOP_GUILD_ID': 1, owner_key: 42})
            self.assertEqual(blocked(42, NEWS_NAME, {})['error'], 'revoked')


class PrivateCalendarReplies(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.data = snapshot([row('Red USD'), row('Earlier USD', when='2026-11-30T09:00:00-05:00'),
            row('Medium USD', impact='Medium'), row('Low USD', impact='Low'), row('Yen story', 'JPY')])

    def answer(self, text, prior=None):
        history = [{'role': 'user', 'content': prior}, {'role': 'assistant', 'content': 'Next week?'}] if prior else []
        return direct_calendar_reply(42, 42, text, history, now=NOW, snapshot=self.data)

    def test_short_followup_after_week_question_and_on_its_own(self):
        for word in ('broader US', 'Broader U.S.', 'broader us', 'broader U.S. calendar', 'broader United States'):
            for prior in (None, 'Do we have news this week?'):
                with self.subTest(word=word, prior=prior):
                    answer = self.answer(word, prior)
                    for marker in ('Earlier USD', 'Red USD', 'Medium USD', 'Low USD', '8:30 AM EST', 'Forex Factory'):
                        self.assertIn(marker, answer)
                    self.assertNotIn('Yen story', answer)
        self.assertNotIn('Low USD', self.answer('US news this week'))
        self.assertIn('Yen story', self.answer('Show us the news this week'))
        self.assertEqual(query('broader US', self.data)['matching_count'], 4)
        self.assertNotIn('Low USD', owner_shift_calendar(self.data, NOW, phase='pre', shift='day'))

    def test_retain_period_without_hallucinating_a_second_week(self):
        self.assertIn('Coverage is unavailable', self.answer('broader US', 'Next week news?'))
        self.assertIn('Red USD', self.answer('broader US this week', 'News next week'))
        self.assertIn('Red USD', self.answer('broader US', 'Is my journal saved?'))
        self.assertIn('No matching events', self.answer('and USD?', 'News today?'))
        self.assertIn('Red USD', self.answer('Anything for USD/JPY?'))
        self.assertIn('Yen story', self.answer('Anything for USD/JPY?'))
        self.assertNotIn('Earlier USD', self.answer('Anything for USD/JPY?'))
        self.assertIn('Unsupported', self.answer('Anything for USD/XYZ?'))
        self.assertIn('Unsupported', self.answer('Anything for USDXYZ?'))
        self.assertNotIn('Yen story', self.answer('and us?', 'News this week?'))

    def test_failure_and_discord_mentions(self):
        for data in (CalendarSnapshot(), replace(self.data, refresh_failed=True), snapshot([])):
            answer = direct_calendar_reply(42, 42, 'broader US', now=NOW, snapshot=data)
            self.assertNotIn('No matching events', answer)
            self.assertNotIn('0 listed', answer)
            self.assertRegex(answer, 'unavailable|stale|partial')
        text = direct_calendar_reply(42, 42, 'broader US', now=NOW, snapshot=snapshot([row('@everyone <@123>')]))
        self.assertNotIn('@', text)

    def test_nonowner_and_unrelated_turns_never_fetch(self):
        with patch('gbop_voice_web.news_recall.get_calendar_snapshot') as fetch:
            self.assertIsNone(direct_calendar_reply(99, 42, 'broader US'))
            for text in ('What is USD/JPY price?', 'No trade due to news', 'Journal the news',
                         'show me my trade news', 'US?', 'any breaking news?', 'Anything for USD/JPY price?',
                         'Anything for USD/JPY range?', 'Any USD setups?', 'Any USD trades?', 'Any news about my journal?'):
                self.assertIsNone(direct_calendar_reply(42, 42, text), text)
            fetch.assert_not_called()

    async def test_owner_dm_real_entry_with_no_discord_send_or_model_call(self):
        from tests.test_checkin_routing import CheckinMessageDispatchTests
        message, ns, _ = CheckinMessageDispatchTests().fixture()
        ns.update(GTOP_OWNER_USER_ID=20, is_owner=lambda _: True, GBOP_AI_TOOLS=NEWS_TOOLS,
                  init_ai_db=lambda: None, ai_recent_messages=lambda *a, **kw: [
                      {'role': 'user', 'content': 'Any news this week for NAS100?'}])
        extract('bot.py', '_consume_checkin_reply', ns)
        extract('bot.py', 'ai_run_turn', ns)
        message.content = 'broader US'
        with patch('gbop_voice_web.news_recall.get_calendar_snapshot', return_value=self.data), \
             patch('gbop_voice_web.news_recall.datetime', wraps=datetime) as clock:
            clock.now.return_value = NOW
            await ns['on_message'](message)
        message.reply.assert_awaited_once()
        self.assertEqual(message.reply.await_args.args[0], self.answer('broader US'))

    def test_browser_entry_point(self):
        run = extract('gbop_voice_web/server.py', 'run_backend', dict(
            GTOP_GUILD_ID=1, OWNER_USER_ID=42, db=None, TOOLS=NEWS_TOOLS))
        with patch('gbop_voice_web.news_recall.get_calendar_snapshot', return_value=self.data), \
             patch('gbop_voice_web.news_recall.datetime', wraps=datetime) as clock:
            clock.now.return_value = NOW
            self.assertEqual(run([{'role':'user','text':'News this week?'}, {'role':'user','text':'broader US'}], 42),
                self.answer('broader US'))


class SnapshotCacheTests(unittest.TestCase):
    def setUp(self):
        self.patches = [patch.object(feed, name, value) for name, value in {
            '_CACHE_EVENTS': [], '_CACHE_LAST_ATTEMPT_MONO': None,
            '_CACHE_LAST_SUCCESS_MONO': None, '_CACHE_SNAPSHOT': None}.items()]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_shared_cache_failure_throttle_and_recovery(self):
        with patch.object(feed, '_download_calendar_payload', return_value=([row()], snapshot())) as download:
            with patch.object(feed.time, 'monotonic', return_value=100):
                self.assertEqual(len(feed.get_high_impact_events()), 1)
                self.assertEqual(len(feed.get_calendar_snapshot().events), 1)
                download.assert_called_once()
            download.side_effect = RuntimeError('offline')
            with patch.object(feed.time, 'monotonic', return_value=4000):
                result = feed.get_calendar_snapshot()
                self.assertTrue(result.refresh_failed)
                self.assertEqual(len(feed.get_high_impact_events()), 1)
                self.assertEqual(download.call_count, 2)
            download.side_effect = None
            with patch.object(feed.time, 'monotonic', return_value=4400):
                self.assertFalse(feed.get_calendar_snapshot().refresh_failed)
                self.assertEqual(download.call_count, 3)

    def test_initial_failure_is_unavailable_not_empty(self):
        with patch.object(feed, '_download_calendar_payload', side_effect=RuntimeError('offline')):
            data = feed.get_calendar_snapshot()
        result = query(data=data)
        self.assertEqual(result['freshness'], 'unavailable')
        self.assertFalse(result['verified_no_matching_events'])

    def test_downloader_atomic_mirror_and_legacy_fallback(self):
        def response(payload, code=200):
            return httpx.Response(code, json=payload, request=httpx.Request('GET', 'https://example.test/calendar'))
        with patch.object(feed.httpx, 'Client') as client:
            client.return_value.__enter__.return_value.get.side_effect = [
                response({}, 503), response({'version': 1, 'fetched_at': NOW.isoformat(), 'events': [row()]})]
            _, data = feed._download_calendar_payload()
            self.assertEqual(data.source, 'github_snapshot')
            self.assertEqual(data.source_at, NOW)
        with patch.object(feed.httpx, 'Client') as client:
            client.return_value.__enter__.return_value.get.side_effect = [
                response({}, 503), response({}, 404), response([row()])]
            _, data = feed._download_calendar_payload()
            self.assertEqual(data.source, 'github_cache')
            self.assertIsNone(data.source_at)
            self.assertEqual(data.freshness(NOW), 'unverified')


class VoiceNewsTests(unittest.IsolatedAsyncioTestCase):
    async def test_news_reply_to_shift_prompt_is_not_saved_as_checkin(self):
        for text in ('Anything for USD/JPY', 'Do we have news this week?', 'News next week'):
            handler = extract('bot.py', '_consume_checkin_reply', {
                'db': None, 'GTOP_GUILD_ID': 1, 'GTOP_OWNER_USER_ID': 42,
                'member_access_error': lambda *_: None})
            message = NS(guild=None, author=NS(id=42), content=text)
            # No database/writer dependencies needed: the real entry point exits first.
            self.assertFalse(await handler(message))
        self.assertFalse(is_news_request('No trades because of news'))
        self.assertFalse(is_news_request('I stayed out because of news'))

    async def test_private_voice_tool_execution_without_delivery(self):
        session = NS(_voice_turn_count=1, member=NS(id=42), closed=False,
                     websocket=object(), market_context=NS(owner=(1, 42), session_id='test', closed=False),
                     authorize_tool=AsyncMock(return_value=None))
        runner = AsyncMock(return_value=query('Anything for USD/JPY?'))
        result = await guarded_voice_tool(session, NEWS_NAME, {'request': 'Anything for USD/JPY?'}, 'news-1', runner)
        self.assertEqual(result['currencies'], ['JPY', 'USD'])
        runner.assert_awaited_once()
        self.assertFalse(hasattr(session, 'send'))


class OwnerReportDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_calendar_reuses_one_dm_member_daily_news_unchanged(self):
        import discord
        from tests.test_personal_reviews import ScheduledReviewTests
        from gbop_voice_web.member_intelligence import append_shift_news
        db, conn = ScheduledReviewTests.delivery_db(self)
        owner = NS(id=42, send=AsyncMock(return_value=NS(id=50)))
        member = NS(id=99, send=AsyncMock(return_value=NS(id=51)))
        members = {m.id: m for m in (owner, member)}
        summary = owner_shift_calendar(snapshot(), NOW, phase='pre', shift='day')
        builder = Mock(side_effect=lambda *args, news_summary: 'saved focus' + ('\n' + news_summary if news_summary else ''))
        env = {'db': db, 'asyncio': asyncio, 'GTOP_GUILD_ID': 1, 'now': lambda: 'now',
            '_gbop_role_members': lambda: [owner, member],
            '_authorized_scheduled_member': AsyncMock(side_effect=lambda uid: members[uid]),
            'build_pre_shift_message': builder, 'append_shift_news': append_shift_news,
            'discord': discord, 'logger': Mock(), 'is_owner': lambda m: m.id == 42,
            'calendar_excerpt': calendar_excerpt}
        send = extract('bot.py', '_broadcast_gbop_dm', env)
        args = dict(event_key='pre1', personalized_shift='day', shift_date='2026-12-02',
                    news_summary='original daily news', owner_news_summary=summary)
        self.assertEqual(await send('fallback', **args), (2, 0))
        self.assertEqual(await send('fallback', **args), (0, 0))
        owner.send.assert_awaited_once()
        member.send.assert_awaited_once_with('saved focus\noriginal daily news', embed=None)
        self.assertEqual(owner.send.await_args.args[0], 'saved focus')
        self.assertEqual(owner.send.await_args.kwargs['embed'].fields[0].value, summary)
        self.assertEqual(conn.execute('SELECT count(*) c FROM gbop_shift_deliveries').fetchone()['c'], 2)

    async def test_owner_post_report_keeps_review_and_embed_budget(self):
        import discord
        from tests.test_personal_reviews import ScheduledReviewTests
        from gbop_voice_web.snapshots import shift_period
        db, conn = ScheduledReviewTests.delivery_db(self)
        owner = NS(id=42, send=AsyncMock(return_value=NS(id=50)))
        review = discord.Embed(title='Recorded review', description='x' * 4000)
        review.add_field(name='Evidence', value='y' * 1000)
        review.add_field(name='Coverage', value='z' * 800)
        original = deepcopy(review.to_dict())
        env = {'db': db, 'asyncio': asyncio, 'GTOP_GUILD_ID': 1, 'now': lambda: 'now',
            'GBOP_EASTERN_TZ': NY, 'shift_period': shift_period,
            '_gbop_role_members': lambda: [owner], '_authorized_scheduled_member': AsyncMock(return_value=owner),
            'collect_snapshot': Mock(return_value={}), '_snapshot_embed': Mock(return_value=review),
            'discord': discord, 'logger': Mock(), 'is_owner': lambda m: True,
            'calendar_excerpt': calendar_excerpt}
        send = extract('bot.py', '_broadcast_gbop_dm', env)
        self.assertEqual(await send('formation', event_key='post1', checkin_shift='day', shift_date='2026-12-02',
            owner_news_summary=owner_shift_calendar(snapshot(), NOW, phase='post', shift='day')), (1, 0))
        sent = owner.send.await_args.kwargs['embed']
        self.assertLessEqual(len(sent), 6000)
        self.assertEqual(sent.to_dict()['fields'][:2], original['fields'])
        self.assertEqual(sent.description, original['description'])
        self.assertEqual(sent.fields[-1].name, 'Economic calendar')
        self.assertEqual(conn.execute('SELECT count(*) c FROM post_shift_checkins').fetchone()['c'], 1)


if __name__ == '__main__':
    unittest.main()
