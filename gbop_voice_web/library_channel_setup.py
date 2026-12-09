"""One-shot, owner-approved channel setup. Never posts messages or enables delivery."""
import asyncio
import json
from pathlib import Path

import httpx

from gbop_voice_web.library_announcements import CHANNEL_NAME, PROJECT, Receipts, encoded, seed
from gbop_voice_web.library_announcement_runtime import (
    ADMIN, HISTORY, SEND, VIEW, GTOP_GUILD, access_fingerprint, destination_allowed, permissions,
)

CONFIG = Path(__file__).with_name('library_setup.json')
TASK = None
MANAGE_CHANNELS = 1 << 4


async def prepare(api, db, guild_id, member_role_id, bot_id):
    guild, role, bot = str(guild_id), str(member_role_id), str(bot_id)
    if guild != GTOP_GUILD or role == guild or not role.isdecimal() or not bot.isdecimal():
        raise ValueError('Wrong configured guild or member role')

    async def get(path):
        response = await api.get(path)
        response.raise_for_status()
        return response.json()

    me = await get('/users/@me')
    if str(me.get('id')) != bot or me.get('bot') is not True:
        raise ValueError('Wrong bot identity')
    roles = await get(f'/guilds/{guild}/roles')
    member_role = next((r for r in roles if str(r['id']) == role), None)
    if not member_role or member_role.get('managed') is True:
        raise ValueError('Configured member role missing or managed')
    bot_member = await get(f'/guilds/{guild}/members/{bot}')
    if str(bot_member.get('user', {}).get('id')) != bot:
        raise ValueError('Wrong bot member')
    channels = await get(f'/guilds/{guild}/channels')
    matches = [c for c in channels if c.get('name') == CHANNEL_NAME]
    if len(matches) > 1:
        raise ValueError('Duplicate gtop-library channels; no change made')

    ledger = Receipts(db, guild, 'setup')
    def read_previous():
        with ledger.connection() as conn:
            row = conn.execute('SELECT state FROM gbop_watch_runtime WHERE id=? AND owner=?',
                               (ledger.key('setup', 'v1'), ledger.owner)).fetchone()
            return json.loads(row['state']) if row else None
    previous = await asyncio.to_thread(read_previous)
    if previous and previous.get('state') == 'ready':
        config = previous['config']
        if config['member_role_id'] != role or config['bot_id'] != bot or not await destination_allowed(api, config):
            raise ValueError('Reviewed destination changed; no automatic repair')
        return previous

    if not matches:
        if previous:
            raise ValueError('Earlier creation outcome uncertain; no automatic repeat')
        base = permissions(guild, roles, bot_member.get('roles', []), [])
        if not base & (MANAGE_CHANNELS | ADMIN):
            raise ValueError('Existing bot lacks Manage Channels; no grant attempted')
        categories = [c for c in channels if c.get('type') == 4 and c.get('name', '').casefold() == 'education']
        if len(categories) != 1:
            raise ValueError('Exact Education category not uniquely resolved')
        intent = {'state': 'creating', 'guild_id': guild, 'member_role_id': role, 'bot_id': bot,
                  'parent_id': str(categories[0]['id'])}
        def claim_creation():
            with ledger.connection() as conn:
                if not ledger.insert(conn, 'setup', 'v1', intent):
                    raise ValueError('Another setup owns the creation claim')
        await asyncio.to_thread(claim_creation)
        payload = {'name': CHANNEL_NAME, 'type': 0, 'parent_id': categories[0]['id'],
            'topic': 'GTOP education, bookshelf and approved video-library releases.',
            'permission_overwrites': [
                {'id': guild, 'type': 0, 'allow': '0', 'deny': str(VIEW)},
                {'id': role, 'type': 0, 'allow': str(VIEW | HISTORY), 'deny': '0'},
                {'id': bot, 'type': 1, 'allow': str(VIEW | SEND | HISTORY), 'deny': '0'},
            ]}
        # HTTP retries disabled by caller; durable claim precedes the only POST.
        response = await api.post(f'/guilds/{guild}/channels', json=payload)
        response.raise_for_status()
        created = response.json()
        if created.get('name') != CHANNEL_NAME or created.get('type') != 0 or str(created.get('guild_id')) != guild:
            raise ValueError('Channel create response not verified')
        channels = await get(f'/guilds/{guild}/channels')
        matches = [c for c in channels if c.get('name') == CHANNEL_NAME]
        if len(matches) != 1 or str(matches[0]['id']) != str(created.get('id')):
            raise ValueError('Created channel identity not uniquely verified')
    channel = matches[0]
    if channel.get('type') != 0 or str(channel.get('guild_id')) != guild:
        raise ValueError('Wrong existing channel type or guild')
    if previous and previous.get('state') != 'ready':
        # A crash after POST can be reconciled only with the exact intended access.
        expected = {(guild, 0, 0, VIEW), (role, 0, VIEW | HISTORY, 0), (bot, 1, VIEW | SEND | HISTORY, 0)}
        actual = {(str(o['id']), o['type'], int(o['allow']), int(o['deny']))
                  for o in channel.get('permission_overwrites', [])}
        if (previous.get('member_role_id') != role or previous.get('bot_id') != bot
                or str(channel.get('parent_id')) != previous.get('parent_id') or actual != expected):
            raise ValueError('Uncertain creation requires exact reconciliation')
    config = {'enabled': True, 'library_id': PROJECT, 'guild_id': guild,
        'channel_name': CHANNEL_NAME, 'channel_id': str(channel['id']),
        'member_role_id': role, 'bot_id': bot, 'access_fingerprint': access_fingerprint(roles, channel)}
    if not await destination_allowed(api, config):
        raise ValueError('Member or bot effective access unverified; delivery stays disabled')

    def seed_and_record():
        receipts = Receipts(db, guild, channel['id'])
        receipts.bootstrap()
        states = []
        with receipts.connection() as conn:
            for lesson in seed()['lessons']:
                for kind, identity in (('lesson', lesson['lesson_id']), ('url', lesson['url'])):
                    row = conn.execute('SELECT state FROM gbop_watch_runtime WHERE id=? AND owner=?',
                                       (receipts.key(kind, identity), receipts.owner)).fetchone()
                    state = json.loads(row['state']) if row else {}
                    if (state.get('state') != 'seeded' or state.get('lesson_id') != lesson['lesson_id']
                            or state.get('channel_id') != str(channel['id'])):
                        raise ValueError('Silent baseline readback mismatch')
                    states.append(state)
        result = {'state': 'ready', 'config': config, 'member_role_name': member_role['name'],
            'member_view_history': True, 'bot_view_send': True,
            'seeded_ids': [x['lesson_id'] for x in seed()['lessons']], 'seed_receipts_verified': len(states) + 1,
            'announcements_enabled': False, 'messages_posted': 0}
        with ledger.connection() as conn:
            if not ledger.insert(conn, 'setup', 'v1', result):
                conn.execute('UPDATE gbop_watch_runtime SET state=? WHERE id=? AND owner=?',
                             (encoded(result), ledger.key('setup', 'v1'), ledger.owner))
        return result
    return await asyncio.to_thread(seed_and_record)


async def run_setup(db, guild, role, bot, token):
    try:
        async with httpx.AsyncClient(base_url='https://discord.com/api/v10', timeout=15,
                follow_redirects=False, transport=httpx.AsyncHTTPTransport(retries=0),
                headers={'Authorization': 'Bot ' + token}) as api:
            result = await asyncio.wait_for(prepare(api, db, guild, role, bot), timeout=90)
        print('[GBOP-LIBRARY-SETUP] ' + encoded(result), flush=True)
    except Exception as exc:
        # Only our deterministic ValueErrors are safe; HTTP bodies/headers are never logged.
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        print('[GBOP-LIBRARY-SETUP] blocked: ' + reason, flush=True)


def start_library_setup(client, db, guild, role, token):
    global TASK
    try:
        enabled = json.loads(CONFIG.read_text()).get('enabled') is True
    except (OSError, ValueError):
        enabled = False
    if enabled and TASK is None:
        TASK = asyncio.create_task(run_setup(db, guild, role, client.user.id, token))
    return TASK
