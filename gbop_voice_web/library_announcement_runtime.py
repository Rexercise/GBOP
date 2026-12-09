"""Disabled-by-default library poller in the existing GBOP process."""
import asyncio
import json
import logging
import os
from pathlib import Path

from gbop_voice_web.library_announcements import (
    CHANNEL_NAME, PROJECT, ChannelSender, PublicCatalog, Receipts, digest, poll_once,
)

TASK = None
log = logging.getLogger(__name__)
CONFIG = Path(__file__).with_name('library_destination.json')
GTOP_GUILD = '1266909944901533766'
VIEW, SEND, HISTORY, ADMIN = 1 << 10, 1 << 11, 1 << 16, 1 << 3


def permissions(guild_id, roles, role_ids, overwrites, member_id=None):
    """Discord's documented everyone -> aggregate roles -> member precedence."""
    selected = {str(guild_id), *map(str, role_ids)}
    base = 0
    for role in roles:
        if str(role['id']) in selected:
            base |= int(role['permissions'])
    if base & ADMIN:
        return (1 << 64) - 1
    for layer in (
        [x for x in overwrites if x['type'] == 0 and str(x['id']) == str(guild_id)],
        [x for x in overwrites if x['type'] == 0 and str(x['id']) in selected - {str(guild_id)}],
        [x for x in overwrites if x['type'] == 1 and str(x['id']) == str(member_id)],
    ):
        allow = deny = 0
        for item in layer:
            allow |= int(item['allow']); deny |= int(item['deny'])
        base = (base & ~deny) | allow
    return base


def access_fingerprint(roles, channel):
    """Pin reviewed access, not just the channel name. Any drift fails closed."""
    return digest({
        'roles': sorted([(str(x['id']), str(x['permissions'])) for x in roles]),
        'channel': {k: channel.get(k) for k in ('id', 'guild_id', 'name', 'type', 'parent_id')},
        'overwrites': sorted([(str(x['id']), x['type'], str(x['allow']), str(x['deny']))
                              for x in channel.get('permission_overwrites', [])]),
    })


def validate_destination(config, guild_id, member_role_id, bot_id):
    if (config.get('enabled') is not True or config.get('library_id') != PROJECT
            or str(config.get('guild_id')) != GTOP_GUILD or str(guild_id) != GTOP_GUILD
            or config.get('channel_name') != CHANNEL_NAME
            or str(config.get('member_role_id')) != str(member_role_id)
            or str(config.get('bot_id')) != str(bot_id)
            or not str(config.get('channel_id', '')).isdecimal()
            or len(config.get('access_fingerprint', '')) != 64):
        raise ValueError('Library destination is not reviewed and enabled')


async def destination_allowed(api, config):
    """Read only; never create channels, grants, webhooks or roles."""
    guild, channel_id = str(config['guild_id']), str(config['channel_id'])
    async def get(path):
        response = await api.get(path)
        response.raise_for_status()
        return response.json()
    channels = await get(f'/guilds/{guild}/channels')
    matches = [c for c in channels if c.get('name') == CHANNEL_NAME]
    if len(matches) != 1 or str(matches[0]['id']) != channel_id:
        return False
    channel = matches[0]
    if channel.get('type') != 0 or str(channel.get('guild_id')) != guild:
        return False
    roles = await get(f'/guilds/{guild}/roles')
    if access_fingerprint(roles, channel) != config['access_fingerprint']:
        return False
    role = str(config['member_role_id'])
    if not any(str(r['id']) == role for r in roles):
        return False
    overwrites = channel.get('permission_overwrites', [])
    member_access = permissions(guild, roles, [role], overwrites)
    if member_access & (VIEW | HISTORY) != VIEW | HISTORY:
        return False
    bot = await get(f"/guilds/{guild}/members/{config['bot_id']}")
    if str(bot.get('user', {}).get('id')) != str(config['bot_id']) or bot.get('user', {}).get('bot') is not True:
        return False
    bot_access = permissions(guild, roles, bot.get('roles', []), overwrites, config['bot_id'])
    return bot_access & (VIEW | SEND) == VIEW | SEND


async def run_loop(client, db, config, token):
    catalog = PublicCatalog()
    sender = None
    async def authorize():
        return client.is_ready() and await destination_allowed(sender.client, config)
    sender = ChannelSender(token, config['bot_id'], config['channel_id'], authorize=authorize)
    receipts = Receipts(db, config['guild_id'], config['channel_id'])
    first_poll = True
    try:
        while not client.is_closed():
            await client.wait_until_ready()
            try:
                await asyncio.wait_for(sender.verify(), timeout=30)
                result = await asyncio.wait_for(poll_once(receipts, catalog, sender), timeout=90)
                if first_poll:
                    print('[GBOP-LIBRARY] ' + json.dumps({
                        'state': 'active', 'channel_id': config['channel_id'],
                        'access': 'verified', **result}, sort_keys=True), flush=True)
                    first_poll = False
                if result['sent'] or result['held']:
                    log.info('Library announcements: sent=%d held=%d', result['sent'], result['held'])
            except Exception:
                # Avoid raw exception bodies (tokens, URL payloads, private data).
                log.warning('Library announcements paused: manifest, destination or receipt unverified')
            await asyncio.sleep(300)
    finally:
        await catalog.close()
        await sender.close()


def start_library_announcements(client, db, guild_id, member_role_id, token):
    global TASK
    if os.getenv('GBOP_LIBRARY_ANNOUNCEMENTS') != '1':
        return None
    try:
        config = json.loads(CONFIG.read_text())
        validate_destination(config, guild_id, member_role_id, client.user.id)
    except Exception:
        log.warning('Library announcements remain disabled: destination review incomplete')
        return None
    if TASK is None or TASK.done():
        TASK = asyncio.create_task(run_loop(client, db, config, token))
    return TASK
