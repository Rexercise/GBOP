import asyncio
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import httpx

from gbop_voice_web import library_channel_setup as setup
from gbop_voice_web.library_announcement_runtime import VIEW, HISTORY, SEND

GUILD, ROLE, BOT, CHANNEL, CATEGORY = setup.GTOP_GUILD, '20', '30', '40', '50'


class SetupTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'db.sqlite'
        with self.db() as conn:
            conn.execute('CREATE TABLE gbop_watch_runtime(id TEXT PRIMARY KEY,owner TEXT NOT NULL,lease_until BIGINT NOT NULL,last_tick BIGINT NOT NULL,state TEXT NOT NULL)')
            conn.execute("INSERT INTO gbop_watch_runtime VALUES('unrelated','market',5,6,'unchanged')")
        self.roles = [{'id': GUILD, 'name': '@everyone', 'permissions': '0'},
                      {'id': ROLE, 'name': 'GTOP Member', 'permissions': str(SEND)},
                      {'id': '31', 'name': 'GBOP', 'permissions': str(setup.MANAGE_CHANNELS)}]
        self.channels = [{'id': CATEGORY, 'guild_id': GUILD, 'type': 4, 'name': 'Education'}]
        self.calls = []; self.posts = []; self.lose_reply = False
        self.api = httpx.AsyncClient(base_url='https://discord.com/api/v10', transport=httpx.MockTransport(self.http))
        self.addAsyncCleanup(self.api.aclose)

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path); conn.row_factory = sqlite3.Row
        try:
            with conn: yield conn
        finally: conn.close()

    async def http(self, request):
        path = request.url.path; self.calls.append((request.method, path))
        if request.method == 'POST':
            self.assertEqual(path, f'/api/v10/guilds/{GUILD}/channels')
            data = json.loads(request.content); self.posts.append(data)
            self.channels.append({**data, 'id': CHANNEL, 'guild_id': GUILD})
            if self.lose_reply: raise httpx.ReadTimeout('synthetic lost response')
            return httpx.Response(201, json=self.channels[-1])
        if path.endswith('/users/@me'): value = {'id': BOT, 'bot': True}
        elif path.endswith('/roles'): value = self.roles
        elif path.endswith('/members/' + BOT): value = {'user': {'id': BOT, 'bot': True}, 'roles': ['31']}
        elif path.endswith('/channels'): value = self.channels
        else: raise AssertionError(path)
        return httpx.Response(200, json=value)

    async def run_setup(self):
        return await setup.prepare(self.api, self.db, GUILD, ROLE, BOT)

    async def test_create_access_readback_silent_seed_restart_no_message(self):
        result = await self.run_setup()
        self.assertEqual(result['state'], 'ready')
        self.assertEqual(result['seed_receipts_verified'], 13)
        self.assertEqual(len(result['seeded_ids']), 6)
        self.assertFalse(result['announcements_enabled'])
        self.assertEqual(result['messages_posted'], 0)
        self.assertEqual(await self.run_setup(), result)
        self.assertEqual(len(self.posts), 1)
        with self.db() as conn:
            self.assertEqual(conn.execute("SELECT state FROM gbop_watch_runtime WHERE id='unrelated'").fetchone()[0], 'unchanged')
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM gbop_watch_runtime').fetchone()[0], 15)
        self.assertFalse(any('/messages' in path for _, path in self.calls))

    async def test_duplicate_name_no_create(self):
        self.channels += [{'id': str(i), 'guild_id': GUILD, 'type': 0, 'name': 'gtop-library'} for i in [41, 42]]
        with self.assertRaisesRegex(ValueError, 'Duplicate'): await self.run_setup()
        self.assertEqual(self.posts, [])

    async def test_missing_manage_channels_no_permission_changes(self):
        self.roles[-1]['permissions'] = '0'
        with self.assertRaisesRegex(ValueError, 'lacks Manage Channels'): await self.run_setup()
        self.assertEqual(self.posts, [])

    async def test_wrong_guild_and_everyone_role_rejected(self):
        for guild, role in [('99', ROLE), (GUILD, GUILD)]:
            with self.assertRaises(ValueError): await setup.prepare(self.api, self.db, guild, role, BOT)
        self.assertEqual(self.calls, [])

    async def test_lost_create_response_reconciles_without_second_post(self):
        self.lose_reply = True
        with self.assertRaises(httpx.ReadTimeout): await self.run_setup()
        self.lose_reply = False
        self.assertEqual((await self.run_setup())['state'], 'ready')
        self.assertEqual(len(self.posts), 1)

    async def test_uncertain_create_no_channel_never_retries(self):
        self.lose_reply = True
        with self.assertRaises(httpx.ReadTimeout): await self.run_setup()
        self.channels = self.channels[:1]
        with self.assertRaisesRegex(ValueError, 'uncertain'): await self.run_setup()
        self.assertEqual(len(self.posts), 1)

    async def test_access_drift_is_not_repaired(self):
        await self.run_setup()
        self.channels[-1]['permission_overwrites'][1]['allow'] = '0'
        with self.assertRaisesRegex(ValueError, 'changed'): await self.run_setup()
        self.assertEqual(len(self.posts), 1)

    async def test_existing_channel_denied_member_is_not_changed_or_seeded(self):
        self.channels.append({'id': CHANNEL, 'guild_id': GUILD, 'name': 'gtop-library', 'type': 0,
                              'permission_overwrites': []})
        with self.assertRaisesRegex(ValueError, 'effective access'): await self.run_setup()
        self.assertEqual(self.posts, [])
        with self.db() as conn: self.assertEqual(conn.execute('SELECT COUNT(*) FROM gbop_watch_runtime').fetchone()[0], 1)

    async def test_existing_allowed_channel_preserved(self):
        self.channels.append({'id': CHANNEL, 'guild_id': GUILD, 'name': 'gtop-library', 'type': 0,
            'permission_overwrites': [{'id': ROLE, 'type': 0, 'allow': str(VIEW | HISTORY), 'deny': '0'},
                                     {'id': BOT, 'type': 1, 'allow': str(VIEW | SEND), 'deny': '0'}]})
        before = deepcopy(self.channels)
        self.assertEqual((await self.run_setup())['state'], 'ready')
        self.assertEqual(self.channels, before); self.assertEqual(self.posts, [])

    async def test_database_failure_prevents_channel_creation(self):
        @contextmanager
        def broken():
            raise OSError('synthetic unavailable storage')
            yield
        with self.assertRaises(OSError): await setup.prepare(self.api, broken, GUILD, ROLE, BOT)
        self.assertEqual(self.posts, [])


if __name__ == '__main__': unittest.main()
