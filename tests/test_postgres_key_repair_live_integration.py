"""Live PostgreSQL integration tests for key-constraint repair.

The tests require the disposable PostgreSQL service configured by GitHub Actions.
They refuse to run unless the DSN points to localhost/relaxbo_test.
"""
import logging
import os
import unittest
import uuid
from urllib.parse import urlparse
from unittest.mock import patch

try:
    import asyncpg
except ImportError:  # pragma: no cover - configured in CI
    asyncpg = None

import database_tables


_DSN = os.getenv("RELAXBO_TEST_DATABASE_URL", "").strip()
_PARSED_DSN = urlparse(_DSN)
_SAFE_TEST_DATABASE = (
    _PARSED_DSN.hostname in {"localhost", "127.0.0.1", "::1"}
    and _PARSED_DSN.path.lstrip("/") == "relaxbo_test"
)

# CI opts into strict mode so missing dependencies or a misconfigured DSN
# fail the job instead of turning the integration suite into skipped tests.
if os.getenv("RELAXBO_REQUIRE_PG_KEY_REPAIR_TESTS") == "1":
    if asyncpg is None:
        raise RuntimeError("asyncpg is required for PostgreSQL key-repair CI tests")
    if not _DSN or not _SAFE_TEST_DATABASE:
        raise RuntimeError(
            "CI key-repair tests require localhost PostgreSQL database relaxbo_test"
        )


@unittest.skipUnless(
    asyncpg is not None and _DSN and _SAFE_TEST_DATABASE,
    "requires the isolated localhost/relaxbo_test PostgreSQL CI service",
)
class PostgreSQLKeyRepairLiveIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.conn = await asyncpg.connect(_DSN)
        self.schema = "relaxbo_key_repair_" + uuid.uuid4().hex
        await self.conn.execute(f'CREATE SCHEMA "{self.schema}"')
        await self.conn.execute(f'SET search_path TO "{self.schema}"')

    async def asyncTearDown(self):
        try:
            await self.conn.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
        finally:
            await self.conn.close()

    async def _repair(self, kind, columns):
        with patch.object(
            database_tables,
            "PG_KEY_CONSTRAINTS",
            (("users", kind, columns),),
        ):
            return await database_tables._repair_missing_key_constraints_postgres(
                self.conn, logging.getLogger(__name__)
            )

    async def _constraint_exists(self, name):
        return await self.conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = 'users'::regclass AND conname = $1
            )
            """,
            name,
        )

    async def test_identical_duplicate_primary_key_rows_are_removed_and_constraint_added(self):
        await self.conn.execute(
            "CREATE TABLE users (user_id INTEGER, display_name TEXT)"
        )
        await self.conn.execute(
            "INSERT INTO users VALUES (7, 'same'), (7, 'same')"
        )

        repaired = await self._repair("PRIMARY KEY", ["user_id"])

        self.assertEqual(repaired, 1)
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM users"), 1)
        self.assertTrue(await self._constraint_exists("users_pkey"))
        self.assertEqual(
            await self.conn.fetchval("SELECT user_id FROM users"),
            7,
        )

    async def test_conflicting_unique_rows_are_preserved_and_constraint_is_skipped(self):
        await self.conn.execute(
            "CREATE TABLE users (referral_code TEXT, display_name TEXT)"
        )
        await self.conn.execute(
            "INSERT INTO users VALUES ('same-code', 'Alice'), ('same-code', 'Bob')"
        )

        repaired = await self._repair("UNIQUE", ["referral_code"])

        self.assertEqual(repaired, 0)
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM users"), 2)
        self.assertEqual(
            await self.conn.fetchval(
                "SELECT count(DISTINCT display_name) FROM users"
            ),
            2,
        )
        self.assertFalse(await self._constraint_exists("users_referral_code_key"))

    async def test_unique_null_keys_are_preserved_while_identical_non_null_rows_are_deduplicated(self):
        await self.conn.execute(
            "CREATE TABLE users (referral_code TEXT, display_name TEXT)"
        )
        await self.conn.execute(
            """
            INSERT INTO users VALUES
                (NULL, 'Null-A'),
                (NULL, 'Null-B'),
                ('same-code', 'Same'),
                ('same-code', 'Same')
            """
        )

        repaired = await self._repair("UNIQUE", ["referral_code"])

        self.assertEqual(repaired, 1)
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM users"), 3)
        self.assertEqual(
            await self.conn.fetchval(
                "SELECT count(*) FROM users WHERE referral_code IS NULL"
            ),
            2,
        )
        self.assertTrue(await self._constraint_exists("users_referral_code_key"))

    async def test_null_primary_key_row_is_preserved_and_constraint_is_skipped(self):
        await self.conn.execute(
            "CREATE TABLE users (user_id INTEGER, display_name TEXT)"
        )
        await self.conn.execute(
            "INSERT INTO users VALUES (NULL, 'must-survive'), (8, 'valid')"
        )

        repaired = await self._repair("PRIMARY KEY", ["user_id"])

        self.assertEqual(repaired, 0)
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM users"), 2)
        self.assertEqual(
            await self.conn.fetchval(
                "SELECT count(*) FROM users WHERE user_id IS NULL"
            ),
            1,
        )
        self.assertFalse(await self._constraint_exists("users_pkey"))

    
    async def test_partial_unique_index_does_not_satisfy_full_unique_constraint(self):
        await self.conn.execute(
            "CREATE TABLE users (referral_code TEXT, active BOOLEAN, display_name TEXT)"
        )
        await self.conn.execute(
            "CREATE UNIQUE INDEX users_active_referral_idx "
            "ON users(referral_code) WHERE active"
        )
        await self.conn.execute(
            """
            INSERT INTO users VALUES
                ('inactive-code', FALSE, 'same'),
                ('inactive-code', FALSE, 'same'),
                ('active-code', TRUE, 'active')
            """
        )

        repaired = await self._repair("UNIQUE", ["referral_code"])

        self.assertEqual(repaired, 1)
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM users"), 2)
        self.assertTrue(
            await self._constraint_exists("users_referral_code_key")
        )

    async def test_include_columns_are_not_treated_as_unique_key_columns(self):
        await self.conn.execute(
            "CREATE TABLE users (user_id INTEGER, display_name TEXT)"
        )
        await self.conn.execute(
            "CREATE UNIQUE INDEX users_user_id_cover_idx "
            "ON users(user_id) INCLUDE (display_name)"
        )
        await self.conn.execute(
            "INSERT INTO users VALUES (1, 'Alice'), (2, 'Bob')"
        )

        repaired = await self._repair("UNIQUE", ["user_id"])

        self.assertEqual(repaired, 0)
        self.assertFalse(await self._constraint_exists("users_user_id_key"))
        self.assertEqual(
            await self.conn.fetchval(
                "SELECT count(*) FROM pg_indexes "
                "WHERE schemaname = current_schema() AND tablename = 'users'"
            ),
            1,
        )

    async def test_repair_is_idempotent_on_second_startup_pass(self):
        await self.conn.execute(
            "CREATE TABLE users (user_id INTEGER, display_name TEXT)"
        )
        await self.conn.execute(
            "INSERT INTO users VALUES (9, 'same'), (9, 'same')"
        )

        first = await self._repair("PRIMARY KEY", ["user_id"])
        second = await self._repair("PRIMARY KEY", ["user_id"])

        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM users"), 1)
        self.assertTrue(await self._constraint_exists("users_pkey"))


if __name__ == "__main__":
    unittest.main()
