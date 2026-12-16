"""Ensure destructive PostgreSQL restores run atomically."""
import asyncio
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_MODULE_PATH = (Path(__file__).resolve().parents[1]
                / "handlers" / "pg_restore_fix.py")
_SPEC = importlib.util.spec_from_file_location(
    "pg_restore_fix_under_test", _MODULE_PATH)
pg_restore_fix = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pg_restore_fix)


class _CompletedProcess:
    returncode = 0

    async def communicate(self):
        return b"", b""


class PostgreSQLRestoreAtomicityTests(unittest.TestCase):
    def test_plain_sql_restore_uses_single_transaction(self):
        async def run():
            captured = {}

            async def fake_exec(*args, **kwargs):
                captured["args"] = args
                return _CompletedProcess()

            with tempfile.TemporaryDirectory() as directory:
                sql_file = Path(directory) / "backup.sql"
                sql_file.write_text(
                    "-- PostgreSQL database dump\n", encoding="utf-8")
                with patch.object(pg_restore_fix, "_find_tool",
                                  return_value="/usr/bin/psql"), \
                     patch.object(pg_restore_fix.asyncio,
                                  "create_subprocess_exec",
                                  side_effect=fake_exec):
                    result = await pg_restore_fix._restore_plain_sql(
                        sql_file, "postgresql://bot@db.example/app")
            self.assertTrue(result["ok"])
            self.assertIn("--single-transaction", captured["args"])

        asyncio.run(run())

    def test_plain_sql_temp_file_is_removed_if_process_creation_fails(self):
        async def run():
            captured = {}

            def fake_dedupe(source, destination):
                destination.write_text("-- deduplicated\n", encoding="utf-8")
                return 1

            async def failing_exec(*args, **kwargs):
                captured["target"] = Path(args[-1])
                raise OSError("simulated process creation failure")

            with tempfile.TemporaryDirectory() as directory:
                sql_file = Path(directory) / "backup.sql"
                sql_file.write_text(
                    "-- PostgreSQL database dump\n", encoding="utf-8")
                with patch.object(pg_restore_fix, "_find_tool",
                                  return_value="/usr/bin/psql"), \
                     patch.object(pg_restore_fix, "_dedupe_plain_sql_file",
                                  side_effect=fake_dedupe), \
                     patch.object(pg_restore_fix.asyncio,
                                  "create_subprocess_exec",
                                  side_effect=failing_exec):
                    with self.assertRaises(OSError):
                        await pg_restore_fix._restore_plain_sql(
                            sql_file, "postgresql://bot@db.example/app")
            self.assertIn("target", captured)
            self.assertFalse(captured["target"].exists())

        asyncio.run(run())

    def test_gzip_restore_enforces_expanded_size_limit_and_cleans_temp(self):
        import gzip

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "large.sql.gz"
            with gzip.open(source, "wb") as handle:
                handle.write(b"x" * 128)

            created = {}
            real_mkstemp = tempfile.mkstemp

            def tracked_mkstemp(*args, **kwargs):
                fd, name = real_mkstemp(*args, **kwargs)
                created["path"] = Path(name)
                return fd, name

            with patch.object(pg_restore_fix, "_MAX_DECOMPRESSED_BYTES", 32), \
                 patch.object(pg_restore_fix.tempfile, "mkstemp",
                              side_effect=tracked_mkstemp):
                with self.assertRaises(ValueError):
                    pg_restore_fix._gunzip(source)

            self.assertIn("path", created)
            self.assertFalse(created["path"].exists())


    def test_sqlite_restore_sequence_failure_exits_transaction_and_rolls_back(self):
        import sqlite3
        import sys
        import types
        from unittest.mock import AsyncMock, patch

        class Transaction:
            def __init__(self):
                self.entered = False
                self.rolled_back = False

            async def __aenter__(self):
                self.entered = True
                return self

            async def __aexit__(self, exc_type, exc, tb):
                self.rolled_back = exc_type is not None
                return False

        class FakeConnection:
            def __init__(self):
                self.tx = Transaction()
                self.closed = False

            def transaction(self):
                return self.tx

            async def fetch(self, query, *args):
                if "information_schema.tables" in query:
                    return [{"table_name": "items"}]
                if "information_schema.columns" in query:
                    return [{"column_name": "id", "data_type": "integer"}]
                if "information_schema.table_constraints" in query:
                    return [{"column_name": "id"}]
                raise AssertionError("Unexpected fetch query: " + query)

            async def fetchval(self, query, *args):
                if "pg_get_serial_sequence" in query:
                    return "public.items_id_seq"
                if "SELECT MAX(" in query:
                    return 7
                if "SELECT COUNT(*)" in query:
                    return 1
                raise AssertionError("Unexpected fetchval query: " + query)

            async def execute(self, query, *args):
                if "setval(" in query:
                    raise RuntimeError("simulated setval failure")
                return "OK"

            async def executemany(self, query, args):
                return None

            async def close(self):
                self.closed = True

        async def run():
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "source.db"
                con = sqlite3.connect(source)
                try:
                    con.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
                    con.execute("INSERT INTO items (id) VALUES (7)")
                    con.commit()
                finally:
                    con.close()

                fake_conn = FakeConnection()
                fake_asyncpg = types.SimpleNamespace(
                    connect=AsyncMock(return_value=fake_conn))
                with patch.dict(sys.modules, {"asyncpg": fake_asyncpg}):
                    with self.assertRaisesRegex(
                        RuntimeError, "فشل تحديث sequence"):
                        await pg_restore_fix._restore_sqlite(
                            source, "postgresql://bot@db.example/app")

                self.assertTrue(fake_conn.tx.entered)
                self.assertTrue(fake_conn.tx.rolled_back)
                self.assertTrue(fake_conn.closed)

        asyncio.run(run())

    def test_custom_dump_restore_uses_single_transaction(self):
        async def run():
            captured = {}

            async def fake_exec(*args, **kwargs):
                captured["args"] = args
                return _CompletedProcess()

            with patch.object(pg_restore_fix, "_find_tool",
                              return_value="/usr/bin/pg_restore"), \
                 patch.object(pg_restore_fix.asyncio,
                              "create_subprocess_exec",
                              side_effect=fake_exec):
                result = await pg_restore_fix._restore_custom_dump(
                    Path("backup.dump"),
                    "postgresql://bot@db.example/app")
            self.assertTrue(result["ok"])
            self.assertIn("--single-transaction", captured["args"])

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
