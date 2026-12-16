import os
import stat
import unittest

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
            self.assertEqual(line, r"db.example:5433:appdb:relax@user:p\\:a\\\\ss\\:word" + "\n")
        finally:
            remove_pgpass_file(path)
        self.assertFalse(path.exists())

    def test_uri_without_password_needs_no_temp_file(self):
        dsn = "postgresql://bot@localhost:5432/relax"
        safe_dsn, env, path = prepare_pg_cli_auth(dsn)
        self.assertEqual(safe_dsn, dsn)
        self.assertIsNone(env)
        self.assertIsNone(path)

    def test_keyword_dsn_with_inline_password_is_rejected(self):
        with self.assertRaises(ValueError):
            prepare_pg_cli_auth(
                "host=db.example dbname=relax user=bot password=secret")


if __name__ == "__main__":
    unittest.main()
