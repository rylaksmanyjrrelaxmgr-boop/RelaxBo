"""Regression tests for the legacy MySQL restore path."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import database_backup


class _DummyBackup(database_backup.BackupMixin):
    async def _find_pg_tool(self, name):
        return "/usr/bin/mysql"


class LegacyMySQLRestoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_restore_does_not_guess_from_unrelated_filename_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            requested = Path(directory) / "backup_20261216.db"
            decoy = Path(directory) / "backup_20261216.db.old"
            decoy.write_bytes(b"not the requested backup")

            backup = _DummyBackup.__new__(_DummyBackup)
            backup.USE_POSTGRES = False
            backup.USE_MYSQL = False

            self.assertFalse(await backup.restore_database(requested))
            self.assertTrue(decoy.exists())

    async def test_restore_keeps_password_out_of_argv_and_streams_dump_on_stdin(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = Path(directory) / "backup.sql"
            dump.write_text("CREATE TABLE safe_restore_test (id INT);", encoding="utf-8")

            backup = _DummyBackup.__new__(_DummyBackup)
            backup.USE_POSTGRES = False
            backup.USE_MYSQL = True
            backup.DATABASE_URL = (
                "mysql://restore-user:p%40ss%3Aword@[2001:db8::1]:3307/restore_db"
            )

            observed = {}

            async def fake_create(*args, **kwargs):
                observed["argv"] = args
                observed["stdin"] = kwargs["stdin"]
                observed["credentials_path"] = args[1].split("=", 1)[1]
                observed["credentials"] = Path(
                    observed["credentials_path"]).read_text(encoding="utf-8")
                process = type("Process", (), {"returncode": 0})()
                return process

            with patch.object(
                database_backup.asyncio, "create_subprocess_exec",
                new=AsyncMock(side_effect=fake_create)
            ), patch.object(
                database_backup, "_communicate_process",
                new=AsyncMock(return_value=(b"", b""))
            ):
                self.assertTrue(await backup.restore_database(dump, decompress=False))

            argv_text = " ".join(str(value) for value in observed["argv"])
            self.assertNotIn("p@ss:word", argv_text)
            self.assertIn('password="p@ss:word"', observed["credentials"])
            self.assertIn('host="2001:db8::1"', observed["credentials"])
            self.assertIn("port=3307", observed["credentials"])
            self.assertIsNotNone(observed["stdin"])
            self.assertFalse(Path(observed["credentials_path"]).exists())

    async def test_legacy_postgres_restore_sanitizes_dsn_and_uses_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = Path(directory) / "backup.dump"
            dump.write_bytes(b"custom-format-dump")

            backup = _DummyBackup.__new__(_DummyBackup)
            backup.USE_POSTGRES = True
            backup.USE_MYSQL = False
            backup.DATABASE_URL = "postgresql://restore-user:supersecret@db/relax"

            observed = {}
            pgpass = Path(directory) / "pgpass"

            async def fake_create(*args, **kwargs):
                observed["argv"] = args
                observed["env"] = kwargs.get("env")
                return type("Process", (), {"returncode": 0})()

            with patch.object(
                database_backup, "prepare_pg_cli_auth",
                return_value=("postgresql://restore-user@db/relax",
                              {"PGPASSFILE": str(pgpass)}, pgpass)
            ) as prepare, patch.object(
                database_backup, "remove_pgpass_file"
            ) as cleanup, patch.object(
                database_backup.asyncio, "create_subprocess_exec",
                new=AsyncMock(side_effect=fake_create)
            ), patch.object(
                database_backup, "_communicate_process",
                new=AsyncMock(return_value=(b"", b""))
            ):
                self.assertTrue(await backup.restore_database(dump, decompress=False))

            argv_text = " ".join(str(value) for value in observed["argv"])
            self.assertNotIn("supersecret", argv_text)
            self.assertIn("--single-transaction", observed["argv"])
            self.assertIn("postgresql://restore-user@db/relax", observed["argv"])
            self.assertEqual(observed["env"], {"PGPASSFILE": str(pgpass)})
            prepare.assert_called_once_with(backup.DATABASE_URL)
            cleanup.assert_called_once_with(pgpass)

    async def test_legacy_postgres_restore_removes_pgpass_after_command_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            dump = Path(directory) / "backup.dump"
            dump.write_bytes(b"custom-format-dump")
            backup = _DummyBackup.__new__(_DummyBackup)
            backup.USE_POSTGRES = True
            backup.USE_MYSQL = False
            backup.DATABASE_URL = "postgresql://restore-user:secret@db/relax"
            pgpass = Path(directory) / "pgpass"

            with patch.object(
                database_backup, "prepare_pg_cli_auth",
                return_value=("postgresql://restore-user@db/relax",
                              {"PGPASSFILE": str(pgpass)}, pgpass)
            ), patch.object(
                database_backup, "remove_pgpass_file"
            ) as cleanup, patch.object(
                database_backup.asyncio, "create_subprocess_exec",
                new=AsyncMock(return_value=type("Process", (), {"returncode": 1})())
            ), patch.object(
                database_backup, "_communicate_process",
                new=AsyncMock(return_value=(b"", b"restore failed"))
            ):
                self.assertFalse(await backup.restore_database(dump, decompress=False))

            cleanup.assert_called_once_with(pgpass)


if __name__ == "__main__":
    unittest.main()
