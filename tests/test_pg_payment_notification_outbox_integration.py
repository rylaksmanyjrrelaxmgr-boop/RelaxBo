"""Live PostgreSQL integration tests for payment notification outbox.

Runs only against the isolated PostgreSQL service configured by CI. The test
creates and drops only the payment outbox table and minimal migration fixtures.
"""
import asyncio
import os
import unittest
from urllib.parse import urlparse

try:
    import asyncpg
except ImportError:  # pragma: no cover - CI installs the driver
    asyncpg = None


class _SingleConnectionPool:
    def __init__(self, connection):
        self.connection = connection

    async def acquire(self):
        return self.connection

    async def release(self, connection):
        return None


_DSN = os.getenv("RELAXBO_TEST_DATABASE_URL", "").strip()
_SCHEMA = "relaxbo_ci_payment_notification_outbox"


@unittest.skipUnless(asyncpg is not None and _DSN,
                     "requires isolated PostgreSQL CI service")
class PostgreSQLPaymentOutboxIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        os.environ["DATABASE_URL"] = _DSN
        import database as database_module

        if not database_module.USE_POSTGRES:
            self.fail("database module did not select PostgreSQL")

        self.database_module = database_module
        self.original_migrations = database_module._MIGRATIONS_TYPES
        database_module._MIGRATIONS_TYPES = {
            "invoices": [("duration_days", "INTEGER")],
            "gift_codes": [
                ("invoice_number", "TEXT"),
                ("duration_days", "INTEGER"),
            ],
        }

        self.conn = await asyncpg.connect(_DSN)
        await self.conn.execute(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE')
        await self.conn.execute(f'CREATE SCHEMA "{_SCHEMA}"')
        await self.conn.execute(f'SET search_path TO "{_SCHEMA}"')
        await self.conn.execute("""
            CREATE TABLE invoices (
                number TEXT PRIMARY KEY,
                plan_id BIGINT NOT NULL,
                duration_days_snapshot INTEGER
            )
        """)
        await self.conn.execute("""
            CREATE TABLE gift_codes (
                id BIGSERIAL PRIMARY KEY,
                code TEXT NOT NULL UNIQUE,
                plan_id BIGINT,
                creator_id BIGINT,
                created_at TIMESTAMP,
                invoice_number TEXT
            )
        """)
        await self.conn.execute("""
            CREATE TABLE plans (
                id BIGINT PRIMARY KEY,
                duration_days INTEGER
            )
        """)
        # Current schema migration verifies these moderation columns too.
        await self.conn.execute("""
            CREATE TABLE user_violations (
                user_id BIGINT NOT NULL,
                chat_id BIGINT NOT NULL,
                counter_version BIGINT NOT NULL DEFAULT 0,
                penalty_cycle_claimed BIGINT,
                PRIMARY KEY (user_id, chat_id)
            )
        """)

        self.db = database_module.Database()

        async def skip_text_hash(conn):
            return False

        async def skip_bigint_ids(conn):
            return 0

        async def skip_delete_penalty_type(conn):
            return False

        self.db._ensure_text_hash_column = skip_text_hash
        self.db._ensure_bigint_ids = skip_bigint_ids
        self.db._migrate_delete_penalty_type = skip_delete_penalty_type

        await self.db._migrate_schema(self.conn)
        # A second run verifies the outbox table and due index migration are
        # idempotent on an already-initialized PostgreSQL database.
        await self.db._migrate_schema(self.conn)

        self.db._pool = _SingleConnectionPool(self.conn)
        self.db._initialized = True

    async def asyncTearDown(self):
        if getattr(self, "conn", None) is not None:
            try:
                await self.conn.execute(
                    f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE'
                )
            finally:
                await self.conn.close()
        if getattr(self, "db", None) is not None:
            self.db._initialized = False
            self.db._pool = None
        if getattr(self, "database_module", None) is not None:
            self.database_module._MIGRATIONS_TYPES = self.original_migrations

    async def _outbox_row(self, event_key):
        return await self.conn.fetchrow(
            """
            SELECT event_key, user_id, message, status, attempts,
                   claim_token, locked_until, last_error
            FROM payment_notification_outbox
            WHERE event_key = $1
            """,
            event_key,
        )

    async def test_postgres_migration_and_notification_lifecycle(self):
        table = await self.conn.fetchval(
            "SELECT to_regclass('payment_notification_outbox')"
        )
        self.assertEqual(table, "payment_notification_outbox")
        index = await self.conn.fetchval(
            """
            SELECT EXISTS (
                SELECT 1 FROM pg_indexes
                WHERE schemaname = $1
                  AND tablename = 'payment_notification_outbox'
                  AND indexname = 'idx_payment_notification_outbox_due'
            )
            """,
            _SCHEMA,
        )
        self.assertTrue(index)

        self.assertTrue(await self.db.enqueue_payment_notification(
            "pg:sent-once", 8001, "payment confirmed", "HTML"
        ))
        self.assertFalse(await self.db.enqueue_payment_notification(
            "pg:sent-once", 8001, "duplicate payload", "HTML"
        ))
        row = await self._outbox_row("pg:sent-once")
        self.assertEqual(row["message"], "payment confirmed")
        self.assertEqual(row["status"], "pending")

        claimed = await self.db.claim_payment_notification()
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed["event_key"], "pg:sent-once")
        self.assertEqual(claimed["status"], "processing")
        self.assertIsNotNone(claimed["claim_token"])
        # The live lease prevents another worker from claiming the same row.
        self.assertIsNone(await self.db.claim_payment_notification())

        self.assertFalse(await self.db.mark_payment_notification_sent(
            claimed["id"], "wrong-claim-token"
        ))
        self.assertTrue(await self.db.mark_payment_notification_sent(
            claimed["id"], claimed["claim_token"]
        ))
        sent = await self._outbox_row("pg:sent-once")
        self.assertEqual(sent["status"], "sent")
        self.assertEqual(sent["message"], "")
        self.assertIsNone(sent["claim_token"])

    async def test_postgres_two_workers_cannot_claim_the_same_notification(self):
        self.assertTrue(await self.db.enqueue_payment_notification(
            "pg:claim-race", 8005, "one worker only"
        ))

        pool_a = await asyncpg.create_pool(
            _DSN, min_size=1, max_size=1,
            server_settings={"search_path": _SCHEMA},
        )
        pool_b = await asyncpg.create_pool(
            _DSN, min_size=1, max_size=1,
            server_settings={"search_path": _SCHEMA},
        )
        db_a = self.database_module.Database()
        db_b = self.database_module.Database()
        db_a._pool = pool_a
        db_b._pool = pool_b
        db_a._initialized = True
        db_b._initialized = True
        try:
            results = await asyncio.gather(
                db_a.claim_payment_notification(),
                db_b.claim_payment_notification(),
            )
            claimed = [row for row in results if row is not None]
            self.assertEqual(len(claimed), 1)
            self.assertEqual(claimed[0]["event_key"], "pg:claim-race")
            persisted = await self._outbox_row("pg:claim-race")
            self.assertEqual(persisted["status"], "processing")
            self.assertEqual(persisted["attempts"], 1)
            self.assertEqual(persisted["claim_token"], claimed[0]["claim_token"])
        finally:
            db_a._initialized = False
            db_b._initialized = False
            await pool_a.close()
            await pool_b.close()

    async def test_postgres_lease_renewal_and_expiry_fencing(self):
        self.assertTrue(await self.db.enqueue_payment_notification(
            "pg:lease-heartbeat", 8004, "long-running send"
        ))
        claimed = await self.db.claim_payment_notification(lease_seconds=30)
        self.assertIsNotNone(claimed)
        original = await self.conn.fetchval(
            "SELECT locked_until FROM payment_notification_outbox WHERE id = $1",
            claimed["id"],
        )

        self.assertTrue(await self.db.renew_payment_notification_lease(
            claimed["id"], claimed["claim_token"], lease_seconds=300
        ))
        renewed = await self.conn.fetchval(
            "SELECT locked_until FROM payment_notification_outbox WHERE id = $1",
            claimed["id"],
        )
        self.assertGreater(renewed, original)
        self.assertIsNone(await self.db.claim_payment_notification())

        # An expired owner cannot revive its lease, even before another worker
        # claims the row. A new claim token fences the former owner afterwards.
        await self.conn.execute(
            """
            UPDATE payment_notification_outbox
            SET locked_until = CURRENT_TIMESTAMP - INTERVAL '1 second'
            WHERE id = $1
            """,
            claimed["id"],
        )
        self.assertFalse(await self.db.renew_payment_notification_lease(
            claimed["id"], claimed["claim_token"], lease_seconds=300
        ))
        # An expired owner cannot acknowledge or reschedule before a new
        # worker has reclaimed the row.
        self.assertFalse(await self.db.mark_payment_notification_sent(
            claimed["id"], claimed["claim_token"]
        ))
        self.assertFalse(await self.db.retry_payment_notification(
            claimed["id"], claimed["claim_token"], 1,
            "stale worker must not retry", max_attempts=20,
        ))
        reclaimed = await self.db.claim_payment_notification()
        self.assertIsNotNone(reclaimed)
        self.assertEqual(reclaimed["attempts"], claimed["attempts"] + 1)
        self.assertNotEqual(reclaimed["claim_token"], claimed["claim_token"])
        self.assertFalse(await self.db.renew_payment_notification_lease(
            claimed["id"], claimed["claim_token"], lease_seconds=300
        ))
        self.assertTrue(await self.db.renew_payment_notification_lease(
            reclaimed["id"], reclaimed["claim_token"], lease_seconds=300
        ))

    async def test_postgres_retry_and_dead_letter_transitions(self):
        self.assertTrue(await self.db.enqueue_payment_notification(
            "pg:retry", 8002, "retry me"
        ))
        claimed = await self.db.claim_payment_notification()
        self.assertEqual(claimed["event_key"], "pg:retry")

        self.assertTrue(await self.db.retry_payment_notification(
            claimed["id"], claimed["claim_token"], 1,
            "temporary Telegram failure", max_attempts=20,
        ))
        pending = await self._outbox_row("pg:retry")
        self.assertEqual(pending["status"], "pending")
        self.assertEqual(pending["attempts"], 1)
        self.assertIsNone(pending["claim_token"])
        self.assertEqual(pending["last_error"], "temporary Telegram failure")

        # Advance the due time in the isolated test database instead of
        # sleeping through the production exponential-backoff interval.
        await self.conn.execute(
            """
            UPDATE payment_notification_outbox
            SET next_attempt_at = CURRENT_TIMESTAMP
            WHERE event_key = $1
            """,
            "pg:retry",
        )
        claimed_again = await self.db.claim_payment_notification()
        self.assertEqual(claimed_again["event_key"], "pg:retry")
        self.assertTrue(await self.db.retry_payment_notification(
            claimed_again["id"], claimed_again["claim_token"], 20,
            "retry budget exhausted", max_attempts=20,
        ))
        dead = await self._outbox_row("pg:retry")
        self.assertEqual(dead["status"], "dead")
        self.assertEqual(dead["attempts"], 2)
        self.assertIsNone(dead["claim_token"])
        self.assertIsNone(await self.db.claim_payment_notification())

    async def test_postgres_outbox_enqueue_rolls_back_with_parent_transaction(self):
        with self.assertRaisesRegex(RuntimeError, "force rollback"):
            async with self.db.transaction() as conn:
                await self.db._enqueue_payment_notification_with_conn(
                    conn, "pg:rolled-back", 8003, "must not persist", "HTML"
                )
                raise RuntimeError("force rollback")

        count = await self.conn.fetchval(
            "SELECT COUNT(*) FROM payment_notification_outbox "
            "WHERE event_key = $1",
            "pg:rolled-back",
        )
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
