"""Approved-publication announcements; separate from member DMs and market alerts.

The public manifest is controlled by the existing library publisher. It is not
scraped from titles or page text. No runtime DDL, no automatic replay of an
uncertain Discord POST, and no bootstrap announcement of the six old lessons.
"""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import httpx

PROJECT = 'appgprj_6b15c61f3fd4819185eff59f8ae38870'
ORIGIN = 'https://gtop-shareable-lessons.valid-pear-8499.chatgpt.site'
MANIFEST_URL = ORIGIN + '/announcements.json'
CHANNEL_NAME = 'gtop-library'
PREFIX = 'library_publication_v1:'
MAX_BYTES = 128 * 1024
SEED_FILE = Path(__file__).with_name('library_seed.json')


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def utc(value):
    if not isinstance(value, str):
        raise ValueError('Missing publication time')
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Publication time requires timezone')
    return parsed.astimezone(timezone.utc)


def text(value, limit):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(ord(c) < 32 for c in value) or '@' in value or '<' in value
            or 'http' in value.lower()):
        raise ValueError('Invalid announcement text')
    return value.strip()


def public_url(value):
    if not isinstance(value, str):
        raise ValueError('Missing public lesson URL')
    p = urlsplit(value)
    if (p.scheme != 'https' or p.username or p.password or p.port or p.query or p.fragment
            or p.path not in ('', '/') or not re.fullmatch(
                r'[a-z0-9-]+\.valid-pear-8499\.chatgpt\.site', p.netloc)
            or p.hostname in ('sauce-call-private-library.valid-pear-8499.chatgpt.site',
                              'gtop-shareable-lessons.valid-pear-8499.chatgpt.site')):
        raise ValueError('Only approved standalone public lesson origins are supported')
    return value.rstrip('/') + '/'


def seed():
    return json.loads(SEED_FILE.read_text())


@dataclass(frozen=True)
class Lesson:
    id: str
    title: str
    takeaway: str
    url: str
    approval_ref: str
    deployment_id: str
    published_at: str

    @property
    def content(self):
        # Plain text prevents markdown links from disguising another URL.
        return f'New GTOP lesson: {self.title}\n{self.takeaway}\n{self.url}'


def parse_manifest(raw, *, now=None):
    """Reject foreign/malformed catalogs before making any storage or send call."""
    now = datetime.now(timezone.utc) if now is None else now
    if (not isinstance(raw, dict) or raw.get('schema_version') != 1
            or raw.get('library_id') != PROJECT or raw.get('library_url') != ORIGIN + '/'):
        raise ValueError('Wrong library manifest')
    rows = raw.get('lessons')
    if not isinstance(rows, list) or len(rows) > 200:
        raise ValueError('Invalid lesson collection')
    old = {r['lesson_id']: r['url'] for r in seed()['lessons']}
    seen_ids, seen_urls, eligible = set(), set(), []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Invalid lesson')
        ident = row.get('lesson_id')
        if not isinstance(ident, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,79}', ident):
            raise ValueError('Missing permanent lesson identity')
        if ident in seen_ids:
            raise ValueError('Duplicate lesson identity')
        seen_ids.add(ident)
        # Drafts/withdrawn entries carry no publishable details and never trigger.
        if row.get('approved') is not True or row.get('publication_status') != 'succeeded':
            continue
        url = public_url(row.get('url'))
        if url in seen_urls:
            raise ValueError('Duplicate lesson URL')
        seen_urls.add(url)
        if ident in old:
            if url != old[ident]:
                raise ValueError('Seed identity changed')
            continue
        if url in old.values():
            raise ValueError('An existing lesson cannot acquire a new identity')
        if row.get('audience') != 'public':
            raise ValueError('Lesson was not approved for public viewing')
        approval = text(row.get('approval_ref'), 120)
        approved_at, published_at = utc(row.get('approved_at')), utc(row.get('published_at'))
        if not approved_at <= published_at <= now or published_at <= utc(seed()['seeded_through']):
            raise ValueError('Unverified publication chronology')
        deployment = row.get('deployment_id')
        if not isinstance(deployment, str) or not re.fullmatch(r'appgdep_[a-zA-Z0-9_-]+', deployment):
            raise ValueError('Missing successful deployment receipt')
        eligible.append(Lesson(ident, text(row.get('title'), 180), text(row.get('takeaway'), 400),
                               url, approval, deployment, row['published_at']))
    return sorted(eligible, key=lambda x: (utc(x.published_at), x.id))


