import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import database


class TransactionPhaseTimingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # Bypass Database.__new__ so this test never mutates the process-wide
        # singleton (database.DB) or inherits state from other test cases.
        self.db = object.__new__(database.Database)
        self.db._commit_timeout = 1.0
        self.conn = MagicMock(name="connection")
        self.tx = MagicMock(name="transaction")
        self.tx.start = AsyncMock()
        self.tx.commit = AsyncMock()
        self.tx.rollback = AsyncMock()
        self.conn.transaction.return_value = self.tx
        self.db._get_connection = AsyncMock(return_value=self.conn)
        self.db._return_connection = AsyncMock()
        self.db._destroy_connection = AsyncMock()
        self.logged_phases = []
        self.db._log_db_phase = MagicMock(
            side_effect=lambda phase, started: self.logged_phases.append(phase)
        )
        self.backend_patches = [
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
            patch.object(database, "_pg_in_transaction", return_value=False),
        ]
        for item in self.backend_patches:
            item.start()
            self.addCleanup(item.stop)

    async def test_success_logs_each_transaction_phase_without_changing_commit(self):
        async with self.db.transaction() as conn:
            self.assertIs(conn, self.conn)

        self.db._get_connection.assert_awaited_once_with()
        self.tx.start.assert_awaited_once_with()
        self.tx.commit.assert_awaited_once_with()
        self.tx.rollback.assert_not_awaited()
        self.db._return_connection.assert_awaited_once_with(self.conn)
        self.db._destroy_connection.assert_not_awaited()

        for phase in (
            "transaction_pool_acquire",
            "transaction_begin",
            "transaction_body",
            "transaction_commit",
            "transaction_connection_return",
            "transaction_total",
        ):
            self.assertIn(phase, self.logged_phases)

    async def test_body_failure_logs_duration_and_preserves_rollback(self):
        with self.assertRaisesRegex(ValueError, "body failed"):
            async with self.db.transaction():
                raise ValueError("body failed")

        self.tx.start.assert_awaited_once_with()
        self.tx.commit.assert_not_awaited()
        self.tx.rollback.assert_awaited_once_with()
        self.db._return_connection.assert_awaited_once_with(self.conn)
        self.db._destroy_connection.assert_not_awaited()
        self.assertIn("transaction_body", self.logged_phases)
        self.assertIn("transaction_rollback", self.logged_phases)
        self.assertIn("transaction_connection_return", self.logged_phases)
        self.assertIn("transaction_total", self.logged_phases)


if __name__ == "__main__":
    unittest.main()
