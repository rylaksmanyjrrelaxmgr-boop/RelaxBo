import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import database


class DatabasePoolTimeoutRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = database.Database.__new__(database.Database)
        self.db._recovering_pool = False
        self.db._spawn_bg_task = lambda coro: coro.close()

        self.backend_patches = [
            patch.object(database, "DB_TYPE", "postgres"),
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
            patch.object(
                database,
                "asyncpg",
                SimpleNamespace(
                    exceptions=SimpleNamespace(
                        DeadlockDetectedError=type("DeadlockDetectedError", (Exception,), {}),
                        PostgresConnectionError=type("PostgresConnectionError", (Exception,), {}),
                    )
                ),
                create=True,
            ),
        ]
        for item in self.backend_patches:
            item.start()
            self.addCleanup(item.stop)

    async def test_query_retry_helper_does_not_retry_pool_acquire_timeout(self):
        # Pool acquisition happens before query execution; this helper currently
        # does not classify its RuntimeError as retryable. Keep this behavior
        # explicit so a future fix can target the acquisition boundary itself.
        attempts = 0

        async def executor(query, params):
            nonlocal attempts
            attempts += 1
            raise RuntimeError("DB pool acquire timeout")

        with patch.object(database.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(RuntimeError, "DB pool acquire timeout"):
                await self.db._execute_with_retry(
                    "SELECT 1", (), executor, max_retries=3
                )

        self.assertEqual(attempts, 1)

    async def test_connection_acquire_timeout_is_normalized_without_retry(self):
        pool = SimpleNamespace(acquire=AsyncMock(side_effect=database.asyncio.TimeoutError()))
        self.db._closing = False
        self.db._initialized = True
        self.db._pool = pool
        self.db._connection_timeout = 0.01

        with self.assertRaisesRegex(RuntimeError, "DB pool acquire timeout"):
            await self.db._get_connection()

        pool.acquire.assert_awaited_once_with()

    async def test_unrelated_runtime_error_is_not_retried(self):
        attempts = 0

        async def executor(query, params):
            nonlocal attempts
            attempts += 1
            raise RuntimeError("invalid query configuration")

        with patch.object(database.asyncio, "sleep", new=AsyncMock()):
            with self.assertRaisesRegex(
                RuntimeError, "invalid query configuration"
            ):
                await self.db._execute_with_retry(
                    "SELECT 1", (), executor, max_retries=3
                )

        self.assertEqual(attempts, 1)

    async def test_transaction_start_failure_rolls_back_and_returns_connection(self):
        tx = SimpleNamespace(
            start=AsyncMock(side_effect=RuntimeError("transaction start timeout")),
            rollback=AsyncMock(),
        )
        conn = SimpleNamespace(transaction=lambda: tx)
        self.db._get_connection = AsyncMock(return_value=conn)
        self.db._return_connection = AsyncMock()

        with self.assertRaisesRegex(RuntimeError, "transaction start timeout"):
            async with self.db.transaction():
                self.fail("transaction body must not run when tx.start fails")

        tx.start.assert_awaited_once()
        tx.rollback.assert_awaited_once()
        self.db._return_connection.assert_awaited_once_with(conn)


if __name__ == "__main__":
    unittest.main()
