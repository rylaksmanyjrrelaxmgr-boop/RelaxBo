"""Live PostgreSQL integration tests for payment notification outbox methods.

Runs only against the isolated PostgreSQL service supplied by CI. The test
uses a dedicated schema and drops only that schema during teardown.
"""
import asyncio
import os
import unittest

try:
    import asyncpg
except ImportError:  # pragma: no cover - configured CI installs asyncpg
    asyncpg = None

try:
    import database as database_module
except Exception:  # pragma: no cover - reported by the test when misconfigured
    database_module = None

_DSN = os.getenv("RELAXBO_TEST_POSTGRES_URL", "").strip()
_SCHEMA = "relaxbo_ci_payment_notification_outbox"


@unittest.skipUnless(
    asyncpg is not None and _DSN and database_module is not None
    and getattr(database_module, "USE_POSTGRES", False),
    "requires isolated PostgreSQL service and DATABASE_URL",
)
class PostgreSQLPaymentNotificationOutboxTests(unittest.TestCase):
    def tearDown(self):
        async def drop_schema():
            conn = await asyncpg.connect(_DSN)
            try:
                await conn.execute(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE')
            finally:
                await conn.close()

        asyncio.run(drop_schema())

    def test_postgres_outbox_enqueue_rollback_claim_retry_and_sent(self):
        async def exercise():
            conn = await asyncpg.connect(_DSN)
            try:
                await conn.execute(f'DROP SCHEMA IF EXISTS "{_SCHEMA}" CASCADE')
                await conn.execute(f'CREATE SCHEMA "{_SCHEMA}"')
                await conn.execute(f'SET search_path TO "{_SCHEMA}"')
                await conn.execute(
                    """
                    CREATE TABLE payment_notification_outbox (
                        id BIGSERIAL PRIMARY KEY,
                        event_key TEXT NOT NULL UNIQUE,
                        user_id BIGINT NOT NULL,
                        message TEXT NOT NULL,
                        parse_mode TEXT,
                        status TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0,
                        next_attempt_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        locked_until TIMESTAMP,
                        claim_token VARCHAR(64),
                        last_error TEXT,
                        created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        sent_at TIMESTAMP
                    )
                    """
                )

                # Use production Database transaction/outbox methods against
                # this isolated connection; no global pool or production DB.
                db = database_module.Database()
                db._initialized = True

                async def get_connection():
                    return conn

                async def return_connection(_conn):
                    return None

                async def destroy_connection(_conn):
                    return None

                db._get_connection = get_connection
                db._return_connection = return_connection
                db._destroy_connection = destroy_connection

                source_path = (
                    __import__("pathlib").Path(__file__).resolve().parents[1]
                    / "database.py"
                )
                source = source_path.read_text(encoding="utf-8")
                migration = source[
                    source.index("async def _migrate_schema"):
                    source.index("def _get_secondary_indexes")
                ]
                self.assertIn(
                    "CREATE TABLE IF NOT EXISTS payment_notification_outbox",
                    migration,
                )
                self.assertIn("idx_payment_notification_outbox_due", migration)

                # An enqueue in a failed payment transaction must roll back.
                with self.assertRaisesRegex(RuntimeError, "force rollback"):
                    async with db.transaction() as tx_conn:
                        await db._enqueue_payment_notification_with_conn(
                            tx_conn, "subscription:rollback", 8101,
                            "payment confirmation",
                        )
                        raise RuntimeError("force rollback")

                rolled_back = await conn.fetchval(
                    "SELECT COUNT(*) FROM payment_notification_outbox "
                    "WHERE event_key = $1",
                    "subscription:rollback",
                )
                self.assertEqual(rolled_back, 0)

                # Event keys are idempotent, including recovery retries.
                first = await db.enqueue_payment_notification(
                    "subscription:paid-1", 8102,
                    "subscription active", "HTML",
                )
                duplicate = await db.enqueue_payment_notification(
                    "subscription:paid-1", 8102, "duplicate text", "HTML"
                )
                self.assertTrue(first)
                self.assertFalse(duplicate)

                row = await conn.fetchrow(
                    "SELECT user_id, message, status "
                    "FROM payment_notification_outbox WHERE event_key = $1",
                    "subscription:paid-1",
                )
                self.assertEqual(
                    dict(row),
                    {
                        "user_id": 8102,
                        "message": "subscription active",
                        "status": "pending",
                    },
                )

                # Race two independent PostgreSQL connections for one row.
                # Exactly one worker must obtain the lease.
                conn2 = await asyncpg.connect(_DSN)
                try:
                    await conn2.execute(f'SET search_path TO "{_SCHEMA}"')
                    # Database is a process-wide singleton. Use a test-only
                    # subclass with its own singleton slot so the two workers
                    # cannot accidentally share one asyncpg connection.
                    class _ConcurrentDatabase(database_module.Database):
                        _instance = None

                    db2 = _ConcurrentDatabase()
                    db2._initialized = True

                    async def get_connection_2():
                        return conn2

                    async def return_connection_2(_conn):
                        return None

                    async def destroy_connection_2(_conn):
                        return None

                    db2._get_connection = get_connection_2
                    db2._return_connection = return_connection_2
                    db2._destroy_connection = destroy_connection_2
                    claims = await asyncio.gather(
                        db.claim_payment_notification(),
                        db2.claim_payment_notification(),
                    )
                finally:
                    await conn2.close()

                successful_claims = [claim for claim in claims if claim]
                self.assertEqual(len(successful_claims), 1)
                claimed = successful_claims[0]
                self.assertEqual(claimed["event_key"], "subscription:paid-1")
                self.assertTrue(claimed["claim_token"])
                self.assertFalse(
                    await db.mark_payment_notification_sent(
                        claimed["id"], "wrong-claim-token"
                    )
                )
                self.assertTrue(
                    await db.retry_payment_notification(
                        claimed["id"], claimed["claim_token"], 1,
                        "simulated Telegram outage",
                    )
                )

                retried = await conn.fetchrow(
                    "SELECT status, attempts, claim_token, last_error "
                    "FROM payment_notification_outbox WHERE id = $1",
                    claimed["id"],
                )
                self.assertEqual(
                    tuple(retried),
                    ("pending", 1, None, "simulated Telegram outage"),
                )

                await conn.execute(
                    "UPDATE payment_notification_outbox "
                    "SET next_attempt_at = CURRENT_TIMESTAMP WHERE id = $1",
                    claimed["id"],
                )
                reclaimed = await db.claim_payment_notification()
                self.assertIsNotNone(reclaimed)
                self.assertEqual(reclaimed["id"], claimed["id"])
                self.assertNotEqual(
                    reclaimed["claim_token"], claimed["claim_token"]
                )
                self.assertTrue(
                    await db.mark_payment_notification_sent(
                        reclaimed["id"], reclaimed["claim_token"]
                    )
                )

                sent = await conn.fetchrow(
                    "SELECT status, attempts, claim_token, locked_until, sent_at "
                    "FROM payment_notification_outbox WHERE id = $1",
                    claimed["id"],
                )
                self.assertEqual(sent["status"], "sent")
                self.assertEqual(sent["attempts"], 1)
                self.assertIsNone(sent["claim_token"])
                self.assertIsNone(sent["locked_until"])
                self.assertIsNotNone(sent["sent_at"])
            finally:
                await conn.close()

        asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
