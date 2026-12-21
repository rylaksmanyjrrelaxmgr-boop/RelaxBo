"""Live integration coverage for the atomic moderation counter.

Only runs against the explicitly isolated CI database URLs. The MySQL CI
service database is dedicated to this workflow; PostgreSQL uses a private
per-test schema. Never point these variables at production.
"""
import asyncio
import os
import unittest
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from urllib.parse import unquote, urlparse

from database_groups import GroupsMixin


class _TimeUtils:
    @staticmethod
    def utc_now():
        # Match database.TimeUtils.utc_now(): naive UTC for SQL adapters.
        return datetime.utcnow()


class _PostgresCounterDB(GroupsMixin):
    USE_POSTGRES = True
    USE_MYSQL = False

    def __init__(self, pool):
        self.pool = pool
        self.TimeUtils = _TimeUtils

    def _get_penalty_lock(self, user_id, chat_id):
        # Let the database row lock provide cross-connection serialization.
        return None

    def _prepare_query(self, query):
        index = 0
        while "?" in query:
            index += 1
            query = query.replace("?", f"${index}", 1)
        return query

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                yield conn

    async def _execute_with_conn(self, conn, query, *params):
        await conn.execute(query, *params)

    async def _fetchval_with_conn(self, conn, query, *params, default=None):
        value = await conn.fetchval(query, *params)
        return value if value is not None else default

    async def execute(self, query, params=()):
        async with self.pool.acquire() as conn:
            result = await conn.execute(self._prepare_query(query), *params)
        return int(result.rsplit(" ", 1)[-1])


class _MySQLCounterDB(GroupsMixin):
    USE_POSTGRES = False
    USE_MYSQL = True

    def __init__(self, pool):
        self.pool = pool
        self.TimeUtils = _TimeUtils

    def _get_penalty_lock(self, user_id, chat_id):
        return None

    def _prepare_query(self, query):
        return query.replace("?", "%s")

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
        async with conn.cursor() as cursor:
            await cursor.execute(query.replace("?", "%s"), params)

    async def _fetchval_with_conn(self, conn, query, *params, default=None):
        async with conn.cursor() as cursor:
            await cursor.execute(query.replace("?", "%s"), params)
            row = await cursor.fetchone()
            return row[0] if row else default

    async def execute(self, query, params=()):
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(query.replace("?", "%s"), params)
                changed = cursor.rowcount
            await conn.commit()
        return changed


