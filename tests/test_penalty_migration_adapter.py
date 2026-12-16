import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

import database


class _MigrationDB:
    def __init__(self, already=False):
        self.already = already
        self.calls = []
        self.active_context = None
        self.execution_contexts = []

    @asynccontextmanager
    async def connection(self):
        previous = self.active_context
        self.active_context = "connection"
        try:
            yield object()
        finally:
            self.active_context = previous

    @asynccontextmanager
    async def transaction(self):
        previous = self.active_context
        self.active_context = "transaction"
        try:
            yield object()
        finally:
            self.active_context = previous

    async def _fetchval_with_conn(self, conn, query, *params, default=None):
        self.calls.append(("fetch", query, params))
        return "1" if self.already else default

    async def _execute_with_conn(self, conn, query, *params):
        self.calls.append(("execute", query, params))
        self.execution_contexts.append(self.active_context)
        return "UPDATE 1"


class PenaltyMigrationAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_migration_uses_adapter_and_is_idempotent_for_postgres(self):
        db = _MigrationDB()
        with patch.object(database, "USE_MYSQL", False):
            await database.Database._migrate_penalty_defaults(db)
            calls_after_first_run = len(db.calls)
            db.already = True
            await database.Database._migrate_penalty_defaults(db)

        self.assertEqual(len(db.calls), calls_after_first_run + 2)
        self.assertEqual(db.calls[-1][0], "fetch")
        self.assertEqual(
            [call[0] for call in db.calls],
            ["execute", "fetch", "execute", "execute", "execute", "execute", "execute", "fetch"],
        )
        create_sql = db.calls[0][1]
        select_sql = db.calls[1][1]
        upsert_call = next(
            call for call in db.calls
            if call[1].startswith("INSERT INTO bootstrap_meta")
        )
        upsert_sql = upsert_call[1]
        self.assertIn("CREATE TABLE IF NOT EXISTS bootstrap_meta", create_sql)
        self.assertIn("key VARCHAR(255) PRIMARY KEY", create_sql)
        self.assertNotIn("$1", select_sql)
        self.assertNotIn("{}", select_sql)
        self.assertIn("ON CONFLICT (key)", upsert_sql)
        self.assertEqual(upsert_call[2], ("penalty_migrated_v5776", "1"))

    async def test_migration_uses_sqlite_upsert_syntax(self):
        db = _MigrationDB()
        with patch.object(database, "USE_MYSQL", False), patch.object(
            database, "USE_POSTGRES", False
        ):
            await database.Database._migrate_penalty_defaults(db)

        create_sql = db.calls[0][1]
        select_sql = db.calls[1][1]
        upsert_sql = db.calls[-1][1]
        self.assertIn("CREATE TABLE IF NOT EXISTS bootstrap_meta", create_sql)
        self.assertIn("key VARCHAR(255) PRIMARY KEY", create_sql)
        self.assertIn("SELECT value", select_sql)
        self.assertIn("WHERE key = ?", select_sql)
        self.assertIn("ON CONFLICT (key)", upsert_sql)
        self.assertIn("SET value = excluded.value", upsert_sql)
        self.assertEqual(
            db.calls[-1][2], ("penalty_migrated_v5776", "1")
        )

    async def test_migration_uses_mysql_upsert_syntax(self):
        db = _MigrationDB()
        with patch.object(database, "USE_MYSQL", True):
            await database.Database._migrate_penalty_defaults(db)

        create_sql = db.calls[0][1]
        select_sql = db.calls[1][1]
        upsert_sql = db.calls[-1][1]
        self.assertIn("CREATE TABLE IF NOT EXISTS bootstrap_meta", create_sql)
        self.assertIn("`key` VARCHAR(255) PRIMARY KEY", create_sql)
        self.assertIn("SELECT `value`", select_sql)
        self.assertIn("WHERE `key` = ?", select_sql)
        self.assertIn("ON DUPLICATE KEY UPDATE", upsert_sql)
        self.assertIn("`value` = VALUES(`value`)", upsert_sql)
        self.assertEqual(db.execution_contexts[0], "connection")
        self.assertTrue(
            all(ctx == "transaction" for ctx in db.execution_contexts[1:])
        )


if __name__ == "__main__":
    unittest.main()
