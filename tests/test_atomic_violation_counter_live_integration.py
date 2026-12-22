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
import database_migrations as database_migrations_module
from database_migrations import MigrationsMixin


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
            status = await conn.execute(self._prepare_query(query), *params)
            return int(status.rsplit(" ", 1)[-1])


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
                affected = cursor.rowcount
            await conn.commit()
            return affected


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
                    counter_version BIGINT DEFAULT 0,
                    penalty_cycle_claimed BIGINT DEFAULT NULL,
                    last_violation_time TIMESTAMP WITHOUT TIME ZONE,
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
        self.assertEqual(
            await self.db.increment_violation_count(
                101, -101, return_generation=True
            ),
            (3, 3),
        )
        self.assertTrue(await self.db.reset_violation_count(
            101, -101, expected_count=3, expected_generation=3
        ))
        self.assertEqual(await self.db.increment_violation_count(101, -101), 1)
        self.assertEqual(await self.db.increment_violation_count(101, -101), 2)
        self.assertEqual(await self.db.increment_violation_count(101, -101), 3)
        stale_reset = await self.db.reset_violation_count(
            101, -101, expected_count=3, expected_generation=3
        )
        self.assertFalse(stale_reset)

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

    async def test_postgres_legacy_counter_with_generation_offset_can_claim(self):
        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO user_violations "
                "(user_id, chat_id, violation_count, counter_version) "
                "VALUES ($1, $2, $3, $4)",
                105, -105, 2, 0,
            )
        snapshot = await self.db.increment_violation_count(
            105, -105, return_generation=True
        )
        self.assertEqual(snapshot, (3, 1))
        self.assertTrue(await self.db.claim_violation_penalty(
            105, -105, expected_count=3,
            expected_generation=1, threshold=3,
        ))

    async def test_postgres_successful_penalty_preserves_late_strikes(self):
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                206, -206, return_generation=True
            )
        self.assertEqual(snapshot, (3, 3))
        self.assertTrue(await self.db.claim_violation_penalty(
            206, -206, expected_count=3, expected_generation=3, threshold=3
        ))
        self.assertEqual(
            await self.db.increment_violation_count(
                206, -206, return_generation=True
            ),
            (4, 4),
        )
        self.assertTrue(await self.db.complete_violation_penalty(
            206, -206, expected_cycle_id=0, threshold=3
        ))
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT violation_count, counter_version, penalty_cycle_claimed, "
                "last_violation_time FROM user_violations "
                "WHERE user_id=$1 AND chat_id=$2",
                206, -206,
            )
        self.assertEqual(tuple(row)[:3], (1, 4, 0))
        self.assertIsNotNone(row["last_violation_time"])

    async def test_postgres_penalty_cycle_claim_is_atomic_and_idempotent(self):
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                104, -104, return_generation=True
            )
        self.assertEqual(snapshot, (3, 3))
        claims = await asyncio.gather(*[
            self.db.claim_violation_penalty(
                104, -104, expected_count=3,
                expected_generation=3, threshold=3,
            ) for _ in range(2)
        ])
        self.assertEqual(sum(claims), 1)
        current = await self.db.increment_violation_count(
            104, -104, return_generation=True
        )
        self.assertEqual(current, (4, 4))
        self.assertFalse(await self.db.claim_violation_penalty(
            104, -104, expected_count=4,
            expected_generation=4, threshold=3,
        ))
        self.assertTrue(await self.db.reset_violation_count(
            104, -104, expected_count=4, expected_generation=4
        ))
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                104, -104, return_generation=True
            )
        self.assertEqual(snapshot, (3, 7))
        self.assertTrue(await self.db.claim_violation_penalty(
            104, -104, expected_count=3,
            expected_generation=7, threshold=3,
        ))


    async def test_postgres_definitive_rejection_releases_claim(self):
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                207, -207, return_generation=True
            )
        self.assertEqual(snapshot, (3, 3))
        self.assertTrue(await self.db.claim_violation_penalty(
            207, -207, expected_count=3, expected_generation=3, threshold=3
        ))
        self.assertEqual(
            await self.db.increment_violation_count(
                207, -207, return_generation=True
            ),
            (4, 4),
        )
        self.assertTrue(await self.db.release_violation_penalty(
            207, -207, expected_cycle_id=0
        ))
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT violation_count, counter_version, penalty_cycle_claimed "
                "FROM user_violations WHERE user_id=$1 AND chat_id=$2",
                207, -207,
            )
        self.assertEqual(tuple(row), (4, 4, None))
        self.assertTrue(await self.db.claim_violation_penalty(
            207, -207, expected_count=4, expected_generation=4, threshold=3
        ))

    async def test_postgres_legacy_counter_schema_migration_preserves_data(self):
        class _MigrationDB(MigrationsMixin):
            pass

        table = "legacy_user_violations"
        async with self.pool.acquire() as conn:
            await conn.execute(
                f"""
                CREATE TABLE "{table}" (
                    user_id BIGINT NOT NULL,
                    chat_id BIGINT NOT NULL,
                    violation_count INTEGER DEFAULT 0,
                    last_violation_time TIMESTAMP WITHOUT TIME ZONE,
                    PRIMARY KEY (user_id, chat_id)
                )
                """
            )
            await conn.execute(
                f'INSERT INTO "{table}" '
                '(user_id, chat_id, violation_count, last_violation_time) '
                "VALUES ($1, $2, $3, $4)",
                71002, -10071002, 2, datetime(2026, 12, 20, 12, 30),
            )

            # Exercise the real PostgreSQL branch of the migration helper,
            # while keeping the override local and restoring it unconditionally.
            previous = database_migrations_module.USE_POSTGRES
            try:
                database_migrations_module.USE_POSTGRES = True
                added = await _MigrationDB()._execute_batch_migrations(
                    conn, table, [
                        ("counter_version", "BIGINT DEFAULT 0"),
                        ("penalty_cycle_claimed", "BIGINT DEFAULT NULL"),
                    ]
                )
                self.assertEqual(added, 2)
                columns = await conn.fetch(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = $1",
                    table,
                )
                column_names = {row["column_name"] for row in columns}
                self.assertIn("counter_version", column_names)
                self.assertIn("penalty_cycle_claimed", column_names)
                row = await conn.fetchrow(
                    f'SELECT violation_count, last_violation_time, counter_version '
                    f'FROM "{table}" WHERE user_id = $1 AND chat_id = $2',
                    71002, -10071002,
                )
                self.assertEqual(row["violation_count"], 2)
                self.assertEqual(row["last_violation_time"], datetime(2026, 12, 20, 12, 30))
                self.assertEqual(row["counter_version"], 0)

                # PostgreSQL ADD COLUMN IF NOT EXISTS must be safe to repeat.
                await _MigrationDB()._execute_batch_migrations(
                    conn, table, [
                        ("counter_version", "BIGINT DEFAULT 0"),
                        ("penalty_cycle_claimed", "BIGINT DEFAULT NULL"),
                    ]
                )
                count = await conn.fetchval(
                    "SELECT COUNT(*) FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = $1 "
                    "AND column_name IN ('counter_version', 'penalty_cycle_claimed')",
                    table,
                )
                self.assertEqual(count, 2)
            finally:
                database_migrations_module.USE_POSTGRES = previous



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
                        counter_version BIGINT DEFAULT 0,
                        penalty_cycle_claimed BIGINT DEFAULT NULL,
                        last_violation_time DATETIME NULL,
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

    async def test_mysql_legacy_counter_with_generation_offset_can_claim(self):
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "INSERT INTO user_violations "
                    "(user_id, chat_id, violation_count, counter_version) "
                    "VALUES (%s, %s, %s, %s)",
                    (205, -205, 2, 0),
                )
            await conn.commit()
        snapshot = await self.db.increment_violation_count(
            205, -205, return_generation=True
        )
        self.assertEqual(snapshot, (3, 1))
        self.assertTrue(await self.db.claim_violation_penalty(
            205, -205, expected_count=3,
            expected_generation=1, threshold=3,
        ))

    async def test_mysql_successful_penalty_preserves_late_strikes(self):
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                206, -206, return_generation=True
            )
        self.assertEqual(snapshot, (3, 3))
        self.assertTrue(await self.db.claim_violation_penalty(
            206, -206, expected_count=3, expected_generation=3, threshold=3
        ))
        self.assertEqual(
            await self.db.increment_violation_count(
                206, -206, return_generation=True
            ),
            (4, 4),
        )
        self.assertTrue(await self.db.complete_violation_penalty(
            206, -206, expected_cycle_id=0, threshold=3
        ))
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "SELECT violation_count, counter_version, penalty_cycle_claimed, "
                    "last_violation_time FROM user_violations "
                    "WHERE user_id=%s AND chat_id=%s",
                    (206, -206),
                )
                row = await cursor.fetchone()
        self.assertEqual(tuple(row)[:3], (1, 4, 0))
        self.assertIsNotNone(row[3])

    async def test_mysql_penalty_cycle_claim_is_atomic_and_idempotent(self):
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                204, -204, return_generation=True
            )
        self.assertEqual(snapshot, (3, 3))
        claims = await asyncio.gather(*[
            self.db.claim_violation_penalty(
                204, -204, expected_count=3,
                expected_generation=3, threshold=3,
            ) for _ in range(2)
        ])
        self.assertEqual(sum(claims), 1)
        current = await self.db.increment_violation_count(
            204, -204, return_generation=True
        )
        self.assertEqual(current, (4, 4))
        self.assertFalse(await self.db.claim_violation_penalty(
            204, -204, expected_count=4,
            expected_generation=4, threshold=3,
        ))
        self.assertTrue(await self.db.reset_violation_count(
            204, -204, expected_count=4, expected_generation=4
        ))
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                204, -204, return_generation=True
            )
        self.assertEqual(snapshot, (3, 7))
        self.assertTrue(await self.db.claim_violation_penalty(
            204, -204, expected_count=3,
            expected_generation=7, threshold=3,
        ))

    async def test_mysql_definitive_rejection_releases_claim(self):
        for _ in range(3):
            snapshot = await self.db.increment_violation_count(
                207, -207, return_generation=True
            )
        self.assertEqual(snapshot, (3, 3))
        self.assertTrue(await self.db.claim_violation_penalty(
            207, -207, expected_count=3, expected_generation=3, threshold=3
        ))
        self.assertEqual(
            await self.db.increment_violation_count(
                207, -207, return_generation=True
            ),
            (4, 4),
        )
        self.assertTrue(await self.db.release_violation_penalty(
            207, -207, expected_cycle_id=0
        ))
        async with self.pool.acquire() as conn:
            async with conn.cursor() as cursor:
                await cursor.execute(
                    "SELECT violation_count, counter_version, penalty_cycle_claimed "
                    "FROM user_violations WHERE user_id=%s AND chat_id=%s",
                    (207, -207),
                )
                row = await cursor.fetchone()
        self.assertEqual(tuple(row), (4, 4, None))
        self.assertTrue(await self.db.claim_violation_penalty(
            207, -207, expected_count=4, expected_generation=4, threshold=3
        ))

    async def test_mysql_counter_sequence_reset_and_concurrency(self):
        self.assertEqual(await self.db.increment_violation_count(201, -201), 1)
        self.assertEqual(await self.db.increment_violation_count(201, -201), 2)
        self.assertEqual(
            await self.db.increment_violation_count(
                201, -201, return_generation=True
            ),
            (3, 3),
        )
        self.assertTrue(await self.db.reset_violation_count(
            201, -201, expected_count=3, expected_generation=3
        ))
        self.assertEqual(await self.db.increment_violation_count(201, -201), 1)
        self.assertEqual(await self.db.increment_violation_count(201, -201), 2)
        self.assertEqual(await self.db.increment_violation_count(201, -201), 3)
        stale_reset = await self.db.reset_violation_count(
            201, -201, expected_count=3, expected_generation=3
        )
        self.assertFalse(stale_reset)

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


if __name__ == "__main__":
    unittest.main()