class AtomicViolationCounterPostgresIntegrationTests(
    unittest.IsolatedAsyncioTestCase
):
    async def asyncSetUp(self):
        dsn = os.getenv("RELAXBO_TEST_DATABASE_URL")
        if not dsn:
            self.skipTest("requires isolated PostgreSQL CI service")

        import asyncpg

        self.schema = "counter_test_" + uuid.uuid4().hex
        admin = await asyncpg.connect(dsn)
        try:
            await admin.execute(f'CREATE SCHEMA "{self.schema}"')
        finally:
            await admin.close()

        self.pool = await asyncpg.create_pool(
            dsn=dsn,
            min_size=1,
            max_size=20,
            server_settings={"search_path": self.schema},
        )
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE user_violations (
                    user_id BIGINT NOT NULL,
                    chat_id BIGINT NOT NULL,
                    violation_count INTEGER DEFAULT 0,
                    last_violation_time TIMESTAMP WITHOUT TIME ZONE,
                    penalty_claimed INTEGER DEFAULT 0,
                    penalty_claimed_threshold INTEGER DEFAULT 0,
                    penalty_claim_token VARCHAR(64),
                    PRIMARY KEY (user_id, chat_id)
                )
                """
            )
        self.db = _PostgresCounterDB(self.pool)

    async def asyncTearDown(self):
        if getattr(self, "pool", None):
            await self.pool.close()
        dsn = os.getenv("RELAXBO_TEST_DATABASE_URL")
        if dsn and getattr(self, "schema", None):
            import asyncpg
            admin = await asyncpg.connect(dsn)
            try:
                await admin.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
            finally:
                await admin.close()

    async def _assert_counter_contract(self):
        self.assertEqual(await self.db.increment_violation_count(101, -101), 1)
        self.assertEqual(await self.db.increment_violation_count(101, -101), 2)
        self.assertEqual(await self.db.increment_violation_count(101, -101), 3)

        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO user_violations "
                "(user_id, chat_id, violation_count, last_violation_time) "
                "VALUES ($1, $2, $3, $4)",
                102, -102, 9, datetime.utcnow() - timedelta(hours=25),
            )
        self.assertEqual(await self.db.increment_violation_count(102, -102), 1)

        results = await asyncio.gather(*[
            self.db.increment_violation_count(103, -103) for _ in range(20)
        ])
        self.assertEqual(sorted(results), list(range(1, 21)))
        async with self.pool.acquire() as conn:
            stored = await conn.fetchval(
                "SELECT violation_count FROM user_violations "
                "WHERE user_id = $1 AND chat_id = $2", 103, -103,
            )
        self.assertEqual(stored, 20)

    async def test_postgres_counter_sequence_reset_and_concurrency(self):
        await self._assert_counter_contract()
        for _ in range(3):
            await self.db.increment_violation_count(104, -104)
        claims = await asyncio.gather(*[
            self.db.claim_violation_penalty(104, -104, 3)
            for _ in range(8)
        ])
        tokens = [token for token in claims if token]
        self.assertEqual(len(tokens), 1)
        await self.db.increment_violation_count(104, -104)
        self.assertTrue(
            await self.db.finish_violation_penalty(
                104, -104, claim_token=tokens[0], success=True
            )
        )
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT violation_count, penalty_claimed "
                "FROM user_violations WHERE user_id = $1 AND chat_id = $2",
                104, -104,
            )
        self.assertEqual((row["violation_count"], row["penalty_claimed"]), (1, 0))


class AtomicViolationCounterMySQLIntegrationTests(
    unittest.IsolatedAsyncioTestCase
):
    async def asyncSetUp(self):
        dsn = os.getenv("RELAXBO_TEST_MYSQL_URL")
        if not dsn:
            self.skipTest("requires isolated MySQL CI service")

        import asyncmy

        parsed = urlparse(dsn)
        self.pool = await asyncmy.create_pool(
            host=parsed.hostname or "127.0.0.1",
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            db=(parsed.path or "/").lstrip("/"),
            minsize=1,
            maxsize=20,
            autocommit=False,
            charset="utf8mb4",
        )
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                # The workflow's MySQL database is disposable and dedicated
                # to CI; this test owns this table for its entire process.
                await cursor.execute("DROP TABLE IF EXISTS user_violations")
                await cursor.execute(
                    """
                    CREATE TABLE user_violations (
                        user_id BIGINT NOT NULL,
                        chat_id BIGINT NOT NULL,
                        violation_count INT DEFAULT 0,
                        last_violation_time DATETIME NULL,
                        penalty_claimed INT DEFAULT 0,
                        penalty_claimed_threshold INT DEFAULT 0,
                        penalty_claim_token VARCHAR(64) NULL,
                        PRIMARY KEY (user_id, chat_id)
                    ) ENGINE=InnoDB
                    """
                )
            await conn.commit()
        self.db = _MySQLCounterDB(self.pool)

    async def asyncTearDown(self):
        if getattr(self, "pool", None):
            async with self.pool.acquire() as conn:
                async with conn.cursor() as cursor:
                    await cursor.execute("DROP TABLE IF EXISTS user_violations")
                await conn.commit()
            self.pool.close()
            await self.pool.wait_closed()

    async def test_mysql_counter_sequence_reset_and_concurrency(self):
        self.assertEqual(await self.db.increment_violation_count(201, -201), 1)
        self.assertEqual(await self.db.increment_violation_count(201, -201), 2)
        self.assertEqual(await self.db.increment_violation_count(201, -201), 3)

        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "INSERT INTO user_violations "
                    "(user_id, chat_id, violation_count, last_violation_time) "
                    "VALUES (%s, %s, %s, %s)",
                    (202, -202, 9, datetime.utcnow() - timedelta(hours=25)),
                )
            await conn.commit()
        self.assertEqual(await self.db.increment_violation_count(202, -202), 1)

        results = await asyncio.gather(*[
            self.db.increment_violation_count(203, -203) for _ in range(20)
        ])
        self.assertEqual(sorted(results), list(range(1, 21)))
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "SELECT violation_count FROM user_violations "
                    "WHERE user_id = %s AND chat_id = %s", (203, -203),
                )
                row = await cursor.fetchone()
        self.assertEqual(row[0], 20)

        for _ in range(3):
            await self.db.increment_violation_count(204, -204)
        claims = await asyncio.gather(*[
            self.db.claim_violation_penalty(204, -204, 3)
            for _ in range(8)
        ])
        tokens = [token for token in claims if token]
        self.assertEqual(len(tokens), 1)
        await self.db.increment_violation_count(204, -204)
        self.assertTrue(
            await self.db.finish_violation_penalty(
                204, -204, claim_token=tokens[0], success=True
            )
        )
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "SELECT violation_count, penalty_claimed "
                    "FROM user_violations WHERE user_id = %s AND chat_id = %s",
                    (204, -204),
                )
                row = await cursor.fetchone()
        self.assertEqual((row[0], row[1]), (1, 0))


if __name__ == "__main__":
    unittest.main()
