"""Behavioral tests for the real default-plan bootstrap and trial migration."""
import os
import unittest
from unittest.mock import patch

import aiosqlite
import database


@unittest.skipUnless(
    os.getenv("RELAXBO_RUN_TRIAL_MIGRATION_TESTS") == "1",
    "run in the dedicated isolated SQLite migration CI step",
)
class TrialPlanMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.backend_patch = patch.multiple(
            database,
            DB_TYPE="sqlite",
            USE_POSTGRES=False,
            USE_MYSQL=False,
        )
        self.backend_patch.start()
        self.addCleanup(self.backend_patch.stop)

        self.conn = await aiosqlite.connect(":memory:")
        await self.conn.execute(
            """CREATE TABLE plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT,
                price NUMERIC NOT NULL,
                currency TEXT,
                duration_days INTEGER NOT NULL,
                max_channels INTEGER NOT NULL,
                max_posts INTEGER NOT NULL,
                features TEXT,
                is_active INTEGER NOT NULL DEFAULT 1,
                is_gift INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP
            )"""
        )
        self.db = database.Database.__new__(database.Database)
        # Exercise Database._init_default_data and Database._execute_with_conn
        # directly; a high threshold keeps test SQL out of slow-query logging.
        self.db._slow_query_log_threshold = 60.0
        self.migration_updates = []
        execute_with_conn = self.db._execute_with_conn

        async def track_migration_updates(conn, query, *params):
            result = await execute_with_conn(conn, query, *params)
            if query.lstrip().upper().startswith("UPDATE PLANS SET"):
                self.migration_updates.append((query, params, result))
            return result

        # Observe the real executor's affected-row count without replacing it.
        self.db._execute_with_conn = track_migration_updates
        self.executed_sql = []
        execute_with_logging = self.db._execute_with_logging

        async def track_sql(query, params, conn, executor, skip_explain=False):
            self.executed_sql.append((query, params))
            return await execute_with_logging(
                query, params, conn, executor, skip_explain=skip_explain
            )

        self.db._execute_with_logging = track_sql

    async def asyncTearDown(self):
        await self.conn.close()

    async def _seed_trial(
        self,
        *,
        duration=30,
        description="تجربة مجانية 30 يوم",
        price=0,
        max_channels=100,
        max_posts=200,
        features='{"auto_publish":true,"security":true}',
    ):
        await self.conn.execute(
            """INSERT INTO plans
               (name, description, price, currency, duration_days,
                max_channels, max_posts, features, is_active, is_gift,
                created_at)
               VALUES (?, ?, ?, 'XTR', ?, ?, ?, ?, 1, 0, CURRENT_TIMESTAMP)""",
            (
                "تجربة", description, price, duration, max_channels,
                max_posts, features,
            ),
        )
        await self.conn.commit()

    async def _bootstrap(self):
        # This is the production bootstrap method, not a copied SQL fragment.
        await self.db._init_default_data(self.conn)
        await self.conn.commit()

    async def _trial_row(self):
        cursor = await self.conn.execute(
            """SELECT price, duration_days, description,
                      max_channels, max_posts, features
               FROM plans WHERE name = 'تجربة' ORDER BY id LIMIT 1"""
        )
        try:
            return await cursor.fetchone()
        finally:
            await cursor.close()

    async def test_real_database_executor_updates_legacy_trial_row(self):
        await self._seed_trial()
        cursor = await self.conn.execute(
            "SELECT name, price, duration_days, name = ?, price = 0, "
            "duration_days = 30 FROM plans",
            ("تجربة",),
        )
        try:
            before = await cursor.fetchone()
        finally:
            await cursor.close()
        self.assertEqual(
            before, ("تجربة", 0, 30, 1, 1, 1),
            f"Legacy row does not match the guarded migration: {before!r}",
        )
        self.assertEqual(database.DB_TYPE, "sqlite")
        self.assertFalse(database.USE_POSTGRES)
        self.assertFalse(database.USE_MYSQL)

        changed = await self.db._execute_with_conn(
            self.conn,
            "UPDATE plans SET duration_days = ? "
            "WHERE name = ? AND price = 0 AND duration_days = 30",
            20,
            "تجربة",
        )
        await self.conn.commit()
        self.assertEqual(
            changed, 1,
            f"Executor did not update the matching row; SQL={self.executed_sql!r}",
        )
        row = await self._trial_row()
        self.assertEqual(row[1], 20)

    async def test_fresh_bootstrap_creates_twenty_day_trial(self):
        await self._bootstrap()
        self.assertEqual(
            await self._trial_row(),
            (0, 20, "تجربة مجانية", 100, 200,
             '{"auto_publish":true,"security":true}'),
        )

    async def test_legacy_default_30_day_trial_migrates_and_keeps_owner_limits(self):
        await self._seed_trial(
            duration=30,
            description="تجربة مجانية 30 يوم",
            max_channels=17,
            max_posts=431,
            features='{"owner_feature":true}',
        )

        await self._bootstrap()

        self.assertEqual(
            len(self.migration_updates), 2,
            f"Expected both guarded UPDATEs to execute: {self.migration_updates!r}",
        )
        self.assertEqual(
            await self._trial_row(),
            (0, 20, "تجربة مجانية", 17, 431, '{"owner_feature":true}'),
        )

    async def test_already_migrated_20_day_trial_is_left_unchanged(self):
        await self._seed_trial(
            duration=20,
            description="تجربة مجانية",
            max_channels=23,
            max_posts=777,
            features='{"custom":1}',
        )

        await self._bootstrap()

        self.assertEqual(
            await self._trial_row(),
            (0, 20, "تجربة مجانية", 23, 777, '{"custom":1}'),
        )

    async def test_owner_custom_duration_and_description_are_preserved(self):
        await self._seed_trial(
            duration=25,
            description="وصف كتبه المالك",
            max_channels=31,
            max_posts=999,
            features='{"owner":true}',
        )

        await self._bootstrap()

        self.assertEqual(
            await self._trial_row(),
            (0, 25, "وصف كتبه المالك", 31, 999, '{"owner":true}'),
        )

    async def test_legacy_duration_migrates_without_overwriting_custom_description(self):
        await self._seed_trial(
            duration=30,
            description="وصف مخصص من المالك",
            max_channels=12,
            max_posts=345,
        )

        await self._bootstrap()

        self.assertEqual(
            len(self.migration_updates), 2,
            f"Expected both guarded UPDATEs to execute: {self.migration_updates!r}",
        )
        self.assertEqual(
            await self._trial_row(),
            (0, 20, "وصف مخصص من المالك", 12, 345,
             '{"auto_publish":true,"security":true}'),
        )

    async def test_paid_plan_named_trial_is_not_migrated(self):
        await self._seed_trial(
            duration=30,
            description="باقة مدفوعة مخصصة",
            price=75,
            max_channels=9,
            max_posts=250,
        )

        await self._bootstrap()

        self.assertEqual(
            await self._trial_row(),
            (75, 30, "باقة مدفوعة مخصصة", 9, 250,
             '{"auto_publish":true,"security":true}'),
        )

    async def test_bootstrap_migration_is_idempotent(self):
        await self._seed_trial()
        await self._bootstrap()
        first = await self._trial_row()

        await self._bootstrap()

        self.assertEqual(await self._trial_row(), first)


if __name__ == "__main__":
    unittest.main()
