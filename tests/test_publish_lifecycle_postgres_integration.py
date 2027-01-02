"""PostgreSQL integration tests for publish claims and auto-recycle eligibility.

Uses only the isolated PostgreSQL service configured by GitHub Actions.
Each test gets a private schema and never touches application/production data.
"""
import os
import uuid
import asyncio
from datetime import datetime, timedelta, timezone
import unittest
from contextlib import asynccontextmanager
from unittest.mock import patch

try:
    import asyncpg
except ImportError:  # pragma: no cover - CI installs asyncpg
    asyncpg = None

import database
from database_channels_posts import ChannelsPostsMixin


_DSN = os.getenv("RELAXBO_TEST_DATABASE_URL", "").strip()


class _PostgresPostsDB(ChannelsPostsMixin):
    def __init__(self, pool):
        self.pool = pool

    async def _get_channel_lock(self, channel_db_id):
        return asyncio.Lock()

    async def _has_removed_at_column(self):
        return True

    def _compute_publish_interval(self, row):
        return database.Database._compute_publish_interval(self, row)

    async def mark_published_and_advance(
        self, channel_db_id, post_id, **kwargs
    ):
        return await database.Database.mark_published_and_advance(
            self, channel_db_id, post_id, **kwargs)

    @staticmethod
    def _prepare(query):
        index = 0
        while "?" in query:
            index += 1
            query = query.replace("?", f"${index}", 1)
        return query

    async def fetchone(self, query, params=()):
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(self._prepare(query), *params)

    async def fetchval(self, query, params=(), default=None):
        async with self.pool.acquire() as conn:
            value = await conn.fetchval(self._prepare(query), *params)
            return value if value is not None else default

    async def execute(self, query, params=()):
        async with self.pool.acquire() as conn:
            status = await conn.execute(self._prepare(query), *params)
            return int(status.rsplit(" ", 1)[-1])

    @asynccontextmanager
    async def transaction(self):
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                yield conn

    async def _execute_with_conn(self, conn, query, *params):
        status = await conn.execute(self._prepare(query), *params)
        return int(status.rsplit(" ", 1)[-1])

    async def _fetchall_with_conn(self, conn, query, *params):
        return await conn.fetch(self._prepare(query), *params)

    async def _fetchone_with_conn(self, conn, query, *params):
        return await conn.fetchrow(self._prepare(query), *params)

    async def _fetchval_with_conn(self, conn, query, *params, default=None):
        value = await conn.fetchval(self._prepare(query), *params)
        return value if value is not None else default

    async def _invalidate_post_cache(self, post_id):
        return None


