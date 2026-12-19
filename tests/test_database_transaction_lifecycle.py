"""Focused lifecycle tests for Database.transaction() using a controlled SQLite fake.

These tests exercise the real context-manager implementation without touching
an external database or requiring production credentials.
"""
import unittest
from unittest.mock import patch

import database as database_module


class _FakeSQLiteConnection:
    def __init__(self, fail_on=()):
        self.statements = []
        self.fail_on = set(fail_on)

    async def execute(self, statement):
        self.statements.append(statement)
        if statement in self.fail_on:
            raise RuntimeError(f"simulated {statement} failure")
        return None


class DatabaseTransactionLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.conn = _FakeSQLiteConnection()
        self.returned = []
        self.destroyed = []
        self.db = database_module.Database.__new__(database_module.Database)
        self.db._commit_timeout = 1

        async def get_connection():
            return self.conn

        async def return_connection(conn):
            self.returned.append(conn)

        async def destroy_connection(conn):
            self.destroyed.append(conn)

        # Bind minimal pool lifecycle hooks while retaining the production
        # Database.transaction() implementation under test.
        self.db._get_connection = get_connection
        self.db._return_connection = return_connection
        self.db._destroy_connection = destroy_connection

    async def _run_transaction(self, body=None):
        with patch.object(database_module, "USE_POSTGRES", False), \
             patch.object(database_module, "USE_MYSQL", False):
            async with self.db.transaction():
                if body is not None:
                    await body()

    async def test_success_commits_and_returns_connection(self):
        await self._run_transaction()

        self.assertEqual(
            self.conn.statements,
            ["BEGIN TRANSACTION", "COMMIT"],
        )
        self.assertEqual(self.returned, [self.conn])
        self.assertEqual(self.destroyed, [])

    async def test_body_error_rolls_back_and_returns_connection(self):
        async def fail_body():
            raise ValueError("operation failed")

        with self.assertRaisesRegex(ValueError, "operation failed"):
            await self._run_transaction(fail_body)

        self.assertEqual(
            self.conn.statements,
            ["BEGIN TRANSACTION", "ROLLBACK"],
        )
        self.assertEqual(self.returned, [self.conn])
        self.assertEqual(self.destroyed, [])

    async def test_commit_failure_rolls_back_and_destroys_connection(self):
        self.conn.fail_on.add("COMMIT")

        with self.assertRaisesRegex(RuntimeError, "COMMIT failure"):
            await self._run_transaction()

        self.assertEqual(
            self.conn.statements,
            ["BEGIN TRANSACTION", "COMMIT", "ROLLBACK"],
        )
        self.assertEqual(self.returned, [])
        self.assertEqual(self.destroyed, [self.conn])

    async def test_rollback_failure_destroys_connection(self):
        self.conn.fail_on.add("ROLLBACK")

        async def fail_body():
            raise ValueError("operation failed")

        with self.assertRaisesRegex(ValueError, "operation failed"):
            await self._run_transaction(fail_body)

        self.assertEqual(
            self.conn.statements,
            ["BEGIN TRANSACTION", "ROLLBACK"],
        )
        self.assertEqual(self.returned, [])
        self.assertEqual(self.destroyed, [self.conn])


if __name__ == "__main__":
    unittest.main()
