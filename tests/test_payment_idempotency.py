import sqlite3
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SUBSCRIPTIONS = (ROOT / "database_subscriptions.py").read_text(encoding="utf-8")
MIGRATIONS = (ROOT / "database_migrations.py").read_text(encoding="utf-8")
DATABASE = (ROOT / "database.py").read_text(encoding="utf-8")
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")


class PaymentIdempotencySourceTests(unittest.TestCase):
    def test_subscription_claim_is_conditional_and_checks_rowcount(self):
        start = SUBSCRIPTIONS.index("async def activate_subscription_with_payment")
        end = SUBSCRIPTIONS.index("# إنشاء كود هدية", start)
        method = SUBSCRIPTIONS[start:end]
        self.assertIn("AND status = 'pending'", method)
        self.assertIn("AND provider_payment_id IS NULL", method)
        self.assertIn("AND plan_id = {}", method)
        self.assertIn("if changed != 1:", method)
        self.assertIn("invoice_number, user_id, plan_id", method)

    def test_gift_claim_and_insert_share_one_transaction(self):
        start = SUBSCRIPTIONS.index(
            "async def mark_gift_invoice_paid_and_create_code"
        )
        end = SUBSCRIPTIONS.index("async def get_gift_code_for_invoice", start)
        method = SUBSCRIPTIONS[start:end]
        self.assertIn("async with self.transaction() as conn:", method)
        self.assertIn("AND status = 'pending'", method)
        self.assertIn("if changed != 1:", method)
        self.assertIn("invoice_number,", method)
        self.assertIn("created, invoice_number,", method)

    def test_gift_invoice_reference_has_unique_migration_index(self):
        self.assertIn('"gift_codes": [', MIGRATIONS)
        self.assertIn('("invoice_number", "VARCHAR(128)")', MIGRATIONS)
        self.assertIn("CREATE UNIQUE INDEX IF NOT EXISTS", DATABASE)
        self.assertIn("idx_gift_codes_invoice_number", DATABASE)

    def test_mysql_gift_index_uses_shared_index_inspector(self):
        migration = DATABASE[
            DATABASE.index("async def _migrate_schema"):
            DATABASE.index("async def _index_exists", DATABASE.index("async def _migrate_schema"))
        ]
        self.assertIn(
            'self._index_exists(\n                        conn, "gift_codes", "idx_gift_codes_invoice_number"',
            migration,
        )
        self.assertIn("CREATE UNIQUE INDEX idx_gift_codes_invoice_number", migration)
        self.assertNotIn("SHOW INDEX FROM gift_codes", migration)

    def test_required_gift_schema_failure_is_retried_on_next_boot(self):
        migration = DATABASE[
            DATABASE.index("async def _migrate_schema"):
            DATABASE.index("def _get_secondary_indexes", DATABASE.index("async def _migrate_schema"))
        ]
        self.assertIn("required_payment_columns", migration)
        self.assertIn('"invoices": {"duration_days"}', migration)
        self.assertIn('"gift_codes": {"invoice_number", "duration_days"}', migration)
        self.assertIn("missing_payment_columns", migration)
        self.assertIn("Required payment snapshot migrations missing", migration)
        self.assertIn("UPDATE invoices SET duration_days", migration)
        self.assertIn("UPDATE gift_codes SET duration_days", migration)
        self.assertIn("information_schema.columns", MIGRATIONS)
        self.assertIn("AND table_name = %s AND column_name = %s", MIGRATIONS)
        self.assertNotIn("SHOW COLUMNS FROM `{table}` LIKE %s", MIGRATIONS)
        add_column_safe = MIGRATIONS[
            MIGRATIONS.index("async def _add_column_safe"):
            MIGRATIONS.index("async def _execute_batch_migrations")
        ]
        self.assertIn("FROM information_schema.columns", add_column_safe)
        self.assertIn("AND table_name = %s AND column_name = %s", add_column_safe)
        self.assertIn("raise RuntimeError(", migration)
        # Required payment-schema checks must fail before the outbox migration;
        # successful migrations must still create the outbox before summary.
        required_check = migration.index(
            "Required payment snapshot migrations missing"
        )
        outbox_create = migration.index(
            "CREATE TABLE IF NOT EXISTS payment_notification_outbox"
        )
        summary = migration.index("if total_added > 0:")
        self.assertLess(required_check, outbox_create)
        self.assertLess(outbox_create, summary)

        bootstrap = DATABASE[
            DATABASE.index("async def _do_bootstrap_inner"):
            DATABASE.index("async def _bootstrap", DATABASE.index("async def _do_bootstrap_inner"))
        ]
        self.assertIn("migration_ok, migration_error =", bootstrap)
        self.assertIn("if not migration_ok:", bootstrap)
        self.assertIn('raise RuntimeError(\n                    "required schema migration failed"', bootstrap)
        self.assertIn("bootstrap_hash was not updated", bootstrap)

    def test_database_bootstrap_fails_closed_for_core_schema_errors(self):
        migration = DATABASE[
            DATABASE.index("async def _migrate_schema"):
            DATABASE.index("async def _index_exists", DATABASE.index("async def _migrate_schema"))
        ]
        self.assertIn("missing_migration_columns = {", migration)
        self.assertIn('"Required schema migrations missing: "', migration)

        bootstrap = DATABASE[
            DATABASE.index("async def _do_bootstrap_inner"):
            DATABASE.index("async def _bootstrap", DATABASE.index("async def _do_bootstrap_inner"))
        ]
        self.assertIn('raise RuntimeError(\n                    "required core table creation failed"', bootstrap)
        self.assertIn('raise RuntimeError(\n                    "failed to persist the required tables_hash marker"', bootstrap)
        self.assertIn('raise RuntimeError(\n                    "failed to persist the required bootstrap_hash marker"', bootstrap)
        self.assertIn("bootstrap_ok = await self._do_bootstrap_inner(conn)", DATABASE)
        self.assertIn("if not bootstrap_ok:", DATABASE)

    def test_bot_startup_stops_when_database_initialization_returns_false(self):
        start = BOT.index("    t0 = time.monotonic()", BOT.index("async def main"))
        end = BOT.index("    # 🆕 v5.7.27", start)
        startup = BOT[start:end]
        self.assertIn("_db_init_ok = await DB.pre_initialize()", startup)
        self.assertIn("_db_init_ok = await initialize_db()", startup)
        self.assertIn("if not _db_init_ok:", startup)
        self.assertIn('raise RuntimeError("database initialization failed")', startup)

    def test_subscription_plan_name_fallback_excludes_gift_plans(self):
        start = SUBSCRIPTIONS.index("async def get_plan_by_name")
        end = SUBSCRIPTIONS.index("async def get_all_plans", start)
        method = SUBSCRIPTIONS[start:end]
        self.assertIn("AND is_active = 1 AND is_gift = 0", method)

    def test_existing_subscription_survives_plan_deactivation(self):
        start = SUBSCRIPTIONS.index("async def get_active_subscription")
        end = SUBSCRIPTIONS.index("async def get_subscription_end", start)
        method = SUBSCRIPTIONS[start:end]
        self.assertIn("JOIN plans p ON s.plan_id = p.id", method)
        self.assertNotIn("p.is_active = 1", method)
        active_plan = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def get_active_plan"):
            SUBSCRIPTIONS.index("async def get_subscription_end")
        ]
        self.assertIn("SELECT * FROM plans WHERE id", active_plan)
        self.assertNotIn("get_plan(sub['plan_id'])", active_plan)

    def test_invoice_validator_binds_payload_plan_to_invoice_and_record(self):
        start = BOT.index("async def _validate_invoice_for_payment")
        end = BOT.index("async def pre_checkout", start)
        method = BOT[start:end]
        self.assertIn("invoice_plan_id != payload_plan_id", method)
        self.assertIn("resolved_plan_id != payload_plan_id", method)
        self.assertIn("int(plan.get('is_gift') or 0) != 0", method)
        self.assertIn('"plan_mismatch"', method)

    def test_pre_checkout_uses_invoice_snapshot_not_current_plan_price(self):
        start = BOT.index("async def pre_checkout")
        end = BOT.index("async def successful_payment", start)
        method = BOT[start:end]
        self.assertIn("invoice.get('amount')", method)
        self.assertIn("invoice.get('currency')", method)
        self.assertNotIn("plan.get('price')", method)
        self.assertIn("q_currency != invoice_currency", method)

    def test_final_payment_handler_checks_currency_and_amount(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("async def keep_alive", start)
        method = BOT[start:end]
        self.assertIn("paid_currency != invoice_currency", method)
        self.assertIn("paid_amount != invoice_amount", method)
        self.assertIn("mark_gift_invoice_paid_and_create_code", method)

    def test_successful_payment_db_error_is_retried_by_durable_inbox(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("async def keep_alive", start)
        handler = BOT[start:end]
        self.assertIn("retry this durable Telegram update", handler)
        self.assertIn("raise RuntimeError(", handler)
        self.assertNotIn("successful_payment DB verification failed", handler)
        self.assertNotIn("تواصل مع الدعم", handler)

    def test_subscription_failure_remains_retryable_until_confirmed(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("elif data.get('type') == 'gift'", start)
        handler = BOT[start:end]
        self.assertIn("current_invoice = await DB.get_invoice(invoice['number'])", handler)
        self.assertIn("current_invoice.get('provider_payment_id') == payment_id", handler)
        self.assertIn("Subscription payment is not yet confirmed as applied", handler)
        self.assertIn("raise RuntimeError(", handler)
        self.assertNotIn("subscription payment needs manual recovery", handler)

    def test_sqlite_duplicate_payment_can_claim_invoice_only_once(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE invoices (
                number TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                provider_payment_id TEXT,
                paid_at TEXT
            );
            CREATE TABLE gift_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                invoice_number TEXT UNIQUE
            );
            INSERT INTO invoices(number, user_id, status)
            VALUES ('INV-1', 7, 'pending');
        """)
        sql = (
            "UPDATE invoices SET status='paid', provider_payment_id=?, "
            "paid_at=? WHERE number=? AND user_id=? "
            "AND status='pending' AND provider_payment_id IS NULL"
        )
        first = db.execute(sql, ("charge-1", "now", "INV-1", 7)).rowcount
        if first == 1:
            db.execute(
                "INSERT INTO gift_codes(code, invoice_number) VALUES (?, ?)",
                ("gift-1", "INV-1"),
            )
        db.commit()

        second = db.execute(sql, ("charge-1", "later", "INV-1", 7)).rowcount
        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertEqual(
            db.execute(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number='INV-1'"
            ).fetchone()[0],
            1,
        )

    def test_gift_insert_failure_rolls_back_invoice_payment(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE invoices (
                number TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                provider_payment_id TEXT,
                paid_at TEXT
            );
            CREATE TABLE gift_codes (
                code TEXT UNIQUE NOT NULL,
                invoice_number TEXT UNIQUE
            );
            INSERT INTO invoices(number, user_id, status)
            VALUES ('INV-2', 8, 'pending');
            INSERT INTO gift_codes(code, invoice_number)
            VALUES ('already-used', 'OLD-INVOICE');
        """)
        db.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            with db:
                changed = db.execute(
                    "UPDATE invoices SET status='paid', provider_payment_id=?, "
                    "paid_at=? WHERE number=? AND user_id=? "
                    "AND status='pending' AND provider_payment_id IS NULL",
                    ("charge-2", "now", "INV-2", 8),
                ).rowcount
                self.assertEqual(changed, 1)
                db.execute(
                    "INSERT INTO gift_codes(code, invoice_number) VALUES (?, ?)",
                    ("already-used", "INV-2"),
                )
        self.assertEqual(
            db.execute(
                "SELECT status FROM invoices WHERE number='INV-2'"
            ).fetchone()[0],
            "pending",
        )


class DatabaseBootstrapBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def test_migrate_schema_raises_when_declared_column_remains_missing(self):
        from unittest.mock import AsyncMock
        import database as database_module

        original_migrations = database_module._MIGRATIONS_TYPES
        original_use_mysql = database_module.USE_MYSQL
        original_use_postgres = database_module.USE_POSTGRES
        try:
            database_module._MIGRATIONS_TYPES = {
                "bootstrap_probe": [("required_column", "INTEGER")]
            }
            database_module.USE_MYSQL = False
            database_module.USE_POSTGRES = False

            db = database_module.Database.__new__(
                database_module.Database
            )
            db._fetch_all_columns_map = AsyncMock(
                return_value={"bootstrap_probe": set()}
            )
            db._execute_batch_migrations = AsyncMock(return_value=0)

            with self.assertRaisesRegex(
                RuntimeError, "Required schema migrations missing"
            ):
                await db._migrate_schema(object())

            db._execute_batch_migrations.assert_awaited_once()
            self.assertEqual(
                db._fetch_all_columns_map.await_count, 2
            )
        finally:
            database_module._MIGRATIONS_TYPES = original_migrations
            database_module.USE_MYSQL = original_use_mysql
            database_module.USE_POSTGRES = original_use_postgres


if __name__ == "__main__":
    unittest.main()
