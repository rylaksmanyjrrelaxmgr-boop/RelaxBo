"""Regression tests preventing silent data loss in PostgreSQL key repair/restore."""

import asyncio
import importlib.util
import logging
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import database_tables


ROOT = Path(__file__).resolve().parents[1]
_RESTORE_PATH = ROOT / "handlers" / "pg_restore_fix.py"
_SPEC = importlib.util.spec_from_file_location(
    "pg_restore_fix_safe_dedup_test", _RESTORE_PATH
)
pg_restore_fix = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pg_restore_fix)


class _FakeTransaction:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _FakeRepairConnection:
    def transaction(self):
        return _FakeTransaction()

    def __init__(self, *, has_null=False, conflicting=False, deleted=0):
        self.has_null = has_null
        self.conflicting = conflicting
        self.deleted = deleted
        self.fetchval_queries = []
        self.executed = []

    async def fetch(self, query, *args):
        if "SELECT tablename" in query:
            return [{"tablename": "users"}]
        if "FROM pg_index" in query:
            return []
        raise AssertionError("Unexpected fetch query: " + query)

    async def fetchval(self, query, *args):
        self.fetchval_queries.append(query)
        if "IS NULL" in query:
            return self.has_null
        if "COUNT(DISTINCT to_jsonb" in query:
            return self.conflicting
        if "WITH d AS" in query:
            return self.deleted
        raise AssertionError("Unexpected fetchval query: " + query)

    async def execute(self, query, *args):
        self.executed.append(query)
        return "OK"


class PostgresKeyRepairSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def _run_repair(self, kind, cols, conn):
        with patch.object(
            database_tables,
            "PG_KEY_CONSTRAINTS",
            (("users", kind, cols),),
        ):
            return await database_tables._repair_missing_key_constraints_postgres(
                conn, logging.getLogger(__name__)
            )

    async def test_unique_null_keys_are_excluded_from_dedup(self):
        conn = _FakeRepairConnection()
        repaired = await self._run_repair(
            "UNIQUE", ["referral_code"], conn
        )

        self.assertEqual(repaired, 1)
        self.assertTrue(any(
            "WHERE referral_code IS NOT NULL" in query
            for query in conn.fetchval_queries
        ))
        self.assertTrue(any(
            "ADD CONSTRAINT users_referral_code_key UNIQUE"
            in query for query in conn.executed
        ))

    async def test_primary_key_null_rows_are_preserved_and_repair_skipped(self):
        conn = _FakeRepairConnection(has_null=True)
        repaired = await self._run_repair(
            "PRIMARY KEY", ["user_id"], conn
        )

        self.assertEqual(repaired, 0)
        self.assertFalse(any("WITH d AS" in q for q in conn.fetchval_queries))
        self.assertFalse(any("ADD CONSTRAINT" in q for q in conn.executed))

    async def test_conflicting_duplicate_rows_are_preserved(self):
        conn = _FakeRepairConnection(conflicting=True)
        repaired = await self._run_repair(
            "UNIQUE", ["referral_code"], conn
        )

        self.assertEqual(repaired, 0)
        self.assertFalse(any("WITH d AS" in q for q in conn.fetchval_queries))
        self.assertFalse(any("ADD CONSTRAINT" in q for q in conn.executed))

    async def test_identical_duplicate_rows_can_be_removed_before_repair(self):
        conn = _FakeRepairConnection(deleted=2)
        repaired = await self._run_repair(
            "PRIMARY KEY", ["user_id"], conn
        )

        self.assertEqual(repaired, 1)
        self.assertTrue(any("WITH d AS" in q for q in conn.fetchval_queries))
        self.assertGreaterEqual(len(conn.executed), 3)
        self.assertEqual(
            conn.executed[0], "SET LOCAL lock_timeout = '5s'"
        )
        self.assertEqual(
            conn.executed[1],
            "LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE",
        )
        self.assertTrue(any(
            "ADD CONSTRAINT users_pkey PRIMARY KEY"
            in q for q in conn.executed
        ))