@unittest.skipUnless(asyncpg is not None and _DSN, "requires isolated PostgreSQL CI service")
class PostRecyclePostgresIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.schema = "post_recycle_" + uuid.uuid4().hex
        admin = await asyncpg.connect(_DSN)
        try:
            await admin.execute(f'CREATE SCHEMA "{self.schema}"')
        finally:
            await admin.close()

        self.pool = await asyncpg.create_pool(
            dsn=_DSN,
            min_size=1,
            max_size=3,
            server_settings={"search_path": self.schema},
        )
        # This is deliberately a minimal, per-test schema: it creates only
        # the publish/recycle tables below and intentionally omits the global
        # application "settings" table. A shared optional-setting lookup may
        # therefore produce PostgreSQL's "relation settings does not exist"
        # in this isolated fixture. That log is expected only for this partial
        # test schema; it is not evidence that the production schema is missing
        # settings, and it must not be suppressed or worked around globally.
        async with self.pool.acquire() as conn:
            await conn.execute("""
                CREATE TABLE users (
                    user_id BIGINT PRIMARY KEY,
                    auto_recycle INTEGER NOT NULL DEFAULT 1
                )
            """)
            await conn.execute("""
                CREATE TABLE user_channels (
                    id INTEGER PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    banned INTEGER NOT NULL DEFAULT 0,
                    removed_at TIMESTAMPTZ
                )
            """)
            await conn.execute("""
                CREATE TABLE schedule (
                    channel_db_id INTEGER PRIMARY KEY,
                    schedule_type TEXT DEFAULT 'interval_minutes',
                    interval_minutes INTEGER DEFAULT 12,
                    interval_hours INTEGER DEFAULT 0,
                    interval_days INTEGER DEFAULT 0,
                    publish_time TEXT DEFAULT '00:00',
                    next_publish_date TIMESTAMP
                )
            """)
            await conn.execute("""
                CREATE TABLE last_publish (
                    channel_db_id INTEGER PRIMARY KEY,
                    last_publish_time TIMESTAMP
                )
            """)
            await conn.execute("""
                CREATE TABLE posts (
                    id INTEGER PRIMARY KEY,
                    channel_db_id INTEGER NOT NULL,
                    text TEXT,
                    media_type TEXT,
                    media_file_id TEXT,
                    published INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER DEFAULT 0,
                    publish_claim_version BIGINT NOT NULL DEFAULT 0,
                    publish_claimed_at TIMESTAMP,
                    publish_delivery_started INTEGER NOT NULL DEFAULT 0,
                    published_at TIMESTAMP
                )
            """)
        self.db = _PostgresPostsDB(self.pool)

    async def asyncTearDown(self):
        pool = getattr(self, "pool", None)
        if pool:
            await pool.close()
        if getattr(self, "schema", None):
            admin = await asyncpg.connect(_DSN)
            try:
                await admin.execute(f'DROP SCHEMA IF EXISTS "{self.schema}" CASCADE')
            finally:
                await admin.close()

    async def _seed_channel(self, posts):
        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO users (user_id, auto_recycle) VALUES (1, 1)"
            )
            await conn.execute(
                "INSERT INTO user_channels (id, user_id) VALUES (44, 1)"
            )
            await conn.execute(
                "INSERT INTO schedule (channel_db_id, next_publish_date) "
                "VALUES (44, (NOW() AT TIME ZONE 'UTC') - INTERVAL '1 minute')"
            )
            for post_id, fail_count in posts:
                await conn.execute(
                    """INSERT INTO posts
                       (id, channel_db_id, text, published, fail_count, published_at)
                       VALUES ($1, 44, $2, 1, $3, NOW())""",
                    post_id, f"post-{post_id}", fail_count,
                )

    async def test_recycle_keeps_posts_at_failure_limit_excluded(self):
        await self._seed_channel([(1, 3), (2, 1)])

        with patch.object(database, "CACHE_AVAILABLE", False):
            post, was_recycled = await self.db.get_next_post(44)

        self.assertIsNotNone(post)
        self.assertEqual(post["id"], 2)
        self.assertTrue(was_recycled)

        async with self.pool.acquire() as conn:
            failed = await conn.fetchrow(
                "SELECT published, fail_count FROM posts WHERE id = 1"
            )
            eligible = await conn.fetchrow(
                "SELECT published, fail_count FROM posts WHERE id = 2"
            )
        self.assertEqual(tuple(failed), (1, 3))
        self.assertEqual(tuple(eligible), (0, 0))

    async def test_atomic_claim_allows_only_one_concurrent_publisher(self):
        await self._seed_channel([(10, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE posts SET published = 0 WHERE id = 10")
        second_worker = _PostgresPostsDB(self.pool)

        with patch.object(database, "DB_TYPE", "postgres"):
            results = await asyncio.gather(
                self.db.claim_post_for_publish(10, 44),
                second_worker.claim_post_for_publish(10, 44),
            )

        self.assertEqual(sorted(results), [False, True])
        async with self.pool.acquire() as conn:
            state = await conn.fetchval(
                "SELECT published FROM posts WHERE id = 10")
        self.assertEqual(state, 2)

    async def test_automatic_claim_rechecks_schedule_under_channel_lock(self):
        await self._seed_channel([(23, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id = 23")
            await conn.execute(
                "UPDATE schedule SET next_publish_date = "
                "(NOW() AT TIME ZONE 'UTC') + INTERVAL '10 minutes' "
                "WHERE channel_db_id = 44")

        with patch.object(database, "DB_TYPE", "postgres"):
            claimed = await self.db.claim_post_for_publish(
                23, 44, require_due_schedule=True)

        self.assertFalse(claimed)
        async with self.pool.acquire() as conn:
            state = await conn.fetchval(
                "SELECT published FROM posts WHERE id = 23")
        self.assertEqual(state, 0)

    async def test_only_one_active_publish_claim_per_channel(self):
        await self._seed_channel([(24, 0), (25, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id IN (24, 25)")

        with patch.object(database, "DB_TYPE", "postgres"):
            self.assertTrue(await self.db.claim_post_for_publish(24, 44))
            self.assertFalse(await self.db.claim_post_for_publish(25, 44))

        async with self.pool.acquire() as conn:
            states = await conn.fetch(
                "SELECT id, published FROM posts WHERE id IN (24,25) "
                "ORDER BY id")
        self.assertEqual([tuple(row) for row in states], [(24, 2), (25, 0)])

    async def test_stale_selected_post_is_rejected_after_schedule_advances(self):
        await self._seed_channel([(26, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id = 26")
            old_marker = await conn.fetchval(
                "SELECT next_publish_date FROM schedule WHERE channel_db_id = 44")

        with patch.object(database, "DB_TYPE", "postgres"):
            self.assertTrue(await self.db.claim_post_for_publish(26, 44))
            self.assertTrue(await self.db.mark_published_and_advance(44, 26))
            # Simulate a stale queued selection surviving until after recycle.
            await self.db.execute(
                "UPDATE posts SET published = 0 WHERE id = 26")
            claimed = await self.db.claim_post_for_publish(
                26, 44, expected_schedule_marker=old_marker,
                validate_schedule_marker=True)

        self.assertFalse(claimed)

    async def test_claim_release_and_completion_are_conditional(self):
        await self._seed_channel([(11, 0), (12, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id IN (11, 12)")

        with patch.object(database, "DB_TYPE", "postgres"):
            self.assertTrue(await self.db.claim_post_for_publish(11, 44))
            self.assertFalse(await self.db.claim_post_for_publish(11, 44))
            self.assertTrue(await self.db.release_post_publish_claim(11, 44))
            self.assertTrue(await self.db.claim_post_for_publish(11, 44))
            self.assertTrue(await self.db.mark_published_and_advance(44, 11))
            self.assertFalse(await self.db.release_post_publish_claim(11, 44))

            self.assertTrue(await self.db.claim_post_for_publish(12, 44))
            self.assertTrue(await self.db.release_post_publish_claim(12, 44))

        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, published FROM posts ORDER BY id")
        self.assertEqual([tuple(row) for row in rows], [(11, 1), (12, 0)])
        async with self.pool.acquire() as conn:
            last_publish = await conn.fetchval(
                "SELECT last_publish_time FROM last_publish "
                "WHERE channel_db_id = 44")
            next_publish = await conn.fetchval(
                "SELECT next_publish_date FROM schedule "
                "WHERE channel_db_id = 44")
        self.assertIsNotNone(last_publish)
        self.assertIsNotNone(next_publish)

    async def test_stale_attempt_cannot_release_complete_or_ban_new_claim(self):
        await self._seed_channel([(27, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id = 27")

        with patch.object(database, "DB_TYPE", "postgres"):
            old_version = await self.db.claim_post_for_publish(
                27, 44, return_claim_version=True)
            self.assertIsInstance(old_version, int)
            self.assertTrue(await self.db.release_post_publish_claim(
                27, 44, claim_version=old_version))

            current_version = await self.db.claim_post_for_publish(
                27, 44, return_claim_version=True)
            self.assertGreater(current_version, old_version)

            self.assertFalse(await self.db.release_post_publish_claim(
                27, 44, claim_version=old_version))
            self.assertFalse(await self.db.mark_published_and_advance(
                44, 27, claim_version=old_version))
            self.assertFalse(await self.db.ban_channel_after_publish_forbidden(
                44, 27, release_claim=True,
                claim_version=old_version))

            async with self.pool.acquire() as conn:
                state = await conn.fetchval(
                    "SELECT published FROM posts WHERE id = 27")
                banned = await conn.fetchval(
                    "SELECT banned FROM user_channels WHERE id = 44")
            self.assertEqual(state, 2)
            self.assertEqual(banned, 0)

            self.assertTrue(await self.db.mark_published_and_advance(
                44, 27, claim_version=current_version))

        async with self.pool.acquire() as conn:
            state = await conn.fetchval(
                "SELECT published FROM posts WHERE id = 27")
        self.assertEqual(state, 1)

    async def test_claim_fails_closed_when_channel_is_missing(self):
        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO posts "
                "(id, channel_db_id, text, published, fail_count) "
                "VALUES (13, 999, 'orphan', 0, 0)"
            )

        with patch.object(database, "DB_TYPE", "postgres"):
            claimed = await self.db.claim_post_for_publish(13, 999)

        self.assertFalse(claimed)
        async with self.pool.acquire() as conn:
            state = await conn.fetchval(
                "SELECT published FROM posts WHERE id = 13")
        self.assertEqual(state, 0)

    async def test_removed_channel_cleanup_skips_active_publish_claim(self):
        await self._seed_channel([(13, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE user_channels SET removed_at = NOW() - INTERVAL '30 days' "
                "WHERE id = 44")
            await conn.execute(
                "UPDATE posts SET published = 2 WHERE id = 13")

        cutoff = datetime.now(timezone.utc) - timedelta(days=10)
        with (
            patch.object(database, "DB_TYPE", "postgres"),
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
        ):
            self.db._removed_col_cache = None
            deleted = await self.db.hard_delete_removed_channels_before(cutoff)

        self.assertEqual(deleted, 0)
        async with self.pool.acquire() as conn:
            self.assertEqual(
                await conn.fetchval(
                    "SELECT COUNT(*) FROM user_channels WHERE id = 44"),
                1,
            )
            self.assertEqual(
                await conn.fetchval(
                    "SELECT published FROM posts WHERE id = 13"),
                2,
            )

        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id = 13")
        with (
            patch.object(database, "DB_TYPE", "postgres"),
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
        ):
            self.db._removed_col_cache = None
            deleted = await self.db.hard_delete_removed_channels_before(cutoff)
        self.assertEqual(deleted, 1)
        async with self.pool.acquire() as conn:
            self.assertEqual(
                await conn.fetchval(
                    "SELECT COUNT(*) FROM user_channels WHERE id = 44"),
                0,
            )

    async def test_delete_post_preserves_active_publish_claim(self):
        await self._seed_channel([(14, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id = 14")

        with patch.object(database, "DB_TYPE", "postgres"):
            self.assertTrue(await self.db.claim_post_for_publish(14, 44))
            deleted = await self.db.delete_post(1, 14, 44)

        self.assertFalse(deleted)
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT published FROM posts WHERE id = 14")
        self.assertEqual(row["published"], 2)

    async def test_reset_posts_preserves_claim_and_resets_other_rows(self):
        await self._seed_channel([(15, 0), (16, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id = 15")
        
        with patch.object(database, "DB_TYPE", "postgres"):
            self.assertTrue(await self.db.claim_post_for_publish(15, 44))
            with (
                patch.object(database, "CACHE_AVAILABLE", False),
                patch.object(database.internal_cache, "invalidate") as invalidate,
            ):
                reset_count = await self.db.reset_posts(1, 44)

        self.assertEqual(reset_count, 1)
        self.assertEqual(invalidate.await_count, 3)
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, published FROM posts WHERE id IN (15, 16) "
                "ORDER BY id")
        self.assertEqual(
            [(row["id"], row["published"]) for row in rows],
            [(15, 2), (16, 0)],
        )

    async def test_delete_channel_is_blocked_by_active_publish_claim(self):
        await self._seed_channel([(17, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0 WHERE id = 17")

        with patch.object(database, "DB_TYPE", "postgres"):
            self.assertTrue(await self.db.claim_post_for_publish(17, 44))
            deleted = await self.db.delete_channel(1, 44)

        self.assertFalse(deleted)
        async with self.pool.acquire() as conn:
            self.assertEqual(
                await conn.fetchval(
                    "SELECT COUNT(*) FROM user_channels WHERE id = 44"),
                1,
            )
            self.assertEqual(
                await conn.fetchval(
                    "SELECT published FROM posts WHERE id = 17"),
                2,
            )

    async def test_recycle_returns_none_when_all_posts_reached_failure_limit(self):
        await self._seed_channel([(1, 3), (2, 4)])

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await self.db.get_next_post(44)

        self.assertEqual(result, (None, False))
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, published, fail_count FROM posts ORDER BY id"
            )
        self.assertEqual(
            [tuple(row) for row in rows],
            [(1, 1, 3), (2, 1, 4)],
        )




    async def test_stale_claim_recovery_never_releases_started_or_legacy_claims(self):
        await self._seed_channel([(30, 0)])
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE posts SET published = 0, published_at = NULL "
                "WHERE id = 30"
            )

        with patch.object(database, "DB_TYPE", "postgres"):
            started_version = await self.db.claim_post_for_publish(
                30, 44, return_claim_version=True)
            self.assertTrue(await self.db.mark_publish_delivery_started(
                30, 44, claim_version=started_version))

            async with self.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE posts SET publish_claimed_at = "
                    "NOW() - INTERVAL '20 minutes' WHERE id = 30"
                )
            self.assertEqual(
                await self.db.release_expired_pre_delivery_claims(44), 0)
            state = await self.db.fetchval(
                "SELECT published FROM posts WHERE id = 30")
            self.assertEqual(state, 2)

            self.assertTrue(await self.db.release_post_publish_claim(
                30, 44, claim_version=started_version))
            pre_send_version = await self.db.claim_post_for_publish(
                30, 44, return_claim_version=True)
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE posts SET publish_claimed_at = "
                    "NOW() - INTERVAL '20 minutes', "
                    "publish_delivery_started = 0 WHERE id = 30"
                )
            self.assertEqual(
                await self.db.release_expired_pre_delivery_claims(44), 1)
            state = await self.db.fetchval(
                "SELECT published FROM posts WHERE id = 30")
            self.assertEqual(state, 0)

            legacy_version = await self.db.claim_post_for_publish(
                30, 44, return_claim_version=True)
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE posts SET publish_claimed_at = NULL, "
                    "publish_delivery_started = 0 WHERE id = 30"
                )
            self.assertEqual(
                await self.db.release_expired_pre_delivery_claims(44), 0)
            state = await self.db.fetchval(
                "SELECT published FROM posts WHERE id = 30")
            self.assertEqual(state, 2)
            self.assertGreater(legacy_version, pre_send_version)

if __name__ == "__main__":
    unittest.main()
