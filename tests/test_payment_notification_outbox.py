import asyncio
import sqlite3
import unittest
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest import mock

def _utils_module():
    module = ModuleType("utils")

    async def safe_send(*args, **kwargs):
        return None

    module.safe_send = safe_send
    return module


# The CI test job intentionally installs only database drivers. Keep this
# worker-focused suite independent from the full Telegram runtime dependency
# graph imported by utils.py.
with mock.patch.dict(sys.modules, {"utils": _utils_module()}):
    import payment_notification_outbox as outbox


ROOT = Path(__file__).resolve().parents[1]
DATABASE = (ROOT / "database.py").read_text(encoding="utf-8")
SUBSCRIPTIONS = (ROOT / "database_subscriptions.py").read_text(encoding="utf-8")
BOT = (ROOT / "bot.py").read_text(encoding="utf-8")
WORKER = (ROOT / "payment_notification_outbox.py").read_text(encoding="utf-8")
UTILS = (ROOT / "utils.py").read_text(encoding="utf-8")


def _config_module(config):
    module = ModuleType("config")
    module.CONFIG = config
    return module


class PaymentNotificationOutboxTests(unittest.TestCase):
    def test_bootstrap_hash_is_bumped_for_new_outbox_migration(self):
        self.assertIn("BOOTSTRAP_DATA_VERSION = 9", DATABASE)
        migration = DATABASE[
            DATABASE.index("async def _migrate_schema"):
            DATABASE.index("def _get_secondary_indexes", DATABASE.index("async def _migrate_schema"))
        ]
        self.assertIn("CREATE TABLE IF NOT EXISTS payment_notification_outbox", migration)
        self.assertIn("idx_payment_notification_outbox_due", migration)
        self.assertIn('if not await _table_exists(conn, "payment_notification_outbox")', migration)

    def test_success_notifications_are_enqueued_inside_payment_transactions(self):
        gift = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def mark_gift_invoice_paid_and_create_code"):
            SUBSCRIPTIONS.index("async def get_invoice")
        ]
        subscription = SUBSCRIPTIONS[
            SUBSCRIPTIONS.index("async def activate_subscription_with_payment"):
            SUBSCRIPTIONS.index("# إنشاء كود هدية", SUBSCRIPTIONS.index("async def activate_subscription_with_payment"))
        ]
        self.assertIn("async with self.transaction() as conn:", gift)
        self.assertIn("await self._enqueue_payment_notification_with_conn(", gift)
        self.assertIn('f"gift:{invoice_number}"', gift)
        self.assertIn("async with self.transaction() as conn:", subscription)
        self.assertIn("await self._enqueue_payment_notification_with_conn(", subscription)
        self.assertIn('f"subscription:{invoice_number}"', subscription)

    def test_queue_claim_and_delivery_use_lease_and_retry(self):
        self.assertIn("claim_token", SUBSCRIPTIONS)
        self.assertIn("locked_until", SUBSCRIPTIONS)
        self.assertIn("status = 'processing'", SUBSCRIPTIONS)
        self.assertIn('status = "dead"', SUBSCRIPTIONS)
        self.assertIn("safe_send(", WORKER)
        self.assertIn("if sent is None:", WORKER)
        self.assertIn("retry_payment_notification(", WORKER)
        self.assertIn("mark_payment_notification_sent(", WORKER)
        self.assertIn("renew_payment_notification_lease(", SUBSCRIPTIONS)
        self.assertIn("_send_with_lease_heartbeat(", WORKER)

    def test_dead_letters_alert_configured_operators_only_after_terminal_transition(self):
        self.assertIn("def _payment_notification_admin_ids():", WORKER)
        self.assertIn('getattr(CONFIG, "PRIMARY_OWNER_ID", 0)', WORKER)
        self.assertIn('getattr(CONFIG, "DEVELOPER_IDS", ())', WORKER)
        self.assertIn("html.escape(str(error)[:500])", WORKER)
        self.assertIn(
            "if retry_scheduled and attempt >= _MAX_ATTEMPTS:",
            WORKER,
        )
        self.assertIn(
            "await _alert_payment_notification_dead_letter(",
            WORKER,
        )


    def test_dead_letter_alert_sends_escaped_message_to_unique_operators(self):
        config = SimpleNamespace(
            PRIMARY_OWNER_ID=101,
            DEVELOPER_IDS=(202, "101", 303, 0, "invalid", -5),
        )
        safe_send = mock.AsyncMock(return_value=object())
        with mock.patch.dict(sys.modules, {"config": _config_module(config)}), \
             mock.patch.object(outbox, "safe_send", safe_send):
            asyncio.run(
                outbox._alert_payment_notification_dead_letter(
                    mock.sentinel.bot, 77, 909, 20, "<failure & details>",
                )
            )

        self.assertEqual(
            [call.args[1] for call in safe_send.await_args_list],
            [101, 202, 303],
        )
        for call in safe_send.await_args_list:
            self.assertEqual(call.args[0], mock.sentinel.bot)
            self.assertEqual(call.kwargs, {"parse_mode": "HTML"})
            self.assertIn("&lt;failure &amp; details&gt;", call.args[2])

    def test_dead_letter_alert_continues_after_send_failure_and_handles_no_recipients(self):
        config = SimpleNamespace(
            PRIMARY_OWNER_ID=101,
            DEVELOPER_IDS=(202, 303),
        )
        safe_send = mock.AsyncMock(
            side_effect=[RuntimeError("blocked"), None, object()]
        )
        with mock.patch.dict(sys.modules, {"config": _config_module(config)}), \
             mock.patch.object(outbox, "safe_send", safe_send):
            asyncio.run(
                outbox._alert_payment_notification_dead_letter(
                    mock.sentinel.bot, 78, 910, 20, "delivery failed",
                )
            )
        self.assertEqual(safe_send.await_count, 3)

        empty_config = SimpleNamespace(
            PRIMARY_OWNER_ID=0,
            DEVELOPER_IDS=(),
        )
        safe_send.reset_mock()
        with mock.patch.dict(sys.modules, {"config": _config_module(empty_config)}), \
             mock.patch.object(outbox, "safe_send", safe_send):
            asyncio.run(
                outbox._alert_payment_notification_dead_letter(
                    mock.sentinel.bot, 79, 911, 20, "delivery failed",
                )
            )
        safe_send.assert_not_awaited()


    def test_worker_alerts_only_after_database_confirms_dead_transition(self):
        async def run_case(retry_scheduled):
            database = SimpleNamespace(
                claim_payment_notification=mock.AsyncMock(
                    side_effect=[
                        {
                            "id": 88,
                            "claim_token": "claim-88",
                            "user_id": 912,
                            "message": "payment confirmed",
                            "parse_mode": None,
                            "attempts": 19,
                        },
                        None,
                    ]
                ),
                retry_payment_notification=mock.AsyncMock(
                    return_value=retry_scheduled
                ),
                mark_payment_notification_sent=mock.AsyncMock(
                    return_value=True
                ),
            )
            alert = mock.AsyncMock()
            sleep = mock.AsyncMock(side_effect=asyncio.CancelledError)
            with mock.patch.object(outbox, "DB", database), \
                 mock.patch.object(outbox, "_send_with_lease_heartbeat", mock.AsyncMock(return_value=None)), \
                 mock.patch.object(outbox, "_alert_payment_notification_dead_letter", alert), \
                 mock.patch.object(outbox.asyncio, "sleep", sleep):
                with self.assertRaises(asyncio.CancelledError):
                    await outbox.payment_notification_outbox_loop(mock.sentinel.bot)
            database.retry_payment_notification.assert_awaited_once_with(
                88, "claim-88", 20, "safe_send returned None",
                max_attempts=outbox._MAX_ATTEMPTS,
            )
            return alert

        confirmed_alert = asyncio.run(run_case(True))
        confirmed_alert.assert_awaited_once_with(
            mock.sentinel.bot, 88, 912, 20, "safe_send returned None",
        )

        stale_claim_alert = asyncio.run(run_case(False))
        stale_claim_alert.assert_not_awaited()

    def test_alert_exception_is_not_misreported_as_retry_schedule_failure(self):
        async def run_case():
            database = SimpleNamespace(
                claim_payment_notification=mock.AsyncMock(
                    side_effect=[
                        {
                            "id": 89,
                            "claim_token": "claim-89",
                            "user_id": 913,
                            "message": "payment confirmed",
                            "parse_mode": None,
                            "attempts": 19,
                        },
                        None,
                    ]
                ),
                retry_payment_notification=mock.AsyncMock(return_value=True),
                mark_payment_notification_sent=mock.AsyncMock(return_value=True),
            )
            alert = mock.AsyncMock(side_effect=RuntimeError("config unavailable"))
            sleep = mock.AsyncMock(side_effect=asyncio.CancelledError)
            with (
                mock.patch.object(outbox, "DB", database),
                mock.patch.object(outbox, "_send_with_lease_heartbeat", mock.AsyncMock(return_value=None)),
                mock.patch.object(outbox, "_alert_payment_notification_dead_letter", alert),
                mock.patch.object(outbox.asyncio, "sleep", sleep),
                self.assertLogs(outbox.logger, level="ERROR") as captured,
            ):
                with self.assertRaises(asyncio.CancelledError):
                    await outbox.payment_notification_outbox_loop(mock.sentinel.bot)

            database.retry_payment_notification.assert_awaited_once()
            alert.assert_awaited_once()
            logs = "\n".join(captured.output)
            self.assertIn("Could not alert operators for payment notification dead-letter", logs)
            self.assertNotIn("Could not schedule payment notification retry", logs)

        asyncio.run(run_case())

    def test_payment_handler_no_longer_sends_success_inline(self):
        start = BOT.index("async def successful_payment")
        end = BOT.index("async def keep_alive", start)
        handler = BOT[start:end]
        self.assertIn("payment_notification_outbox_loop", BOT)
        self.assertIn("DB.enqueue_payment_notification(", handler)
        self.assertNotIn('await safe_send(context.bot, user_id, f"✅ تم تفعيل اشتراك', handler)
        self.assertNotIn('await safe_send(\n                context.bot, user_id,\n                f"🎉 كود الهدية:', handler)

    def test_cleanup_prunes_only_sent_notifications_older_than_90_days(self):
        self.assertIn(
            '"DELETE FROM payment_notification_outbox "',
            UTILS,
        )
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

    def test_sqlite_outbox_is_transactional_and_deduplicated(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("""
            CREATE TABLE payment_notification_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                parse_mode TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                locked_until TEXT,
                claim_token TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                sent_at TEXT
            )
        """)
        db.execute("BEGIN")
        db.execute(
            "INSERT OR IGNORE INTO payment_notification_outbox "
            "(event_key,user_id,message) VALUES (?,?,?)",
            ("subscription:inv-1", 123, "paid"),
        )
        db.rollback()
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM payment_notification_outbox").fetchone()[0],
            0,
        )

        db.execute(
            "INSERT OR IGNORE INTO payment_notification_outbox "
            "(event_key,user_id,message) VALUES (?,?,?)",
            ("subscription:inv-1", 123, "paid"),
        )
        db.execute(
            "INSERT OR IGNORE INTO payment_notification_outbox "
            "(event_key,user_id,message) VALUES (?,?,?)",
            ("subscription:inv-1", 123, "duplicate"),
        )
        row = db.execute(
            "SELECT user_id,message,status FROM payment_notification_outbox "
            "WHERE event_key=?",
            ("subscription:inv-1",),
        ).fetchone()
        self.assertEqual(row, (123, "paid", "pending"))
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM payment_notification_outbox").fetchone()[0],
            1,
        )


if __name__ == "__main__":
    unittest.main()
