import sqlite3
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SUBSCRIPTIONS = (ROOT / "database_subscriptions.py").read_text(encoding="utf-8")
MIGRATIONS = (ROOT / "database_migrations.py").read_text(encoding="utf-8")
DATABASE = (ROOT / "database.py").read_text(encoding="utf-8")
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
UTILS = (ROOT / "utils.py").read_text(encoding="utf-8")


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
        self.assertIn(
            'gift_columns = await self._fetch_all_columns_map(',
            migration,
        )
        self.assertIn(
            '"invoice_number" not in gift_columns.get("gift_codes", set())',
            migration,
        )
        self.assertIn(
            'invoice_columns = await self._fetch_all_columns_map(',
            migration,
        )
        self.assertIn(
            '"duration_days_snapshot" not in invoice_columns.get("invoices", set())',
            migration,
        )
        self.assertNotIn(
            'self._column_exists(conn, "gift_codes", "invoice_number")',
            migration,
        )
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
        self.assertIn(
            'raise RuntimeError(\n                    "Required migration missing: payment_notification_outbox"',
            migration,
        )
        self.assertIn("if total_added > 0:", migration)

        bootstrap = DATABASE[
            DATABASE.index("async def _do_bootstrap_inner"):
            DATABASE.index("async def _bootstrap", DATABASE.index("async def _do_bootstrap_inner"))
        ]
        self.assertIn("migration_ok, migration_error =", bootstrap)
        self.assertIn("if migration_ok:", bootstrap)
        self.assertIn("bootstrap_hash was not updated", bootstrap)

    def test_payment_plan_lookups_keep_previously_issued_invoices_valid(self):
        normal = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def get_plan_for_payment"):
            SUBSCRIPTIONS.index("async def get_gift_plan_for_payment")
        ]
        gift = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def get_gift_plan_for_payment"):
            SUBSCRIPTIONS.index("async def get_plan_by_name")
        ]
        self.assertIn("WHERE id = {}", normal)
        self.assertIn("is_gift = 0", normal)
        self.assertNotIn("is_active", normal)
        self.assertIn("is_gift = 1", gift)
        self.assertNotIn("is_active", gift)
        validator = BOT[
            BOT.index("async def _validate_invoice_for_payment"):
            BOT.index("async def pre_checkout")
        ]
        self.assertIn("DB.get_plan_for_payment(plan_id)", validator)
        self.assertIn("DB.get_gift_plan_for_payment(plan_id)", validator)

    def test_paid_invoice_can_activate_subscription_after_plan_is_disabled(self):
        method = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def activate_subscription_with_payment"):
            SUBSCRIPTIONS.index("# إنشاء كود هدية")
        ]
        self.assertIn("SELECT * FROM plans", method)
        self.assertNotIn("is_active = 1", method)
        self.assertIn("AND status = 'pending'", method)
        self.assertIn("AND plan_id = {}", method)

    def test_paid_invoice_gift_code_can_be_redeemed_after_plan_is_disabled(self):
        method = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def redeem_gift_code"):
            SUBSCRIPTIONS.index("# منح اشتراك يدوي")
        ]
        self.assertIn("LEFT JOIN invoices i", method)
        self.assertIn("i.plan_id = p.id", method)
        self.assertIn("i.status = 'paid'", method)
        self.assertIn("p.is_active = 1 OR i.number IS NOT NULL", method)
        self.assertIn("gift_code.get('invoice_number')", method)

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE plans (
                id INTEGER PRIMARY KEY, is_gift INTEGER, is_active INTEGER
            );
            CREATE TABLE invoices (
                number TEXT PRIMARY KEY, plan_id INTEGER, status TEXT
            );
            INSERT INTO plans VALUES (4, 1, 0), (5, 1, 1);
            INSERT INTO invoices VALUES ('PAID-4', 4, 'paid'),
                                        ('PENDING-4', 4, 'pending');
        """)
        sql = (
            "SELECT id FROM plans p WHERE p.id=? AND p.is_gift=1 "
            "AND (p.is_active=1 OR EXISTS ("
            "SELECT 1 FROM invoices i WHERE i.number=? "
            "AND i.plan_id=p.id AND i.status='paid'))"
        )
        self.assertEqual(db.execute(sql, (4, "PAID-4")).fetchone(), (4,))
        self.assertIsNone(db.execute(sql, (4, "PENDING-4")).fetchone())
        self.assertIsNone(db.execute(sql, (4, None)).fetchone())
        self.assertEqual(db.execute(sql, (5, None)).fetchone(), (5,))

    def test_invoice_duration_snapshot_is_created_atomically_from_active_plan(self):
        create = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def create_invoice"):
            SUBSCRIPTIONS.index("async def mark_invoice_paid")
        ]
        self.assertIn("INSERT INTO invoices", create)
        self.assertIn("SELECT {}, {}, p.id", create)
        self.assertIn("p.duration_days", create)
        self.assertIn("AND p.is_active = 1", create)
        self.assertIn("p.duration_days IS NOT NULL AND p.duration_days > 0", create)
        self.assertIn("duration_days_snapshot", create)
        self.assertIn('("duration_days_snapshot", "INTEGER")', MIGRATIONS)
        self.assertIn('"invoices": [', MIGRATIONS)
        migration = DATABASE[
            DATABASE.index("async def _migrate_schema"):
            DATABASE.index("def _get_secondary_indexes", DATABASE.index("async def _migrate_schema"))
        ]
        self.assertIn("Required migration missing: invoices.duration_days_snapshot", migration)
        self.assertIn("UPDATE invoices SET duration_days_snapshot", migration)
        self.assertIn(
            "duration_days_snapshot INTEGER",
            (ROOT / "database_tables.py").read_text(encoding="utf-8"),
        )

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE plans (
                id INTEGER PRIMARY KEY, duration_days INTEGER, is_active INTEGER
            );
            CREATE TABLE invoices (
                number TEXT, user_id INTEGER, plan_id INTEGER, amount INTEGER,
                currency TEXT, status TEXT, provider TEXT, created_at TEXT,
                duration_days_snapshot INTEGER
            );
            INSERT INTO plans VALUES
                (1, 30, 1), (2, 14, 0), (3, NULL, 1), (4, 0, 1);
        """)
        sql = (
            "INSERT INTO invoices "
            "(number, user_id, plan_id, amount, currency, status, provider, "
            "created_at, duration_days_snapshot) "
            "SELECT ?, ?, p.id, ?, ?, 'pending', ?, ?, p.duration_days "
            "FROM plans p WHERE p.id = ? AND p.is_active = 1 "
            "AND p.duration_days IS NOT NULL AND p.duration_days > 0"
        )
        inserted = db.execute(
            sql, ("INV-SNAP", 10, 500, "XTR", "xtr", "now", 1)
        ).rowcount
        self.assertEqual(inserted, 1)
        db.execute("UPDATE plans SET duration_days=7 WHERE id=1")
        self.assertEqual(
            db.execute(
                "SELECT duration_days_snapshot FROM invoices WHERE number=?",
                ("INV-SNAP",),
            ).fetchone(),
            (30,),
        )
        for invalid_plan_id in (2, 3, 4):
            self.assertEqual(
                db.execute(
                    sql, (
                        f"INV-INVALID-{invalid_plan_id}", 10, 100,
                        "XTR", "xtr", "now", invalid_plan_id,
                    )
                ).rowcount,
                0,
            )

    def test_subscription_activation_uses_invoice_duration_snapshot(self):
        method = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def activate_subscription_with_payment"):
            SUBSCRIPTIONS.index("# إنشاء كود هدية")
        ]
        self.assertIn("invoice.get('duration_days_snapshot')", method)
        self.assertIn("if duration_days is None:", method)
        self.assertIn("duration_days = plan['duration_days']", method)
        self.assertIn("timedelta(days=duration_days)", method)

    def test_gift_redemption_uses_paid_invoice_duration_snapshot(self):
        method = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def redeem_gift_code"):
            SUBSCRIPTIONS.index("# منح اشتراك يدوي")
        ]
        self.assertIn("COALESCE(i.duration_days_snapshot", method)
        self.assertIn("p.duration_days) AS days", method)
        self.assertIn("i.status = 'paid'", method)
        self.assertIn("p.is_active = 1 OR i.number IS NOT NULL", method)
        self.assertIn("duration_days = int(plan['days'])", method)
        self.assertIn("if duration_days <= 0:", method)
        self.assertIn("timedelta(days=duration_days)", method)

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE plans (
                id INTEGER PRIMARY KEY, name TEXT, description TEXT, price INTEGER,
                duration_days INTEGER, is_gift INTEGER, is_active INTEGER
            );
            CREATE TABLE invoices (
                number TEXT PRIMARY KEY, plan_id INTEGER, status TEXT,
                duration_days_snapshot INTEGER
            );
            INSERT INTO plans VALUES
                (4, 'gift', '', 100, 7, 1, 0),
                (5, 'active gift', '', 100, 30, 1, 1);
            INSERT INTO invoices VALUES
                ('PAID-4', 4, 'paid', 30),
                ('OLD-PAID-4', 4, 'paid', NULL),
                ('PENDING-4', 4, 'pending', 30);
        """)
        sql = (
            "SELECT p.id, COALESCE(i.duration_days_snapshot, p.duration_days) AS days "
            "FROM plans p LEFT JOIN invoices i "
            "ON i.number = ? AND i.plan_id = p.id AND i.status = 'paid' "
            "WHERE p.id = ? AND p.is_gift = 1 "
            "AND (p.is_active = 1 OR i.number IS NOT NULL)"
        )
        self.assertEqual(
            db.execute(sql, ("PAID-4", 4)).fetchone(), (4, 30)
        )
        self.assertEqual(
            db.execute(sql, ("OLD-PAID-4", 4)).fetchone(), (4, 7)
        )
        self.assertIsNone(db.execute(sql, ("PENDING-4", 4)).fetchone())
        self.assertIsNone(db.execute(sql, (None, 4)).fetchone())
        self.assertEqual(
            db.execute(sql, (None, 5)).fetchone(), (5, 30)
        )

    def test_subscription_plan_name_fallback_excludes_gift_plans(self):
        start = SUBSCRIPTIONS.index("async def get_plan_by_name")
        end = SUBSCRIPTIONS.index("async def get_all_plans", start)
        method = SUBSCRIPTIONS[start:end]
        self.assertIn("AND is_active = 1 AND is_gift = 0", method)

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

    def test_successful_payment_db_error_does_not_promise_automatic_retry(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("async def keep_alive", start)
        handler = BOT[start:end]
        self.assertNotIn("سيتم التحقق من الدفع تلقائياً لاحقاً", handler)
        self.assertIn("successful_payment DB verification failed", handler)
        self.assertIn("لا تعاود الدفع", handler)
        self.assertIn("_notify_dev_log", handler)

    def test_subscription_failure_confirms_commit_and_escalates_for_recovery(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("elif data.get('type') == 'gift'", start)
        handler = BOT[start:end]
        self.assertIn("current_invoice = await DB.get_invoice(invoice['number'])", handler)
        self.assertIn("current_invoice.get('provider_payment_id') == payment_id", handler)
        self.assertIn("subscription payment needs manual recovery", handler)
        self.assertIn("لا تعاود الدفع", handler)

    def test_successful_payment_webhook_waits_and_returns_retryable_status(self):
        start = UTILS.index("async def webhook_handler")
        end = UTILS.index("async def _health_handler", start)
        handler = UTILS[start:end]
        self.assertIn("is_successful_payment", handler)
        self.assertIn("await _telegram_app.process_update(update_obj)", handler)
        self.assertIn("_WEBHOOK_RETRYABLE_FAILURES", handler)
        self.assertIn("status=500", handler)
        self.assertIn("status=503", handler)
        self.assertLess(
            handler.index("await _telegram_app.process_update(update_obj)"),
            handler.index("_WEBHOOK_PROCESSED[update_id] = time.monotonic()"),
        )

    def test_error_handler_marks_retryable_payment_updates(self):
        start = UTILS.index("class ErrorHandler:")
        end = UTILS.index("SECURITY_TOGGLE_MAP:", start)
        handler = UTILS[start:end]
        self.assertIn("isinstance(context.error, WebhookRetryableError)", handler)
        self.assertIn("_WEBHOOK_RETRYABLE_FAILURES.add(update.update_id)", handler)
        self.assertIn("update.update_id in _WEBHOOK_INFLIGHT", handler)

    def test_successful_payment_database_failure_raises_retryable_error(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("async def keep_alive", start)
        handler = BOT[start:end]
        self.assertIn(
            "WebhookRetryableError(\n            \"Temporary database failure while validating successful payment\"",
            handler,
        )
        self.assertIn("Subscription payment was not committed", handler)
        self.assertIn("Gift invoice remains pending after successful payment", handler)
        self.assertIn("Temporary database failure while recovering paid invoice", handler)
        self.assertIn("Temporary database failure while recovering already-issued gift", handler)

    def test_webhook_handler_returns_500_when_payment_processing_marks_retry(self):
        import ast
        import asyncio
        import time
        from collections import OrderedDict
        from types import SimpleNamespace

        module = ast.parse(UTILS)
        node = next(
            item for item in module.body
            if isinstance(item, ast.AsyncFunctionDef)
            and item.name == "webhook_handler"
        )
        namespace = {}
        exec(
            compile(ast.Module(body=[node], type_ignores=[]), "<webhook_handler>", "exec"),
            namespace,
        )
        retry_ids = set()
        processed = OrderedDict()
        inflight = {}
        calls = []

        class FakeLogger:
            def error(self, *args, **kwargs):
                pass
            def warning(self, *args, **kwargs):
                pass
            def exception(self, *args, **kwargs):
                pass

        class FakeRequest:
            headers = {}
            content_type = "application/json"
            remote = "127.0.0.1"
            async def json(self):
                return {
                    "update_id": 701,
                    "message": {"successful_payment": {"currency": "XTR"}},
                }

        async def process_update(update):
            calls.append(update.update_id)
            retry_ids.add(update.update_id)

        app = SimpleNamespace(
            bot=object(),
            process_update=process_update,
        )
        namespace.update({
            "CONFIG": SimpleNamespace(WEBHOOK_SECRET=None),
            "_telegram_app": app,
            "Update": SimpleNamespace(
                de_json=lambda data, bot: SimpleNamespace(update_id=data["update_id"])
            ),
            "_WEBHOOK_PROCESSED": processed,
            "_WEBHOOK_INFLIGHT": inflight,
            "_WEBHOOK_RETRYABLE_FAILURES": retry_ids,
            "asyncio": asyncio,
            "_WEBHOOK_PROCESSED_MAX": 2000,
            "_WEBHOOK_PROCESSED_TTL": 180.0,
            "_webhook_lock": asyncio.Lock(),
            "time": time,
            "logger": FakeLogger(),
            "web": SimpleNamespace(
                Response=lambda status, text: SimpleNamespace(status=status, text=text)
            ),
            "_NON_RETRYABLE_WEBHOOK_ERRORS": set(),
        })
        response = asyncio.run(namespace["webhook_handler"](FakeRequest()))
        self.assertEqual(response.status, 500)
        self.assertNotIn(701, processed)
        self.assertEqual(calls, [701])
        self.assertNotIn(701, inflight)

    def test_payment_retry_survives_user_notification_failure(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("async def keep_alive", start)
        handler = BOT[start:end]
        validation = handler[
            handler.index('if err == "db_error":'):
            handler.index("if invoice is None or plan is None:")
        ]
        self.assertIn(
            "Could not notify user about temporary payment verification failure",
            validation,
        )
        self.assertIn(
            "raise _utils_module.WebhookRetryableError(",
            validation,
        )
        subscription = handler[
            handler.index("if data.get('type') == 'subscription':"):
            handler.index("elif data.get('type') == 'gift':")
        ]
        self.assertIn(
            "Could not notify user about failed subscription activation",
            subscription,
        )
        self.assertIn(
            "raise _utils_module.WebhookRetryableError(",
            subscription,
        )

    def test_webhook_startup_preserves_pending_telegram_updates(self):
        self.assertIn("delete_webhook(drop_pending_updates=False)", BOT)
        self.assertIn("drop_pending_updates=False,", BOT)
        self.assertNotIn("drop_pending_updates=True", BOT)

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


if __name__ == "__main__":
    unittest.main()
