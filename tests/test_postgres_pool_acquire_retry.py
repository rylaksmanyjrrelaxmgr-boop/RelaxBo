import time
import unittest
from unittest.mock import AsyncMock, patch

import database


class PostgresPoolAcquireRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend_patches = [
            patch.object(database, "DB_TYPE", "postgres"),
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
        ]
        for item in self.backend_patches:
            item.start()
            self.addCleanup(item.stop)

        self.db = database.Database.__new__(database.Database)
        self.db._closing = False
        self.db._initialized = True
        self.db._connection_timeout = 0.01
        self.db._use_weak_conn_cache = False
        self.conn = object()
        self.db._conn_last_used = {self.conn: time.monotonic()}

    async def test_transient_pool_acquire_timeout_is_retried(self):
        pool = AsyncMock()
        pool.acquire = AsyncMock(
            side_effect=[database.asyncio.TimeoutError(), self.conn]
        )
        self.db._pool = pool

        with patch.object(database.asyncio, "sleep", new=AsyncMock()) as sleep:
            result = await self.db._get_connection()

        self.assertIs(result, self.conn)
        self.assertEqual(pool.acquire.await_count, 2)
        sleep.assert_awaited_once_with(0.25)

    async def test_pool_acquire_timeout_stops_after_bounded_attempts(self):
        pool = AsyncMock()
        pool.acquire = AsyncMock(
            side_effect=database.asyncio.TimeoutError()
        )
        self.db._pool = pool

        with patch.object(database.asyncio, "sleep", new=AsyncMock()) as sleep:
            with self.assertRaisesRegex(RuntimeError, "DB pool acquire timeout"):
                await self.db._get_connection()

        self.assertEqual(pool.acquire.await_count, 3)
        self.assertEqual(sleep.await_count, 2)
        self.assertEqual(
            [call.args[0] for call in sleep.await_args_list],
            [0.25, 0.5],
        )

    async def test_cancellation_during_acquire_is_not_retried_or_swallowed(self):
        pool = AsyncMock()
        pool.acquire = AsyncMock(
            side_effect=database.asyncio.CancelledError()
        )
        self.db._pool = pool

        with patch.object(database.asyncio, "sleep", new=AsyncMock()) as sleep:
            with self.assertRaises(database.asyncio.CancelledError):
                await self.db._get_connection()

        pool.acquire.assert_awaited_once()
        sleep.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
