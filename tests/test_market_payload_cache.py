"""Database-validated market caching, with synthetic SQLite payloads only."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import sqlite3
import unittest
import zlib
from unittest.mock import patch

from gbop_voice_web import market_data as market, market_payload_cache as cache
import test_market_bridge as fixture


class MarketPayloadCacheTests(unittest.TestCase):
    def setUp(self):
        fixture.MarketTests.setUp(self)
        self.conn.create_function('md5', 1, lambda value: hashlib.md5(value.encode()).hexdigest())
        self.transferred = []
        self.identity = ('NAS100', 'USTECm', 300, self.now // 86400 * 86400)
        self.namespace = object()
        parent = self
        class Adapter:
            def execute(_, sql, params=()):
                cursor = parent.conn.execute(sql, params)
                if 'payload_fingerprint' not in sql:
                    return cursor
                class Cursor:
                    def fetchone(_):
                        row = cursor.fetchone()
                        parent.transferred.append(len((row['payload'] or '').encode()) if row else 0)
                        return row
                return Cursor()
            def market_history_row(adapter, identity):
                return cache.read_history(adapter, parent.namespace, identity)
            def market_feed_row(adapter, asset):
                return cache.read_feed(adapter, parent.namespace, asset)
        self.adapter = Adapter()
        @contextmanager
        def db():
            with self.conn:
                yield self.adapter
        self.cached_db = db

    tearDown = fixture.MarketTests.tearDown

    def insert(self, payload):
        self.conn.execute('INSERT INTO gbop_market_history VALUES(?,?,?,?,?)', (*self.identity, payload))

    def test_identical_history_returns_identical_bytes_without_retransfer(self):
        payload = json.dumps([{'time': self.now-300, 'notes': 'x'*100000}])
        self.insert(payload)
        for _ in range(5):
            self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], payload)
        self.assertEqual(self.transferred, [len(payload), 0, 0, 0, 0])

    def test_external_correction_is_visible_on_the_very_next_read(self):
        self.insert('[{"time":1,"close":100}]')
        self.adapter.market_history_row(self.identity)
        corrected = '[{"time":1,"close":101}]'
        self.conn.execute('UPDATE gbop_market_history SET payload=?', (corrected,))
        self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], corrected)
        self.assertEqual(self.transferred[-1], len(corrected))

    def test_delete_and_recreate_never_serves_a_cached_missing_row(self):
        self.insert('[]')
        self.adapter.market_history_row(self.identity)
        self.conn.execute('DELETE FROM gbop_market_history')
        self.assertIsNone(self.adapter.market_history_row(self.identity))
        self.insert('[{"time":2}]')
        self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], '[{"time":2}]')

    def test_feed_cache_keeps_tick_and_capture_freshness_checks(self):
        market.ingest(self.cached_db, self.payload, self.now)
        self.assertTrue(market.read_feed(self.cached_db, 'NAS', self.now)['is_live'])
        stale = market.read_feed(self.cached_db, 'NAS', self.now+121)
        self.assertFalse(stale['is_live'])
        self.assertEqual(stale['capture_age_seconds'], 121)
        self.assertEqual(self.transferred[-1], 0)
        self.payload['captured_at'] += 200
        market.ingest(self.cached_db, self.payload, self.now+200)
        updated = market.read_feed(self.cached_db, 'NAS', self.now+200)
        self.assertEqual(updated['capture_age_seconds'], 0)
        self.assertFalse(updated['is_live'])  # An unchanged old tick is still stale.

    def test_ingest_cache_matches_uncached_history_and_preserves_corrections(self):
        self.payload['instruments'][0]['bars'] = fixture.MarketTests.bars(self)
        versions = [deepcopy(self.payload)]
        second = deepcopy(self.payload)
        second['captured_at'] += 30
        second['instruments'][0]['bars'][-1]['close'] += 1
        versions.append(second)
        third = deepcopy(second)
        third['captured_at'] += 30
        versions.append(third)
        snapshots = []
        for db in (self.db, self.cached_db):
            self.conn.execute('DELETE FROM gbop_market_history')
            self.conn.execute('DELETE FROM gbop_market_feed')
            for value in versions:
                market.ingest(db, value, value['captured_at'])
            snapshots.append([tuple(r) for r in self.conn.execute('SELECT * FROM gbop_market_history ORDER BY day_utc')])
        self.assertEqual(*snapshots)

    def test_eviction_during_query_uses_the_exact_validated_snapshot(self):
        self.insert('[]')
        self.adapter.market_history_row(self.identity)
        original = self.adapter.execute
        def execute(sql, params=()):
            cursor = original(sql, params)
            with cache._lock:
                cache._cache.clear()
                cache._bytes = 0
            return cursor
        with patch.object(self.adapter, 'execute', side_effect=execute):
            self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], '[]')

    def test_cache_is_bounded_and_oversized_rows_still_read_losslessly(self):
        with cache._lock:
            cache._cache.clear()
            cache._bytes = 0
        with patch.object(cache, 'MAX_BYTES', 10), patch.object(cache, 'MAX_ENTRIES', 2):
            for i in range(4):
                cache._remember((self.namespace, i), str(i), 'xx')
            self.assertLessEqual(cache._bytes, 10)
            self.assertLessEqual(len(cache._cache), 2)
            payload = '[{"time":1,"notes":"larger than cache"}]'
            self.insert(payload)
            for _ in range(2):
                self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], payload)
            self.assertEqual(self.transferred[-2:], [len(payload), len(payload)])

    def test_database_failure_is_not_hidden_by_cached_market_data(self):
        self.insert('[]')
        self.adapter.market_history_row(self.identity)
        with patch.object(self.adapter, 'execute', side_effect=RuntimeError('database unavailable')):
            with self.assertRaisesRegex(RuntimeError, 'database unavailable'):
                self.adapter.market_history_row(self.identity)

    def test_compressed_storage_preserves_exact_unicode_payload_and_budget(self):
        payload = '  [{"notes":"Δ café 🐢", "close":1.2300e2}]\n' * 200
        self.insert(payload)
        for _ in range(3):
            self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], payload)
        entry = cache._cache[(self.namespace, 'gbop_market_history', *self.identity)]
        self.assertIsInstance(entry[1], bytes)
        self.assertEqual(zlib.decompress(entry[1]).decode('utf-8'), payload)
        self.assertEqual(entry[2], len(payload.encode('utf-8')))
        self.assertLess(len(entry[1]), entry[2] // 4)

    def test_compression_does_not_expand_decoded_retention_limit(self):
        with cache._lock:
            cache._cache.clear()
            cache._bytes = 0
        with patch.object(cache, 'MAX_BYTES', 250), patch.object(cache, 'MAX_ENTRIES', 10):
            for i in range(4):
                cache._remember((self.namespace, i), str(i), 'x' * 100)
            self.assertEqual(list(cache._cache), [(self.namespace, 2), (self.namespace, 3)])
            self.assertEqual(cache._bytes, 200)

    def test_concurrent_correction_keeps_query_snapshot_then_reads_new_payload(self):
        old, new = '[{"time":1,"close":100}]', '[{"time":1,"close":101}]'
        self.insert(old)
        self.adapter.market_history_row(self.identity)
        original = self.adapter.execute
        def execute(sql, params=()):
            cursor = original(sql, params)
            # Freeze this query's row before another reader observes a correction.
            row = cursor.fetchone()
            self.conn.execute('UPDATE gbop_market_history SET payload=?', (new,))
            cache._remember((self.namespace, 'gbop_market_history', *self.identity),
                            hashlib.md5(new.encode()).hexdigest(), new)
            class Snapshot:
                def fetchone(self):
                    return row
            return Snapshot()
        with patch.object(self.adapter, 'execute', side_effect=execute):
            self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], old)
        self.assertEqual(self.adapter.market_history_row(self.identity)['payload'], new)

    def test_all_nine_feeds_advance_and_keep_history_on_cached_reads(self):
        self.payload['instruments'] = [dict(asset=asset, symbol=asset+'m', bid=101,
            ask=102, tick_time=self.now, bars=fixture.MarketTests.bars(self))
            for asset in sorted(market.ASSETS)]
        market.ingest(self.cached_db, self.payload, self.now)
        for asset in sorted(market.ASSETS):
            first = market.read_feed(self.cached_db, asset, self.now)
            self.assertEqual(market.read_feed(self.cached_db, asset, self.now), first)
            self.assertTrue(first['is_live'])
        self.payload['captured_at'] += 30
        for item in self.payload['instruments']:
            item.update(tick_time=self.now+30, bid=103, ask=104)
            item['bars'][-1]['close'] += .25
        market.ingest(self.cached_db, self.payload, self.now+30)
        for asset in sorted(market.ASSETS):
            updated = market.read_feed(self.cached_db, asset, self.now+30)
            self.assertEqual(updated['bid'], 103)
            self.assertEqual(updated['capture_age_seconds'], 0)
            self.assertEqual(updated['tick_age_seconds'], 0)
            self.assertTrue(updated['is_live'])
            self.assertEqual(updated['bars'], next(i['bars'] for i in self.payload['instruments'] if i['asset']==asset))
        self.assertEqual(self.conn.execute('SELECT COUNT(DISTINCT asset) FROM gbop_market_history').fetchone()[0], 9)
