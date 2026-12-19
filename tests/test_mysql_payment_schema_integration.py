import asyncio
import os
import unittest
from urllib.parse import unquote, urlparse


class _SingleConnectionPool:
    def __init__(self, connection):
        self.connection = connection

    async def acquire(self):
        return self.connection

    async def release(self, connection):
        return None


class _ConnectionFactoryPool:
    """Give each transaction an independent MySQL connection."""

    def __init__(self, connect_kwargs):
        self.connect_kwargs = connect_kwargs

    async def acquire(self):
        import asyncmy
        return await asyncmy.connect(**self.connect_kwargs)

    async def release(self, connection):
        await connection.ensure_closed()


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
            "invoices": [("duration_days_snapshot", "INTEGER")],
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

        # Keep this test focused on payment invoice/gift schema migrations.
        # Other migrations require unrelated production tables.
        self.db._ensure_text_hash_column = skip_text_hash
        self.db._ensure_bigint_ids = skip_bigint_ids
        self.db._migrate_delete_penalty_type = skip_delete_penalty_type

        await self._execute("DROP TABLE IF EXISTS payment_notification_outbox")
        await self._execute("DROP TABLE IF EXISTS migration_probe")
        await self._execute("DROP TABLE IF EXISTS gift_codes")
        await self._execute("DROP TABLE IF EXISTS invoices")
        await self._execute(
            """
            CREATE TABLE gift_codes (
                id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                code VARCHAR(64) NOT NULL UNIQUE,
                plan_id INT,
                creator_id BIGINT,
                created_at DATETIME,
                invoiceXnumber VARCHAR(128),
                invoice_number_extra VARCHAR(128),
                CONSTRAINT chk_test_reject_plan CHECK (plan_id <> 999)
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
            CREATE TABLE invoices (
                number VARCHAR(128) PRIMARY KEY,
                user_id BIGINT NOT NULL,
                plan_id BIGINT NOT NULL,
                amount INT NOT NULL DEFAULT 0,
                currency VARCHAR(10) NOT NULL DEFAULT 'XTR',
                status VARCHAR(20) NOT NULL DEFAULT 'pending',
                provider VARCHAR(30) DEFAULT 'xtr',
                provider_payment_id VARCHAR(128) NULL,
                paid_at DATETIME NULL,
                created_at DATETIME NULL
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
                await self._execute("DROP TABLE IF EXISTS payment_notification_outbox")
                await self._execute("DROP TABLE IF EXISTS migration_probe")
                await self._execute("DROP TABLE IF EXISTS gift_codes")
                await self._execute("DROP TABLE IF EXISTS invoices")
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

    async def test_mysql_gift_payment_is_atomic_and_idempotent(self):
        await self.db._migrate_schema(self.conn)
        self.db._pool = _SingleConnectionPool(self.conn)
        self.db._initialized = True
        try:
            await self._execute(
                "INSERT INTO invoices "
                "(number, user_id, plan_id, amount, currency, status) "
                "VALUES (%s, %s, %s, %s, %s, 'pending')",
                ("INV-MYSQL-OK", 7001, 12, 100, "XTR"),
            )
            code = await self.db.mark_gift_invoice_paid_and_create_code(
                "INV-MYSQL-OK", 7001, "PAY-MYSQL-OK", 12
            )
            self.assertTrue(code)

            paid = await self._fetchone(
                "SELECT status, provider_payment_id FROM invoices "
                "WHERE number = %s",
                ("INV-MYSQL-OK",),
            )
            self.assertEqual(paid, ("paid", "PAY-MYSQL-OK"))
            gift = await self._fetchone(
                "SELECT code, invoice_number FROM gift_codes "
                "WHERE invoice_number = %s",
                ("INV-MYSQL-OK",),
            )
            self.assertEqual(gift, (code, "INV-MYSQL-OK"))
            notice = await self._fetchone(
                "SELECT user_id, message, status FROM payment_notification_outbox "
                "WHERE event_key = %s",
                ("gift:INV-MYSQL-OK",),
            )
            self.assertEqual(
                notice,
                (7001, f"🎉 كود الهدية: <code>{code}</code>", "pending"),
            )

            duplicate = await self.db.mark_gift_invoice_paid_and_create_code(
                "INV-MYSQL-OK", 7001, "PAY-MYSQL-DUP", 12
            )
            self.assertIsNone(duplicate)
            count = await self._fetchone(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number = %s",
                ("INV-MYSQL-OK",),
            )
            self.assertEqual(count[0], 1)
            outbox_count = await self._fetchone(
                "SELECT COUNT(*) FROM payment_notification_outbox "
                "WHERE event_key = %s",
                ("gift:INV-MYSQL-OK",),
            )
            self.assertEqual(outbox_count[0], 1)

            # Exercise the real lease claim and retry path on MySQL.
            claimed = await self.db.claim_payment_notification()
            self.assertIsNotNone(claimed)
            self.assertEqual(claimed["event_key"], "gift:INV-MYSQL-OK")
            self.assertTrue(await self.db.retry_payment_notification(
                claimed["id"], claimed["claim_token"], 1,
                "simulated Telegram outage",
            ))
            retried = await self._fetchone(
                "SELECT status, attempts, claim_token FROM payment_notification_outbox "
                "WHERE event_key = %s",
                ("gift:INV-MYSQL-OK",),
            )
            self.assertEqual(retried, ("pending", 1, None))

            await self._execute(
                "INSERT INTO invoices "
                "(number, user_id, plan_id, amount, currency, status) "
                "VALUES (%s, %s, %s, %s, %s, 'pending')",
                ("INV-MYSQL-ROLLBACK", 7002, 12, 100, "XTR"),
            )
            # The CHECK constraint rejects plan 999 without requiring
            # elevated MySQL privileges to create a trigger.
            await self._execute(
                "UPDATE invoices SET plan_id = %s WHERE number = %s",
                (999, "INV-MYSQL-ROLLBACK"),
            )
            failed = await self.db.mark_gift_invoice_paid_and_create_code(
                "INV-MYSQL-ROLLBACK", 7002, "PAY-MYSQL-ROLLBACK", 999
            )
            self.assertIsNone(failed)

            rolled_back = await self._fetchone(
                "SELECT status, provider_payment_id FROM invoices "
                "WHERE number = %s",
                ("INV-MYSQL-ROLLBACK",),
            )
            self.assertEqual(rolled_back, ("pending", None))
            gift_count = await self._fetchone(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number = %s",
                ("INV-MYSQL-ROLLBACK",),
            )
            self.assertEqual(gift_count[0], 0)
            rollback_notice_count = await self._fetchone(
                "SELECT COUNT(*) FROM payment_notification_outbox "
                "WHERE event_key = %s",
                ("gift:INV-MYSQL-ROLLBACK",),
            )
            self.assertEqual(rollback_notice_count[0], 0)
        finally:
            self.db._initialized = False
            self.db._pool = None

    async def test_mysql_create_invoice_captures_duration_snapshot(self):
        await self._execute("DROP TABLE IF EXISTS plans")
        await self._execute(
            """
            CREATE TABLE plans (
                id BIGINT PRIMARY KEY,
                duration_days INT NULL,
                is_active TINYINT NOT NULL DEFAULT 1
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
            """
        )
        await self._execute(
            "INSERT INTO plans(id, duration_days, is_active) "
            "VALUES (1, 30, 1), (2, 14, 0), (3, NULL, 1), (4, 0, 1)"
        )
        await self._execute(
            "INSERT INTO invoices "
            "(number, user_id, plan_id, amount, currency, status) "
            "VALUES ('INV-LEGACY-SNAPSHOT', 7101, 1, 500, 'XTR', 'pending')"
        )
        await self.db._migrate_schema(self.conn)
        legacy_snapshot = await self._fetchone(
            "SELECT duration_days_snapshot FROM invoices "
            "WHERE number = %s",
            ("INV-LEGACY-SNAPSHOT",),
        )
        self.assertEqual(legacy_snapshot, (30,))
        self.db._pool = _SingleConnectionPool(self.conn)
        self.db._initialized = True
        try:
            invoice_number = await self.db.create_invoice(
                7101, 1, 500, currency="XTR", provider="xtr"
            )
            self.assertTrue(invoice_number)
            snapshot = await self._fetchone(
                "SELECT plan_id, amount, status, duration_days_snapshot "
                "FROM invoices WHERE number = %s",
                (invoice_number,),
            )
            self.assertEqual(snapshot, (1, 500, "pending", 30))

            await self._execute(
                "UPDATE plans SET duration_days = 7 WHERE id = 1"
            )
            unchanged = await self._fetchone(
                "SELECT duration_days_snapshot FROM invoices WHERE number = %s",
                (invoice_number,),
            )
            self.assertEqual(unchanged, (30,))

            for invalid_plan_id in (2, 3, 4):
                rejected = await self.db.create_invoice(
                    7101, invalid_plan_id, 100
                )
                self.assertEqual(rejected, "")
        finally:
            self.db._initialized = False
            self.db._pool = None
            await self._execute("DROP TABLE IF EXISTS plans")

    async def test_mysql_concurrent_gift_claim_creates_exactly_one_code(self):
        await self.db._migrate_schema(self.conn)
        parsed = urlparse(os.getenv("RELAXBO_TEST_MYSQL_URL"))
        connect_kwargs = {
            "host": parsed.hostname,
            "port": parsed.port or 3306,
            "user": unquote(parsed.username or ""),
            "password": unquote(parsed.password or ""),
            "db": parsed.path.lstrip("/"),
            "charset": "utf8mb4",
            "autocommit": True,
        }
        # Separate connections are essential: a single shared connection
        # cannot reproduce two webhook workers racing for the same invoice.
        self.db._pool = _ConnectionFactoryPool(connect_kwargs)
        self.db._initialized = True
        try:
            await self._execute(
                "INSERT INTO invoices "
                "(number, user_id, plan_id, amount, currency, status) "
                "VALUES (%s, %s, %s, %s, %s, 'pending')",
                ("INV-MYSQL-RACE", 7010, 12, 100, "XTR"),
            )
            results = await asyncio.gather(*[
                self.db.mark_gift_invoice_paid_and_create_code(
                    "INV-MYSQL-RACE", 7010, f"PAY-RACE-{index}", 12
                )
                for index in range(12)
            ])

            issued_codes = [code for code in results if code]
            self.assertEqual(len(issued_codes), 1)

            paid = await self._fetchone(
                "SELECT status FROM invoices WHERE number = %s",
                ("INV-MYSQL-RACE",),
            )
            self.assertEqual(paid, ("paid",))
            count = await self._fetchone(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number = %s",
                ("INV-MYSQL-RACE",),
            )
            self.assertEqual(count[0], 1)
        finally:
            self.db._initialized = False
            self.db._pool = None

    async def test_mysql_table_bootstrap_uses_asyncmy_cursor_adapter(self):
        # Exercise the real MySQL table factory, which historically called
        # conn.execute() even though asyncmy exposes execution through cursors.
        await self._execute("DROP TABLE IF EXISTS migration_probe")
        await self._execute("DROP TABLE IF EXISTS gift_codes")
        await self._execute("DROP TABLE IF EXISTS invoices")

        await self.db._create_tables(self.conn)
        await self.db._migrate_schema(self.conn)

        for table in ("users", "plans", "subscriptions", "invoices", "gift_codes", "payment_notification_outbox"):
            row = await self._fetchone(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
                (table,),
            )
            self.assertEqual(row[0], 1, f"MySQL bootstrap did not create {table}")

        columns = await self.db._fetch_all_columns_map(
            self.conn, ["gift_codes", "invoices"]
        )
        self.assertIn("invoice_number", columns.get("gift_codes", set()))
        self.assertIn("provider_payment_id", columns.get("invoices", set()))

    async def test_mysql_transaction_commits_and_rolls_back(self):
        # Ensure the payment column exists before testing transaction control.
        await self.db._migrate_schema(self.conn)

        # Exercise Database.transaction() with the actual asyncmy connection,
        # not a fake connection API. asyncmy exposes SQL execution via cursors.
        self.db._pool = _SingleConnectionPool(self.conn)
        self.db._initialized = True
        try:
            async with self.db.transaction() as conn:
                await self.db._execute_with_conn(
                    conn,
                    "INSERT INTO gift_codes(code, invoice_number) "
                    "VALUES (%s, %s)",
                    "transaction-commit-code",
                    "INV-TX-COMMIT",
                )

            committed = await self._fetchone(
                "SELECT code FROM gift_codes WHERE invoice_number = %s",
                ("INV-TX-COMMIT",),
            )
            self.assertEqual(committed[0], "transaction-commit-code")

            with self.assertRaisesRegex(RuntimeError, "force rollback"):
                async with self.db.transaction() as conn:
                    await self.db._execute_with_conn(
                        conn,
                        "INSERT INTO gift_codes(code, invoice_number) "
                        "VALUES (%s, %s)",
                        "transaction-rollback-code",
                        "INV-TX-ROLLBACK",
                    )
                    raise RuntimeError("force rollback")

            rolled_back = await self._fetchone(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number = %s",
                ("INV-TX-ROLLBACK",),
            )
            self.assertEqual(rolled_back[0], 0)
        finally:
            self.db._initialized = False
            self.db._pool = None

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
            await self.db._column_exists(
                self.conn, "invoices", "duration_days_snapshot"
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


    async def test_mysql_subscription_claim_is_idempotent_across_db_instances(self):
        """Independent Database objects must not rely on process-local user locks."""
        await self.db._migrate_schema(self.conn)

        # Use a minimal fixture. Separate Database instances intentionally have
        # separate per-user asyncio locks and independent database connections.
        await self._execute("DROP TABLE IF EXISTS subscriptions")
        await self._execute("DROP TABLE IF EXISTS plans")
        await self._execute("DROP TABLE IF EXISTS users")
        await self._execute("""
            CREATE TABLE users (
                user_id BIGINT PRIMARY KEY,
                subscription_end DATETIME NULL,
                updated_at DATETIME NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        await self._execute("""
            CREATE TABLE plans (
                id BIGINT PRIMARY KEY,
                name VARCHAR(128) NOT NULL,
                duration_days INT NOT NULL
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)
        await self._execute("""
            CREATE TABLE subscriptions (
                id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                user_id BIGINT NOT NULL,
                plan_id BIGINT NOT NULL,
                status VARCHAR(20) NOT NULL DEFAULT 'active',
                start_date DATETIME,
                end_date DATETIME,
                auto_renew TINYINT NOT NULL DEFAULT 0,
                provider VARCHAR(30),
                provider_subscription_id VARCHAR(128),
                created_at DATETIME,
                updated_at DATETIME
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """)

        user_id = 7901
        plan_id = 92
        invoice_number = "INV-MYSQL-SUB-RACE"
        await self._execute("INSERT INTO users(user_id) VALUES (%s)", (user_id,))
        await self._execute(
            "INSERT INTO plans(id, name, duration_days) VALUES (%s, %s, %s)",
            (plan_id, "Concurrency test plan", 30),
        )
        await self._execute(
            "INSERT INTO invoices "
            "(number, user_id, plan_id, amount, currency, status, duration_days_snapshot) "
            "VALUES (%s, %s, %s, %s, %s, 'pending', %s)",
            (invoice_number, user_id, plan_id, 100, "XTR", 30),
        )

        parsed = urlparse(os.getenv("RELAXBO_TEST_MYSQL_URL"))
        connect_kwargs = {
            "host": parsed.hostname,
            "port": parsed.port or 3306,
            "user": unquote(parsed.username or ""),
            "password": unquote(parsed.password or ""),
            "db": parsed.path.lstrip("/"),
            "charset": "utf8mb4",
            "autocommit": True,
        }
        # Database() is a process-wide singleton; bypass __new__ here so the
        # race really uses independent per-instance locks and connection pools.
        db_a = object.__new__(self.database_module.Database)
        db_a.__init__()
        db_b = object.__new__(self.database_module.Database)
        db_b.__init__()
        db_a._pool = _ConnectionFactoryPool(connect_kwargs)
        db_b._pool = _ConnectionFactoryPool(connect_kwargs)
        db_a._initialized = True
        db_b._initialized = True
        try:
            results = await asyncio.gather(
                db_a.activate_subscription_with_payment(
                    user_id, invoice_number, "PAY-SUB-RACE-A", plan_id
                ),
                db_b.activate_subscription_with_payment(
                    user_id, invoice_number, "PAY-SUB-RACE-B", plan_id
                ),
            )
            self.assertEqual(sorted(results), [False, True])

            invoice = await self._fetchone(
                "SELECT status, provider_payment_id FROM invoices WHERE number = %s",
                (invoice_number,),
            )
            self.assertEqual(invoice[0], "paid")
            self.assertIn(invoice[1], {"PAY-SUB-RACE-A", "PAY-SUB-RACE-B"})

            subscriptions = await self._fetchone(
                "SELECT COUNT(*) FROM subscriptions WHERE user_id = %s",
                (user_id,),
            )
            self.assertEqual(subscriptions[0], 1)

            notices = await self._fetchone(
                "SELECT COUNT(*) FROM payment_notification_outbox "
                "WHERE event_key = %s",
                (f"subscription:{invoice_number}",),
            )
            self.assertEqual(notices[0], 1)
        finally:
            db_a._initialized = False
            db_b._initialized = False
            db_a._pool = None
            db_b._pool = None
            await self._execute(
                "DELETE FROM payment_notification_outbox WHERE event_key = %s",
                (f"subscription:{invoice_number}",),
            )
            await self._execute(
                "DELETE FROM subscriptions WHERE user_id = %s", (user_id,)
            )
            await self._execute(
                "DELETE FROM invoices WHERE number = %s", (invoice_number,)
            )
            await self._execute("DROP TABLE IF EXISTS subscriptions")
            await self._execute("DROP TABLE IF EXISTS plans")
            await self._execute("DROP TABLE IF EXISTS users")


if __name__ == "__main__":
    unittest.main()
