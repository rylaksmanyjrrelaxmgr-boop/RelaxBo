import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import database


class PostgresStaleConnectionRecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.backend_patches = [
            patch.object(database, "DB_TYPE", "postgres"),
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
            patch.object(database, "PG_CONN_PING_IDLE_THRESHOLD", 0),
        ]
        for item in self.backend_patches:
            item.start()
            self.addCleanup(item.stop)

        self.db = database.Database.__new__(database.Database)
        self.db._closing = False
        self.db._initialized = True
        self.db._connection_timeout = 0.01
        self.db._use_weak_conn_cache = False
        self.db._slow_query_log_threshold = 999
        self.conn = MagicMock(name="stale_connection")
        self.conn.is_in_transaction.return_value = False
        self.conn.fetchval = AsyncMock(side_effect=RuntimeError("stale socket"))
        self.replacement = MagicMock(name="replacement_connection")
        self.replacement.is_in_transaction.return_value = False
        self.db._conn_last_used = {
            self.conn: time.monotonic() - 60,
        }

        self.pool = MagicMock()
        self.pool.acquire = AsyncMock(side_effect=[self.conn, self.replacement])
        self.pool.release = AsyncMock()
        self.db._pool = self.pool

    async def _destroy_stale(self, conn):
        self.db._conn_last_used.pop(conn, None)

    async def test_failed_idle_ping_returns_only_replacement(self):
        with patch.object(
            self.db, "_destroy_connection",
            new=AsyncMock(side_effect=self._destroy_stale)
        ) as destroy:
            result = await self.db._get_connection()

        self.assertIs(result, self.replacement)
        destroy.assert_awaited_once_with(self.conn)
        self.pool.release.assert_awaited_once_with(self.conn)
        self.assertEqual(self.pool.acquire.await_count, 2)
        self.assertNotIn(self.conn, self.db._conn_last_used)
        self.assertIn(self.replacement, self.db._conn_last_used)

    async def test_poisoned_transaction_connection_is_replaced(self):
        self.conn.is_in_transaction.return_value = True
        with patch.object(
            self.db, "_destroy_connection",
            new=AsyncMock(side_effect=self._destroy_stale)
        ) as destroy:
            result = await self.db._get_connection()

        self.assertIs(result, self.replacement)
        destroy.assert_awaited_once_with(self.conn)
        self.conn.fetchval.assert_not_awaited()
        self.pool.release.assert_awaited_once_with(self.conn)
        self.assertEqual(self.pool.acquire.await_count, 2)

    async def test_failed_replacement_never_returns_destroyed_connection(self):
        self.pool.acquire.side_effect = [
            self.conn,
            database.asyncio.TimeoutError(),
            database.asyncio.TimeoutError(),
            database.asyncio.TimeoutError(),
        ]

        with patch.object(
            self.db, "_destroy_connection", new=AsyncMock()
        ) as destroy, patch.object(
            database.asyncio, "sleep", new=AsyncMock()
        ):
            with self.assertRaisesRegex(
                RuntimeError, "connection recycle failed"
            ):
                await self.db._get_connection()

        destroy.assert_awaited_once_with(self.conn)
        self.pool.release.assert_awaited_once_with(self.conn)
        self.assertEqual(self.pool.acquire.await_count, 4)

    async def test_cancellation_during_replacement_is_propagated(self):
        self.pool.acquire.side_effect = [
            self.conn, database.asyncio.CancelledError()
        ]

        with patch.object(
            self.db, "_destroy_connection", new=AsyncMock()
        ) as destroy:
            with self.assertRaises(database.asyncio.CancelledError):
                await self.db._get_connection()

        destroy.assert_awaited_once_with(self.conn)
        self.pool.release.assert_awaited_once_with(self.conn)
        self.assertEqual(self.pool.acquire.await_count, 2)


if __name__ == "__main__":
    unittest.main()
