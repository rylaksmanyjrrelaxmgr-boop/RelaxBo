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
            "invoices": [("duration_days", "INTEGER DEFAULT NULL")],
            "gift_codes": [
                ("invoice_number", "VARCHAR(128)"),
                ("duration_days", "INTEGER DEFAULT NULL"),
            ],
            "user_violations": [
                ("counter_version", "BIGINT DEFAULT 0"),
                ("penalty_cycle_claimed", "BIGINT DEFAULT NULL"),
            ],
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

        await self._execute("DROP TABLE IF EXISTS payment_notification_outbox")
        await self._execute("DROP TABLE IF EXISTS migration_probe")
        await self._execute("DROP TABLE IF EXISTS invoice_checkout_claims")
        await self._execute("DROP TABLE IF EXISTS invoice_requests")
        await self._execute("DROP TABLE IF EXISTS gift_codes")
        await self._execute("DROP TABLE IF EXISTS invoices")
        await self._execute("DROP TABLE IF EXISTS user_violations")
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
        # Simulate an existing deployment before the counter-generation
        # migration: the table exists, but the additive column does not.
        await self._execute(
            """
            CREATE TABLE user_violations (
                user_id BIGINT NOT NULL,
                chat_id BIGINT NOT NULL,
                violation_count INT DEFAULT 0,
                last_violation_time DATETIME NULL,
                PRIMARY KEY (user_id, chat_id)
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
                await self._execute("DROP TABLE IF EXISTS invoice_checkout_claims")
                await self._execute("DROP TABLE IF EXISTS invoice_requests")
                await self._execute("DROP TABLE IF EXISTS gift_codes")
                await self._execute("DROP TABLE IF EXISTS invoices")
                await self._execute("DROP TABLE IF EXISTS user_violations")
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

    async def test_mysql_adds_counter_version_to_existing_violation_table(self):
        await self.db._migrate_schema(self.conn)

        self.assertTrue(
            await self.db._column_exists(
                self.conn, "user_violations", "counter_version"
            )
        )
        self.assertTrue(
            await self.db._column_exists(
                self.conn, "user_violations", "penalty_cycle_claimed"
            )
        )
        # Re-running the additive migration must remain idempotent.
        await self.db._migrate_schema(self.conn)
        row = await self._fetchone(
            "SELECT COUNT(*) FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = DATABASE() "
            "AND TABLE_NAME = %s AND COLUMN_NAME = %s",
            ("user_violations", "counter_version"),
        )
        self.assertEqual(int(row[0]), 1)

    async def test_mysql_gift_payment_is_atomic_and_idempotent(self):
        await self.db._migrate_schema(self.conn)
        self.db._pool = _SingleConnectionPool(self.conn)
        self.db._initialized = True
        try:
            await self._execute(
                "INSERT INTO invoices "
                "(number, user_id, plan_id, amount, currency, status, duration_days) "
                "VALUES (%s, %s, %s, %s, %s, 'pending', %s)",
                ("INV-MYSQL-OK", 7001, 12, 100, "XTR", 30),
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

            duplicate = await self.db.mark_gift_invoice_paid_and_create_code(
                "INV-MYSQL-OK", 7001, "PAY-MYSQL-DUP", 12
            )
            self.assertIsNone(duplicate)
            count = await self._fetchone(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number = %s",
                ("INV-MYSQL-OK",),
            )
            self.assertEqual(count[0], 1)

            await self._execute(
                "INSERT INTO invoices "
                "(number, user_id, plan_id, amount, currency, status, duration_days) "
                "VALUES (%s, %s, %s, %s, %s, 'pending', %s)",
                ("INV-MYSQL-ROLLBACK", 7002, 12, 100, "XTR", 30),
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
        finally:
            self.db._initialized = False
            self.db._pool = None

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
                "(number, user_id, plan_id, amount, currency, status, duration_days) "
                "VALUES (%s, %s, %s, %s, %s, 'pending', %s)",
                ("INV-MYSQL-RACE", 7010, 12, 100, "XTR", 30),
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
        await self._execute("DROP TABLE IF EXISTS invoice_checkout_claims")
        await self._execute("DROP TABLE IF EXISTS invoice_requests")
        await self._execute("DROP TABLE IF EXISTS gift_codes")
        await self._execute("DROP TABLE IF EXISTS invoices")

        await self.db._create_tables(self.conn)
        await self.db._migrate_schema(self.conn)

        for table in ("users", "plans", "subscriptions", "invoices", "gift_codes", "invoice_requests", "invoice_checkout_claims", "payment_notification_outbox"):
            row = await self._fetchone(
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
                (table,),
            )
            self.assertEqual(row[0], 1, f"MySQL bootstrap did not create {table}")

        self.assertTrue(
            await self.db._index_exists(
                self.conn,
                "payment_notification_outbox",
                "idx_payment_notification_outbox_due",
            )
        )

        columns = await self.db._fetch_all_columns_map(
            self.conn, ["gift_codes", "invoices"]
        )
        self.assertIn("invoice_number", columns.get("gift_codes", set()))
        self.assertIn("duration_days", columns.get("gift_codes", set()))
        self.assertIn("duration_days", columns.get("invoices", set()))
        self.assertIn("provider_payment_id", columns.get("invoices", set()))

        # Exercise durable invoice reuse and atomic checkout claims on MySQL.
        self.db._pool = _SingleConnectionPool(self.conn)
        self.db._initialized = True
        try:
            await self._execute(
                "INSERT INTO users(user_id) VALUES (%s) "
                "ON DUPLICATE KEY UPDATE user_id = VALUES(user_id)",
                (990001,),
            )
            await self._execute(
                "INSERT INTO plans(id, name, price, duration_days) "
                "VALUES (%s, %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE name = VALUES(name)",
                (990001, "invoice-idempotency-ci", 100, 30),
            )
            first = await self.db.create_invoice(
                990001, 990001, 100, request_id="mysql:telegram:990001",
                duration_days=30,
            )
            second = await self.db.create_invoice(
                990001, 990001, 100, request_id="mysql:telegram:990001",
                duration_days=30,
            )
            self.assertTrue(first)
            self.assertEqual(second, first)
            self.assertTrue(
                await self.db.claim_invoice_pre_checkout(first, "mysql-query-1")
            )
            self.assertTrue(
                await self.db.claim_invoice_pre_checkout(first, "mysql-query-1")
            )
            self.assertFalse(
                await self.db.claim_invoice_pre_checkout(first, "mysql-query-2")
            )
            await self._execute(
                "UPDATE invoice_checkout_claims SET claimed_at = %s "
                "WHERE invoice_number = %s",
                ("2000-01-01 00:00:00", first),
            )
            self.assertTrue(
                await self.db.claim_invoice_pre_checkout(first, "mysql-query-2")
            )
        finally:
            self.db._initialized = False
            self.db._pool = None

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


    async def test_mysql_two_workers_cannot_claim_the_same_notification(self):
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
        db_a = self.database_module.Database()
        db_b = self.database_module.Database()
        db_a._pool = _ConnectionFactoryPool(connect_kwargs)
        db_b._pool = _ConnectionFactoryPool(connect_kwargs)
        db_a._initialized = True
        db_b._initialized = True
        event_key = "mysql:claim-race"
        try:
            self.assertTrue(await db_a.enqueue_payment_notification(
                event_key, 7902, "one worker only"
            ))
            results = await asyncio.gather(
                db_a.claim_payment_notification(),
                db_b.claim_payment_notification(),
            )
            claimed = [row for row in results if row is not None]
            self.assertEqual(len(claimed), 1)
            self.assertEqual(claimed[0]["event_key"], event_key)
            persisted = await self._fetchone(
                "SELECT status, attempts, claim_token "
                "FROM payment_notification_outbox WHERE event_key = %s",
                (event_key,),
            )
            self.assertEqual(persisted[0], "processing")
            self.assertEqual(persisted[1], 1)
            self.assertEqual(persisted[2], claimed[0]["claim_token"])
        finally:
            db_a._initialized = False
            db_b._initialized = False
            db_a._pool = None
            db_b._pool = None
            await self._execute(
                "DELETE FROM payment_notification_outbox WHERE event_key = %s",
                (event_key,),
            )

    async def test_mysql_concurrent_subscription_claim_enqueues_one_notice(self):
        await self.db._migrate_schema(self.conn)

        # Independent Database objects use separate local locks and pools;
        # the invoice row condition must enforce the single entitlement.
        for table in ("subscriptions", "plans", "users"):
            await self._execute(f"DROP TABLE IF EXISTS {table}")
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
                duration_days INT NOT NULL,
                is_gift TINYINT NOT NULL DEFAULT 0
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
        invoice_number = "INV-MYSQL-OUTBOX-RACE"
        await self._execute("INSERT INTO users(user_id) VALUES (%s)", (user_id,))
        await self._execute(
            "INSERT INTO plans(id, name, duration_days, is_gift) VALUES (%s, %s, %s, 0)",
            (plan_id, "Outbox race plan", 30),
        )
        await self._execute(
            "INSERT INTO invoices "
            "(number, user_id, plan_id, amount, currency, status, duration_days) "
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
                    user_id, invoice_number, "PAY-OUTBOX-RACE-A", plan_id
                ),
                db_b.activate_subscription_with_payment(
                    user_id, invoice_number, "PAY-OUTBOX-RACE-B", plan_id
                ),
            )
            self.assertEqual(sorted(results), [False, True])

            invoice = await self._fetchone(
                "SELECT status, provider_payment_id FROM invoices WHERE number = %s",
                (invoice_number,),
            )
            self.assertEqual(invoice[0], "paid")
            self.assertIn(invoice[1], {"PAY-OUTBOX-RACE-A", "PAY-OUTBOX-RACE-B"})

            subscriptions = await self._fetchone(
                "SELECT COUNT(*) FROM subscriptions WHERE user_id = %s",
                (user_id,),
            )
            self.assertEqual(subscriptions[0], 1)

            notices = await self._fetchone(
                "SELECT COUNT(*) FROM payment_notification_outbox WHERE event_key = %s",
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
            for table in ("subscriptions", "plans", "users"):
                await self._execute(f"DROP TABLE IF EXISTS {table}")

if __name__ == "__main__":
    unittest.main()
