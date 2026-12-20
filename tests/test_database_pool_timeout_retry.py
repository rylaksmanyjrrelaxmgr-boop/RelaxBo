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

    async def test_pool_acquire_timeout_is_retried(self):
        attempts = 0

        async def executor(query, params):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("DB pool acquire timeout")
            return "ok"

        with patch.object(database.asyncio, "sleep", new=AsyncMock()):
            result = await self.db._execute_with_retry(
                "SELECT 1", (), executor, max_retries=2
            )

        self.assertEqual(result, "ok")
        self.assertEqual(attempts, 2)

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


if __name__ == "__main__":
    unittest.main()
