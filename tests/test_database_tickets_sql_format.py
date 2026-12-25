import asyncio
import unittest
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


if __name__ == "__main__":
    unittest.main()
