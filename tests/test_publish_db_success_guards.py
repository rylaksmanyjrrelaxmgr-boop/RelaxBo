"""Regression tests for publish persistence success handling."""
import ast
import asyncio
import logging
import unittest
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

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
    async def test_telegram_receipt_is_persisted_for_exact_claim_and_chat(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(return_value=22)
        db._fetchone_with_conn = AsyncMock(return_value={
            "publish_telegram_message_ids": "[10]",
            "publish_telegram_chat_id": None,
            "channel_id": -10022,
        })
        db._execute_with_conn = AsyncMock(return_value=1)

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await db.record_publish_telegram_receipt(
                901, 22, -10022, 11, claim_version=7)

        self.assertIs(result, True)
        args = db._execute_with_conn.await_args.args
        self.assertIn("publish_telegram_message_ids = ?", args[1])
        self.assertEqual(args[2], -10022)
        self.assertEqual(args[3], "[10,11]")
        self.assertEqual(args[5:], (901, 22, 7))

    async def test_telegram_receipt_rejects_wrong_chat_without_writing(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(return_value=22)
        db._fetchone_with_conn = AsyncMock(return_value={
            "publish_telegram_message_ids": "[]",
            "publish_telegram_chat_id": None,
            "channel_id": -10099,
        })
        db._execute_with_conn = AsyncMock()

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await db.record_publish_telegram_receipt(
                901, 22, -10022, 11, claim_version=7)

        self.assertIs(result, False)
        db._execute_with_conn.assert_not_awaited()

    async def test_verified_receipt_reconciliation_completes_only_matching_claim(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(return_value=22)
        db._fetchall_with_conn = AsyncMock(return_value=[{
            "id": 901,
            "publish_claim_version": 7,
            "publish_telegram_message_ids": "[10,11]",
        }])
        db.mark_published_and_advance = AsyncMock(return_value=True)

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await db.reconcile_delivered_publish_claims(22)

        self.assertEqual(result, 1)
        reconcile_sql = db._fetchall_with_conn.await_args.args[1]
        self.assertIn("publish_telegram_delivery_complete = 1", reconcile_sql)
        db.mark_published_and_advance.assert_awaited_once_with(
            22, 901, claim_version=7, raise_on_error=True)

    async def test_auto_sender_persists_receipt_for_every_telegram_chunk(self):
        code = _extract_method("utils.py", "BackgroundTasks", "_publish_post")
        sent_messages = [
            SimpleNamespace(chat=SimpleNamespace(id=-10022), message_id=10),
            SimpleNamespace(chat=SimpleNamespace(id=-10022), message_id=11),
        ]
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=sent_messages)
        )
        before_send = AsyncMock(return_value=True)
        after_send = AsyncMock()
        namespace = {
            "_CAPTION_MEDIA_TYPES": {"photo", "video", "document", "audio", "animation"},
            "Forbidden": type("Forbidden", (Exception,), {}),
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
        }
        exec(code, namespace)

        result = await namespace["_publish_post"](
            bot, -10022, {"id": 901, "text": "x" * 4097},
            before_send=before_send, after_send=after_send,
        )

        self.assertIs(result, True)
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(
            [call.args[0].message_id for call in after_send.await_args_list],
            [10, 11],
        )
        before_send.assert_awaited_once()

    async def test_delivery_complete_requires_matching_saved_receipt(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1])
        db._execute_with_conn = AsyncMock(return_value=1)

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await db.mark_publish_telegram_delivery_complete(
                901, 22, -10022, claim_version=7)

        self.assertTrue(result)
        receipt_sql = db._fetchval_with_conn.await_args_list[1].args[1]
        self.assertIn("publish_telegram_message_ids <> '[]'", receipt_sql)
        self.assertIn("publish_claim_version = ?", receipt_sql)
        update_sql = db._execute_with_conn.await_args.args[1]
        self.assertIn("publish_telegram_delivery_complete = 1", update_sql)

    async def test_delivery_complete_retry_accepts_already_saved_flag(self):
        for db_type in ("mysql", "postgres"):
            with self.subTest(db_type=db_type):
                db = database.Database.__new__(database.Database)

                @asynccontextmanager
                async def transaction():
                    yield object()

                db.transaction = transaction
                # Channel exists, receipt is valid, and the final lookup
                # confirms the exact claim was already marked complete.
                db._fetchval_with_conn = AsyncMock(side_effect=[22, 1, 1])
                db._execute_with_conn = AsyncMock(return_value=0)

                with patch.object(database, "DB_TYPE", db_type):
                    result = await db.mark_publish_telegram_delivery_complete(
                        901, 22, -10022, claim_version=7)

                self.assertIs(result, True)
                self.assertEqual(db._fetchval_with_conn.await_count, 3)
                verify_sql = db._fetchval_with_conn.await_args_list[2].args[1]
                self.assertIn("publish_telegram_delivery_complete = 1", verify_sql)
                self.assertEqual(
                    db._fetchval_with_conn.await_args_list[2].args[2:],
                    (901, 22, 7, -10022),
                )

    async def test_delivery_complete_rejects_zero_rows_when_claim_is_not_complete(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1, None])
        db._execute_with_conn = AsyncMock(return_value=0)

        with patch.object(database, "DB_TYPE", "mysql"):
            result = await db.mark_publish_telegram_delivery_complete(
                901, 22, -10022, claim_version=7)

        self.assertIs(result, False)
        self.assertEqual(db._fetchval_with_conn.await_count, 3)

    async def test_completion_retry_is_idempotent_after_commit_response_loss(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db.fetchval = AsyncMock(return_value=None)
        db._fetchval_with_conn = AsyncMock(side_effect=[22, 1])
        db._execute_with_conn = AsyncMock(return_value=0)

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await db.mark_published_and_advance(
                22, 901, claim_version=7, raise_on_error=True)

        self.assertIs(result, True)
        lookup_sql = db._fetchval_with_conn.await_args_list[1].args[1]
        self.assertIn("published = 1", lookup_sql)
        self.assertEqual(
            db._fetchval_with_conn.await_args_list[1].args[2:],
            (901, 22),
        )
        self.assertEqual(db._fetchval_with_conn.await_count, 2)
        db._execute_with_conn.assert_awaited_once()

    async def test_completion_can_reraise_database_errors_for_safe_retry(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def broken_transaction():
            raise RuntimeError("database unavailable")
            yield object()

        db.transaction = broken_transaction
        db.fetchval = AsyncMock(return_value=None)

        with patch.object(database, "DB_TYPE", "postgres"):
            with self.assertRaisesRegex(
                RuntimeError, "database unavailable"
            ):
                await db.mark_published_and_advance(
                    22, 901, claim_version=7, raise_on_error=True)

            # Existing callers retain the historical bool-return contract.
            self.assertIs(
                await db.mark_published_and_advance(22, 901),
                False,
            )

    async def test_database_mark_requires_post_to_belong_to_channel(self):
        db = database.Database.__new__(database.Database)

        @asynccontextmanager
        async def transaction():
            yield object()

        db.transaction = transaction
        db.fetchval = AsyncMock(return_value=None)
        db._execute_with_conn = AsyncMock(return_value=0)
        db._fetchval_with_conn = AsyncMock(side_effect=[22, None])

        with patch.object(database, "DB_TYPE", "postgres"):
            result = await db.mark_published_and_advance(22, 901)

        self.assertIs(result, False)
        self.assertIn(
            "SELECT id FROM user_channels WHERE id = ? FOR UPDATE",
            db._fetchval_with_conn.await_args_list[0].args[1],
        )
        args = db._execute_with_conn.await_args.args
        self.assertIn("WHERE id = ? AND channel_db_id = ? AND published = 2", args[1])
        self.assertEqual(args[3:], (901, 22))
        self.assertEqual(db._execute_with_conn.await_count, 1)

    async def test_automatic_publish_false_db_result_is_not_success(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 901}),
            reconcile_delivered_publish_claims=AsyncMock(return_value=0),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(return_value=False),
            increment_post_fail=AsyncMock(),
            release_post_publish_claim=AsyncMock(return_value=True),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args, **kwargs):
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
        db.mark_published_and_advance.assert_awaited_once_with(
            22, 901, claim_version=1, raise_on_error=True)
        db.increment_post_fail.assert_not_awaited()

    async def test_automatic_publish_retries_db_confirmation_without_resending(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            get_next_post=AsyncMock(return_value={"id": 902}),
            reconcile_delivered_publish_claims=AsyncMock(return_value=0),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(
                side_effect=[
                    RuntimeError("database timeout"),
                    RuntimeError("connection reset"),
                    True,
                ]
            ),
            increment_post_fail=AsyncMock(),
        )
        publish_post = AsyncMock(return_value=True)

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            _publish_post = publish_post

        sleep = AsyncMock()
        namespace = {
            "DB": db,
            "BackgroundTasks": FakeBackgroundTasks,
            "asyncio": SimpleNamespace(
                sleep=sleep, CancelledError=asyncio.CancelledError),
            "logger": logging.getLogger(__name__),
            "suppress": __import__("contextlib").suppress,
            "safe_send": AsyncMock(),
        }
        exec(code, namespace)

        import sys
        from types import ModuleType
        bot_module = ModuleType("bot")
        bot_module.record_bot_metric = Mock()
        with patch.dict(sys.modules, {"bot": bot_module}):
            result = await namespace["_publish_single_channel"](
                object(), {"id": 22, "channel_id": -10022, "user_id": 7},
                published_count=1, has_sub=True,
            )

        self.assertIs(result, True)
        self.assertEqual(db.mark_published_and_advance.await_count, 3)
        self.assertEqual(
            [call.kwargs["raise_on_error"]
             for call in db.mark_published_and_advance.await_args_list],
            [True, True, True],
        )
        self.assertEqual(
            [call.args for call in sleep.await_args_list],
            [(1.0,), (2.0,)],
        )
        publish_post.assert_awaited_once()
        db.increment_post_fail.assert_not_awaited()

    async def test_automatic_ambiguous_delivery_keeps_claim_without_retry(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 909}),
            reconcile_delivered_publish_claims=AsyncMock(return_value=0),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(),
            release_post_publish_claim=AsyncMock(return_value=True),
            increment_post_fail=AsyncMock(),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args, **kwargs):
                return "ambiguous"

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
        db.claim_post_for_publish.assert_awaited_once_with(
            909, 22, require_due_schedule=True,
            return_claim_version=True)
        db.mark_published_and_advance.assert_not_awaited()
        db.release_post_publish_claim.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()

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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(return_value=False),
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
        db.mark_published_and_advance.assert_awaited_once_with(22, 903, claim_version=1)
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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(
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

    async def test_manual_atomic_confirmation_exception_is_ambiguous(self):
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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(
                side_effect=RuntimeError("atomic schedule confirmation failed")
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
            None, bot, 22, -10022, {"id": 905, "text": "hello"}
        )

        self.assertEqual(result, "db_pending")
        db.mark_published_and_advance.assert_awaited_once_with(22, 905, claim_version=1)
        db.update_last_publish.assert_not_awaited()
        db.update_next_publish.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()
        circuit.record_success.assert_not_called()
        circuit.record_failure.assert_not_called()
        circuit.release_half_open.assert_called_once()

    async def test_manual_sender_rejects_media_without_file_id_before_claim(self):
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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(return_value=True),
            release_post_publish_claim=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(
            send_photo=AsyncMock(),
            send_message=AsyncMock(),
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
            None, bot, 22, -10022,
            {"id": 921, "text": "caption", "media_type": "photo",
             "media_file_id": None},
        )

        self.assertIs(result, False)
        db.claim_post_for_publish.assert_not_awaited()
        bot.send_photo.assert_not_awaited()
        bot.send_message.assert_not_awaited()

    async def test_manual_publish_uses_atomic_post_and_schedule_confirmation(self):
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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(return_value=True),
            mark_post_published=AsyncMock(),
            update_last_publish=AsyncMock(),
            update_next_publish=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock(return_value=object()))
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
            None, bot, 22, -10022, {"id": 915, "text": "hello"}
        )

        self.assertIs(result, True)
        db.claim_post_for_publish.assert_awaited_once_with(
            915, 22, return_claim_version=True)
        db.mark_published_and_advance.assert_awaited_once_with(22, 915, claim_version=1)
        db.mark_post_published.assert_not_awaited()
        db.update_last_publish.assert_not_awaited()
        db.update_next_publish.assert_not_awaited()
        circuit.record_success.assert_called_once()

    async def test_manual_atomic_confirmation_false_is_not_success(self):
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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(return_value=False),
            update_last_publish=AsyncMock(),
            update_next_publish=AsyncMock(),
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
        db.mark_published_and_advance.assert_awaited_once_with(22, 906, claim_version=1)
        db.update_last_publish.assert_not_awaited()
        db.update_next_publish.assert_not_awaited()
        circuit.record_success.assert_not_called()
        circuit.record_failure.assert_not_called()
        circuit.release_half_open.assert_called_once()

    async def test_manual_followup_failure_keeps_claim_and_is_not_success(self):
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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            release_post_publish_claim=AsyncMock(return_value=True),
            mark_post_published=AsyncMock(return_value=True),
            update_last_publish=AsyncMock(return_value=True),
            update_next_publish=AsyncMock(return_value=True),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(
            send_photo=AsyncMock(return_value=object()),
            send_message=AsyncMock(
                side_effect=RuntimeError("follow-up delivery failed")),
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
            None, bot, 22, -10022,
            {"id": 910, "text": "x" * 1100, "media_type": "photo",
             "media_file_id": "file-id"},
        )

        self.assertEqual(result, "db_pending")
        db.claim_post_for_publish.assert_awaited_once_with(
            910, 22, return_claim_version=True)
        db.mark_post_published.assert_not_awaited()
        db.release_post_publish_claim.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()
        circuit.record_success.assert_not_called()
        circuit.release_half_open.assert_called_once()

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


    async def test_claim_is_atomic_and_locks_channel_parent(self):
        code = _extract_method(
            "database_channels_posts.py",
            "ChannelsPostsMixin", "claim_post_for_publish"
        )
        conn = object()

        class FakeDB:
            def __init__(self):
                self.fetches = []
                self.updates = []

            async def _has_removed_at_column(self):
                return False

            @asynccontextmanager
            async def transaction(self):
                yield conn

            async def _fetchval_with_conn(self, connection, query, *params, default=None):
                self.fetches.append((query, params))
                return 0 if "COUNT(*)" in query else 22

            async def _execute_with_conn(self, connection, query, *params):
                self.updates.append((query, params))
                return 1

            async def _invalidate_post_cache(self, post_id):
                return None

        db = FakeDB()
        namespace = {"logger": logging.getLogger(__name__)}
        exec(code, namespace)
        with unittest.mock.patch.object(database, "DB_TYPE", "postgres"):
            result = await namespace["claim_post_for_publish"](db, 920, 22)

        self.assertTrue(result)
        self.assertIn("FOR UPDATE", db.fetches[0][0])
        self.assertEqual(db.fetches[0][1], (22,))
        self.assertIn(
            "WHERE id = ? AND channel_db_id = ? AND published = 0",
            db.updates[0][0],
        )
        self.assertIsNotNone(db.updates[0][1][0])
        self.assertEqual(db.updates[0][1][1:], (920, 22))

    async def test_sqlite_claim_reserves_writer_before_claim_update(self):
        code = _extract_method(
            "database_channels_posts.py",
            "ChannelsPostsMixin", "claim_post_for_publish"
        )
        conn = object()

        class FakeDB:
            def __init__(self):
                self.updates = []
                self.fetches = []

            async def _has_removed_at_column(self):
                return False

            @asynccontextmanager
            async def transaction(self):
                yield conn

            async def _execute_with_conn(self, connection, query, *params):
                self.updates.append((query, params))
                return 1

            async def _fetchval_with_conn(self, connection, query, *params, default=None):
                self.fetches.append((query, params))
                return 0 if "COUNT(*)" in query else 22

            async def _invalidate_post_cache(self, post_id):
                return None

        db = FakeDB()
        namespace = {"logger": logging.getLogger(__name__)}
        exec(code, namespace)
        with unittest.mock.patch.object(database, "DB_TYPE", "sqlite"):
            result = await namespace["claim_post_for_publish"](db, 922, 22)

        self.assertTrue(result)
        self.assertIn(
            "UPDATE user_channels SET id = id WHERE id = ? AND banned = 0",
            db.updates[0][0],
        )
        self.assertIn("UPDATE posts SET published = 2", db.updates[1][0])
        self.assertIn("published = 0", db.updates[1][0])

    async def test_claim_fails_closed_when_channel_was_deleted(self):
        code = _extract_method(
            "database_channels_posts.py",
            "ChannelsPostsMixin", "claim_post_for_publish"
        )
        conn = object()

        class FakeDB:
            @asynccontextmanager
            async def transaction(self):
                yield conn

            async def _fetchval_with_conn(self, connection, query, *params, default=None):
                return None
            async def _has_removed_at_column(self):
                return False

            _execute_with_conn = AsyncMock()
            _invalidate_post_cache = AsyncMock()

        db = FakeDB()
        namespace = {"logger": logging.getLogger(__name__)}
        exec(code, namespace)
        with unittest.mock.patch.object(database, "DB_TYPE", "postgres"):
            result = await namespace["claim_post_for_publish"](db, 921, 22)

        self.assertFalse(result)
        db._execute_with_conn.assert_not_awaited()
        db._invalidate_post_cache.assert_not_awaited()

    async def test_auto_sender_never_retries_after_partial_delivery(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_post"
        )
        rate_after = type(
            "RetryAfter",
            (Exception,),
            {"__init__": lambda self, delay: (
                Exception.__init__(self, "rate limited"),
                setattr(self, "retry_after", delay),
            )[-1]},
        )
        bot = SimpleNamespace(
            send_photo=AsyncMock(return_value=object()),
            send_message=AsyncMock(side_effect=RuntimeError("response lost")),
        )
        namespace = {
            "_CAPTION_MEDIA_TYPES": {"photo", "video", "document", "audio", "animation"},
            "asyncio": asyncio,
            "RetryAfter": rate_after,
            "Forbidden": type("Forbidden", (Exception,), {}),
            "logger": logging.getLogger(__name__),
        }
        exec(code, namespace)
        result = await namespace["_publish_post"](
            bot, -10022,
            {"id": 911, "text": "x" * 1100,
             "media_type": "photo", "media_file_id": "file-id"},
        )

        self.assertEqual(result, "ambiguous")
        bot.send_photo.assert_awaited_once()
        bot.send_message.assert_awaited_once()

    async def test_auto_sender_rejects_media_without_file_id(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_post"
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            send_photo=AsyncMock(),
        )
        namespace = {
            "_CAPTION_MEDIA_TYPES": {"photo", "video", "document", "audio", "animation"},
            "asyncio": asyncio,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "logger": logging.getLogger(__name__),
        }
        exec(code, namespace)
        result = await namespace["_publish_post"](
            bot, -10022,
            {"id": 920, "text": "caption", "media_type": "photo",
             "media_file_id": None},
        )

        self.assertIs(result, False)
        bot.send_photo.assert_not_awaited()
        bot.send_message.assert_not_awaited()

    async def test_auto_sender_forbidden_before_delivery_is_distinct(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_post"
        )
        class ForbiddenError(Exception):
            pass

        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=ForbiddenError("not an admin"))
        )
        namespace = {
            "_CAPTION_MEDIA_TYPES": {"photo", "video", "document", "audio", "animation"},
            "asyncio": asyncio,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": ForbiddenError,
            "logger": logging.getLogger(__name__),
        }
        exec(code, namespace)
        result = await namespace["_publish_post"](
            bot, -10022, {"id": 916, "text": "hello"}
        )

        self.assertEqual(result, "forbidden")
        bot.send_message.assert_awaited_once()

    async def test_auto_sender_forbidden_after_media_keeps_partial_claim(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_post"
        )
        class ForbiddenError(Exception):
            pass

        bot = SimpleNamespace(
            send_photo=AsyncMock(return_value=object()),
            send_message=AsyncMock(side_effect=ForbiddenError("permission changed")),
        )
        namespace = {
            "_CAPTION_MEDIA_TYPES": {"photo", "video", "document", "audio", "animation"},
            "asyncio": asyncio,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": ForbiddenError,
            "logger": logging.getLogger(__name__),
        }
        exec(code, namespace)
        result = await namespace["_publish_post"](
            bot, -10022,
            {"id": 917, "text": "x" * 1100,
             "media_type": "photo", "media_file_id": "file-id"},
        )

        self.assertEqual(result, "forbidden_partial")
        bot.send_photo.assert_awaited_once()
        bot.send_message.assert_awaited_once()

    async def test_auto_sender_rate_limit_before_any_delivery_is_retryable(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_post"
        )

        class RetryAfterError(Exception):
            def __init__(self, delay):
                super().__init__("rate limited")
                self.retry_after = delay

        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=RetryAfterError(10))
        )
        namespace = {
            "_CAPTION_MEDIA_TYPES": {"photo", "video", "document", "audio", "animation"},
            "asyncio": asyncio,
            "RetryAfter": RetryAfterError,
            "Forbidden": type("Forbidden", (Exception,), {}),
            "logger": logging.getLogger(__name__),
        }
        exec(code, namespace)
        result = await namespace["_publish_post"](
            bot, -10022, {"id": 912, "text": "hello"}
        )

        self.assertEqual(result, "rate_limited")
        bot.send_message.assert_awaited_once()

    async def test_automatic_ambiguous_send_keeps_claim_without_retry(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 913}),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            release_post_publish_claim=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(return_value=True),
            increment_post_fail=AsyncMock(),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args, **kwargs):
                return "ambiguous"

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
        db.claim_post_for_publish.assert_awaited_once_with(
            913, 22, require_due_schedule=True,
            return_claim_version=True)
        db.release_post_publish_claim.assert_not_awaited()
        db.mark_published_and_advance.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()

    async def test_auto_forbidden_releases_claim_and_cleans_pending_posts(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 918}),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            ban_channel_after_publish_forbidden=AsyncMock(return_value=True),
            execute=AsyncMock(return_value=1),
            increment_post_fail=AsyncMock(),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args, **kwargs):
                return "forbidden"

        safe_send_mock = AsyncMock()
        namespace = {
            "DB": db,
            "BackgroundTasks": FakeBackgroundTasks,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "suppress": __import__("contextlib").suppress,
            "safe_send": safe_send_mock,
        }
        exec(code, namespace)
        result = await namespace["_publish_single_channel"](
            object(), {"id": 22, "channel_id": -10022, "user_id": 7},
            published_count=0, has_sub=True,
        )

        self.assertIs(result, False)
        db.ban_channel_after_publish_forbidden.assert_awaited_once_with(
            22, 918, release_claim=True, claim_version=1)
        self.assertEqual(db.execute.await_count, 1)
        self.assertIn("DELETE FROM posts", db.execute.await_args.args[0])
        safe_send_mock.assert_awaited_once()

    async def test_auto_forbidden_ban_failure_keeps_claim_and_skips_cleanup(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 922}),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            ban_channel_after_publish_forbidden=AsyncMock(return_value=False),
            execute=AsyncMock(return_value=1),
            increment_post_fail=AsyncMock(),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args, **kwargs):
                return "forbidden"

        safe_send_mock = AsyncMock()
        namespace = {
            "DB": db,
            "BackgroundTasks": FakeBackgroundTasks,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "suppress": __import__("contextlib").suppress,
            "safe_send": safe_send_mock,
        }
        exec(code, namespace)
        result = await namespace["_publish_single_channel"](
            object(), {"id": 22, "channel_id": -10022, "user_id": 7},
            published_count=0, has_sub=True,
        )

        self.assertEqual(result, "db_pending")
        db.ban_channel_after_publish_forbidden.assert_awaited_once_with(
            22, 922, release_claim=True, claim_version=1)
        db.execute.assert_not_awaited()
        safe_send_mock.assert_awaited_once()

    async def test_auto_forbidden_after_partial_delivery_keeps_claim(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 919}),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            ban_channel_after_publish_forbidden=AsyncMock(return_value=True),
            execute=AsyncMock(return_value=1),
            increment_post_fail=AsyncMock(),
        )

        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False

            @staticmethod
            async def _publish_post(*args, **kwargs):
                return "forbidden_partial"

        safe_send_mock = AsyncMock()
        namespace = {
            "DB": db,
            "BackgroundTasks": FakeBackgroundTasks,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "suppress": __import__("contextlib").suppress,
            "safe_send": safe_send_mock,
        }
        exec(code, namespace)
        result = await namespace["_publish_single_channel"](
            object(), {"id": 22, "channel_id": -10022, "user_id": 7},
            published_count=0, has_sub=True,
        )

        self.assertEqual(result, "db_pending")
        db.ban_channel_after_publish_forbidden.assert_awaited_once_with(
            22, 919, release_claim=False, claim_version=1)
        self.assertEqual(db.execute.await_count, 1)
        safe_send_mock.assert_awaited_once()

    async def test_manual_forbidden_bans_before_releasing_claim(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )

        class ForbiddenError(Exception):
            pass

        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
            record_permanent_failure=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            ban_channel_after_publish_forbidden=AsyncMock(return_value=True),
            fetchone=AsyncMock(return_value={"cnt": 0}),
            execute=AsyncMock(return_value=0),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=ForbiddenError("not an admin"))
        )

        async def notify(*args, **kwargs):
            return None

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
            "Forbidden": ForbiddenError,
            "timedelta": timedelta,
            "_MAX_INLINE_SLEEP": 0,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
            "_notify_channel_owner_kicked": notify,
            "ACTIVE_TASKS": set(),
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 920, "text": "hello"}
        )
        await asyncio.sleep(0)

        self.assertIs(result, False)
        db.ban_channel_after_publish_forbidden.assert_awaited_once_with(
            22, 920, release_claim=True, claim_version=1)
        db.fetchone.assert_awaited_once()
        db.execute.assert_not_awaited()

    async def test_manual_forbidden_ban_failure_keeps_claim_and_skips_cleanup(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )

        class ForbiddenError(Exception):
            pass

        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
            record_permanent_failure=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            ban_channel_after_publish_forbidden=AsyncMock(return_value=False),
            fetchone=AsyncMock(return_value={"cnt": 1}),
            execute=AsyncMock(return_value=1),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=ForbiddenError("not an admin"))
        )

        async def notify(*args, **kwargs):
            return None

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
            "Forbidden": ForbiddenError,
            "timedelta": timedelta,
            "_MAX_INLINE_SLEEP": 0,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
            "_notify_channel_owner_kicked": notify,
            "ACTIVE_TASKS": set(),
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 921, "text": "hello"}
        )
        await asyncio.sleep(0)

        self.assertEqual(result, "db_pending")
        db.ban_channel_after_publish_forbidden.assert_awaited_once_with(
            22, 921, release_claim=True, claim_version=1)
        db.fetchone.assert_not_awaited()
        db.execute.assert_not_awaited()

    async def test_manual_retry_after_after_media_delivery_retains_claim(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )

        class RetryAfterError(Exception):
            def __init__(self, delay):
                super().__init__("rate limited")
                self.retry_after = delay

        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
            record_permanent_failure=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            release_post_publish_claim=AsyncMock(return_value=True),
            mark_post_published=AsyncMock(return_value=True),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(
            send_photo=AsyncMock(return_value=object()),
            send_message=AsyncMock(side_effect=RetryAfterError(0)),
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
            "RetryAfter": RetryAfterError,
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "_MAX_INLINE_SLEEP": 0,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022,
            {"id": 914, "text": "x" * 1100,
             "media_type": "photo", "media_file_id": "file-id"},
        )

        self.assertEqual(result, "db_pending")
        bot.send_photo.assert_awaited_once()
        bot.send_message.assert_awaited_once()
        db.release_post_publish_claim.assert_not_awaited()
        db.mark_post_published.assert_not_awaited()
        db.increment_post_fail.assert_not_awaited()


    async def test_auto_sender_rejects_file_id_without_media_type(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_post"
        )
        bot = SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())
        namespace = {
            "_CAPTION_MEDIA_TYPES": {"photo", "video", "document", "audio", "animation"},
            "asyncio": asyncio,
            "RetryAfter": type("RetryAfter", (Exception,), {}),
            "Forbidden": type("Forbidden", (Exception,), {}),
            "logger": logging.getLogger(__name__),
        }
        exec(code, namespace)
        result = await namespace["_publish_post"](
            bot, -10022,
            {"id": 923, "text": "", "media_type": None,
             "media_file_id": "orphan-file-id"},
        )
        self.assertIs(result, False)
        bot.send_message.assert_not_awaited()
        bot.send_photo.assert_not_awaited()

    async def test_manual_sender_rejects_file_id_without_media_type_before_claim(self):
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
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            mark_published_and_advance=AsyncMock(return_value=True),
            release_post_publish_claim=AsyncMock(),
            increment_post_fail=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())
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
            None, bot, 22, -10022,
            {"id": 924, "text": "", "media_type": None,
             "media_file_id": "orphan-file-id"},
        )
        self.assertIs(result, False)
        db.claim_post_for_publish.assert_not_awaited()
        bot.send_message.assert_not_awaited()
        bot.send_photo.assert_not_awaited()

    async def test_auto_rate_limit_releases_claim_without_incrementing_fail_count(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            has_active_subscription=AsyncMock(return_value=True),
            get_next_post=AsyncMock(return_value={"id": 925}),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            release_post_publish_claim=AsyncMock(return_value=True),
            increment_post_fail=AsyncMock(),
        )
        class FakeBackgroundTasks:
            @staticmethod
            def _unwrap_get_next_post(result):
                return result, False
            @staticmethod
            async def _publish_post(*args, **kwargs):
                return "rate_limited"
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
        self.assertIs(result, False)
        db.release_post_publish_claim.assert_awaited_once_with(925, 22, claim_version=1)
        db.increment_post_fail.assert_not_awaited()

    async def test_manual_rate_limit_before_delivery_releases_without_incrementing_fail_count(self):
        code = _extract_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers", "_publish_single"
        )
        class RetryAfterError(Exception):
            def __init__(self, delay):
                super().__init__("rate limited")
                self.retry_after = delay
        circuit = SimpleNamespace(
            is_open=lambda: False,
            record_success=unittest.mock.Mock(),
            record_failure=unittest.mock.Mock(),
            release_half_open=unittest.mock.Mock(),
            record_permanent_failure=unittest.mock.Mock(),
        )
        db = SimpleNamespace(
            claim_post_for_publish=AsyncMock(return_value=1),
            mark_publish_delivery_started=AsyncMock(return_value=True),
            release_post_publish_claim=AsyncMock(return_value=True),
            increment_post_fail=AsyncMock(),
            mark_published_and_advance=AsyncMock(),
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=RetryAfterError(0))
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
            "RetryAfter": RetryAfterError,
            "Forbidden": type("Forbidden", (Exception,), {}),
            "timedelta": timedelta,
            "_MAX_INLINE_SLEEP": 0,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_row_to_dict": lambda value: value,
        }
        exec(code, namespace)
        result = await namespace["_publish_single"](
            None, bot, 22, -10022, {"id": 926, "text": "hello"}
        )
        self.assertIs(result, False)
        db.release_post_publish_claim.assert_awaited_once_with(926, 22, claim_version=1)
        db.increment_post_fail.assert_not_awaited()
        db.mark_published_and_advance.assert_not_awaited()
        bot.send_message.assert_awaited_once()


    async def test_auto_reconciles_delivered_claim_before_expired_subscription_gate(self):
        code = _extract_method(
            "utils.py", "BackgroundTasks", "_publish_single_channel"
        )
        db = SimpleNamespace(
            reconcile_delivered_publish_claims=AsyncMock(return_value=1),
            has_active_subscription=AsyncMock(return_value=False),
            release_expired_pre_delivery_claims=AsyncMock(return_value=0),
        )
        namespace = {
            "DB": db,
            "BackgroundTasks": SimpleNamespace(),
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "suppress": __import__("contextlib").suppress,
            "safe_send": AsyncMock(),
        }
        exec(code, namespace)

        result = await namespace["_publish_single_channel"](
            object(),
            {"id": 22, "channel_id": -10022, "user_id": 7},
            published_count=0,
            has_sub=False,
        )

        self.assertIs(result, False)
        db.reconcile_delivered_publish_claims.assert_awaited_once_with(22)
        db.has_active_subscription.assert_not_awaited()
        db.release_expired_pre_delivery_claims.assert_not_awaited()

if __name__ == "__main__":
    unittest.main()
