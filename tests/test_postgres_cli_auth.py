import asyncio
import stat
import unittest

from database_backup import _communicate_process

from postgres_cli import prepare_pg_cli_auth, remove_pgpass_file


class PostgreSQLCliAuthTests(unittest.TestCase):
    def test_password_is_removed_from_dsn_and_written_to_private_file(self):
        dsn = "postgresql+asyncpg://relax%40user:p%3Aa%5Css%3Aword@db.example:5433/appdb?sslmode=require"
        safe_dsn, env, path = prepare_pg_cli_auth(dsn)
        try:
            self.assertNotIn("p%3Aa", safe_dsn)
            self.assertNotIn("p:a", safe_dsn)
            self.assertNotIn("password", safe_dsn.lower())
            self.assertTrue(safe_dsn.startswith(
                "postgresql://relax%40user@db.example:5433/appdb"))
            self.assertEqual(env["PGPASSFILE"], str(path))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            line = path.read_text(encoding="utf-8")
            self.assertEqual(line, r"db.example:5433:appdb:relax@user:p\:a\\ss\:word" + "\n")
        finally:
            remove_pgpass_file(path)
        self.assertFalse(path.exists())

    def test_query_password_is_removed_from_dsn_and_moved_to_pgpass(self):
        dsn = "postgresql://bot@db.example:5432/relax?sslmode=require&password=s%40cret"
        safe_dsn, env, path = prepare_pg_cli_auth(dsn)
        try:
            self.assertNotIn("password", safe_dsn.lower())
            self.assertNotIn("s%40cret", safe_dsn)
            self.assertIn("sslmode=require", safe_dsn)
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                "db.example:5432:relax:bot:s@cret" + chr(10))
            self.assertEqual(env["PGPASSFILE"], str(path))
        finally:
            remove_pgpass_file(path)

    def test_ipv6_host_is_bracketed_in_pgpass(self):
        dsn = "postgresql://bot:secret@[2001:db8::1]:5432/relax"
        safe_dsn, env, path = prepare_pg_cli_auth(dsn)
        try:
            self.assertIn("@[2001:db8::1]:5432", safe_dsn)
            self.assertEqual(
                path.read_text(encoding="utf-8"),
                r"[2001\:db8\:\:1]:5432:relax:bot:secret" + chr(10))
        finally:
            remove_pgpass_file(path)

    def test_newline_in_password_is_rejected(self):
        with self.assertRaises(ValueError):
            prepare_pg_cli_auth(
                "postgresql://bot:bad%0Ainjected@db.example:5432/relax")

    def test_sslpassword_uri_parameter_is_rejected(self):
        with self.assertRaises(ValueError):
            prepare_pg_cli_auth(
                "postgresql://bot@db.example/relax?sslpassword=private-key-secret")

    def test_conflicting_uri_password_sources_are_rejected(self):
        with self.assertRaises(ValueError):
            prepare_pg_cli_auth(
                "postgresql://bot:uri-secret@db.example/relax?password=query-secret")

    def test_uri_without_password_needs_no_temp_file(self):
        dsn = "postgresql://bot@localhost:5432/relax"
        safe_dsn, env, path = prepare_pg_cli_auth(dsn)
        self.assertEqual(safe_dsn, dsn)
        self.assertIsNone(env)
        self.assertIsNone(path)


    def test_backup_subprocess_is_killed_and_reaped_on_timeout(self):
        class SlowProcess:
            def __init__(self):
                self.returncode = None
                self.killed = False
                self.finished = False

            async def communicate(self):
                await asyncio.sleep(0.02)
                self.finished = True
                return b"", b""

            def kill(self):
                self.killed = True
                self.returncode = -9

            async def wait(self):
                self.finished = True
                return self.returncode

        process = SlowProcess()
        with self.assertRaises(asyncio.TimeoutError):
            asyncio.run(_communicate_process(process, timeout=0.001))
        self.assertTrue(process.killed)
        self.assertTrue(process.finished)

    def test_keyword_dsn_with_inline_password_is_rejected(self):
        with self.assertRaises(ValueError):
            prepare_pg_cli_auth(
                "host=db.example dbname=relax user=bot password=secret")


if __name__ == "__main__":
    unittest.main()
