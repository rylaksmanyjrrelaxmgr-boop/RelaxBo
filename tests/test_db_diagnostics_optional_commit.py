"""Regression tests for optional commit/rollback methods in DB diagnostics."""

import unittest
from unittest.mock import patch

import db_diagnostics


class _FakeDB:
    DB_TYPE = "SQLITE"
    USE_POSTGRES = False
    USE_MYSQL = False

    def __init__(self, *, fail_execute=False, commit=None, rollback=None):
        self.fail_execute = fail_execute
        self.executed = []
        self.commit_calls = 0
        self.rollback_calls = 0
        if commit == "sync":
            self.commit = self._sync_commit
        elif commit == "async":
            self.commit = self._async_commit
        if rollback == "sync":
            self.rollback = self._sync_rollback
        elif rollback == "async":
            self.rollback = self._async_rollback

    async def fetchval(self, sql, params=()):
        return 2

    async def execute(self, sql):
        self.executed.append(sql)
        if self.fail_execute:
            raise RuntimeError("simulated update failure")
        return 2

    def _sync_commit(self):
        self.commit_calls += 1

    async def _async_commit(self):
        self.commit_calls += 1

    def _sync_rollback(self):
        self.rollback_calls += 1

    async def _async_rollback(self):
        self.rollback_calls += 1


class OptionalDBLifecycleMethodTests(unittest.IsolatedAsyncioTestCase):
    async def test_expire_invoices_succeeds_when_commit_method_is_absent(self):
        db = _FakeDB()
        with patch.object(db_diagnostics, "_is_postgres", return_value=False):
            result = await db_diagnostics._fix_expire_stale_invoices(db)

        self.assertTrue(result["success"])
        self.assertEqual(result["affected"], 2)
        self.assertEqual(len(db.executed), 1)

    async def test_reset_failed_posts_succeeds_when_commit_method_is_absent(self):
        db = _FakeDB()
        with patch.object(db_diagnostics, "_is_postgres", return_value=False):
            result = await db_diagnostics._fix_reset_failed_posts(db)

        self.assertTrue(result["success"])
        self.assertEqual(result["affected"], 2)
        self.assertEqual(len(db.executed), 1)

    async def test_sync_and_async_commit_methods_are_supported(self):
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                db = _FakeDB(commit=mode)
                with patch.object(db_diagnostics, "_is_postgres", return_value=False):
                    result = await db_diagnostics._fix_expire_stale_invoices(db)
                self.assertTrue(result["success"])
                self.assertEqual(db.commit_calls, 1)

    async def test_failed_update_without_rollback_method_returns_failure(self):
        db = _FakeDB(fail_execute=True)
        with patch.object(db_diagnostics, "_is_postgres", return_value=False):
            result = await db_diagnostics._fix_expire_stale_invoices(db)

        self.assertFalse(result["success"])
        self.assertEqual(result["affected"], 0)

    async def test_sync_and_async_rollback_methods_are_supported(self):
        for mode in ("sync", "async"):
            with self.subTest(mode=mode):
                db = _FakeDB(fail_execute=True, rollback=mode)
                with patch.object(db_diagnostics, "_is_postgres", return_value=False):
                    result = await db_diagnostics._fix_reset_failed_posts(db)
                self.assertFalse(result["success"])
                self.assertEqual(db.rollback_calls, 1)


if __name__ == "__main__":
    unittest.main()
