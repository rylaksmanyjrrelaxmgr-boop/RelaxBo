"""Live PostgreSQL concurrency test for support-ticket numbering."""
import asyncio
import os
import unittest
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

try:
    import asyncpg
except ImportError:
    asyncpg = None

from database_tickets import TicketsMixin


_DSN = os.getenv("RELAXBO_TEST_DATABASE_URL", "").strip()


class _TimeUtils:
    @staticmethod
    def utc_now():
        return datetime.utcnow()


class _TicketPostgresClient(TicketsMixin):
    USE_POSTGRES = True
    USE_MYSQL = False

    def __init__(self, pool):
        self.pool = pool
        self._lock = asyncio.Lock()
        self._user_locks = {}
        self.TimeUtils = _TimeUtils

    def _tq(self, name):
        return name

    async def _get_user_lock(self, user_id):
        return self._user_locks.setdefault(user_id, asyncio.Lock())

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                yield conn

    async def _execute_with_conn(self, conn, query, *params):
        index = 0
        while "?" in query:
            index += 1
            query = query.replace("?", f"${index}", 1)
        status = await conn.execute(query, *params)
        try:
            return int(status.rsplit(" ", 1)[-1])
        except (ValueError, IndexError):
            return 0

    async def _fetchval_with_conn(self, conn, query, *params, default=None):
        index = 0
        while "?" in query:
            index += 1
            query = query.replace("?", f"${index}", 1)
        value = await conn.fetchval(query, *params)
        return value if value is not None else default


@unittest.skipUnless(asyncpg is not None and _DSN, "requires isolated CI PostgreSQL")
class TicketCounterPostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "ticket_counter_" + uuid.uuid4().hex
        admin = await asyncpg.connect(_DSN)
        try:
            await admin.execute(f'CREATE SCHEMA "{self.schema}"')
        finally:
            await admin.close()
        self.pool = await asyncpg.create_pool(
            dsn=_DSN,
            min_size=1,
            max_size=20,
            server_settings={"search_path": self.schema},
        )
        async with self.pool.acquire() as conn:
            await conn.execute(
                "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)"
            )
            await conn.execute(
                """CREATE TABLE support_tickets (
                    id BIGSERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    username TEXT,
                    message TEXT,
                    media_type TEXT,
                    media_file_id TEXT,
                    ticket_number BIGINT NOT NULL,
                    status TEXT,
                    created_at TIMESTAMP WITHOUT TIME ZONE
                )"""
            )
        self.clients = [
            _TicketPostgresClient(self.pool),
            _TicketPostgresClient(self.pool),
        ]

    async def asyncTearDown(self):
        if getattr(self, "pool", None):
            await self.pool.close()
        if getattr(self, "schema", None):
            admin = await asyncpg.connect(_DSN)
            try:
                await admin.execute(
                    f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE'
                )
            finally:
                await admin.close()

    async def test_concurrent_ticket_numbers_are_unique_across_clients(self):
        results = await asyncio.gather(*[
            self.clients[index % 2].create_ticket(
                user_id=90000 + index,
                username=f"tester{index}",
                content=f"ticket {index}",
            )
            for index in range(32)
        ])
        self.assertTrue(all(number > 0 for number in results), results)
        self.assertEqual(sorted(results), list(range(1, 33)))

        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT COUNT(*) AS total, "
                "COUNT(DISTINCT ticket_number) AS unique_total "
                "FROM support_tickets"
            )
        self.assertEqual(row["total"], 32)
        self.assertEqual(row["unique_total"], 32)


if __name__ == "__main__":
    unittest.main()
