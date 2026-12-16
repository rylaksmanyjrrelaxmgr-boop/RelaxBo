"""Ensure destructive PostgreSQL restores run atomically."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from handlers import pg_restore_fix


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