class RestoreDedupSafetyTests(unittest.TestCase):
    def test_identical_duplicate_rows_are_deduplicated(self):
        kept, removed = pg_restore_fix._dedupe_rows(
            [["1", "same", "Alice"], ["1", "same", "Alice"]],
            ["user_id", "referral_code", "name"],
            [["user_id"]],
        )

        self.assertEqual(kept, [["1", "same", "Alice"]])
        self.assertEqual(removed, 1)

    def test_conflicting_duplicate_rows_are_not_silently_discarded(self):
        with self.assertRaisesRegex(
            pg_restore_fix._RestoreConflictError,
            "conflicting rows in table users",
        ):
            pg_restore_fix._dedupe_rows(
                [["1", "same", "Alice"], ["2", "same", "Bob"]],
                ["user_id", "referral_code", "name"],
                [["referral_code"]],
                table_name="users",
            )

    def test_null_primary_key_aborts_restore_dedup(self):
        with self.assertRaisesRegex(
            pg_restore_fix._RestoreConflictError,
            "NULL value found in PRIMARY KEY",
        ):
            pg_restore_fix._dedupe_rows(
                [[pg_restore_fix._NULLMARK, "Alice"]],
                ["user_id", "name"],
                [("PRIMARY KEY", ["user_id"])],
            )

    def test_multiple_null_unique_keys_are_preserved(self):
        kept, removed = pg_restore_fix._dedupe_rows(
            [
                ["1", pg_restore_fix._NULLMARK, "Alice"],
                ["2", pg_restore_fix._NULLMARK, "Bob"],
                ["3", "same", "Carol"],
                ["3", "same", "Carol"],
            ],
            ["user_id", "referral_code", "name"],
            [["referral_code"]],
            table_name="users",
        )

        self.assertEqual(removed, 1)
        self.assertEqual(len(kept), 3)
        self.assertEqual(kept[0][0], "1")
        self.assertEqual(kept[1][0], "2")

    def test_sqlite_restore_aborts_before_connect_on_conflicting_unique_rows(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "source.db"
                con = sqlite3.connect(source)
                try:
                    con.execute(
                        "CREATE TABLE users ("
                        "user_id INTEGER, referral_code TEXT, name TEXT)"
                    )
                    con.executemany(
                        "INSERT INTO users VALUES (?, ?, ?)",
                        [
                            (1, "duplicate-code", "Alice"),
                            (2, "duplicate-code", "Bob"),
                        ],
                    )
                    con.commit()
                finally:
                    con.close()

                fake_asyncpg = SimpleNamespace(connect=AsyncMock())
                with patch.dict(sys.modules, {"asyncpg": fake_asyncpg}):
                    with self.assertRaises(
                        pg_restore_fix._RestoreConflictError
                    ):
                        await pg_restore_fix._restore_sqlite(
                            source, "postgresql://bot@db.example/app"
                        )
                fake_asyncpg.connect.assert_not_awaited()

        asyncio.run(run())

    def test_plain_sql_restore_aborts_and_cleans_temp_on_conflict(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "backup.sql"
                source.write_text(
                    "COPY public.users (user_id, referral_code, name) "
                    "FROM stdin;\n"
                    "1\tduplicate-code\tAlice\n"
                    "2\tduplicate-code\tBob\n"
                    "\\.\n",
                    encoding="utf-8",
                )
                created = {}
                real_mkstemp = tempfile.mkstemp

                def tracked_mkstemp(*args, **kwargs):
                    fd, name = real_mkstemp(*args, **kwargs)
                    created["path"] = Path(name)
                    return fd, name

                with patch.object(
                    pg_restore_fix, "_find_tool", return_value="/usr/bin/psql"
                ), patch.object(
                    pg_restore_fix.tempfile, "mkstemp",
                    side_effect=tracked_mkstemp,
                ), patch.object(
                    pg_restore_fix.asyncio, "create_subprocess_exec",
                    new=AsyncMock(),
                ) as process:
                    result = await pg_restore_fix._restore_plain_sql(
                        source, "postgresql://bot@db.example/app"
                    )

                self.assertFalse(result["ok"])
                self.assertIn("حماية البيانات", result["error"])
                process.assert_not_awaited()
                self.assertIn("path", created)
                self.assertFalse(created["path"].exists())

        asyncio.run(run())


    def test_sqlite_conflict_returns_safe_error_through_public_restore_entrypoint(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "source.db"
                con = sqlite3.connect(source)
                try:
                    con.execute(
                        "CREATE TABLE users ("
                        "user_id INTEGER, referral_code TEXT, name TEXT)"
                    )
                    con.executemany(
                        "INSERT INTO users VALUES (?, ?, ?)",
                        [
                            (1, "duplicate-code", "Alice"),
                            (2, "duplicate-code", "Bob"),
                        ],
                    )
                    con.commit()
                finally:
                    con.close()

                fake_asyncpg = SimpleNamespace(connect=AsyncMock())
                with patch.object(
                    pg_restore_fix, "_dsn",
                    return_value="postgresql://bot@db.example/app",
                ), patch.dict(sys.modules, {"asyncpg": fake_asyncpg}):
                    result = await pg_restore_fix.restore_backup_to_postgres(
                        source
                    )

                self.assertFalse(result["ok"])
                self.assertEqual(result["mode"], "outer")
                self.assertIn("conflicting rows", result["error"])
                self.assertIn("users", result["error"])
                fake_asyncpg.connect.assert_not_awaited()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