class Receipts:
    """Reuse a backend-only table with its own namespace; no schema/grant changes."""
    def __init__(self, db, guild_id, channel_id):
        self.db = db
        self.owner = f'library:{PROJECT}:{guild_id}'
        self.destination = {'guild_id': str(guild_id), 'channel_id': str(channel_id)}

    @contextmanager
    def connection(self):
        with self.db() as conn:
            if hasattr(conn, '_conn'):
                conn.execute("SET LOCAL statement_timeout = '15000ms'")
            yield conn

    def key(self, kind, identity):
        return PREFIX + digest([PROJECT, self.destination['guild_id'], kind, identity])

    def insert(self, conn, kind, identity, state):
        return conn.execute('''INSERT INTO gbop_watch_runtime(id,owner,lease_until,last_tick,state)
            VALUES (?,?,0,?,?) ON CONFLICT(id) DO NOTHING RETURNING id''',
            (self.key(kind, identity), self.owner, int(time.time()), encoded(state))).fetchone()

    def bootstrap(self):
        baseline = seed()
        metadata = {**self.destination, 'seed_sha256': digest(baseline), 'state': 'seeded'}
        with self.connection() as conn:
            added = self.insert(conn, 'bootstrap', 'v1', metadata)
            if not added:
                row = conn.execute('SELECT state FROM gbop_watch_runtime WHERE id=? AND owner=?',
                    (self.key('bootstrap', 'v1'), self.owner)).fetchone()
                if not row or json.loads(row['state']) != metadata:
                    raise ValueError('Library destination or seed changed; explicit review required')
                return
            for lesson in baseline['lessons']:
                state = {**self.destination, 'state': 'seeded', 'lesson_id': lesson['lesson_id']}
                for kind, identity in (('lesson', lesson['lesson_id']), ('url', lesson['url'])):
                    if not self.insert(conn, kind, identity, state):
                        raise ValueError('Incomplete seed receipt')

    def known(self, lesson):
        with self.connection() as conn:
            row = conn.execute('SELECT state FROM gbop_watch_runtime WHERE id=? AND owner=?',
                (self.key('lesson', lesson.id), self.owner)).fetchone()
        return json.loads(row['state']) if row else None

    def claim(self, lesson):
        state = {**self.destination, 'state': 'pending', 'lesson_id': lesson.id,
                 'url': lesson.url, 'body_sha256': digest(lesson.content),
                 'deployment_id': lesson.deployment_id, 'approval_ref': lesson.approval_ref}
        with self.connection() as conn:
            if not self.insert(conn, 'lesson', lesson.id, state):
                return False
            if not self.insert(conn, 'url', lesson.url, state):
                # Commit a non-send receipt for the duplicate permanent URL.
                state['state'] = 'duplicate_url'
                conn.execute('UPDATE gbop_watch_runtime SET state=? WHERE id=? AND owner=?',
                    (encoded(state), self.key('lesson', lesson.id), self.owner))
                return False
        return True

    def finish(self, lesson, outcome):
        if outcome.get('state') not in ('sent', 'blocked', 'uncertain', 'rate_limited'):
            raise ValueError('Invalid delivery outcome')
        with self.connection() as conn:
            key = self.key('lesson', lesson.id)
            row = conn.execute('SELECT state FROM gbop_watch_runtime WHERE id=? AND owner=?',
                               (key, self.owner)).fetchone()
            previous = row['state'] if row else ''
            state = json.loads(previous)
            if state['state'] != 'pending':
                raise ValueError('Receipt is no longer pending')
            state.update(outcome)
            updated = conn.execute('''UPDATE gbop_watch_runtime SET state=? WHERE id=? AND owner=?
                AND state=? RETURNING id''', (encoded(state), key, self.owner, previous)).fetchone()
            if not updated:
                raise ValueError('Receipt changed concurrently')


async def bounded_get(client, url, limit=MAX_BYTES):
    async with client.stream('GET', url) as response:
        if response.status_code != 200:
            raise ValueError('Public resource unavailable')
        data = bytearray()
        async for part in response.aiter_bytes(chunk_size=16384):
            data.extend(part)
            if len(data) > limit:
                raise ValueError('Public resource exceeds limit')
        return bytes(data), response.headers.get('content-type', '')


