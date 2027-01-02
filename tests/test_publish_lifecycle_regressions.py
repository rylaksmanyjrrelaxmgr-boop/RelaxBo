"""Regression coverage for post recycle eligibility."""
import ast
import asyncio
import logging
import unittest
from pathlib import Path
from typing import Dict, Optional, Tuple
from unittest.mock import AsyncMock, patch

import database


def _load_method(method_name):
    source = Path("database_channels_posts.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    mixin = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef)
        and node.name == "ChannelsPostsMixin"
    )
    method = next(
        node for node in mixin.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == method_name
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {
        "Tuple": Tuple,
        "Optional": Optional,
        "Dict": Dict,
        "logger": logging.getLogger(__name__),
    }
    exec(compile(isolated, "database_channels_posts.py", "exec"), namespace)
    return namespace[method_name]


def _load_get_next_post():
    return _load_method("get_next_post")


def _load_invalidate_post_cache():
    return _load_method("_invalidate_post_cache")


class _RecycleDB:
    class _Transaction:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    def __init__(self):
        self.selects = []
        self.updates = []
        self.fetchvals = []

    def transaction(self):
        return self._Transaction()

    async def _get_channel_lock(self, channel_db_id):
        return asyncio.Lock()

    async def _execute_with_conn(self, conn, query, *params):
        self.updates.append((query, params))
        return 1

    async def _fetchval_with_conn(self, conn, query, *params, default=0):
        self.fetchvals.append(query)
        if "SELECT COUNT(*) FROM posts" in query:
            return 0
        return 44

    async def fetchone(self, query, params):
        self.selects.append(query)
        return None

    async def fetchval(self, query, params, default=0):
        self.fetchvals.append(query)
        if "SELECT COUNT(*) FROM posts" in query:
            return 0
        return 1

    async def execute(self, query, params):
        self.updates.append((query, params))
        return 1


class PublishRecycleRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_automatic_selection_rechecks_schedule_before_pending_post(self):
        class _StaleDueListDB(_RecycleDB):
            async def fetchval(self, query, params, default=0):
                self.fetchvals.append(query)
                if "LEFT JOIN schedule" in query:
                    return 0
                return 1

        db = _StaleDueListDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(
                db, 44, require_due_schedule=True)

        self.assertEqual(result, (None, False))
        self.assertEqual(db.selects, [])
        self.assertEqual(db.updates, [])
        self.assertIn("next_publish_date <= ?", db.fetchvals[0])

    async def test_missing_schedule_row_is_due_for_automatic_publish(self):
        pending = {"id": 905, "text": "pending without schedule"}

        class _NoScheduleDB(_RecycleDB):
            async def fetchone(self, query, params):
                self.selects.append(query)
                return pending

        db = _NoScheduleDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(db, 44, require_due_schedule=True)

        self.assertEqual(result, (pending, False))
        schedule_check = db.fetchvals[0]
        self.assertIn("LEFT JOIN schedule s", schedule_check)
        self.assertIn("s.next_publish_date IS NULL", schedule_check)
        self.assertIn("s.next_publish_date <= ?", schedule_check)

    async def test_recycle_does_not_reselect_posts_at_failure_limit(self):
        db = _RecycleDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(db, 44)

        self.assertEqual(result, (None, False))
        self.assertEqual(len(db.selects), 2)
        failure_guard = "(p.fail_count IS NULL OR p.fail_count < 3)"
        self.assertIn(failure_guard, db.selects[0])
        self.assertIn(failure_guard, db.selects[1])
        recycle_updates = [
            sql for sql, _ in db.updates
            if "UPDATE posts SET published = 0" in sql
        ]
        self.assertEqual(len(recycle_updates), 1)
        self.assertIn(
            "WHERE channel_db_id = ? AND published = 1",
            recycle_updates[0],
        )
        self.assertIn(
            "(fail_count IS NULL OR fail_count < 3)",
            recycle_updates[0],
        )

    
    async def test_stale_next_post_cache_is_never_returned(self):
        fresh_post = {
            "id": 902,
            "text": "current database row",
            "media_type": None,
            "media_file_id": None,
            "fail_count": 0,
        }

        class _DatabaseWithFreshPost(_RecycleDB):
            async def fetchone(self, query, params):
                self.selects.append(query)
                return fresh_post

        class _StalePostsCache:
            get_next_post = AsyncMock(return_value={
                "id": 901, "text": "already published elsewhere"
            })
            set_next_post = AsyncMock()

        db = _DatabaseWithFreshPost()
        cache = _StalePostsCache()
        get_next_post = _load_get_next_post()

        with (
            patch.object(database, "CACHE_AVAILABLE", True),
            patch.object(database, "posts_cache", cache),
        ):
            result = await get_next_post(db, 44)

        self.assertEqual(result, (fresh_post, False))
        self.assertEqual(len(db.selects), 1)
        cache.get_next_post.assert_not_awaited()
        cache.set_next_post.assert_not_awaited()

    async def test_auto_recycle_waits_until_next_schedule_is_due(self):
        class _FutureScheduleDB(_RecycleDB):
            async def fetchone(self, query, params):
                self.selects.append(query)
                return None if len(self.selects) == 1 else {"id": 903}

            async def fetchval(self, query, params, default=0):
                self.fetchvals.append(query)
                if "SELECT COUNT(*) FROM posts" in query:
                    return 0
                if "LEFT JOIN schedule" in query:
                    return 0
                return 1

        db = _FutureScheduleDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(
                db, 44, require_due_schedule=True)

        self.assertEqual(result, (None, False))
        self.assertEqual(len(db.updates), 0)
        self.assertIn("next_publish_date <= ?", db.fetchvals[0])

    async def test_stale_automatic_schedule_blocks_pending_post_selection(self):
        class _PendingButNotDueDB(_RecycleDB):
            async def fetchone(self, query, params, default=None):
                self.selects.append(query)
                return {"id": 904, "text": "pending"}

            async def fetchval(self, query, params, default=0):
                self.fetchvals.append(query)
                if "LEFT JOIN schedule" in query:
                    return 0
                return 1

        db = _PendingButNotDueDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(
                db, 44, require_due_schedule=True)

        self.assertEqual(result, (None, False))
        self.assertEqual(db.selects, [])
        self.assertEqual(len(db.updates), 0)
        self.assertIn("next_publish_date <= ?", db.fetchvals[0])

    async def test_manual_recycle_is_not_blocked_by_future_schedule(self):
        class _FutureScheduleDB(_RecycleDB):
            async def fetchone(self, query, params):
                self.selects.append(query)
                return {"id": 903} if len(self.selects) == 2 else None

            async def fetchval(self, query, params, default=0):
                self.fetchvals.append(query)
                if "SELECT COUNT(*) FROM posts" in query:
                    return 0
                if "LEFT JOIN schedule" in query:
                    return 0
                return 1

        db = _FutureScheduleDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(db, 44)

        self.assertEqual(result, ({"id": 903}, True))
        self.assertTrue(any(
            "UPDATE posts SET published = 0" in sql
            for sql, _ in db.updates
        ))
        self.assertFalse(any("FROM schedule" in q for q in db.fetchvals))

    async def test_auto_recycle_waits_for_active_publish_claim(self):
        class _ClaimedDB(_RecycleDB):
            async def fetchval(self, query, params, default=0):
                self.fetchvals.append(query)
                return 1

            async def _fetchval_with_conn(self, conn, query, *params, default=0):
                self.fetchvals.append(query)
                if "SELECT COUNT(*) FROM posts" in query:
                    return 1
                return 44

        db = _ClaimedDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(db, 44)

        self.assertEqual(result, (None, False))
        self.assertFalse(any(
            "UPDATE posts SET published = 0" in sql
            for sql, _ in db.updates
        ))
        self.assertIn("published = 2", db.fetchvals[-1])

    async def test_stale_cache_is_ignored_after_auto_recycle(self):
        recycled_post = {
            "id": 903,
            "text": "recycled database row",
            "media_type": None,
            "media_file_id": None,
            "fail_count": 0,
        }

        class _DatabaseWithRecycledPost(_RecycleDB):
            async def fetchone(self, query, params):
                self.selects.append(query)
                return recycled_post if len(self.selects) == 2 else None

        class _StalePostsCache:
            get_next_post = AsyncMock(return_value={
                "id": 901, "text": "stale cached row"
            })
            set_next_post = AsyncMock()
            invalidate = AsyncMock()

        db = _DatabaseWithRecycledPost()
        cache = _StalePostsCache()
        get_next_post = _load_get_next_post()

        with (
            patch.object(database, "CACHE_AVAILABLE", True),
            patch.object(database, "posts_cache", cache),
        ):
            result = await get_next_post(db, 44)

        self.assertEqual(result, (recycled_post, True))
        self.assertEqual(len(db.selects), 2)
        self.assertTrue(any(
            "UPDATE posts SET published = 0" in sql
            for sql, _ in db.updates
        ))
        cache.get_next_post.assert_not_awaited()
        cache.set_next_post.assert_not_awaited()
        cache.invalidate.assert_awaited_once_with(44)

    async def test_cache_lookup_failure_falls_back_to_global_invalidation(self):
        class _FailingLookupDB:
            async def fetchval(self, query, params):
                raise RuntimeError("temporary database lookup failure")

        class _RecordingPostsCache:
            def __init__(self):
                self.invalidations = []

            async def invalidate(self, channel_db_id=None):
                self.invalidations.append(channel_db_id)

        cache = _RecordingPostsCache()
        invalidate = _load_invalidate_post_cache()
        with (
            patch.object(database, "CACHE_AVAILABLE", True),
            patch.object(database, "posts_cache", cache),
        ):
            await invalidate(_FailingLookupDB(), 123)

        self.assertEqual(cache.invalidations, [None])



if __name__ == "__main__":
    unittest.main()
