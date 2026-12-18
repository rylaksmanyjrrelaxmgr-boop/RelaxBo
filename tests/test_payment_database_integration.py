import sqlite3
import unittest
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
                amount INTEGER NOT NULL DEFAULT 0,
                currency TEXT DEFAULT 'XTR',
                status TEXT NOT NULL,
                provider TEXT DEFAULT 'xtr',
                created_at TEXT,
                provider_payment_id TEXT,
                paid_at TEXT,
                duration_days INTEGER
            );
            CREATE TABLE gift_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE NOT NULL,
                plan_id INTEGER NOT NULL,
                creator_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                invoice_number TEXT UNIQUE,
                duration_days INTEGER,
                used_by INTEGER,
                used_at TEXT
            );
            CREATE TABLE plans (
                id INTEGER PRIMARY KEY,
                is_active INTEGER NOT NULL,
                duration_days INTEGER NOT NULL,
                name TEXT DEFAULT 'Gift plan',
                description TEXT DEFAULT '',
                price INTEGER DEFAULT 0,
                is_gift INTEGER DEFAULT 1
            );
            CREATE TABLE subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                plan_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                provider TEXT NOT NULL,
                payment_id TEXT NOT NULL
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
            (user_id, plan_id, expires_at.isoformat(), provider, ""),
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

    async def test_real_gift_method_claims_invoice_once_and_recovers_code(self):
        self.db.conn.execute(
            """
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('GIFT-1', 10, 3, 'pending', 17)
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
        self.assertEqual(
            self.db.conn.execute(
                "SELECT COUNT(*) FROM gift_codes WHERE invoice_number=?",
                ("GIFT-1",),
            ).fetchone()[0],
            1,
        )
        self.assertEqual(
            self.db.conn.execute(
                "SELECT duration_days FROM gift_codes WHERE invoice_number=?",
                ("GIFT-1",),
            ).fetchone()[0],
            17,
        )

    async def test_real_gift_method_rolls_back_payment_when_code_insert_fails(self):
        self.db.conn.execute(
            """
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('GIFT-2', 11, 3, 'pending', 17)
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
            INSERT INTO invoices(number, user_id, plan_id, status)
            VALUES ('SUB-1', 12, 3, 'pending');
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

    async def test_real_subscription_claim_rejects_plan_changed_after_read(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days) VALUES (3, 1, 30);
            INSERT INTO invoices(number, user_id, plan_id, status)
            VALUES ('SUB-PLAN-RACE', 16, 3, 'pending');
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

    async def test_invoice_creation_preserves_duration_after_plan_edit(self):
        self.db.conn.execute(
            "INSERT INTO plans(id, is_active, duration_days) VALUES (30, 1, 30)"
        )
        self.db.conn.commit()
        invoice_number = await self.db.create_invoice(30, 30, 500)
        self.assertTrue(invoice_number)
        self.db.conn.execute("UPDATE plans SET duration_days=90 WHERE id=30")
        snapshot = self.db.conn.execute(
            "SELECT duration_days FROM invoices WHERE number=?",
            (invoice_number,),
        ).fetchone()[0]
        self.assertEqual(snapshot, 30)

    async def test_subscription_payment_uses_invoice_snapshot_after_plan_edit(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days) VALUES (31, 1, 30);
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('SUB-SNAPSHOT', 31, 31, 'pending', 30);
            UPDATE plans SET duration_days=90, is_active=0 WHERE id=31;
            """
        )
        result = await self.db.activate_subscription_with_payment(
            user_id=31, invoice_number="SUB-SNAPSHOT",
            payment_id="charge-snapshot", plan_id=31,
        )
        self.assertTrue(result)
        expires_at = self.db.conn.execute(
            "SELECT expires_at FROM subscriptions WHERE user_id=31"
        ).fetchone()[0]
        from datetime import datetime
        remaining = datetime.fromisoformat(expires_at) - datetime.utcnow()
        self.assertGreater(remaining.total_seconds(), 29 * 86400)
        self.assertLess(remaining.total_seconds(), 31 * 86400)

    async def test_gift_redemption_uses_code_snapshot_after_plan_edit(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days, name, is_gift)
            VALUES (32, 0, 90, 'Gift', 1);
            INSERT INTO gift_codes(code, plan_id, creator_id, created_at, duration_days)
            VALUES ('GIFT-SNAPSHOT', 32, 999, '2026-12-18', 17);
            """
        )
        self.db.conn.commit()
        result = await self.db.redeem_gift_code(33, "GIFT-SNAPSHOT")
        self.assertEqual(result, (True, 17))

    async def test_invoice_plan_lookup_allows_disabled_plans_without_reopening_sales(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days, is_gift)
            VALUES (40, 0, 30, 0);
            INSERT INTO plans(id, is_active, duration_days, is_gift)
            VALUES (41, 0, 20, 1);
            """
        )
        self.db.conn.commit()

        subscription_plan = await self.db.get_plan_for_invoice(40)
        gift_plan = await self.db.get_gift_plan_for_invoice(41)

        self.assertEqual(subscription_plan["id"], 40)
        self.assertEqual(gift_plan["id"], 41)
        # New purchase listings must still hide inactive plans after this lookup.
        self.assertIsNone(await self.db.get_gift_plan(41))

    async def test_manual_gift_code_snapshots_plan_duration(self):
        self.db.conn.execute(
            "INSERT INTO plans(id, is_active, duration_days) VALUES (34, 1, 25)"
        )
        self.db.conn.commit()
        code = await self.db.create_gift_code(34, 900)
        self.assertTrue(code)
        self.db.conn.execute("UPDATE plans SET duration_days=80 WHERE id=34")
        snapshot = self.db.conn.execute(
            "SELECT duration_days FROM gift_codes WHERE code=?", (code,)
        ).fetchone()[0]
        self.assertEqual(snapshot, 25)

    async def test_legacy_gift_invoice_falls_back_to_plan_duration(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days) VALUES (35, 1, 40);
            INSERT INTO invoices(number, user_id, plan_id, status, duration_days)
            VALUES ('GIFT-LEGACY-INVOICE', 35, 35, 'pending', NULL);
            """
        )
        self.db.conn.commit()
        code = await self.db.mark_gift_invoice_paid_and_create_code(
            "GIFT-LEGACY-INVOICE", 35, "legacy-charge", 35,
        )
        self.assertTrue(code)
        duration = self.db.conn.execute(
            "SELECT duration_days FROM gift_codes WHERE invoice_number=?",
            ("GIFT-LEGACY-INVOICE",),
        ).fetchone()[0]
        self.assertEqual(duration, 40)

    async def test_legacy_gift_code_redemption_falls_back_to_plan_duration(self):
        self.db.conn.executescript(
            """
            INSERT INTO plans(id, is_active, duration_days, name, is_gift)
            VALUES (36, 1, 55, 'Legacy gift', 1);
            INSERT INTO gift_codes(
                code, plan_id, creator_id, created_at, duration_days
            ) VALUES ('GIFT-LEGACY-CODE', 36, 999, '2026-12-18', NULL);
            """
        )
        self.db.conn.commit()
        result = await self.db.redeem_gift_code(37, "GIFT-LEGACY-CODE")
        self.assertEqual(result, (True, 55))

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
