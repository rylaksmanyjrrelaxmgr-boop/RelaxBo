import os
import unittest
from urllib.parse import unquote, urlparse


class MySQLPaymentSchemaIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        dsn = os.getenv("RELAXBO_TEST_MYSQL_URL")
        if not dsn:
            self.skipTest("requires isolated MySQL CI service")

        os.environ["DATABASE_URL"] = dsn
        parsed = urlparse(dsn)
        if not parsed.hostname or not parsed.path.lstrip("/"):
            self.fail("RELAXBO_TEST_MYSQL_URL must include host and database")

        import asyncmy
        import database as database_module

        if not database_module.USE_MYSQL:
            self.fail("database module did not select MySQL from DATABASE_URL")

        self.database_module = database_module
        self.original_migrations = database_module._MIGRATIONS_TYPES
        database_module._MIGRATIONS_TYPES = {
            "gift_codes": [("invoice_number", "VARCHAR(128)")],
        }

        self.conn = await asyncmy.connect(
            host=parsed.hostname,
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            db=parsed.path.lstrip("/"),
            charset="utf8mb4",
            autocommit=True,
        )
        self.db = database_module.Database()
        self.db._group_security_columns_cache = None

        async def skip_text_hash(conn):
            return False

        async def skip_bigint_ids(conn):
            return 0

        async def skip_delete_penalty_type(conn):
            return False

        # Keep this test focused on the gift schema migration. These unrelated
        # migrations require their own production tables and are not part of
        # the isolated schema under test.
        self.db._ensure_text_hash_column = skip_text_hash
        self.db._ensure_bigint_ids = skip_bigint_ids
        self.db._migrate_delete_penalty_type = skip_delete_penalty_type

        await self._execute("DROP TABLE IF EXISTS migration_probe")
        await self._execute("DROP TABLE IF EXISTS gift_codes")
        await self._execute(
            """
            CREATE TABLE gift_codes (
                id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                code VARCHAR(64) NOT NULL UNIQUE,
                invoiceXnumber VARCHAR(128),
                invoice_number_extra VARCHAR(128)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """
        )
        await self._execute(
            """
            CREATE TABLE migration_probe (
                id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                invoiceXnumber VARCHAR(128),
                invoice_number_extra VARCHAR(128)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """
        )
        await self._execute(
            """
            INSERT INTO gift_codes(code, invoiceXnumber, invoice_number_extra)
            VALUES ('existing-code', 'legacy-ref', 'near-match')
            """
        )

    async def asyncTearDown(self):
        if getattr(self, "conn", None) is not None:
            try:
                await self._execute("DROP TABLE IF EXISTS migration_probe")
                await self._execute("DROP TABLE IF EXISTS gift_codes")
            finally:
                await self.conn.ensure_closed()
        if getattr(self, "database_module", None) is not None:
            self.database_module._MIGRATIONS_TYPES = self.original_migrations

    async def _execute(self, query, params=()):
        cursor = await self.conn.cursor()
        try:
            await cursor.execute(query, params)
            return cursor.rowcount
        finally:
            await cursor.close()

    async def _fetchone(self, query, params=()):
        cursor = await self.conn.cursor()
        try:
            await cursor.execute(query, params)
            return await cursor.fetchone()
        finally:
            await cursor.close()

    async def test_exact_column_lookup_and_idempotent_gift_migration(self):
        # The underscore in invoice_number is a LIKE wildcard. These similar
        # names must not be mistaken for the exact target column.
        self.assertFalse(
            await self.db._column_exists(
                self.conn, "migration_probe", "invoice_number"
            )
        )
        await self.db._add_column_safe(
            self.conn, "migration_probe", "invoice_number", "VARCHAR(128)"
        )
        self.assertTrue(
            await self.db._column_exists(
                self.conn, "migration_probe", "invoice_number"
            )
        )

        self.assertFalse(
            await self.db._column_exists(
                self.conn, "gift_codes", "invoice_number"
            )
        )
        await self.db._migrate_schema(self.conn)

        self.assertTrue(
            await self.db._column_exists(
                self.conn, "gift_codes", "invoice_number"
            )
        )
        self.assertTrue(
            await self.db._index_exists(
                self.conn, "gift_codes", "idx_gift_codes_invoice_number"
            )
        )

        preserved = await self._fetchone(
            "SELECT code, invoiceXnumber, invoice_number_extra "
            "FROM gift_codes WHERE code = %s",
            ("existing-code",),
        )
        self.assertEqual(
            preserved,
            ("existing-code", "legacy-ref", "near-match"),
        )

        # A second migration must not add a second index or fail.
        await self.db._migrate_schema(self.conn)
        index_count = await self._fetchone(
            "SELECT COUNT(*) FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = %s AND INDEX_NAME = %s",
            ("gift_codes", "idx_gift_codes_invoice_number"),
        )
        self.assertEqual(index_count[0], 1)

        await self._execute(
            "INSERT INTO gift_codes(code, invoice_number) VALUES (%s, %s)",
            ("first-paid-code", "INV-UNIQUE-1"),
        )
        with self.assertRaises(Exception):
            await self._execute(
                "INSERT INTO gift_codes(code, invoice_number) VALUES (%s, %s)",
                ("duplicate-paid-code", "INV-UNIQUE-1"),
            )


if __name__ == "__main__":
    unittest.main()
