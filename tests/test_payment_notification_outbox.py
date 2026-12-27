"""Regression checks for the durable payment notification outbox."""

import sqlite3
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DATABASE = (ROOT / "database.py").read_text(encoding="utf-8")
SUBSCRIPTIONS = (ROOT / "database_subscriptions.py").read_text(encoding="utf-8")
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
WORKER = (ROOT / "payment_notification_outbox.py").read_text(encoding="utf-8")
UTILS = (ROOT / "utils.py").read_text(encoding="utf-8")


class PaymentNotificationOutboxTests(unittest.TestCase):
    def test_additive_migration_creates_outbox_for_all_database_engines(self):
        self.assertIn("BOOTSTRAP_DATA_VERSION = 9", DATABASE)
        migration = DATABASE[
            DATABASE.index("async def _migrate_schema"):
            DATABASE.index("def _get_secondary_indexes")
        ]
        self.assertEqual(
            migration.count("CREATE TABLE IF NOT EXISTS payment_notification_outbox"),
            3,
        )
        self.assertIn("idx_payment_notification_outbox_due", migration)
        self.assertIn(
            'if not await _table_exists(conn, "payment_notification_outbox")',
            migration,
        )

    def test_successful_entitlements_enqueue_in_the_same_transaction(self):
        gift_start = SUBSCRIPTIONS.index(
            "async def mark_gift_invoice_paid_and_create_code"
        )
        gift_end = SUBSCRIPTIONS.index("async def get_invoice", gift_start)
        gift = SUBSCRIPTIONS[gift_start:gift_end]

        subscription_start = SUBSCRIPTIONS.index(
            "async def activate_subscription_with_payment"
        )
        subscription_end = SUBSCRIPTIONS.index(
            "# إنشاء كود هدية", subscription_start
        )
        subscription = SUBSCRIPTIONS[subscription_start:subscription_end]

        self.assertIn("async with self.transaction() as conn:", gift)
        self.assertIn("await self._enqueue_payment_notification_with_conn(", gift)
        self.assertIn('f"gift:{invoice_number}"', gift)
        self.assertIn("async with self.transaction() as conn:", subscription)
        self.assertIn("await self._enqueue_payment_notification_with_conn(", subscription)
        self.assertIn('f"subscription:{invoice_number}"', subscription)

    def test_expired_leases_cannot_be_renewed_acknowledged_or_retried(self):
        renew_start = SUBSCRIPTIONS.index(
            "async def renew_payment_notification_lease"
        )
        renew_end = SUBSCRIPTIONS.index(
            "async def mark_payment_notification_sent", renew_start
        )
        sent_start = renew_end
        retry_start = SUBSCRIPTIONS.index(
            "async def retry_payment_notification", sent_start
        )
        retry_end = SUBSCRIPTIONS.index(
            "async def mark_gift_invoice_paid_and_create_code", retry_start
        )
        self.assertIn("locked_until > {}", SUBSCRIPTIONS[renew_start:renew_end])
        self.assertIn("locked_until > {}", SUBSCRIPTIONS[sent_start:retry_start])
        self.assertIn("locked_until > {}", SUBSCRIPTIONS[retry_start:retry_end])
        claim_start = SUBSCRIPTIONS.index("async def claim_payment_notification")
        claim_end = SUBSCRIPTIONS.index(
            "async def renew_payment_notification_lease", claim_start
        )
        self.assertIn("attempts = attempts + 1", SUBSCRIPTIONS[claim_start:claim_end])
        self.assertNotIn(
            "attempts = attempts + 1", SUBSCRIPTIONS[retry_start:retry_end]
        )

    def test_worker_is_supervised_and_payment_handler_does_not_send_success_inline(self):
        self.assertIn(
            '("payment_notification_outbox", payment_notification_outbox_loop, (app.bot,))',
            BOT,
        )
        start = BOT.index("async def successful_payment")
        end = BOT.index("async def keep_alive", start)
        handler = BOT[start:end]
        self.assertIn("DB.enqueue_payment_notification(", handler)
        self.assertNotIn(
            'await safe_send(context.bot, user_id, f"✅ تم تفعيل اشتراك',
            handler,
        )
        self.assertIn("from payment_notification_outbox import payment_notification_outbox_loop", BOT)

    def test_cleanup_prunes_only_old_sent_notifications(self):
        self.assertIn(
            '"WHERE status = \'sent\' AND sent_at < ?"',
            UTILS,
        )
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("""
            CREATE TABLE payment_notification_outbox (
                event_key TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                sent_at TEXT
            )
        """)
        db.executemany(
            "INSERT INTO payment_notification_outbox VALUES (?, ?, ?)",
            [
                ("old-sent", "sent", "2026-01-01 00:00:00"),
                ("recent-sent", "sent", "2026-12-01 00:00:00"),
                ("pending", "pending", None),
                ("processing", "processing", None),
                ("dead", "dead", None),
            ],
        )
        db.execute(
            "DELETE FROM payment_notification_outbox "
            "WHERE status = 'sent' AND sent_at < ?",
            ("2026-09-20 00:00:00",),
        )
        remaining = {
            row[0] for row in db.execute(
                "SELECT event_key FROM payment_notification_outbox"
            )
        }
        self.assertEqual(
            remaining, {"recent-sent", "pending", "processing", "dead"}
        )

    def test_event_key_unique_and_transactional_sqlite_behavior(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("""
            CREATE TABLE payment_notification_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
            )
        """)
        db.execute("BEGIN")
        db.execute(
            "INSERT OR IGNORE INTO payment_notification_outbox "
            "(event_key, user_id, message) VALUES (?, ?, ?)",
            ("subscription:inv-1", 123, "paid"),
        )
        db.rollback()
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM payment_notification_outbox").fetchone()[0],
            0,
        )
        db.execute(
            "INSERT OR IGNORE INTO payment_notification_outbox "
            "(event_key, user_id, message) VALUES (?, ?, ?)",
            ("subscription:inv-1", 123, "paid"),
        )
        db.execute(
            "INSERT OR IGNORE INTO payment_notification_outbox "
            "(event_key, user_id, message) VALUES (?, ?, ?)",
            ("subscription:inv-1", 123, "duplicate"),
        )
        row = db.execute(
            "SELECT user_id, message, status FROM payment_notification_outbox "
            "WHERE event_key = ?",
            ("subscription:inv-1",),
        ).fetchone()
        self.assertEqual(row, (123, "paid", "pending"))


if __name__ == "__main__":
    unittest.main()
