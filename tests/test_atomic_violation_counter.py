import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from database_groups import GroupsMixin


class _TimeUtils:
    @staticmethod
    def utc_now():
        return datetime.now(timezone.utc)


class _SQLiteCounterDB(GroupsMixin):
    USE_POSTGRES = False
    USE_MYSQL = False

    def __init__(self, path):
        self._conn = sqlite3.connect(
            str(path), timeout=10, check_same_thread=False
        )
        self._conn.execute("PRAGMA busy_timeout = 10000")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_violations (
                user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                violation_count INTEGER DEFAULT 0,
                last_violation_time TEXT,
                penalty_claimed INTEGER DEFAULT 0,
                penalty_claimed_threshold INTEGER DEFAULT 0,
                penalty_claim_token VARCHAR(64),
                PRIMARY KEY (user_id, chat_id)
            )
            """
        )
        self._conn.commit()
        self._lock = asyncio.Lock()
        self.TimeUtils = _TimeUtils

    def _prepare_query(self, query):
        return query

    @asynccontextmanager
    async def transaction(self):
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    async def _execute_with_conn(self, conn, query, *args):
        return conn.execute(query, args)

    async def _fetchval_with_conn(self, conn, query, *args, default=None):
        row = conn.execute(query, args).fetchone()
        return row[0] if row else default

    async def execute(self, query, params=()):
        cursor = self._conn.execute(query, params)
        self._conn.commit()
        return cursor.rowcount

    def close(self):
        self._conn.close()


class AtomicViolationCounterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = _SQLiteCounterDB(Path(self.temp_dir.name) / "counter.db")

    async def asyncTearDown(self):
        self.db.close()
        self.temp_dir.cleanup()

    async def test_counter_advances_one_two_three(self):
        self.assertEqual(
            [await self.db.increment_violation_count(10, -100)],
            [1],
        )
        self.assertEqual(await self.db.increment_violation_count(10, -100), 2)
        self.assertEqual(await self.db.increment_violation_count(10, -100), 3)

    async def test_concurrent_calls_from_separate_db_clients_do_not_lose_increments(self):
        # Each call owns its own SQLite connection and event loop, modelling
        # independent workers without sharing a connection across threads.
        clients = [
            _SQLiteCounterDB(Path(self.temp_dir.name) / "counter.db")
            for _ in range(30)
        ]
        try:
            results = await asyncio.gather(*[
                asyncio.to_thread(
                    asyncio.run,
                    client.increment_violation_count(20, -200),
                )
                for client in clients
            ])
            self.assertEqual(sorted(results), list(range(1, 31)))
            stored = self.db._conn.execute(
                "SELECT violation_count FROM user_violations "
                "WHERE user_id = ? AND chat_id = ?",
                (20, -200),
            ).fetchone()[0]
            self.assertEqual(stored, 30)
        finally:
            for client in clients:
                client.close()

    async def test_counter_resets_after_more_than_24_hours(self):
        old_time = datetime.now(timezone.utc) - timedelta(hours=25)
        self.db._conn.execute(
            "INSERT INTO user_violations "
            "(user_id, chat_id, violation_count, last_violation_time) "
            "VALUES (?, ?, ?, ?)",
            (30, -300, 8, old_time),
        )
        self.db._conn.commit()

        self.assertEqual(await self.db.increment_violation_count(30, -300), 1)
        stored = self.db._conn.execute(
            "SELECT violation_count FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?",
            (30, -300),
        ).fetchone()[0]
        self.assertEqual(stored, 1)


    async def test_penalty_claim_is_single_winner_across_clients(self):
        for _ in range(3):
            await self.db.increment_violation_count(40, -400)
        clients = [
            _SQLiteCounterDB(Path(self.temp_dir.name) / "counter.db")
            for _ in range(2)
        ]
        try:
            claims = await asyncio.gather(*[
                client.claim_violation_penalty(40, -400, 3)
                for client in clients
            ])
            self.assertEqual(sum(bool(token) for token in claims), 1)
            self.assertEqual(len({token for token in claims if token}), 1)
        finally:
            for client in clients:
                client.close()

    async def test_successful_claim_consumes_only_claimed_strikes(self):
        for _ in range(3):
            await self.db.increment_violation_count(41, -410)
        claim_token = await self.db.claim_violation_penalty(41, -410, 3)
        self.assertTrue(claim_token)
        # A fourth strike arrives while the third-strike penalty is applying.
        self.assertEqual(
            await self.db.increment_violation_count(41, -410), 4
        )
        self.assertFalse(
            await self.db.claim_violation_penalty(41, -410, 3)
        )
        self.assertTrue(
            await self.db.finish_violation_penalty(
                41, -410, claim_token=claim_token, success=True
            )
        )
        stored = self.db._conn.execute(
            "SELECT violation_count, penalty_claimed, last_violation_time "
            "FROM user_violations WHERE user_id = ? AND chat_id = ?",
            (41, -410),
        ).fetchone()
        self.assertEqual(stored[:2], (1, 0))
        self.assertIsNotNone(stored[2])

    async def test_failed_claim_can_be_retried_without_losing_strikes(self):
        for _ in range(3):
            await self.db.increment_violation_count(42, -420)
        first_token = await self.db.claim_violation_penalty(42, -420, 3)
        self.assertTrue(first_token)
        self.assertTrue(
            await self.db.finish_violation_penalty(
                42, -420, claim_token=first_token, success=False
            )
        )
        second_token = await self.db.claim_violation_penalty(42, -420, 3)
        self.assertTrue(second_token)
        self.assertNotEqual(first_token, second_token)
        # A delayed worker cannot finish a newer worker's claim.
        self.assertFalse(
            await self.db.finish_violation_penalty(
                42, -420, claim_token=first_token, success=False
            )
        )
        self.assertTrue(
            await self.db.finish_violation_penalty(
                42, -420, claim_token=second_token, success=True
            )
        )

    async def test_counter_reset_preserves_in_flight_penalty_claim(self):
        for _ in range(3):
            await self.db.increment_violation_count(44, -440)
        claim_token = await self.db.claim_violation_penalty(44, -440, 3)
        self.assertTrue(claim_token)
        self.assertTrue(
            await self.db.reset_violation_count(44, -440)
        )
        # A no-penalty path may clear strikes, but must not release another
        # worker's in-flight claim and permit a duplicate Telegram action.
        self.assertFalse(
            await self.db.claim_violation_penalty(44, -440, 3)
        )
        row = self.db._conn.execute(
            "SELECT violation_count, penalty_claimed, "
            "penalty_claimed_threshold, penalty_claim_token FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?",
            (44, -440),
        ).fetchone()
        self.assertEqual(row[:3], (0, 1, 3))
        self.assertEqual(row[3], claim_token)
        self.assertTrue(
            await self.db.finish_violation_penalty(
                44, -440, claim_token=claim_token, success=True
            )
        )
        row = self.db._conn.execute(
            "SELECT violation_count, penalty_claimed, "
            "penalty_claimed_threshold, penalty_claim_token FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?",
            (44, -440),
        ).fetchone()
        self.assertEqual(row, (0, 0, 0, None))

    async def test_24_hour_reset_clears_stale_claim(self):
        old_time = datetime.now(timezone.utc) - timedelta(hours=25)
        self.db._conn.execute(
            "INSERT INTO user_violations "
            "(user_id, chat_id, violation_count, last_violation_time, "
            "penalty_claimed, penalty_claimed_threshold, penalty_claim_token) "
            "VALUES (?, ?, ?, ?, 1, 3, ?)",
            (43, -430, 3, old_time, "stale-worker-token"),
        )
        self.db._conn.commit()
        self.assertEqual(
            await self.db.increment_violation_count(43, -430), 1
        )
        self.assertFalse(
            await self.db.claim_violation_penalty(43, -430, 3)
        )
        row = self.db._conn.execute(
            "SELECT penalty_claimed, penalty_claimed_threshold, "
            "penalty_claim_token FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?",
            (43, -430),
        ).fetchone()
        self.assertEqual(row, (0, 0, None))



if __name__ == "__main__":
    unittest.main()
