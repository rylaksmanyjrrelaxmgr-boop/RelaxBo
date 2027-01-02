"""Safety tests for durable publish claims and ambiguous Telegram outcomes."""
import ast
import asyncio
import logging
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import database


def _method(path, class_name, method_name, extra_globals=None):
    source = Path(path).read_text(encoding="utf-8")
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == method_name
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {
        "logger": logging.getLogger(__name__),
        "asyncio": asyncio,
        "_CAPTION_MEDIA_TYPES": {
            "photo", "video", "document", "audio", "animation",
        },
        "RetryAfter": type("RetryAfter", (Exception,), {}),
        "Forbidden": type("Forbidden", (Exception,), {}),
    }
    namespace.update(extra_globals or {})
    exec(compile(isolated, path, "exec"), namespace)
    return namespace[method_name]


class PublishClaimLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_claim_is_one_atomic_pending_to_inflight_update(self):
        claim = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "claim_post_for_publish",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchone_with_conn = AsyncMock(return_value={"id": 22})
        db._has_removed_at_column = AsyncMock(return_value=False)
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 0])
        db._execute_with_conn = AsyncMock(side_effect=[1, 1])
        db._invalidate_post_cache = AsyncMock(side_effect=RuntimeError("cache unavailable"))

        with patch.object(database, "DB_TYPE", "sqlite"):
            result = await claim(db, 91, 22)

        self.assertIs(result, True)
        self.assertEqual(db._execute_with_conn.await_count, 2)
        lock_sql = db._execute_with_conn.await_args_list[0].args[1]
        claim_sql = db._execute_with_conn.await_args_list[1].args[1]
        self.assertIn("UPDATE user_channels SET id = id", lock_sql)
        self.assertIn("SET published = 2", claim_sql)
        self.assertIn("id = ? AND channel_db_id = ? AND published = 0", claim_sql)
        self.assertIn("fail_count < 3", claim_sql)
        self.assertIsNotNone(db._execute_with_conn.await_args_list[1].args[2])
        self.assertEqual(db._execute_with_conn.await_args_list[1].args[3:], (91, 22))
        db._invalidate_post_cache.assert_awaited_once_with(91)

    async def test_automatic_claim_accepts_channel_without_schedule_row(self):
        claim = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "claim_post_for_publish",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._has_removed_at_column = AsyncMock(return_value=False)
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 0, 1])
        db._execute_with_conn = AsyncMock(side_effect=[1, 1])
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "sqlite"):
            result = await claim(db, 91, 22, require_due_schedule=True)

        self.assertTrue(result)
        schedule_sql = db._fetchval_with_conn.await_args_list[2].args[1]
        self.assertIn("LEFT JOIN schedule s", schedule_sql)
        self.assertIn("s.next_publish_date IS NULL", schedule_sql)
        self.assertIn("s.next_publish_date <= ?", schedule_sql)

    async def test_second_publisher_cannot_claim_already_claimed_post(self):
        claim = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "claim_post_for_publish",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._has_removed_at_column = AsyncMock(return_value=False)
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 0])
        db._execute_with_conn = AsyncMock(side_effect=[1, 0])
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "sqlite"):
            result = await claim(db, 91, 22)

        self.assertIs(result, False)
        self.assertEqual(db._execute_with_conn.await_count, 2)
        db._invalidate_post_cache.assert_not_awaited()

    async def test_postgres_claim_locks_channel_before_updating_post(self):
        claim = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "claim_post_for_publish",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._has_removed_at_column = AsyncMock(return_value=False)
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 0])
        db._execute_with_conn = AsyncMock(return_value=1)
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await claim(db, 91, 22)

        self.assertIs(result, True)
        lock_sql = db._fetchval_with_conn.await_args_list[0].args[1]
        self.assertIn("FOR UPDATE", lock_sql)
        self.assertIn("UPDATE posts SET published = 2",
                      db._execute_with_conn.await_args.args[1])

    async def test_claim_returns_monotonic_attempt_identity_when_requested(self):
        claim = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "claim_post_for_publish",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._has_removed_at_column = AsyncMock(return_value=False)
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 0, 17])
        db._execute_with_conn = AsyncMock(side_effect=[1, 1])
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "sqlite"):
            result = await claim(db, 91, 22, return_claim_version=True)

        self.assertEqual(result, 17)
        claim_sql = db._execute_with_conn.await_args_list[1].args[1]
        self.assertIn("publish_claim_version = COALESCE", claim_sql)
        self.assertEqual(
            db._fetchval_with_conn.await_args_list[2].args[1],
            "SELECT publish_claim_version FROM posts "
            "WHERE id = ? AND channel_db_id = ? AND published = 2",
        )

    async def test_release_rejects_a_stale_claim_version(self):
        release = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "release_post_publish_claim",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1])
        db._execute_with_conn = AsyncMock(return_value=0)
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await release(db, 91, 22, claim_version=16)

        self.assertFalse(result)
        claim_sql, claim_params = (
            db._fetchval_with_conn.await_args_list[1].args[1],
            db._fetchval_with_conn.await_args_list[1].args[2:],
        )
        self.assertIn("publish_claim_version = ?", claim_sql)
        self.assertEqual(claim_params, (91, 22, 16))
        release_sql, release_params = (
            db._execute_with_conn.await_args.args[1],
            db._execute_with_conn.await_args.args[2:],
        )
        self.assertIn("publish_claim_version = ?", release_sql)
        self.assertEqual(release_params, (91, 22, 16))
        db._invalidate_post_cache.assert_not_awaited()

    async def test_release_only_changes_an_existing_inflight_claim(self):
        release = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "release_post_publish_claim",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1])
        db._execute_with_conn = AsyncMock(return_value=1)
        db._invalidate_post_cache = AsyncMock(side_effect=RuntimeError("cache unavailable"))

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await release(db, 91, 22)

        self.assertIs(result, True)
        lock_sql = db._fetchval_with_conn.await_args_list[0].args[1]
        claim_sql = db._fetchval_with_conn.await_args_list[1].args[1]
        update_sql = db._execute_with_conn.await_args.args[1]
        self.assertIn("FOR UPDATE", lock_sql)
        self.assertIn("published = 2", claim_sql)
        self.assertIn("SET published = 0", update_sql)
        self.assertIn("id = ? AND channel_db_id = ? AND published = 2",
                      update_sql)
        self.assertEqual(db._execute_with_conn.await_args.args[2:], (91, 22))
        db._invalidate_post_cache.assert_awaited_once_with(91)

    async def test_forbidden_ban_and_claim_release_share_channel_lock(self):
        ban = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "ban_channel_after_publish_forbidden",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1, 1])
        db._execute_with_conn = AsyncMock(return_value=1)
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await ban(db, 91, 22, release_claim=True)

        self.assertTrue(result)
        self.assertIn(
            "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
            db._fetchval_with_conn.await_args_list[0].args[1],
        )
        self.assertIn("SET banned = 1", db._execute_with_conn.await_args_list[0].args[1])
        self.assertIn("SET published = 0", db._execute_with_conn.await_args_list[1].args[1])
        self.assertEqual(db._execute_with_conn.await_count, 2)

    async def test_forbidden_ban_failure_does_not_release_claim(self):
        ban = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "ban_channel_after_publish_forbidden",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1, 0])
        db._execute_with_conn = AsyncMock(return_value=1)
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await ban(db, 91, 22, release_claim=True)

        self.assertFalse(result)
        self.assertEqual(db._execute_with_conn.await_count, 1)
        self.assertIn("SET banned = 1", db._execute_with_conn.await_args.args[1])

    async def test_manual_completion_requires_matching_channel_and_claim(self):
        complete = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "mark_post_published",
        )
        db = type("DB", (), {})()
        db.execute = AsyncMock(return_value=1)
        db._invalidate_post_cache = AsyncMock()

        result = await complete(db, 91, 22)

        self.assertIs(result, True)
        sql, params = db.execute.await_args.args
        self.assertIn("id = ? AND channel_db_id = ? AND published = 2", sql)
        self.assertEqual(params[1:], (91, 22))
        db._invalidate_post_cache.assert_awaited_once_with(91)

    async def test_removed_channel_cleanup_skips_claimed_channel(self):
        cleanup = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "hard_delete_removed_channels_before",
        )
        conn = object()
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield conn

        db.transaction = transaction
        db._has_removed_at_column = AsyncMock(return_value=True)
        db._execute_with_conn = AsyncMock(side_effect=[2, 1])
        db._fetchall_with_conn = AsyncMock(return_value=[
            {"id": 44}, {"id": 45},
        ])
        db._fetchval_with_conn = AsyncMock(side_effect=[1, 0])

        with patch.object(database, "DB_TYPE", "sqlite"):
            deleted = await cleanup(db, "2026-01-01")

        self.assertEqual(deleted, 1)
        self.assertEqual(db._fetchval_with_conn.await_count, 2)
        delete_args = db._execute_with_conn.await_args.args
        delete_sql, delete_params = delete_args[1], delete_args[2:]
        self.assertIn("NOT EXISTS", delete_sql)
        self.assertIn("p.published = 2", delete_sql)
        self.assertEqual(delete_params, (45, "2026-01-01"))

    async def test_automatic_sender_does_not_retry_a_timeout(self):
        send = _method("utils.py", "BackgroundTasks", "_publish_post")
        timeout = asyncio.TimeoutError("response lost")
        bot = type("Bot", (), {})()
        bot.send_photo = AsyncMock(side_effect=timeout)

        result = await send(
            bot, -10022,
            {"id": 91, "text": "caption", "media_type": "photo",
             "media_file_id": "file-id"},
        )

        self.assertEqual(result, "ambiguous")
        bot.send_photo.assert_awaited_once()

    async def test_followup_chunk_failure_is_not_reported_as_success(self):
        send = _method("utils.py", "BackgroundTasks", "_publish_post")
        bot = type("Bot", (), {})()
        bot.send_photo = AsyncMock(return_value=object())
        bot.send_message = AsyncMock(
            side_effect=RuntimeError("follow-up failed"))
        long_text = "x" * 1100

        result = await send(
            bot, -10022,
            {"id": 92, "text": long_text, "media_type": "photo",
             "media_file_id": "file-id"},
        )

        self.assertEqual(result, "ambiguous")
        bot.send_photo.assert_awaited_once()
        bot.send_message.assert_awaited_once()

    async def test_channel_delete_handler_uses_guarded_database_method(self):
        source = Path("handlers/handlers_channels_delete.py").read_text(
            encoding="utf-8")
        module = ast.parse(source)
        function = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_execute_delete"
        )
        isolated = ast.Module(body=[function], type_ignores=[])
        ast.fix_missing_locations(isolated)
        namespace = {
            "logger": logging.getLogger(__name__),
            "_verify_ownership": AsyncMock(return_value={
                "channel_name": "test", "channel_id": -10022,
            }),
        }
        exec(compile(isolated, "handlers/handlers_channels_delete.py", "exec"),
             namespace)

        db = type("DB", (), {})()
        db.fetchval = AsyncMock(side_effect=[1, 1])
        db.delete_channel = AsyncMock(return_value=False)
        db.add_admin_log = AsyncMock()
        namespace["DB"] = db

        result = await namespace["_execute_delete"](22, 7)

        self.assertIs(result, False)
        db.delete_channel.assert_awaited_once_with(7, 22)
        db.add_admin_log.assert_not_awaited()
        self.assertFalse(any(
            "DELETE FROM user_channels" in str(call)
            for call in db.fetchval.await_args_list
        ))

    async def test_claimed_rows_are_protected_from_reset_and_delete_paths(self):
        source = Path("database_channels_posts.py").read_text(encoding="utf-8")
        callback = Path("handlers/handlers_callback.py").read_text(
            encoding="utf-8")
        reset_start = source.index("    async def reset_posts(")
        reset_end = source.index("    async def ", reset_start + 10)
        reset_code = source[reset_start:reset_end]
        delete_post_start = source.index("    async def delete_post(")
        delete_post_end = source.index(
            "    async def reset_posts(", delete_post_start)
        delete_post_code = source[delete_post_start:delete_post_end]
        delete_channel_start = source.index("    async def delete_channel(")
        delete_channel_end = source.index(
            "    # ═", delete_channel_start)
        delete_channel_code = source[delete_channel_start:delete_channel_end]

        self.assertIn("COALESCE(published, 0) IN (0, 1)", reset_code)
        self.assertIn("WHERE id = ? AND published = 0",
                      source[source.index("    async def increment_post_fail("):
                             source.index("    async def delete_post(")])
        self.assertIn("COALESCE(published, 0) <> 2", delete_post_code)
        self.assertIn("published = 2", delete_channel_code)
        self.assertIn("FOR UPDATE", delete_channel_code)
        self.assertIn("SET id = id", delete_channel_code)
        clear_start = callback.index("            if base_data == CB.POST_CLEAR:")
        clear_end = callback.index(
            "            if base_data == CB.PUB_ALL:", clear_start)
        self.assertIn("published = 2", callback[clear_start:clear_end])
        self.assertIn("COALESCE(published, 0) <> 2", callback[clear_start:clear_end])
        self.assertIn("قيد الإرسال/نتيجة غير محسومة",
                      callback[callback.index("async def _show_post_list"):
                               callback.index("async def _show_admin_channels")])


    async def test_claim_release_uses_same_parent_channel_lock_as_claim(self):
        release = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "release_post_publish_claim",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1])
        db._execute_with_conn = AsyncMock(return_value=1)
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await release(db, 91, 22)

        self.assertIs(result, True)
        lock_sql = db._fetchval_with_conn.await_args_list[0].args[1]
        claim_sql = db._fetchval_with_conn.await_args_list[1].args[1]
        update_sql = db._execute_with_conn.await_args.args[1]
        self.assertIn("FOR UPDATE", lock_sql)
        self.assertIn("published = 2", claim_sql)
        self.assertIn("id = ? AND channel_db_id = ? AND published = 2",
                      update_sql)
        self.assertEqual(db._execute_with_conn.await_args.args[2:],
                         (91, 22))
        db._invalidate_post_cache.assert_awaited_once_with(91)





    async def test_stale_recovery_releases_only_expired_pre_delivery_claims(self):
        recover = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "release_expired_pre_delivery_claims",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._execute_with_conn = AsyncMock(side_effect=[1, 1])
        db._fetchval_with_conn = AsyncMock(return_value=22)
        db._fetchall_with_conn = AsyncMock(return_value=[{"id": 91}])
        db._invalidate_post_cache = AsyncMock()

        with patch.object(database, "DB_TYPE", "sqlite"):
            result = await recover(db, 22, lease_seconds=600)

        self.assertEqual(result, 1)
        select_sql = db._fetchall_with_conn.await_args.args[1]
        update_sql = db._execute_with_conn.await_args.args[1]
        self.assertIn("publish_claimed_at IS NOT NULL", select_sql)
        self.assertIn("COALESCE(publish_delivery_started, 0) = 0", select_sql)
        self.assertIn("publish_claimed_at <= ?", update_sql)
        self.assertIn("publish_delivery_started = 0", update_sql)
        db._invalidate_post_cache.assert_awaited_once_with(91)

    async def test_delivery_start_marker_requires_current_claim_version(self):
        mark_started = _method(
            "database_channels_posts.py",
            "ChannelsPostsMixin",
            "mark_publish_delivery_started",
        )
        db = type("DB", (), {})()

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._execute_with_conn = AsyncMock(side_effect=[1, 1])
        db._fetchval_with_conn = AsyncMock(return_value=22)

        with patch.object(database, "DB_TYPE", "sqlite"):
            result = await mark_started(db, 91, 22, claim_version=7)

        self.assertTrue(result)
        update_sql = db._execute_with_conn.await_args_list[1].args[1]
        self.assertIn("publish_delivery_started = 1", update_sql)
        self.assertIn("publish_claim_version = ?", update_sql)
        self.assertEqual(
            db._execute_with_conn.await_args_list[1].args[2:],
            (91, 22, 7),
        )

    async def test_sender_marks_claim_before_first_telegram_request(self):
        send = _method("utils.py", "BackgroundTasks", "_publish_post")
        events = []

        async def mark_started():
            events.append("marker")
            return True

        async def send_photo(*args, **kwargs):
            events.append("telegram")
            return object()

        bot = type("Bot", (), {})()
        bot.send_photo = AsyncMock(side_effect=send_photo)

        result = await send(
            bot, -10022,
            {"id": 91, "text": "caption", "media_type": "photo",
             "media_file_id": "file-id"},
            before_send=mark_started,
        )

        self.assertIs(result, True)
        self.assertEqual(events, ["marker", "telegram"])

    async def test_sender_blocks_telegram_when_claim_marker_is_rejected(self):
        send = _method("utils.py", "BackgroundTasks", "_publish_post")
        bot = type("Bot", (), {})()
        bot.send_photo = AsyncMock(return_value=object())

        result = await send(
            bot, -10022,
            {"id": 91, "text": "caption", "media_type": "photo",
             "media_file_id": "file-id"},
            before_send=AsyncMock(return_value=False),
        )

        self.assertIs(result, False)
        bot.send_photo.assert_not_awaited()

    async def test_no_eligible_post_invalidates_cached_due_channel_list(self):
        db = type("DB", (), {})()
        db.release_expired_pre_delivery_claims = AsyncMock()
        db.get_next_post = AsyncMock(return_value=None)
        cache = {-10022: [{"id": 91}]}
        logger = type("Logger", (), {"info": Mock()})()
        background_tasks = type(
            "BackgroundTasks",
            (),
            {"_unwrap_get_next_post": staticmethod(lambda result: (None, False))},
        )

        publish = _method(
            "utils.py",
            "BackgroundTasks",
            "_publish_single_channel",
            extra_globals={
                "DB": db,
                "BackgroundTasks": background_tasks,
                "_channels_publish_cache": cache,
                "logger": logger,
            },
        )

        result = await publish(
            object(), {"id": 22, "user_id": 7, "channel_id": -10022},
            0, has_sub=True,
        )

        self.assertIs(result, False)
        self.assertEqual(cache, {})
        db.release_expired_pre_delivery_claims.assert_awaited_once_with(22)
        db.get_next_post.assert_awaited_once_with(22, require_due_schedule=True)
        logger.info.assert_called_once()
        self.assertIn(
            "AUTO-PUBLISH-CHANNEL-CACHE-INVALIDATED",
            logger.info.call_args.args[0],
        )


    async def test_subscription_database_error_retries_channel_instead_of_skipping(self):
        db = type("DB", (), {})()
        db.has_active_subscription = AsyncMock(
            side_effect=RuntimeError("temporary database outage")
        )
        logger = type("Logger", (), {"warning": Mock()})()
        background_tasks = type(
            "BackgroundTasks",
            (),
            {"_unwrap_get_next_post": staticmethod(lambda result: (None, False))},
        )

        publish = _method(
            "utils.py",
            "BackgroundTasks",
            "_publish_single_channel",
            extra_globals={
                "DB": db,
                "BackgroundTasks": background_tasks,
                "logger": logger,
            },
        )

        result = await publish(
            object(),
            {"id": 22, "user_id": 7, "channel_id": -10022},
            0,
            has_sub=None,
        )

        self.assertEqual(result, "db_retry")
        db.has_active_subscription.assert_awaited_once_with(7)
        logger.warning.assert_called_once()
        self.assertIn(
            "AUTO-PUBLISH-SUBSCRIPTION-DB-RETRY",
            logger.warning.call_args.args[0],
        )

if __name__ == "__main__":
    unittest.main()