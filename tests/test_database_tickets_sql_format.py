import asyncio
import os
import tempfile
import unittest
import aiosqlite
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from database_tickets import TicketsMixin


class _TimeUtils:
    @staticmethod
    def utc_now():
        return datetime.now(timezone.utc)


class _TicketDB(TicketsMixin):
    def __init__(self, backend):
        self.USE_POSTGRES = backend == "postgres"
        self.USE_MYSQL = backend == "mysql"
        self._lock = asyncio.Lock()
        self.TimeUtils = _TimeUtils
        self.calls = []

    async def _get_user_lock(self, user_id):
        return self._lock

    @asynccontextmanager
    async def transaction(self):
        yield object()

    async def _fetchval_with_conn(self, conn, query, *params, default=None):
        self.calls.append((query, params))
        return "7"

    async def _execute_with_conn(self, conn, query, *params):
        self.calls.append((query, params))
        return 1


class TicketSQLFormattingTests(unittest.IsolatedAsyncioTestCase):
    async def test_ticket_sql_identifiers_are_interpolated_for_each_backend(self):
        expected_seed = {
            "postgres": "ON CONFLICT (key) DO NOTHING",
            "sqlite": "ON CONFLICT(key) DO NOTHING",
            "mysql": "ON DUPLICATE KEY UPDATE `key` = VALUES(`key`)",
        }
        expected_upsert = {
            "postgres": "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
            "sqlite": "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            "mysql": "ON DUPLICATE KEY UPDATE `value` = VALUES(`value`)",
        }

        for backend in ("postgres", "sqlite", "mysql"):
            with self.subTest(backend=backend):
                db = _TicketDB(backend)
                ticket_number = await db.create_ticket(
                    user_id=123, username="tester", content="test"
                )

                self.assertEqual(ticket_number, 8)
                seed_sql, seed_params = db.calls[0]
                select_sql, select_params = db.calls[1]
                upsert_sql, upsert_params = db.calls[2]

                self.assertIn(expected_seed[backend], seed_sql)
                self.assertEqual(seed_params, ("last_ticket_number", "0"))
                self.assertNotIn("{}", select_sql)
                self.assertIn("SELECT", select_sql)
                self.assertIn("settings", select_sql)
                self.assertEqual(select_params, ("last_ticket_number",))
                if backend in ("postgres", "mysql"):
                    self.assertIn("FOR UPDATE", select_sql)
                else:
                    self.assertNotIn("FOR UPDATE", select_sql)

                self.assertNotIn("{}", upsert_sql)
                self.assertIn(expected_upsert[backend], upsert_sql)
                self.assertEqual(upsert_params, ("last_ticket_number", "8"))


    async def test_ticket_numbers_are_unique_across_independent_sqlite_clients(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = os.path.join(tmp, "tickets.sqlite3")
            async with aiosqlite.connect(db_path) as conn:
                await conn.execute(
                    "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)"
                )
                await conn.execute(
                    """CREATE TABLE support_tickets (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER, username TEXT, message TEXT,
                        media_type TEXT, media_file_id TEXT,
                        ticket_number INTEGER, status TEXT, created_at TEXT
                    )"""
                )
                await conn.commit()

            class SQLiteClient(TicketsMixin):
                USE_POSTGRES = False
                USE_MYSQL = False

                def __init__(self):
                    self._lock = asyncio.Lock()
                    self.TimeUtils = _TimeUtils

                async def _get_user_lock(self, user_id):
                    # Each client owns a different process-local lock.
                    return asyncio.Lock()

                @asynccontextmanager
                async def transaction(self):
                    conn = await aiosqlite.connect(db_path, timeout=10)
                    await conn.execute("BEGIN IMMEDIATE")
                    try:
                        yield conn
                        await conn.commit()
                    except BaseException:
                        await conn.rollback()
                        raise
                    finally:
                        await conn.close()

                async def _fetchval_with_conn(
                    self, conn, query, *params, default=None
                ):
                    cursor = await conn.execute(query, params)
                    row = await cursor.fetchone()
                    return row[0] if row else default

                async def _execute_with_conn(self, conn, query, *params):
                    cursor = await conn.execute(query, params)
                    return cursor.rowcount

            clients = [SQLiteClient(), SQLiteClient()]
            results = await asyncio.gather(*[
                clients[index % 2].create_ticket(
                    user_id=1000 + index,
                    username=f"user{index}",
                    content=f"ticket {index}",
                )
                for index in range(20)
            ])

            self.assertTrue(all(number > 0 for number in results))
            self.assertEqual(sorted(results), list(range(1, 21)))
            async with aiosqlite.connect(db_path) as conn:
                cursor = await conn.execute(
                    "SELECT COUNT(DISTINCT ticket_number), COUNT(*) "
                    "FROM support_tickets"
                )
                unique_count, total_count = await cursor.fetchone()
            self.assertEqual(unique_count, 20)
            self.assertEqual(total_count, 20)



if __name__ == "__main__":
    unittest.main()
