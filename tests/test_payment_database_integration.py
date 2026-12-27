import sqlite3
import unittest
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from database_subscriptions import SubscriptionMixin


class SQLiteSubscriptionHarness(SubscriptionMixin):
    """Run the real SubscriptionMixin methods against an isolated SQLite DB."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            """
            CREATE TABLE invoices (
                number TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                plan_id INTEGER NOT NULL,
                amount INTEGER,
                currency TEXT DEFAULT 'XTR',
                status TEXT NOT NULL,
                provider TEXT DEFAULT 'xtr',
                provider_payment_id TEXT,
                paid_at TEXT,
                created_at TEXT,
                duration_days INTEGER
            );
            CREATE TABLE invoice_requests (
                request_id TEXT PRIMARY KEY,
                invoice_number TEXT NOT NULL UNIQUE,
                created_at TEXT
            );
            CREATE TABLE invoice_checkout_claims (
                invoice_number TEXT PRIMARY KEY,
                query_id TEXT NOT NULL,
                claimed_at TEXT NOT NULL
            );
            CREATE TABLE gift_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                plan_id INTEGER NOT NULL,
                creator_id INTEGER NOT NULL,
                used_by INTEGER,
                used_at TEXT,
                created_at TEXT NOT NULL,
                invoice_number TEXT UNIQUE,
                duration_days INTEGER
            );
            CREATE TABLE plans (
                id INTEGER PRIMARY KEY,
                name TEXT,
                description TEXT,
                price INTEGER,
                is_active INTEGER NOT NULL,
                duration_days INTEGER NOT NULL,
                is_gift INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                plan_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                payment_id TEXT NOT NULL
            );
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
            );
            """
        )
        self._locks = {}

    def close(self):
        self.conn.close()

    @asynccontextmanager
    async def transaction(self):
        self.conn.execute("BEGIN")
        try:
            yield self.conn
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise

    async def _execute_with_conn(self, conn, query, *params):
        cursor = conn.execute(query, params)
        return cursor.rowcount

    async def _fetchone_with_conn(self, conn, query, *params):
        row = conn.execute(query, params).fetchone()
        return dict(row) if row else None

    async def execute(self, query, params=()):
        cursor = self.conn.execute(query, params)
        self.conn.commit()
        return cursor.rowcount

    async def fetchone(self, query, params=()):
        row = self.conn.execute(query, params).fetchone()
        return dict(row) if row else None

    async def _get_user_lock(self, user_id):
        return self._locks.setdefault(user_id, __import__("asyncio").Lock())

    async def _get_current_end(self, conn, user_id):
        return None

    async def _insert_subscription_full(
        self, conn, user_id, plan_id, expires_at, provider, payment_id
    ):
        conn.execute(
            """
            INSERT INTO subscriptions
                (user_id, plan_id, expires_at, provider, payment_id)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, plan_id, expires_at.isoformat(), provider, payment_id),
        )

    async def _insert_subscription_simple(
        self, conn, user_id, plan_id, expires_at, provider
    ):
        conn.execute(
            "INSERT INTO subscriptions "
            "(user_id, plan_id, expires_at, provider, payment_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (user_id, plan_id, expires_at.isoformat(), provider, "gift"),
        )

    async def _refresh_user_subscription_end(self, conn, user_id):
        return None


class PaymentDatabaseIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = SQLiteSubscriptionHarness()
        self.addCleanup(self.db.close)
        self.cache_patch = patch(
            "database_subscriptions.user_cache.invalidate",
            new_callable=AsyncMock,
        )
        self.cache_patch.start()
        self.addCleanup(self.cache_patch.stop)

    async def test_create_invoice_reuses_same_invoice_and_term_snapshot(self):
        self.db.conn.execute(
            "INSERT INTO plans(id, is_active, duration_days) VALUES (3, 1, 30)"
        )
        self.db.conn.commit()
        first = await self.db.create_invoice(
            user_id=21, plan_id=3, amount=100,
            request_id="telegram:90001", duration_days=30,
        )
        self.db.conn.execute(
            "UPDATE plans SET duration_days=90 WHERE id=3"
        )
        self.db.conn.commit()
        second = await self.db.create_invoice(
            user_id=21, plan_id=3, amount=100,
            request_id="telegram:90001", duration_days=90,
        )

        self.assertTrue(first)
        self.assertEqual(second, first)
        self.assertEqual(
            self.db.conn.execute(
                "SELECT COUNT(*) FROM invoices WHERE user_id=21"
            ).fetchone()[0],
            1,
        )
        snapshot = self.db.conn.execute(
            "SELECT duration_days FROM invoices WHERE number=?",
            (first,),
        ).fetchone()
        self.assertEqual(snapshot[0], 30)
        recovered = await self.db.get_invoice_by_request_id(
            "telegram:90001", 21
        )
        self.assertEqual(recovered["number"], first)
        self.assertEqual(recovered["duration_days"], 30)
        self.assertEqual(
            self.db.conn.execute(
                "SELECT COUNT(*) FROM invoice_requests "
                "WHERE request_id='telegram:90001'"
            ).fetchone()[0],
            1,
        )

    async def test_create_invoice_database_error_is_propagated_for_durable_retry(self):
        class FailingInvoiceInsertDB(SQLiteSubscriptionHarness):
            async def _execute_with_conn(self, conn, query, *params):
                if query.startswith("INSERT INTO invoices"):
                    raise RuntimeError("temporary invoice database outage")
                return await super()._execute_with_conn(conn, query, *params)

        db = FailingInvoiceInsertDB()
        self.addCleanup(db.close)

        with self.assertRaisesRegex(
            RuntimeError, "temporary invoice database outage"
        ):
            await db.create_invoice(
                user_id=22, plan_id=3, amount=100,
                request_id="telegram:invoice-db-outage",
                duration_days=30,
            )

        self.assertEqual(
            db.conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0], 0
        )
        self.assertEqual(
            db.conn.execute("SELECT COUNT(*) FROM invoice_requests").fetchone()[0], 0
        )

    async def test_pre_checkout_claim_is_idempotent_and_expires_automatically(self):
        self.db.conn.execute(
            """
            INSERT INTO invoices(number, user_id, plan_id, status)
            VALUES ('PRE-1', 31, 3, 'pending')
            """
        )
        self.db.conn.commit()

        self.assertTrue(
            await self.db.claim_invoice_pre_checkout("PRE-1", "query-1")
        )
        self.assertTrue(
            await self.db.claim_invoice_pre_checkout("PRE-1", "query-1")
        )
        self.assertFalse(
            await self.db.claim_invoice_pre_checkout("PRE-1", "query-2")
        )

        self.db.conn.execute(
            "UPDATE invoice_checkout_claims "
            "SET claimed_at='2000-01-01 00:00:00' WHERE invoice_number='PRE-1'"
        )
        self.db.conn.commit()
        self.assertTrue(
            await self.db.claim_invoice_pre_checkout("PRE-1", "query-2")
        )

        self.db.conn.execute(
            "UPDATE invoices SET status='paid' WHERE number='PRE-1'"
        )
        self.db.conn.commit()
        self.assertFalse(
            await self.db.claim_invoice_pre_checkout("PRE-1", "query-3")
        )

    async def test_real_gift_method_claims_invoice_once_and_recovers_code(self):
        self.db.conn.execute(
            """
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('GIFT-1', 10, 3, 'pending', 30)
            """
        )
        self.db.conn.commit()

        first = await self.db.mark_gift_invoice_paid_and_create_code(
            invoice_number="GIFT-1",
            user_id=10,
            payment_id="charge-gift-1",
            plan_id=3,
        )
        second = await self.db.mark_gift_invoice_paid_and_create_code(
            invoice_number="GIFT-1",
            user_id=10,
            payment_id="charge-gift-1",
            plan_id=3,
        )

        self.assertTrue(first)
        self.assertIsNone(second)
        self.assertEqual(
            await self.db.get_gift_code_for_invoice("GIFT-1"), first
        )
        row = self.db.conn.execute(
            "SELECT status, provider_payment_id FROM invoices WHERE number=?",
            ("GIFT-1",),
        ).fetchone()
        self.assertEqual(tuple(row), ("paid", "charge-gift-1"))
        gift_row = self.db.conn.execute(
            "SELECT duration_days FROM gift_codes WHERE invoice_number=?",
            ("GIFT-1",),
        ).fetchone()
        self.assertEqual(gift_row[0], 30)
        notice = self.db.conn.execute(
            "SELECT user_id, message, parse_mode, status "
            "FROM payment_notification_outbox WHERE event_key=?",
            ("gift:GIFT-1",),
        ).fetchone()
        self.assertEqual(notice[0], 10)
        self.assertIn(first, notice[1])
        self.assertEqual(tuple(notice[2:]), ("HTML", "pending"))
        self.assertEqual(
            self.db.conn.execute(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number=?",
                ("GIFT-1",),
            ).fetchone()[0],
            1,
        )

    async def test_real_gift_method_rolls_back_payment_when_code_insert_fails(self):
        self.db.conn.execute(
            """
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('GIFT-2', 11, 3, 'pending', 30)
            """
        )
        self.db.conn.execute(
            """
            CREATE TRIGGER reject_gift_insert
            BEFORE INSERT ON gift_codes
            BEGIN
                SELECT RAISE(ABORT, 'simulated gift insert failure');
            END;
            """
        )
        self.db.conn.commit()

        result = await self.db.mark_gift_invoice_paid_and_create_code(
            invoice_number="GIFT-2",
            user_id=11,
            payment_id="charge-gift-2",
            plan_id=3,
        )

        self.assertIsNone(result)
        row = self.db.conn.execute(
            "SELECT status, provider_payment_id FROM invoices WHERE number=?",
            ("GIFT-2",),
        ).fetchone()
        self.assertEqual(tuple(row), ("pending", None))
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM gift_codes").fetchone()[0],
            0,
        )
        self.assertEqual(
            self.db.conn.execute(
                "SELECT COUNT(*) FROM payment_notification_outbox"
            ).fetchone()[0],
            0,
        )

    async def test_real_gift_method_rejects_plan_mismatch(self):
        self.db.conn.execute(
            """
            INSERT INTO invoices(number, user_id, plan_id, status)
            VALUES ('GIFT-PLAN-MISMATCH', 15, 4, 'pending')
            """
        )
        self.db.conn.commit()

        result = await self.db.mark_gift_invoice_paid_and_create_code(
            invoice_number="GIFT-PLAN-MISMATCH",
            user_id=15,
            payment_id="charge-gift-mismatch",
            plan_id=3,
        )

        self.assertIsNone(result)
        self.assertEqual(
            self.db.conn.execute(
                "SELECT status FROM invoices WHERE number='GIFT-PLAN-MISMATCH'"
            ).fetchone()[0],
            "pending",
        )
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM gift_codes").fetchone()[0],
            0,
        )

    async def test_real_subscription_method_activates_only_once(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days) VALUES (3, 1, 30);
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('SUB-1', 12, 3, 'pending', 30);
            """
        )

        first = await self.db.activate_subscription_with_payment(
            user_id=12,
            invoice_number="SUB-1",
            payment_id="charge-sub-1",
            plan_id=3,
        )
        second = await self.db.activate_subscription_with_payment(
            user_id=12,
            invoice_number="SUB-1",
            payment_id="charge-sub-1",
            plan_id=3,
        )

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(
            self.db.conn.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE user_id=12"
            ).fetchone()[0],
            1,
        )
        row = self.db.conn.execute(
            "SELECT status, provider_payment_id FROM invoices WHERE number=?",
            ("SUB-1",),
        ).fetchone()
        self.assertEqual(tuple(row), ("paid", "charge-sub-1"))
        notice = self.db.conn.execute(
            "SELECT user_id, message, status FROM payment_notification_outbox "
            "WHERE event_key=?",
            ("subscription:SUB-1",),
        ).fetchone()
        self.assertEqual(notice[0], 12)
        self.assertIn("تم تفعيل اشتراك", notice[1])
        self.assertEqual(notice[2], "pending")

    async def test_real_subscription_claim_rejects_plan_changed_after_read(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days) VALUES (3, 1, 30);
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('SUB-PLAN-RACE', 16, 3, 'pending', 30);
            """
        )
        original_fetch = self.db._fetchone_with_conn

        async def change_invoice_plan_after_read(conn, query, *params):
            row = await original_fetch(conn, query, *params)
            if "FROM invoices" in query:
                conn.execute(
                    "UPDATE invoices SET plan_id=4 WHERE number='SUB-PLAN-RACE'"
                )
            return row

        self.db._fetchone_with_conn = change_invoice_plan_after_read
        result = await self.db.activate_subscription_with_payment(
            user_id=16,
            invoice_number="SUB-PLAN-RACE",
            payment_id="charge-sub-race",
            plan_id=3,
        )

        self.assertFalse(result)
        row = self.db.conn.execute(
            "SELECT status, plan_id FROM invoices WHERE number='SUB-PLAN-RACE'"
        ).fetchone()
        self.assertEqual(tuple(row), ("pending", 4))
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0],
            0,
        )

    async def test_real_subscription_method_rejects_plan_mismatch(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days) VALUES (3, 1, 30);
            INSERT INTO invoices(number, user_id, plan_id, status)
            VALUES ('SUB-2', 13, 4, 'pending');
            """
        )

        result = await self.db.activate_subscription_with_payment(
            user_id=13,
            invoice_number="SUB-2",
            payment_id="charge-sub-2",
            plan_id=3,
        )

        self.assertFalse(result)
        self.assertEqual(
            self.db.conn.execute(
                "SELECT status FROM invoices WHERE number='SUB-2'"
            ).fetchone()[0],
            "pending",
        )
        self.assertEqual(
            self.db.conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0],
            0,
        )

    async def test_existing_invoice_keeps_duration_after_plan_disabled_and_changed(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days, is_gift)
            VALUES (30, 0, 90, 0);
            INSERT INTO invoices(
                number, user_id, plan_id, status, duration_days
            ) VALUES ('SUB-SNAPSHOT', 300, 30, 'pending', 30);
            """
        )

        started = datetime.now(timezone.utc)
        result = await self.db.activate_subscription_with_payment(
            user_id=300,
            invoice_number="SUB-SNAPSHOT",
            payment_id="charge-snapshot",
            plan_id=30,
        )

        self.assertTrue(result)
        row = self.db.conn.execute(
            "SELECT expires_at FROM subscriptions WHERE user_id=300"
        ).fetchone()
        expires_at = datetime.fromisoformat(row[0])
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        remaining = (expires_at - started).total_seconds() / 86400
        self.assertGreater(remaining, 29.9)
        self.assertLess(remaining, 30.1)

    async def test_gift_code_keeps_duration_after_plan_disabled_and_changed(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days, is_gift)
            VALUES (31, 0, 90, 1);
            INSERT INTO gift_codes(
                code, plan_id, creator_id, created_at, duration_days
            ) VALUES ('GIFT-SNAPSHOT', 31, 900, '2026-01-01', 30);
            """
        )

        started = datetime.now(timezone.utc)
        success, days = await self.db.redeem_gift_code(301, "GIFT-SNAPSHOT")

        self.assertTrue(success)
        self.assertEqual(days, 30)
        row = self.db.conn.execute(
            "SELECT expires_at FROM subscriptions WHERE user_id=301"
        ).fetchone()
        expires_at = datetime.fromisoformat(row[0])
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        remaining = (expires_at - started).total_seconds() / 86400
        self.assertGreater(remaining, 29.9)
        self.assertLess(remaining, 30.1)

    async def test_real_mark_invoice_paid_is_idempotent(self):
        self.db.conn.execute(
            """
            INSERT INTO invoices(number, user_id, plan_id, status)
            VALUES ('INV-1', 14, 3, 'pending')
            """
        )
        self.db.conn.commit()

        first = await self.db.mark_invoice_paid("INV-1", "charge-1")
        second = await self.db.mark_invoice_paid("INV-1", "charge-1")

        self.assertTrue(first)
        self.assertFalse(second)


if __name__ == "__main__":
    unittest.main()
