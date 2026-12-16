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
