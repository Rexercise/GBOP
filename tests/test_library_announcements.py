"""Offline production-path tests: synthetic HTTP + durable SQLite, no bot login."""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from gbop_voice_web import library_announcements as lib
from gbop_voice_web import library_announcement_runtime as runtime
from gbop_voice_web.library_publication import add_publication


NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


def baseline():
    return {'schema_version': 1, 'library_id': lib.PROJECT, 'library_url': lib.ORIGIN + '/',
        'lessons': [{**x, 'approved': True, 'publication_status': 'succeeded', 'baseline_only': True}
                    for x in lib.seed()['lessons']]}


def new_lesson(ident='synthetic-new-lesson', url='https://synthetic-lesson.valid-pear-8499.chatgpt.site/'):
    return {'lesson_id': ident, 'title': 'Synthetic teaching lesson', 'takeaway': 'A synthetic learning takeaway.',
        'url': url, 'approved': True, 'audience': 'public', 'approval_ref': 'synthetic-approval-1',
        'approved_at': '2026-12-09T01:42:00Z', 'publication_status': 'succeeded',
        'deployment_id': 'appgdep_synthetic', 'published_at': '2026-12-09T01:43:00Z'}


class ManifestTests(unittest.TestCase):
    def parse(self, data):
        return lib.parse_manifest(data, now=NOW)

    def test_exact_six_are_silent_and_new_success_is_eligible(self):
        data = baseline()
        self.assertEqual(self.parse(data), [])
        data['lessons'].append(new_lesson())
        self.assertEqual([x.id for x in self.parse(data)], ['synthetic-new-lesson'])

    def test_drafts_failed_unapproved_and_withdrawn_do_not_trigger(self):
        for changes in ({'approved': False}, {'publication_status': 'draft'},
                        {'publication_status': 'failed'}, {'publication_status': 'withdrawn'}):
            data = baseline(); data['lessons'].append({**new_lesson(), **changes})
            self.assertEqual(self.parse(data), [])

    def test_foreign_library_and_malformed_records_fail_closed(self):
        mutations = [lambda d: d.update(library_id='old-owner-only-library'),
            lambda d: d.update(library_url='https://evil.invalid/'),
            lambda d: d['lessons'].append(deepcopy(d['lessons'][0])),
            lambda d: d['lessons'].append({'lesson_id': 'missing-id!', 'approved': False})]
        for mutate in mutations:
            data = baseline(); mutate(data)
            with self.assertRaises(ValueError): self.parse(data)

    def test_publication_requires_approval_audience_receipt_and_ordered_dates(self):
        for changes in ({'audience': 'owner-only'}, {'deployment_id': ''}, {'approval_ref': ''},
                        {'published_at': '2026-12-08T00:00:00Z'}, {'published_at': '2026-12-11T00:00:00Z'},
                        {'approved_at': '2026-12-09T02:00:00Z'}, {'approved_at': '2026-12-09T00:00:00'},
                        {'title': '@everyone'}, {'takeaway': 'Go to https://evil.invalid'},
                        {'title': 'x\nextra'}):
            data = baseline(); data['lessons'].append({**new_lesson(), **changes})
            with self.assertRaises(ValueError): self.parse(data)

    def test_private_external_query_and_redirector_urls_rejected(self):
        for url in ('http://synthetic-lesson.valid-pear-8499.chatgpt.site/', 'https://example.com/',
                    'https://sauce-call-private-library.valid-pear-8499.chatgpt.site/',
                    lib.ORIGIN + '/', 'https://synthetic-lesson.valid-pear-8499.chatgpt.site/?token=secret',
                    'https://u:p@synthetic-lesson.valid-pear-8499.chatgpt.site/',
                    'https://synthetic-lesson.valid-pear-8499.chatgpt.site:443/'):
            with self.assertRaises(ValueError): lib.public_url(url)

    def test_old_seed_cannot_be_renamed_into_new_announcement(self):
        data = baseline(); data['lessons'].append(new_lesson(url=data['lessons'][0]['url']))
        with self.assertRaises(ValueError): self.parse(data)
        data = baseline(); data['lessons'][0]['url'] = new_lesson()['url']
        with self.assertRaises(ValueError): self.parse(data)

    def test_publisher_requires_receipts_and_preserves_inputs(self):
        row = new_lesson()
        approval = {'approved': True, 'library_id': lib.PROJECT, 'lesson_id': row['lesson_id'],
                    'url': row['url'], 'receipt_id': row['approval_ref'], 'approved_at': row['approved_at']}
        publication = {'status': 'succeeded', 'url': row['url'], 'audience': 'public',
            'anonymous_player_verified': True, 'playback_qa_passed': True,
            'deployment_id': row['deployment_id'], 'published_at': row['published_at'],
            'verified_at': '2026-12-09T01:44:00Z'}
        before = baseline()
        after = add_publication(before, row, approval, publication, now=NOW)
        self.assertEqual(len(before['lessons']), 6)
        self.assertEqual(len(after['lessons']), 7)
        self.assertEqual(add_publication(after, row, approval, publication, now=NOW), after)
        draft = baseline()
        draft['lessons'].append({'lesson_id':row['lesson_id'], 'approved':False})
        self.assertEqual(add_publication(draft,row,approval,publication,now=NOW),after)
        for changes in ({'status': 'failed'}, {'audience': 'private'}, {'playback_qa_passed': False}):
            with self.assertRaises(ValueError):
                add_publication(before, row, approval, {**publication, **changes}, now=NOW)


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'receipts.db'
        with self.db() as conn:
            conn.execute('CREATE TABLE gbop_watch_runtime(id TEXT PRIMARY KEY,owner TEXT NOT NULL,lease_until BIGINT NOT NULL,last_tick BIGINT NOT NULL,state TEXT NOT NULL)')
            conn.execute("INSERT INTO gbop_watch_runtime VALUES('market-lease','unrelated',99,100,'untouched')")
        self.manifest = baseline(); self.manifest['lessons'].append(new_lesson())
        self.http_calls = []; self.posts = []; self.outcome = 200; self.allowed = True
        self.player_status = 200; self.manifest_status = 200; self.manifest_mime = 'application/json'
        self.on_read = None; self.reads = 0; self.wrong_bot = False
        self.receipts = lib.Receipts(self.db, 10, 20)
        self.catalog = lib.PublicCatalog(transport=httpx.MockTransport(self.public_http))
        self.sender = lib.ChannelSender('synthetic-token', 30, 20,
            authorize=self.authorize, transport=httpx.MockTransport(self.discord_http))
        self.addAsyncCleanup(self.catalog.close); self.addAsyncCleanup(self.sender.close)

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=10); conn.row_factory = sqlite3.Row
        try:
            with conn: yield conn
        finally: conn.close()

    async def authorize(self):
        return self.allowed

    async def public_http(self, request):
        self.http_calls.append(str(request.url))
        self.assertNotIn('authorization', request.headers)
        if str(request.url) == lib.MANIFEST_URL:
            self.reads += 1
            if self.on_read: self.on_read(self.reads)
            return httpx.Response(self.manifest_status, content=json.dumps(self.manifest),
                                  headers={'content-type': self.manifest_mime})
        return httpx.Response(self.player_status, text='<html><video controls></video></html>',
                              headers={'content-type': 'text/html', 'location': 'https://evil.invalid/'})

    async def discord_http(self, request):
        self.assertEqual(request.headers['authorization'], 'Bot synthetic-token')
        if request.method == 'GET':
            self.assertEqual(request.url.path, '/api/v10/users/@me')
            return httpx.Response(200, json={'bot': True, 'id': '31' if self.wrong_bot else '30'})
        self.assertEqual(request.url.path, '/api/v10/channels/20/messages')
        payload = json.loads(request.content); self.posts.append(payload)
        self.assertEqual(payload['allowed_mentions'], {'parse': []})
        self.assertTrue(payload['enforce_nonce']); self.assertEqual(len(payload['nonce']), 25)
        self.assertEqual(payload['flags'], 4)
        row = lib.parse_manifest(self.manifest)[-1]
        self.assertEqual(self.receipts.known(row)['state'], 'pending')  # New DB connection, committed.
        if self.outcome == 'cancel': raise asyncio.CancelledError()
        if self.outcome == 'timeout': raise httpx.ReadTimeout('synthetic response loss')
        return httpx.Response(self.outcome, json={'id': '40', 'channel_id': '20', 'author': {'id': '30'}})

    async def poll(self):
        return await lib.poll_once(self.receipts, self.catalog, self.sender)

    async def test_one_new_post_retries_restart_edits_reorder_republish_send_nothing_more(self):
        self.assertEqual((await self.poll())['sent'], 1)
        self.receipts = lib.Receipts(self.db, 10, 20)
        row = self.manifest['lessons'][-1]
        row.update(title='Edited title', takeaway='Edited description', deployment_id='appgdep_republish')
        self.manifest['lessons'].reverse()
        for _ in range(3): self.assertEqual((await self.poll())['sent'], 0)
        self.assertEqual(len(self.posts), 1)
        with self.db() as conn:
            self.assertEqual(conn.execute("SELECT state FROM gbop_watch_runtime WHERE id='market-lease'").fetchone()[0], 'untouched')

    async def test_seed_only_and_draft_publish_transition(self):
        self.manifest = baseline(); self.assertEqual((await self.poll())['sent'], 0)
        self.assertEqual(self.posts, [])
        self.manifest['lessons'].append({**new_lesson(), 'approved': False})
        await self.poll(); self.assertEqual(self.posts, [])
        self.manifest['lessons'][-1]['approved'] = True
        self.assertEqual((await self.poll())['sent'], 1)

    async def test_concurrent_polls_make_one_post(self):
        await asyncio.gather(self.poll(), self.poll())
        self.assertEqual(len(self.posts), 1)

    async def test_timeout_and_restart_never_repost(self):
        self.outcome = 'timeout'; self.assertEqual((await self.poll())['held'], 1)
        self.outcome = 200; await self.poll()
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.receipts.known(lib.parse_manifest(self.manifest)[0])['state'], 'uncertain')

    async def test_cancellation_leaves_pending_and_no_retry(self):
        self.outcome = 'cancel'
        with self.assertRaises(asyncio.CancelledError): await self.poll()
        self.outcome = 200; await self.poll(); self.assertEqual(len(self.posts), 1)

    async def test_lost_success_receipt_is_held(self):
        with patch.object(self.receipts, 'finish', side_effect=OSError('synthetic disk failure')):
            with self.assertRaises(OSError): await self.poll()
        await self.poll(); self.assertEqual(len(self.posts), 1)

    async def test_lost_claim_reply_prevents_post(self):
        real = self.receipts.claim
        def lost(*args): real(*args); raise OSError('synthetic lost commit response')
        with patch.object(self.receipts, 'claim', side_effect=lost):
            with self.assertRaises(OSError): await self.poll()
        await self.poll(); self.assertEqual(self.posts, [])

    async def test_known_http_failures_have_no_blind_retry(self):
        for status in (302, 403, 429, 500):
            self.outcome = status
            row = new_lesson(ident=f'synthetic-{status}', url=f'https://synthetic-{status}.valid-pear-8499.chatgpt.site/')
            self.manifest = {**baseline(), 'lessons': baseline()['lessons'] + [row]}
            before = len(self.posts); await self.poll(); await self.poll()
            self.assertEqual(len(self.posts), before + 1)

    async def test_duplicate_url_under_different_id_is_never_reposted(self):
        await self.poll()
        self.manifest['lessons'][-1]['lesson_id'] = 'synthetic-renamed-id'
        await self.poll(); self.assertEqual(len(self.posts), 1)

    async def test_unreachable_player_or_manifest_never_claims_or_sends(self):
        for attr, value in (('player_status', 302), ('player_status', 404),
                            ('manifest_status', 500), ('manifest_mime', 'text/html')):
            original = getattr(self, attr); setattr(self, attr, value)
            with self.assertRaises(ValueError): await self.poll()
            setattr(self, attr, original)
        self.assertEqual(self.posts, [])
        self.assertIsNone(self.receipts.known(lib.parse_manifest(self.manifest)[0]))

    async def test_wrong_bot_or_denied_channel_never_sends(self):
        self.wrong_bot = True
        with self.assertRaises(ValueError): await self.poll()
        self.wrong_bot = False; self.allowed = False
        with self.assertRaises(ValueError): await self.poll()
        self.assertEqual(self.posts, [])

    async def test_approval_withdrawal_between_preflight_and_claim_blocks_send(self):
        def withdraw(count):
            if count == 2: self.manifest['lessons'][-1]['approved'] = False
        self.on_read = withdraw
        self.assertEqual((await self.poll())['held'], 1)
        self.assertEqual(self.posts, [])

    async def test_destination_change_and_missing_storage_fail_closed(self):
        self.manifest = baseline(); await self.poll()
        self.receipts = lib.Receipts(self.db, 10, 21)
        with self.assertRaises(ValueError): await self.poll()
        with self.db() as conn: conn.execute('DROP TABLE gbop_watch_runtime')
        with self.assertRaises(sqlite3.OperationalError): await self.poll()
        self.assertEqual(self.posts, [])

    async def test_catalog_rejects_oversize_json_without_post(self):
        self.manifest['padding'] = 'x' * (lib.MAX_BYTES + 1)
        with self.assertRaises(ValueError): await self.poll()
        self.assertEqual(self.posts, [])

    async def test_sender_requires_preflight_and_rechecks_access_after_claim(self):
        lesson = lib.parse_manifest(self.manifest)[0]
        with self.assertRaises(ValueError): await self.sender.send_once(lesson)
        await self.sender.verify(); self.allowed = False
        self.assertEqual(await self.sender.send_once(lesson), {'state': 'blocked'})
        self.assertEqual(self.posts, [])

    async def test_seed_failure_is_atomic(self):
        with self.db() as conn:
            key = self.receipts.key('lesson', lib.seed()['lessons'][2]['lesson_id'])
            conn.execute("CREATE TRIGGER fail_seed BEFORE INSERT ON gbop_watch_runtime WHEN NEW.id='" + key + "' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.assertRaises(sqlite3.IntegrityError): await self.poll()
        with self.db() as conn:
            self.assertEqual(conn.execute('SELECT count(*) FROM gbop_watch_runtime').fetchone()[0], 1)
        self.assertEqual(self.posts, [])


class DestinationTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        g = runtime.GTOP_GUILD
        roles = [{'id': g, 'permissions': '0'}, {'id': '11', 'permissions': str(runtime.VIEW | runtime.HISTORY)},
                 {'id': '12', 'permissions': str(runtime.VIEW | runtime.SEND)}]
        channel = {'id': '20', 'guild_id': g, 'name': 'gtop-library', 'type': 0,
                   'parent_id': '21', 'permission_overwrites': []}
        config = dict(enabled=True, library_id=lib.PROJECT, guild_id=g, channel_name='gtop-library',
                      channel_id='20', member_role_id='11', bot_id='30', access_fingerprint=runtime.access_fingerprint(roles,channel))
        return roles, channel, config

    async def test_exact_destination_and_role_access(self):
        roles, channel, config = self.fixture()
        async def handler(req):
            if req.url.path.endswith('/channels'): return httpx.Response(200, json=[channel])
            if req.url.path.endswith('/roles'): return httpx.Response(200, json=roles)
            return httpx.Response(200, json={'user': {'id': '30', 'bot': True}, 'roles': ['12']})
        async with httpx.AsyncClient(base_url='https://discord.com/api/v10',transport=httpx.MockTransport(handler)) as api:
            self.assertTrue(await runtime.destination_allowed(api, config))
            channel['name'] = 'playbook'
            self.assertFalse(await runtime.destination_allowed(api, config))
            channel['name'] = 'gtop-library'; roles[1]['permissions'] = '0'
            self.assertFalse(await runtime.destination_allowed(api, config))

    async def test_duplicates_and_wrong_guild_are_rejected(self):
        roles, channel, config = self.fixture()
        async def handler(req): return httpx.Response(200, json=[channel, {**channel, 'id': '99'}])
        async with httpx.AsyncClient(base_url='https://discord.com/api/v10',transport=httpx.MockTransport(handler)) as api:
            self.assertFalse(await runtime.destination_allowed(api,config))
        config['guild_id'] = 'other'
        with self.assertRaises(ValueError): runtime.validate_destination(config,runtime.GTOP_GUILD,'11','30')

    def test_documented_overwrite_precedence(self):
        roles, channel, config = self.fixture(); g = runtime.GTOP_GUILD
        overwrites = [{'id':g,'type':0,'allow':'0','deny':str(runtime.VIEW)},
                      {'id':'11','type':0,'allow':str(runtime.VIEW),'deny':'0'},
                      {'id':'77','type':1,'allow':'0','deny':str(runtime.VIEW)}]
        self.assertTrue(runtime.permissions(g, roles,['11'],overwrites) & runtime.VIEW)
        self.assertFalse(runtime.permissions(g, roles,['11'],overwrites,'77') & runtime.VIEW)

    def test_shipping_disabled_has_no_task_network_or_db_work(self):
        with patch.dict('os.environ', {}, clear=True), patch.object(runtime, 'run_loop') as loop:
            self.assertIsNone(runtime.start_library_announcements(Mock(), Mock(),1,2,'unused'))
            loop.assert_not_called()

    def test_enable_env_alone_does_not_bypass_destination_review(self):
        with patch.dict('os.environ', {'GBOP_LIBRARY_ANNOUNCEMENTS':'1'}), patch.object(runtime, 'run_loop') as loop:
            self.assertIsNone(runtime.start_library_announcements(Mock(),Mock(),1,2,'unused'))
            loop.assert_not_called()

    async def test_enabled_runtime_uses_same_poller_and_stops_cleanly(self):
        roles, channel, config = self.fixture()
        client = Mock(); client.is_closed.side_effect = [False, True]
        client.wait_until_ready = AsyncMock()
        catalog = Mock(); catalog.close = AsyncMock()
        sender = Mock(); sender.close = AsyncMock(); sender.verify = AsyncMock()
        with patch.object(runtime, 'PublicCatalog', return_value=catalog), \
             patch.object(runtime, 'ChannelSender', return_value=sender), \
             patch.object(runtime, 'Receipts') as receipts, \
             patch.object(runtime, 'poll_once', new=AsyncMock(return_value={'sent':0,'held':0,'known':0})) as poll, \
             patch.object(runtime.asyncio, 'sleep', new=AsyncMock()), \
             patch('builtins.print') as output:
            db = Mock()
            await runtime.run_loop(client, db, config, 'synthetic')
            output.assert_called_once()
            self.assertIn('"state": "active"', output.call_args.args[0])
            self.assertIn('"sent": 0', output.call_args.args[0])
            sender.verify.assert_awaited_once()
            poll.assert_awaited_once_with(receipts.return_value, catalog, sender)
            catalog.close.assert_awaited_once(); sender.close.assert_awaited_once()


class PublisherCLITests(unittest.TestCase):
    def test_actual_cli_produces_review_file_and_retry_preserves_it(self):
        row = new_lesson()
        approval = {'approved':True,'library_id':lib.PROJECT,'lesson_id':row['lesson_id'],
            'url':row['url'],'receipt_id':row['approval_ref'],'approved_at':row['approved_at']}
        publication = {'status':'succeeded','url':row['url'],'audience':'public',
            'anonymous_player_verified':True,'playback_qa_passed':True,
            'deployment_id':row['deployment_id'],'published_at':row['published_at'],
            'verified_at':row['published_at']}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); args = [sys.executable,'-m','gbop_voice_web.library_publication']
            for name, value in [('manifest',baseline()),('lesson',row),('approval',approval),('publication',publication)]:
                path = root / (name + '.json'); path.write_text(json.dumps(value))
                args.extend(['--'+name,str(path)])
            out = root / 'output.json'; args.extend(['--output',str(out)])
            result = subprocess.run(args,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            before = out.read_bytes()
            self.assertEqual(len(json.loads(before)['lessons']),7)
            self.assertNotEqual(subprocess.run(args,capture_output=True).returncode,0)
            self.assertEqual(out.read_bytes(),before)
if __name__ == '__main__': unittest.main()
