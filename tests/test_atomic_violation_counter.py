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

    @staticmethod
    def safe_parse_iso(value):
        if isinstance(value, datetime):
            return value
        try:
            return datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None


class _SQLiteCounterDB(GroupsMixin):
    USE_POSTGRES = False
    USE_MYSQL = False

    def __init__(self, path):
        self._conn = sqlite3.connect(
            str(path), timeout=10, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 10000")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_violations (
                user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                violation_count INTEGER DEFAULT 0,
                counter_version BIGINT DEFAULT 0,
                penalty_cycle_claimed BIGINT DEFAULT NULL,
                last_violation_time TEXT,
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

    async def fetchone(self, query, params=()):
        row = self._conn.execute(query, params).fetchone()
        return dict(row) if row is not None else None

    async def execute(self, query, params=()):
        cursor = self._conn.execute(query, params)
        self._conn.commit()
        return cursor.rowcount

    def close(self):
        self._conn.close()


class _RaceInjectingSQLiteCounterDB(_SQLiteCounterDB):
    def __init__(self, path):
        super().__init__(path)
        self.inject_next_reset = True

    async def execute(self, query, params=()):
        if self.inject_next_reset and query.lstrip().upper().startswith(
            "UPDATE USER_VIOLATIONS"
        ):
            self.inject_next_reset = False
            # A fresh strike lands after get_violation_count() read its stale
            # row but before its conditional 24h reset executes.
            await self.increment_violation_count(params[0], params[1])
        return await super().execute(query, params)


class AtomicViolationCounterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = _SQLiteCounterDB(Path(self.temp_dir.name) / "counter.db")

    async def asyncTearDown(self):
        self.db.close()
        self.temp_dir.cleanup()

    async def test_counter_snapshot_includes_claimed_cycle(self):
        await self.db.increment_violation_count(78, -778)
        await self.db.increment_violation_count(78, -778)
        snapshot = await self.db.increment_violation_count(
            78, -778, return_generation=True
        )
        self.assertEqual(snapshot, (3, 3))
        self.assertTrue(await self.db.claim_violation_penalty(
            78, -778, expected_count=3, expected_generation=3,
            threshold=3,
        ))
        self.assertEqual(
            await self.db.get_violation_counter_snapshot(78, -778),
            (3, 3, 0),
        )


    async def test_increment_awaits_async_penalty_lock_provider(self):
        calls = []

        async def get_penalty_lock(user_id, chat_id):
            calls.append((user_id, chat_id))
            return asyncio.Lock()

        self.db._get_penalty_lock = get_penalty_lock
        result = await self.db.increment_violation_count(
            77, -777, return_generation=True
        )
        self.assertEqual(result, (1, 1))
        self.assertEqual(calls, [(77, -777)])

    async def test_counter_advances_one_two_three(self):
        self.assertEqual(
            [await self.db.increment_violation_count(10, -100)],
            [1],
        )
        self.assertEqual(await self.db.increment_violation_count(10, -100), 2)
        self.assertEqual(await self.db.increment_violation_count(10, -100), 3)

    async def test_sqlite_24h_cutoff_compares_datetime_not_text_format(self):
        # A legacy SQLite datetime adapter stores timestamps with a space,
        # while cutoff.isoformat() uses 'T'. A 22-hour-old strike on the
        # previous calendar day must not be reset by lexical text comparison.
        fixed_now = datetime(2026, 12, 21, 20, 0, 0)

        class FixedTimeUtils(_TimeUtils):
            @staticmethod
            def utc_now():
                return fixed_now

        self.db.TimeUtils = FixedTimeUtils
        previous_strike = fixed_now - timedelta(hours=22)
        self.db._conn.execute(
            "INSERT INTO user_violations "
            "(user_id, chat_id, violation_count, counter_version, last_violation_time) "
            "VALUES (?, ?, ?, ?, ?)",
            (11, -110, 1, 1, previous_strike),
        )
        self.db._conn.commit()

        snapshot = await self.db.increment_violation_count(
            11, -110, return_generation=True
        )
        self.assertEqual(snapshot, (2, 2))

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

    async def test_24h_cleanup_does_not_erase_concurrent_new_strike(self):
        race_db = _RaceInjectingSQLiteCounterDB(
            Path(self.temp_dir.name) / "reset-race.db"
        )
        try:
            old_time = datetime.now(timezone.utc) - timedelta(hours=25)
            race_db._conn.execute(
                "INSERT INTO user_violations "
                "(user_id, chat_id, violation_count, last_violation_time) "
                "VALUES (?, ?, ?, ?)",
                (31, -301, 8, old_time.isoformat()),
            )
            race_db._conn.commit()

            # The injected increment must survive the stale cleanup attempt.
            self.assertEqual(await race_db.get_violation_count(31, -301), 1)
            row = race_db._conn.execute(
                "SELECT violation_count FROM user_violations "
                "WHERE user_id = ? AND chat_id = ?",
                (31, -301),
            ).fetchone()
            self.assertEqual(row["violation_count"], 1)
        finally:
            race_db.close()

    async def test_delayed_penalty_reset_does_not_erase_newer_strikes(self):
        self.assertEqual(await self.db.increment_violation_count(41, -401), 1)
        self.assertEqual(await self.db.increment_violation_count(41, -401), 2)
        self.assertEqual(await self.db.increment_violation_count(41, -401), 3)

        # A newer strike arrives after the penalty task captured count=3.
        self.assertEqual(await self.db.increment_violation_count(41, -401), 4)

        # The delayed reset must not clear count=4 using its stale snapshot.
        reset = await self.db.reset_violation_count(
            41, -401, expected_count=3, expected_generation=3
        )
        self.assertFalse(reset)
        stored = self.db._conn.execute(
            "SELECT violation_count FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?",
            (41, -401),
        ).fetchone()[0]
        self.assertEqual(stored, 4)

        # A reset matching the current counter still works.
        self.assertTrue(await self.db.reset_violation_count(
            41, -401, expected_count=4, expected_generation=4
        ))
        stored = self.db._conn.execute(
            "SELECT violation_count FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?",
            (41, -401),
        ).fetchone()[0]
        self.assertEqual(stored, 0)

    async def test_generation_prevents_aba_after_counter_cycles_back(self):
        # The first penalty captures count=3, generation=3.
        self.assertEqual(
            await self.db.increment_violation_count(42, -402), 1
        )
        self.assertEqual(
            await self.db.increment_violation_count(42, -402), 2
        )
        first_snapshot = await self.db.increment_violation_count(
            42, -402, return_generation=True
        )
        self.assertEqual(first_snapshot, (3, 3))
        self.assertTrue(await self.db.reset_violation_count(
            42, -402, expected_count=3, expected_generation=3
        ))

        # A new strike cycle reaches count=3 again, but has a newer generation.
        self.assertEqual(await self.db.increment_violation_count(42, -402), 1)
        self.assertEqual(await self.db.increment_violation_count(42, -402), 2)
        self.assertEqual(await self.db.increment_violation_count(42, -402), 3)
        stale_reset = await self.db.reset_violation_count(
            42, -402, expected_count=3, expected_generation=3
        )
        self.assertFalse(stale_reset)
        row = self.db._conn.execute(
            "SELECT violation_count, counter_version FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?", (42, -402),
        ).fetchone()
        self.assertEqual(row["violation_count"], 3)
        self.assertEqual(row["counter_version"], 6)

        # The current generation can still reset the current counter.
        self.assertTrue(await self.db.reset_violation_count(
            42, -402, expected_count=3, expected_generation=6
        ))

    async def test_penalty_cycle_claim_is_atomic_and_advances_after_reset(self):
        for expected in (1, 2):
            self.assertEqual(await self.db.increment_violation_count(50, -500), expected)
        snapshot = await self.db.increment_violation_count(
            50, -500, return_generation=True
        )
        self.assertEqual(snapshot, (3, 3))

        claim_clients = [
            _SQLiteCounterDB(Path(self.temp_dir.name) / "counter.db")
            for _ in range(2)
        ]
        try:
            claims = await asyncio.gather(*[
                asyncio.to_thread(
                    asyncio.run,
                    client.claim_violation_penalty(
                        50, -500, expected_count=3,
                        expected_generation=3, threshold=3,
                    ),
                )
                for client in claim_clients
            ])
            self.assertEqual(sum(claims), 1)
        finally:
            for client in claim_clients:
                client.close()

        # A fourth strike is still the same penalty cycle.
        self.assertEqual(
            await self.db.increment_violation_count(
                50, -500, return_generation=True
            ),
            (4, 4),
        )
        self.assertFalse(await self.db.claim_violation_penalty(
            50, -500, expected_count=4,
            expected_generation=4, threshold=3,
        ))

        self.assertTrue(await self.db.reset_violation_count(
            50, -500, expected_count=4, expected_generation=4
        ))
        self.assertEqual(await self.db.increment_violation_count(50, -500), 1)
        self.assertEqual(await self.db.increment_violation_count(50, -500), 2)
        next_cycle = await self.db.increment_violation_count(
            50, -500, return_generation=True
        )
        self.assertEqual(next_cycle, (3, 7))
        self.assertTrue(await self.db.claim_violation_penalty(
            50, -500, expected_count=3,
            expected_generation=7, threshold=3,
        ))

    async def test_definitive_rejection_releases_only_its_own_cycle_claim(self):
        for expected in (1, 2):
            await self.db.increment_violation_count(54, -504)
        snapshot = await self.db.increment_violation_count(
            54, -504, return_generation=True
        )
        self.assertEqual(snapshot, (3, 3))
        self.assertTrue(await self.db.claim_violation_penalty(
            54, -504, expected_count=3, expected_generation=3, threshold=3
        ))

        # A newer strike must not prevent release of the same claimed cycle.
        await self.db.increment_violation_count(54, -504)
        self.assertTrue(await self.db.release_violation_penalty(
            54, -504, expected_cycle_id=0
        ))
        self.assertTrue(await self.db.claim_violation_penalty(
            54, -504, expected_count=4, expected_generation=4, threshold=3
        ))

        # Once completed, a stale rejection handler cannot release a later cycle.
        self.assertTrue(await self.db.complete_violation_penalty(
            54, -504, expected_cycle_id=0, threshold=3
        ))
        await self.db.increment_violation_count(54, -504)
        await self.db.increment_violation_count(54, -504)
        next_snapshot = await self.db.increment_violation_count(
            54, -504, return_generation=True
        )
        self.assertEqual(next_snapshot, (4, 7))
        self.assertTrue(await self.db.claim_violation_penalty(
            54, -504, expected_count=4, expected_generation=7, threshold=3
        ))
        self.assertFalse(await self.db.release_violation_penalty(
            54, -504, expected_cycle_id=0
        ))

    async def test_successful_penalty_consumes_threshold_and_preserves_late_strikes(self):
        for expected in (1, 2):
            self.assertEqual(await self.db.increment_violation_count(53, -503), expected)
        first = await self.db.increment_violation_count(
            53, -503, return_generation=True
        )
        self.assertEqual(first, (3, 3))
        self.assertTrue(await self.db.claim_violation_penalty(
            53, -503, expected_count=3, expected_generation=3, threshold=3
        ))

        # A fourth violation arrives after claim but before the success reset.
        self.assertEqual(
            await self.db.increment_violation_count(
                53, -503, return_generation=True
            ),
            (4, 4),
        )
        self.assertTrue(await self.db.complete_violation_penalty(
            53, -503, expected_cycle_id=0, threshold=3
        ))
        row = self.db._conn.execute(
            "SELECT violation_count, counter_version, penalty_cycle_claimed, "
            "last_violation_time FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?", (53, -503),
        ).fetchone()
        self.assertEqual(row["violation_count"], 1)
        self.assertEqual(row["counter_version"], 4)
        self.assertEqual(row["penalty_cycle_claimed"], 0)
        self.assertIsNotNone(row["last_violation_time"])

        # The preserved strike joins the next cycle; the next two strikes
        # reach its threshold and can claim a distinct cycle token.
        self.assertEqual(await self.db.increment_violation_count(53, -503), 2)
        next_snapshot = await self.db.increment_violation_count(
            53, -503, return_generation=True
        )
        self.assertEqual(next_snapshot, (3, 6))
        self.assertTrue(await self.db.claim_violation_penalty(
            53, -503, expected_count=3, expected_generation=6, threshold=3
        ))

    async def test_legacy_counter_with_generation_offset_can_claim(self):
        self.db._conn.execute(
            "INSERT INTO user_violations "
            "(user_id, chat_id, violation_count, counter_version) "
            "VALUES (?, ?, ?, ?)", (52, -502, 2, 0),
        )
        self.db._conn.commit()
        snapshot = await self.db.increment_violation_count(
            52, -502, return_generation=True
        )
        self.assertEqual(snapshot, (3, 1))
        self.assertTrue(await self.db.claim_violation_penalty(
            52, -502, expected_count=3,
            expected_generation=1, threshold=3,
        ))
        # Legacy rows may produce a negative cycle token until the first
        # successful threshold is consumed; it must remain completable.
        self.assertTrue(await self.db.complete_violation_penalty(
            52, -502, expected_cycle_id=-2, threshold=3
        ))
        row = self.db._conn.execute(
            "SELECT violation_count FROM user_violations "
            "WHERE user_id = ? AND chat_id = ?", (52, -502),
        ).fetchone()
        self.assertEqual(row["violation_count"], 0)

    async def test_stale_handler_cannot_claim_after_newer_strike(self):
        await self.db.increment_violation_count(51, -501)
        await self.db.increment_violation_count(51, -501)
        stale_snapshot = await self.db.increment_violation_count(
            51, -501, return_generation=True
        )
        self.assertEqual(stale_snapshot, (3, 3))
        current_snapshot = await self.db.increment_violation_count(
            51, -501, return_generation=True
        )
        self.assertEqual(current_snapshot, (4, 4))

        self.assertFalse(await self.db.claim_violation_penalty(
            51, -501, expected_count=stale_snapshot[0],
            expected_generation=stale_snapshot[1], threshold=3,
        ))
        self.assertTrue(await self.db.claim_violation_penalty(
            51, -501, expected_count=current_snapshot[0],
            expected_generation=current_snapshot[1], threshold=3,
        ))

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


if __name__ == "__main__":
    unittest.main()
