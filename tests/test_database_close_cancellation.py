"""Regression tests for cancellation-safe database shutdown."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import database


class _FakePool:
    def __init__(self, *, fail_first_close=False):
        self.close_calls = 0
        self.fail_first_close = fail_first_close

    async def close(self):
        self.close_calls += 1
        if self.fail_first_close and self.close_calls == 1:
            raise RuntimeError("simulated pool close failure")


class DatabaseCloseCancellationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend_patches = [
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
        ]
        for item in self.backend_patches:
            item.start()
            self.addCleanup(item.stop)

    def _database(self, pool, cleanup_task=None):
        db = database.Database.__new__(database.Database)
        db._lifecycle_lock = asyncio.Lock()
        db._closed = False
        db._closing = False
        db._initialized = True
        db._cleanup_task = cleanup_task
        db._secondary_index_task = None
        db._cache_cleanup_task = None
        db._idle_tx_audit_task = None
        db._bg_tasks = set()
        db._pool = pool
        db._sqlite_queue = None
        db._active_sqlite_conns = set()
        db._use_alive_cache = False
        db._sqlite_alive_ts = None
        return db

    async def test_cancelled_close_propagates_and_keeps_pool_for_retry(self):
        cancel_seen = asyncio.Event()
        release = asyncio.Event()

        async def slow_cleanup():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancel_seen.set()
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        # Keep cancellation cleanup running while the parent
                        # gather itself is being cancelled.
                        continue
                raise

        cleanup_task = asyncio.create_task(slow_cleanup())
        pool = _FakePool()
        db = self._database(pool, cleanup_task)

        with patch.object(database, "clear_all_caches", new=AsyncMock()):
            close_task = asyncio.create_task(db.close())
            await asyncio.wait_for(cancel_seen.wait(), timeout=1.0)
            close_task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await close_task

            self.assertIs(db._pool, pool)
            self.assertFalse(db._closed)
            self.assertFalse(db._initialized)
            self.assertTrue(db._closing)
            self.assertFalse(cleanup_task.done())
            self.assertEqual(pool.close_calls, 0)

            with self.assertRaisesRegex(RuntimeError, "Database is closing"):
                await db.initialize()

            # A later close can finish after the interrupted cleanup task is gone.
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await cleanup_task
            await db.close(raise_on_error=True)

        self.assertEqual(pool.close_calls, 1)
        self.assertIsNone(db._pool)
        self.assertTrue(db._closed)
        self.assertFalse(db._closing)

    async def test_close_timeout_keeps_pool_until_slow_task_finishes(self):
        cancel_seen = asyncio.Event()
        release = asyncio.Event()

        async def slow_cleanup():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancel_seen.set()
                await release.wait()
                raise

        cleanup_task = asyncio.create_task(slow_cleanup())
        await asyncio.sleep(0)
        pool = _FakePool()
        db = self._database(pool, cleanup_task)
        db._close_task_wait_timeout = 0.02

        with patch.object(database, "clear_all_caches", new=AsyncMock()):
            with self.assertRaises(asyncio.TimeoutError):
                await db.close(raise_on_error=True)

            await asyncio.wait_for(cancel_seen.wait(), timeout=1.0)
            self.assertIs(db._pool, pool)
            self.assertFalse(db._closed)
            self.assertFalse(db._initialized)
            self.assertTrue(db._closing)
            self.assertFalse(cleanup_task.done())
            self.assertEqual(pool.close_calls, 0)

            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await cleanup_task

            await db.close(raise_on_error=True)

        self.assertEqual(pool.close_calls, 1)
        self.assertIsNone(db._pool)
        self.assertTrue(db._closed)
        self.assertFalse(db._closing)

    async def test_pool_close_failure_keeps_pool_and_blocks_reinitialize(self):
        pool = _FakePool(fail_first_close=True)
        db = self._database(pool)

        with patch.object(database, "clear_all_caches", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "simulated pool close failure"):
                await db.close(raise_on_error=True)

            self.assertIs(db._pool, pool)
            self.assertFalse(db._closed)
            self.assertTrue(db._closing)

            with self.assertRaisesRegex(RuntimeError, "Database is closing"):
                await db.initialize()

            await db.close(raise_on_error=True)

        self.assertEqual(pool.close_calls, 2)
        self.assertIsNone(db._pool)
        self.assertTrue(db._closed)
        self.assertFalse(db._closing)


if __name__ == "__main__":
    unittest.main()
