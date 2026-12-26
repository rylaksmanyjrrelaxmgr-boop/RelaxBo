"""Regression tests for publish persistence success handling."""
import ast
import asyncio
import logging
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import database


def _extract_method(path, class_name, method_name):
    source = Path(path).read_text(encoding="utf-8")
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    method = next(
        node for node in owner.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == method_name
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    return compile(isolated, path, "exec")


class PublishDatabaseSuccessGuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_database_mark_requires_post_to_belong_to_channel(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._execute_with_conn = AsyncMock(return_value=0)

        result = await db.mark_published_and_advance(22, 901)

        self.assertIs(result, False)
        args = db._execute_with_conn.await_args.args
        self.assertIn("WHERE id = ? AND channel_db_id = ?", args[1])
        self.assertEqual(args[3:], (901, 22))
        self.assertEqual(db._execute_with_conn.await_count, 1)

    async def test_manual_mark_rejects_post_owned_by_another_channel(self):
        code = _extract_method(
            "database_channels_posts.py",
            "ChannelsPostsMixin", "mark_post_published"
        )
        db = SimpleNamespace(
            execute=AsyncMock(return_value=0),
            fetchval=AsyncMock(return_value=None),
            _invalidate_post_cache=AsyncMock(),
        )
        namespace = {"logger": logging.getLogger(__name__)}
        exec(code, namespace)
        result = await namespace["mark_post_published"](db, 903, 22)

        self.assertIs(result, False)
        sql, params = db.execute.await_args.args
        self.assertIn("WHERE id = ? AND published = 0 AND channel_db_id = ?", sql)
        self.assertEqual(params[1:], (903, 22))
        db.fetchval.assert_awaited_once_with(
            "SELECT 1 FROM posts WHERE id = ? AND channel_db_id = ?",
            (903, 22),
        )
        db._invalidate_post_cache.assert_not_awaited()

    async def test_automatic_publish_false_db_result_is_not_success(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 901}),
            mark_published_and_advance=AsyncMock(return_value=False),
            increment_post_fail=AsyncMock(),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args):
                return True

        namespace = {
            "DB": db,
            "BackgroundTasks": FakeBackgroundTasks,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "suppress": __import__("contextlib").suppress,
            "safe_send": AsyncMock(),
        }
        exec(code, namespace)
        result = await namespace["_publish_single_channel"](
            object(), {"id": 22, "channel_id": -10022, "user_id": 7},
            published_count=0, has_sub=True,
        )

        self.assertEqual(result, "db_pending")
        db.mark_published_and_advance.assert_awaited_once_with(22, 901)
        db.increment_post_fail.assert_not_awaited()

    async def test_automatic_publish_exceptions_do_not_become_success(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            get_next_post=AsyncMock(return_value={"id": 902}),
            mark_published_and_advance=AsyncMock(
                side_effect=RuntimeError("database unavailable")
            ),
            increment_post_fail=AsyncMock(),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args):
                return True

        namespace = {
            "DB": db,
            "BackgroundTasks": FakeBackgroundTasks,
            "asyncio": SimpleNamespace(sleep=AsyncMock()),
            "logger": logging.getLogger(__name__),
            "suppress": __import__("contextlib").suppress,
            "safe_send": AsyncMock(),
        }
        exec(code, namespace)
        result = await namespace["_publish_single_channel"](
            object(), {"id": 22, "channel_id": -10022, "user_id": 7},
            published_count=1, has_sub=True,
        )

        self.assertEqual(result, "db_pending")
        self.assertEqual(db.mark_published_and_advance.await_count, 3)

    async def test_manual_publish_false_db_result_does_not_advance_schedule(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
            record_permanent_failure=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            fetchval=AsyncMock(return_value=1),
            mark_post_published=AsyncMock(return_value=False),
            update_last_publish=AsyncMock(),
            update_next_publish=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        namespace = {
            "CallbackHandlers": SimpleNamespace(
                _unwrap_get_next_post=lambda value: value
            ),
            "DB": db,
            "_get_publish_circuit": lambda channel_id: circuit,
            "_metrics_inc": unittest.mock.Mock(),
            "MAX_CAPTION_LENGTH": 1024,
            "MAX_MESSAGE_LENGTH": 4096,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 903, "text": "hello"}
        )

        self.assertEqual(result, "db_pending")
        db.mark_post_published.assert_awaited_once_with(903, 22)
        db.update_last_publish.assert_not_awaited()
        db.update_next_publish.assert_not_awaited()
        circuit.record_success.assert_not_called()
        circuit.record_failure.assert_not_called()
        circuit.release_half_open.assert_called_once()

    async def test_manual_publish_db_exception_is_ambiguous_not_send_failure(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            fetchval=AsyncMock(return_value=1),
            mark_post_published=AsyncMock(
                side_effect=RuntimeError("database unavailable")
            ),
            update_last_publish=AsyncMock(),
            update_next_publish=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        namespace = {
            "CallbackHandlers": SimpleNamespace(
                _unwrap_get_next_post=lambda value: value
            ),
            "DB": db,
            "_get_publish_circuit": lambda channel_id: circuit,
            "_metrics_inc": unittest.mock.Mock(),
            "MAX_CAPTION_LENGTH": 1024,
            "MAX_MESSAGE_LENGTH": 4096,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 904, "text": "hello"}
        )

        self.assertEqual(result, "db_pending")
        db.update_last_publish.assert_not_awaited()
        db.update_next_publish.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()
        circuit.record_failure.assert_not_called()
        circuit.release_half_open.assert_called_once()

    async def test_manual_schedule_exception_is_ambiguous_after_mark(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            fetchval=AsyncMock(return_value=1),
            mark_post_published=AsyncMock(return_value=True),
            update_last_publish=AsyncMock(
                side_effect=RuntimeError("schedule write unavailable")
            ),
            update_next_publish=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        namespace = {
            "CallbackHandlers": SimpleNamespace(
                _unwrap_get_next_post=lambda value: value
            ),
            "DB": db,
            "_get_publish_circuit": lambda channel_id: circuit,
            "_metrics_inc": unittest.mock.Mock(),
            "MAX_CAPTION_LENGTH": 1024,
            "MAX_MESSAGE_LENGTH": 4096,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 905, "text": "hello"}
        )

        self.assertEqual(result, "db_pending")
        db.mark_post_published.assert_awaited_once_with(905, 22)
        db.update_next_publish.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()
        circuit.record_success.assert_not_called()
        circuit.record_failure.assert_not_called()
        circuit.release_half_open.assert_called_once()

    async def test_manual_schedule_false_results_are_not_success(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        for failure_at in ("last", "next"):
            with self.subTest(failure_at=failure_at):
                circuit = SimpleNamespace(
                    is_open=lambda: False,
                    record_success=unittest.mock.Mock(),
                    record_failure=unittest.mock.Mock(),
                    release_half_open=unittest.mock.Mock(),
                )
                db = SimpleNamespace(
                    fetchval=AsyncMock(return_value=1),
                    mark_post_published=AsyncMock(return_value=True),
                    update_last_publish=AsyncMock(
                        return_value=(failure_at != "last")),
                    update_next_publish=AsyncMock(
                        return_value=(failure_at != "next")),
                    increment_post_fail=AsyncMock(),
                )
                namespace = {
                    "CallbackHandlers": SimpleNamespace(
                        _unwrap_get_next_post=lambda value: value
                    ),
                    "DB": db,
                    "_get_publish_circuit": lambda channel_id: circuit,
                    "_metrics_inc": unittest.mock.Mock(),
                    "MAX_CAPTION_LENGTH": 1024,
                    "MAX_MESSAGE_LENGTH": 4096,
                    "RetryAfter": type("RetryAfter", (Exception,), {}),
                    "Forbidden": type("Forbidden", (Exception,), {}),
                    "timedelta": timedelta,
                    "asyncio": asyncio,
                    "logger": logging.getLogger(__name__),
                    "_row_to_dict": lambda value: value,
                }
                exec(code, namespace)
                result = await namespace["_publish_single"](
                    None, SimpleNamespace(send_message=AsyncMock()),
                    22, -10022, {"id": 906, "text": "hello"}
                )

                self.assertEqual(result, "db_pending")
                circuit.record_success.assert_not_called()
                circuit.record_failure.assert_not_called()
                circuit.release_half_open.assert_called_once()
                if failure_at == "last":
                    db.update_next_publish.assert_not_awaited()
                else:
                    db.update_next_publish.assert_awaited_once_with(22)

    async def test_manual_publish_rejects_wrong_channel_before_telegram_send(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            fetchval=AsyncMock(return_value=None),
            mark_post_published=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            send_photo=AsyncMock(),
            send_video=AsyncMock(),
            send_document=AsyncMock(),
            send_audio=AsyncMock(),
            send_voice=AsyncMock(),
            send_animation=AsyncMock(),
            send_sticker=AsyncMock(),
            send_video_note=AsyncMock(),
        )
        namespace = {
            "CallbackHandlers": SimpleNamespace(
                _unwrap_get_next_post=lambda value: value
            ),
            "DB": db,
            "_get_publish_circuit": lambda channel_id: circuit,
            "_metrics_inc": unittest.mock.Mock(),
            "MAX_CAPTION_LENGTH": 1024,
            "MAX_MESSAGE_LENGTH": 4096,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 907, "text": "hello"}
        )

        self.assertIs(result, False)
        db.fetchval.assert_awaited_once_with(
            "SELECT 1 FROM posts WHERE id = ? "
            "AND channel_db_id = ? AND published = 0",
            (907, 22),
        )
        for sender in (
            bot.send_message, bot.send_photo, bot.send_video,
            bot.send_document, bot.send_audio, bot.send_voice,
            bot.send_animation, bot.send_sticker, bot.send_video_note,
        ):
            sender.assert_not_awaited()
        db.mark_post_published.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()
        circuit.release_half_open.assert_called_once()
        circuit.record_success.assert_not_called()
        circuit.record_failure.assert_not_called()

    async def test_manual_publish_ownership_check_error_fails_closed(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            fetchval=AsyncMock(side_effect=RuntimeError("db unavailable")),
            mark_post_published=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            send_photo=AsyncMock(),
            send_video=AsyncMock(),
            send_document=AsyncMock(),
            send_audio=AsyncMock(),
            send_voice=AsyncMock(),
            send_animation=AsyncMock(),
            send_sticker=AsyncMock(),
            send_video_note=AsyncMock(),
        )
        namespace = {
            "CallbackHandlers": SimpleNamespace(
                _unwrap_get_next_post=lambda value: value
            ),
            "DB": db,
            "_get_publish_circuit": lambda channel_id: circuit,
            "_metrics_inc": unittest.mock.Mock(),
            "MAX_CAPTION_LENGTH": 1024,
            "MAX_MESSAGE_LENGTH": 4096,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 908, "text": "hello"}
        )

        self.assertIs(result, False)
        db.fetchval.assert_awaited_once()
        for sender in (
            bot.send_message, bot.send_photo, bot.send_video,
            bot.send_document, bot.send_audio, bot.send_voice,
            bot.send_animation, bot.send_sticker, bot.send_video_note,
        ):
            sender.assert_not_awaited()
        db.mark_post_published.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()
        circuit.release_half_open.assert_called_once()
        circuit.record_success.assert_not_called()
        circuit.record_failure.assert_not_called()

    async def test_manual_publish_without_post_id_is_rejected_before_send(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
        )
        namespace = {
            "CallbackHandlers": SimpleNamespace(
                _unwrap_get_next_post=lambda value: value
            ),
            "DB": SimpleNamespace(),
            "_get_publish_circuit": lambda channel_id: circuit,
            "_metrics_inc": unittest.mock.Mock(),
            "MAX_CAPTION_LENGTH": 1024,
            "MAX_MESSAGE_LENGTH": 4096,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"text": "hello"}
        )

        self.assertIs(result, False)
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
