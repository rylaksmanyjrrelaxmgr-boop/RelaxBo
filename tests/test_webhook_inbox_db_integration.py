"""Live PostgreSQL/MySQL integration tests for durable webhook inbox storage.

These tests use only dedicated CI databases and are skipped unless their
explicit test URLs are configured. They never use the application's DB URL.
"""
import asyncio
import os
import secrets
import unittest
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import webhook_inbox


class _PostgresInboxDB:
    def __init__(self, pool):
        self.pool = pool

    @asynccontextmanager
    async def connection(self):
        async with self.pool.acquire() as conn:
            yield conn

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                yield conn

    async def _execute_with_conn(self, conn, query, *params):
        query = query.replace("INSERT OR IGNORE", "INSERT", 1)
        if query.lstrip().upper().startswith("INSERT "):
            query += " ON CONFLICT DO NOTHING"
        index = 0
        while "?" in query:
            index += 1
            query = query.replace("?", "$" + str(index), 1)
        result = await conn.execute(query, *params)
        try:
            return int(result.rsplit(" ", 1)[1])
        except (ValueError, IndexError):
            return 0

    async def _fetchone_with_conn(self, conn, query, *params):
        index = 0
        while "?" in query:
            index += 1
            query = query.replace("?", "$" + str(index), 1)
        row = await conn.fetchrow(query, *params)
        return dict(row) if row else None


class _MySQLInboxDB:
    def __init__(self, pool, cursor_class):
        self.pool = pool
        self.cursor_class = cursor_class

    @asynccontextmanager
    async def connection(self):
        async with self.pool.acquire() as conn:
            yield conn

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as conn:
            await conn.begin()
            try:
                yield conn
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def _execute_with_conn(self, conn, query, *params):
        query = query.replace("INSERT OR IGNORE", "INSERT IGNORE", 1)
        query = query.replace("?", "%s")
        async with conn.cursor(self.cursor_class) as cursor:
            await cursor.execute(query, params)
            return cursor.rowcount

    async def _fetchone_with_conn(self, conn, query, *params):
        query = query.replace("?", "%s")
        async with conn.cursor(self.cursor_class) as cursor:
            await cursor.execute(query, params)
            row = await cursor.fetchone()
            return dict(row) if row else None

    async def _index_exists(self, conn, table, index):
        async with conn.cursor() as cursor:
            await cursor.execute(
                "SELECT 1 FROM information_schema.statistics "
                "WHERE table_schema = DATABASE() AND table_name = %s "
                "AND index_name = %s LIMIT 1",
                (table, index),
            )
            return await cursor.fetchone() is not None


class WebhookInboxDatabaseIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def _exercise_backend(self, db, db_type):
        await webhook_inbox.ensure_webhook_inbox_table(db, db_type)
        update_id = secrets.randbelow(8_000_000_000_000_000) + 1_000_000_000_000_000
        retry_id = update_id + 1
        payload = {"update_id": update_id, "message": {"text": "integration"}}
        load_ids = []
        try:
            self.assertTrue(await webhook_inbox.enqueue_update(db, update_id, payload))
            self.assertFalse(await webhook_inbox.enqueue_update(db, update_id, payload))

            # Two independent transactions race for the same ready row.
            claims = await asyncio.gather(
                webhook_inbox.claim_next_update(db, lease_seconds=2),
                webhook_inbox.claim_next_update(db, lease_seconds=2),
            )
            acquired = [claim for claim in claims if claim is not None]
            self.assertEqual(len(acquired), 1, "one update must have exactly one owner")
            first = acquired[0]

            self.assertIsNone(await webhook_inbox.claim_next_update(db))
            reclaimed = await webhook_inbox.claim_next_update(
                db, now=first["locked_until"] + 1, lease_seconds=30
            )
            self.assertIsNotNone(reclaimed)
            self.assertNotEqual(first["lock_token"], reclaimed["lock_token"])
            self.assertFalse(
                await webhook_inbox.complete_update(
                    db, update_id, first["lock_token"]
                ),
                "an expired worker must not complete a reclaimed update",
            )
            self.assertTrue(
                await webhook_inbox.complete_update(
                    db, update_id, reclaimed["lock_token"]
                )
            )
            self.assertIsNone(await webhook_inbox.claim_next_update(db))

            # Exercise retry scheduling and terminal parking on this backend.
            self.assertTrue(
                await webhook_inbox.enqueue_update(
                    db, retry_id, {"update_id": retry_id, "message": {"text": "retry"}},
                    now=900.0,
                )
            )
            retry_first = await webhook_inbox.claim_next_update(
                db, now=900.0, lease_seconds=30
            )
            self.assertIsNotNone(retry_first)
            self.assertEqual(retry_first["update_id"], retry_id)
            self.assertTrue(
                await webhook_inbox.retry_update(
                    db, retry_id, retry_first["lock_token"], "temporary failure",
                    attempts=1, max_attempts=2, delay_seconds=10, now=1000.0,
                )
            )
            self.assertIsNone(await webhook_inbox.claim_next_update(db, now=1009.0))
            retry_second = await webhook_inbox.claim_next_update(db, now=1011.0)
            self.assertIsNotNone(retry_second)
            self.assertEqual(retry_second["attempts"], 2)
            self.assertTrue(
                await webhook_inbox.retry_update(
                    db, retry_id, retry_second["lock_token"], "terminal failure",
                    attempts=2, max_attempts=2, delay_seconds=10, now=1012.0,
                )
            )
            self.assertIsNone(await webhook_inbox.claim_next_update(db, now=9999.0))
            async with db.connection() as conn:
                failed = await db._fetchone_with_conn(
                    conn,
                    "SELECT status, last_error FROM telegram_update_inbox WHERE update_id = ?",
                    retry_id,
                )
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["last_error"], "terminal failure")

            # Queue-load regression: multiple consumers drain a prefilled queue.
            load_ids = [update_id + 100 + i for i in range(64)]
            inserted = await asyncio.gather(*[
                webhook_inbox.enqueue_update(
                    db, item_id,
                    {"update_id": item_id, "message": {"text": "load"}},
                )
                for item_id in load_ids
            ])
            self.assertTrue(all(inserted), "all load updates must be persisted")
            claimed_ids = []
            deadline = asyncio.get_running_loop().time() + 15.0

            async def consume_load():
                while len(claimed_ids) < len(load_ids):
                    claim = await webhook_inbox.claim_next_update(
                        db, lease_seconds=30
                    )
                    if claim is None:
                        if asyncio.get_running_loop().time() >= deadline:
                            raise AssertionError("queue did not drain under concurrent load")
                        await asyncio.sleep(0.005)
                        continue
                    claimed_ids.append(claim["update_id"])
                    self.assertTrue(await webhook_inbox.complete_update(
                        db, claim["update_id"], claim["lock_token"]
                    ))

            await asyncio.gather(*(consume_load() for _ in range(8)))
            self.assertEqual(sorted(claimed_ids), sorted(load_ids))
        finally:
            async with db.transaction() as conn:
                await db._execute_with_conn(
                    conn,
                    "DELETE FROM telegram_update_inbox WHERE update_id = ?",
                    update_id,
                )
                await db._execute_with_conn(
                    conn,
                    "DELETE FROM telegram_update_inbox WHERE update_id = ?",
                    retry_id,
                )
                for item_id in load_ids:
                    await db._execute_with_conn(
                        conn,
                        "DELETE FROM telegram_update_inbox WHERE update_id = ?",
                        item_id,
                    )

    async def test_postgres_atomic_claim_and_lease_fencing(self):
        url = os.getenv("RELAXBO_TEST_DATABASE_URL")
        if not url:
            self.skipTest("RELAXBO_TEST_DATABASE_URL is not configured")
        import asyncpg

        pool = await asyncpg.create_pool(dsn=url, min_size=1, max_size=4)
        try:
            await self._exercise_backend(_PostgresInboxDB(pool), "postgres")
        finally:
            await pool.close()

    async def test_mysql_atomic_claim_and_lease_fencing(self):
        url = os.getenv("RELAXBO_TEST_MYSQL_URL")
        if not url:
            self.skipTest("RELAXBO_TEST_MYSQL_URL is not configured")
        import asyncmy
        from asyncmy.cursors import DictCursor

        parsed = urlparse(url)
        pool = await asyncmy.create_pool(
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 3306,
            user=parsed.username,
            password=parsed.password,
            db=(parsed.path or "/").lstrip("/"),
            minsize=1,
            maxsize=4,
            autocommit=True,
        )
        try:
            await self._exercise_backend(_MySQLInboxDB(pool, DictCursor), "mysql")
        finally:
            pool.close()
            await pool.wait_closed()


if __name__ == "__main__":
    unittest.main()
