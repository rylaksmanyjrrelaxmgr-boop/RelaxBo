"""Regression tests for cancellation-safe database shutdown."""

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import database


class _FakePool:
    def __init__(self):
        self.close_calls = 0

    async def close(self):
        self.close_calls += 1


class DatabaseCloseCancellationTests(unittest.IsolatedAsyncioTestCase):
    def _database(self, pool, task=None):
        db = database.Database.__new__(database.Database)
        db._lifecycle_lock = asyncio.Lock()
        db._closed = False
        db._closing = False
        db._initialized = True
        db._pool = pool
        db._cleanup_task = None
        db._secondary_index_task = None
        db._cache_cleanup_task = None
        db._idle_tx_audit_task = None
        db._bg_tasks = set()
        if task is not None:
            db._bg_tasks.add(task)
        return db

    async def test_cancelled_close_propagates_and_retains_open_pool_for_retry(self):
        cancel_started = asyncio.Event()
        allow_cancel_cleanup = asyncio.Event()

        async def slow_cancelled_task():
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancel_started.set()
                while not allow_cancel_cleanup.is_set():
                    try:
                        await allow_cancel_cleanup.wait()
                    except asyncio.CancelledError:
                        # Keep cleanup alive if the parent gather is cancelled
                        # while this task is already unwinding.
                        continue
                raise

        worker = asyncio.create_task(slow_cancelled_task())
        await asyncio.sleep(0)
        pool = _FakePool()
        db = self._database(pool, worker)

        with patch.object(database, "USE_POSTGRES", True), \
             patch.object(database, "USE_MYSQL", False), \
             patch.object(database, "clear_all_caches", new_callable=AsyncMock):
            close_task = asyncio.create_task(db.close())
            await cancel_started.wait()
            close_task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(close_task.done())

            allow_cancel_cleanup.set()
            with self.assertRaises(asyncio.CancelledError):
                await close_task

            self.assertFalse(db._closed)
            self.assertTrue(db._initialized)
            self.assertFalse(db._closing)
            self.assertIs(db._pool, pool)
            self.assertEqual(pool.close_calls, 0)

            # A second close must be able to finish the same pool cleanly.
            await db.close()

        self.assertTrue(db._closed)
        self.assertFalse(db._initialized)
        self.assertIsNone(db._pool)
        self.assertEqual(pool.close_calls, 1)

    async def test_successful_close_marks_database_uninitialized(self):
        pool = _FakePool()
        db = self._database(pool)

        with patch.object(database, "USE_POSTGRES", True), \
             patch.object(database, "USE_MYSQL", False), \
             patch.object(database, "clear_all_caches", return_value=None):
            await db.close()

        self.assertTrue(db._closed)
        self.assertFalse(db._initialized)
        self.assertEqual(pool.close_calls, 1)


if __name__ == "__main__":
    unittest.main()