class PublicCatalog:
    def __init__(self, *, transport=None):
        # No account credentials, redirects, automatic retries, or unbounded cache.
        self.client = httpx.AsyncClient(timeout=15, follow_redirects=False,
            transport=transport or httpx.AsyncHTTPTransport(retries=0),
            headers={'User-Agent': 'GBOP-Library/1', 'Cache-Control': 'no-cache'})

    async def close(self):
        await self.client.aclose()

    async def read(self):
        data, mime = await bounded_get(self.client, MANIFEST_URL)
        if 'application/json' not in mime.lower():
            raise ValueError('Manifest endpoint did not return JSON')
        raw = json.loads(data)
        parse_manifest(raw)
        return raw

    async def verify(self, lesson):
        data, mime = await bounded_get(self.client, public_url(lesson.url))
        # Independent anonymous availability, not proof of audio/playback QA.
        if 'text/html' not in mime.lower() or not re.search(rb'<(?:video|iframe)\b', data, re.I):
            raise ValueError('Public lesson player could not be verified')


class ChannelSender:
    def __init__(self, token, bot_id, channel_id, *, authorize, transport=None):
        self.bot_id, self.channel_id = str(bot_id), str(channel_id)
        self.authorize = authorize
        self.verified = False
        self.client = httpx.AsyncClient(base_url='https://discord.com/api/v10', timeout=20,
            follow_redirects=False, headers={'Authorization': 'Bot ' + token},
            transport=transport or httpx.AsyncHTTPTransport(retries=0))

    async def close(self):
        await self.client.aclose()

    async def verify(self):
        self.verified = False
        response = await self.client.get('/users/@me')
        response.raise_for_status()
        body = response.json()
        if body.get('bot') is not True or str(body.get('id')) != self.bot_id:
            raise ValueError('Unexpected Discord sender')
        if await self.authorize() is not True:
            raise ValueError('Channel identity or member access is unverified')
        self.verified = True

    async def send_once(self, lesson):
        if not self.verified:
            raise ValueError('Discord sender has not been verified')
        if await self.authorize() is not True:
            return {'state': 'blocked'}
        try:
            response = await self.client.post('/channels/' + self.channel_id + '/messages', json={
                'content': lesson.content, 'allowed_mentions': {'parse': []},
                'nonce': digest([PROJECT, lesson.id])[:25], 'enforce_nonce': True,
                'flags': 4})  # Suppress uncontrolled link embeds; plain channel post.
            if response.status_code != 200:
                return {'state': 'rate_limited' if response.status_code == 429 else
                        'blocked' if response.status_code in (400, 403, 404) else 'uncertain'}
            body = response.json()
            if (str(body.get('channel_id')) != self.channel_id
                    or str(body.get('author', {}).get('id')) != self.bot_id
                    or not str(body.get('id', '')).isdecimal()):
                return {'state': 'uncertain'}
            return {'state': 'sent', 'message_id': str(body['id'])}
        except Exception:
            return {'state': 'uncertain'}


async def poll_once(receipts, catalog, sender):
    raw = await catalog.read()
    lessons = parse_manifest(raw)
    await asyncio.to_thread(receipts.bootstrap)
    result = {'seeded': 6, 'sent': 0, 'held': 0, 'known': 0}
    for lesson in lessons:
        if await asyncio.to_thread(receipts.known, lesson):
            result['known'] += 1
            continue
        await catalog.verify(lesson)
        await sender.verify()
        # Refresh approval immediately before the atomic send claim.
        current = {x.id: x for x in parse_manifest(await catalog.read())}
        if current.get(lesson.id) != lesson:
            result['held'] += 1
            continue
        if not await asyncio.to_thread(receipts.claim, lesson):
            result['known'] += 1
            continue
        # Claim is committed before dispatch; cancellation/lost receipt holds it.
        outcome = await sender.send_once(lesson)
        await asyncio.to_thread(receipts.finish, lesson, outcome)
        result['sent' if outcome['state'] == 'sent' else 'held'] += 1
        if outcome['state'] != 'sent':
            break
    return result
