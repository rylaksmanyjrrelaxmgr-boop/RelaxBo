"""Restore must never silently discard conflicting duplicate records."""

import asyncio
import importlib.util
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "handlers" / "pg_restore_fix.py"
SPEC = importlib.util.spec_from_file_location(
    "pg_restore_dedup_conflicts_test", MODULE_PATH
)
pg_restore_fix = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pg_restore_fix)


class RestoreDedupConflictTests(unittest.TestCase):
    def test_identical_duplicate_rows_are_safe_to_collapse(self):
        rows, removed = pg_restore_fix._dedupe_rows(
            [["42", "active"], ["42", "active"]],
            ["chat_id", "status"],
            [["chat_id"]],
            table_name="group_security",
        )
        self.assertEqual(rows, [["42", "active"]])
        self.assertEqual(removed, 1)

    def test_conflicting_duplicate_rows_are_rejected(self):
        with self.assertRaisesRegex(
            pg_restore_fix._ConflictingDuplicateRowsError,
            "group_security.*chat_id",
        ):
            pg_restore_fix._dedupe_rows(
                [["42", "locked"], ["42", "unlocked"]],
                ["chat_id", "status"],
                [["chat_id"]],
                table_name="group_security",
            )

    def test_null_unique_keys_remain_distinct(self):
        rows, removed = pg_restore_fix._dedupe_rows(
            [[None, "first"], [None, "second"]],
            ["external_id", "label"],
            [["external_id"]],
            table_name="items",
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(removed, 0)

    def test_plain_sql_conflict_aborts_before_psql_and_removes_temp_file(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "backup.sql"
                source.write_text(
                    "-- PostgreSQL database dump\n", encoding="utf-8"
                )
                created = {}
                real_mkstemp = tempfile.mkstemp

                def tracked_mkstemp(*args, **kwargs):
                    fd, name = real_mkstemp(*args, dir=directory, **kwargs)
                    created["path"] = Path(name)
                    return fd, name

                with patch.object(
                    pg_restore_fix, "_find_tool", return_value="/usr/bin/psql"
                ), patch.object(
                    pg_restore_fix, "_dedupe_plain_sql_file",
                    side_effect=pg_restore_fix._ConflictingDuplicateRowsError(
                        "conflicting duplicate rows in table group_security"
                    ),
                ), patch.object(
                    pg_restore_fix.tempfile, "mkstemp",
                    side_effect=tracked_mkstemp,
                ), patch.object(
                    pg_restore_fix.asyncio, "create_subprocess_exec",
                    new=AsyncMock(),
                ) as process:
                    result = await pg_restore_fix._restore_plain_sql(
                        source, "postgresql://test/db"
                    )

                self.assertFalse(result["ok"])
                self.assertIn("حماية البيانات", result["error"])
                process.assert_not_awaited()
                self.assertIn("path", created)
                self.assertFalse(created["path"].exists())

        asyncio.run(run())

    def test_sqlite_conflict_aborts_before_opening_postgres_connection(self):
        async def run():
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "backup.db"
                with sqlite3.connect(source) as db:
                    db.execute(
                        "CREATE TABLE items (id INTEGER, value TEXT)"
                    )
                    db.executemany(
                        "INSERT INTO items(id, value) VALUES (?, ?)",
                        [(1, "old"), (1, "new")],
                    )

                fake_asyncpg = types.ModuleType("asyncpg")
                fake_asyncpg.connect = AsyncMock()

                with patch.object(
                    pg_restore_fix, "_key_specs",
                    return_value={"items": [["id"]]},
                ), patch.dict("sys.modules", {"asyncpg": fake_asyncpg}):
                    with self.assertRaises(
                        pg_restore_fix._ConflictingDuplicateRowsError
                    ):
                        await pg_restore_fix._restore_sqlite(source, "dsn")

                fake_asyncpg.connect.assert_not_awaited()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
