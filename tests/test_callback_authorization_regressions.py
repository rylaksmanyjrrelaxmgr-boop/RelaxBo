"""Security and state-lifecycle regression tests for callback/message handlers."""

import ast
import asyncio
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock


ROOT = Path(__file__).resolve().parents[1]


def _load_method(path, class_name, method_name, namespace):
    source = (ROOT / path).read_text(encoding="utf-8")
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == method_name
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, str(ROOT / path), "exec"), namespace)
    return namespace[method_name]


def _common_namespace():
    async def trans(key, lang, default):
        return default

    async def send(*args, **kwargs):
        return None

    return {
        "_trans": trans,
        "safe_send": send,
        "safe_edit": AsyncMock(),
        "logger": logging.getLogger(__name__),
        "_coerce_int": lambda value, default=0: int(value or default),
        "asyncio": asyncio,
    }


class CallbackAuthorizationRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_reply_reset_rechecks_group_admin_before_database_write(self):
        namespace = _common_namespace()
        namespace["is_authorized_in_group"] = AsyncMock(return_value=False)
        namespace["DB"] = SimpleNamespace(execute=AsyncMock())
        handler = _load_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers",
            "_handle_auto_reply",
            namespace,
        )
        query = SimpleNamespace(data="auto_reply_reset:-100123")
        context = SimpleNamespace(
            user_data={"auto_chat": -100123},
            bot=object(),
        )

        await handler(None, context, query, 7001, "ar")

        namespace["is_authorized_in_group"].assert_awaited_once_with(
            context.bot, -100123, 7001
        )
        namespace["DB"].execute.assert_not_awaited()
        self.assertNotIn("auto_chat", context.user_data)

    async def test_legacy_penalty_callback_requires_developer(self):
        namespace = _common_namespace()
        namespace["CONFIG"] = SimpleNamespace(
            is_developer=lambda user_id: False
        )
        namespace["StateManager"] = SimpleNamespace(set=Mock())
        namespace["UserState"] = SimpleNamespace(
            WAIT_PENALTY_DURATION="WAIT_PENALTY_DURATION"
        )
        handler = _load_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers",
            "_handle_advanced_actions",
            namespace,
        )
        query = SimpleNamespace(data="pen_mute")
        context = SimpleNamespace(user_data={}, bot=object())

        await handler(None, context, query, 7002, "ar")

        namespace["StateManager"].set.assert_not_called()
        self.assertNotIn("penalty_type", context.user_data)
        namespace["safe_edit"].assert_awaited_once()

    async def test_contest_winner_callback_requires_developer(self):
        namespace = _common_namespace()
        namespace["CONFIG"] = SimpleNamespace(
            is_developer=lambda user_id: False
        )
        namespace["CB"] = SimpleNamespace(
            DECLARE_WINNER_SEL="declare_winner_sel"
        )
        namespace["DB"] = SimpleNamespace(
            select_random_contest_participant=AsyncMock(return_value=9001)
        )
        handler = _load_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers",
            "_handle_contests",
            namespace,
        )
        query = SimpleNamespace(data="declare_winner_sel:88")
        context = SimpleNamespace(bot=object(), user_data={})

        await handler(None, context, query, 7003, "ar")

        namespace["DB"].select_random_contest_participant.assert_not_awaited()
        namespace["safe_edit"].assert_awaited_once()

    async def test_contest_winner_uses_existing_database_mixin_method(self):
        namespace = _common_namespace()
        namespace["CONFIG"] = SimpleNamespace(
            is_developer=lambda user_id: True
        )
        namespace["CB"] = SimpleNamespace(
            DECLARE_WINNER_SEL="declare_winner_sel"
        )
        namespace["DB"] = SimpleNamespace(
            select_random_contest_participant=AsyncMock(return_value=9002),
            declare_winner=AsyncMock(return_value=True),
        )
        namespace["_fmt"] = lambda template, **kwargs: (
            template.format(**kwargs)
        )
        handler = _load_method(
            "handlers/handlers_callback.py",
            "CallbackHandlers",
            "_handle_contests",
            namespace,
        )
        query = SimpleNamespace(data="declare_winner_sel:89")
        context = SimpleNamespace(bot=object(), user_data={})

        await handler(None, context, query, 7004, "ar")

        namespace["DB"].declare_winner.assert_awaited_once_with(89, 9002)
        namespace["safe_edit"].assert_awaited_once()


class MessageAuthorizationRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_save_rechecks_group_admin_before_database_write(self):
        namespace = _common_namespace()
        namespace["is_authorized_in_group"] = AsyncMock(return_value=False)
        namespace["DB"] = SimpleNamespace(
            add_auto_reply=AsyncMock(return_value=True)
        )
        namespace["MessageHandlers"] = SimpleNamespace(
            _finalize_ban_add=AsyncMock()
        )
        handler = _load_method(
            "handlers/handlers_message.py",
            "MessageHandlers",
            "_save_reply_and_finish",
            namespace,
        )
        context = SimpleNamespace(bot=object(), user_data={})

        await handler(
            None, context, -100125, "hello", "world", "ar", 7005
        )

        namespace["is_authorized_in_group"].assert_awaited_once_with(
            context.bot, -100125, 7005
        )
        namespace["DB"].add_auto_reply.assert_not_awaited()
        namespace["MessageHandlers"]._finalize_ban_add.assert_awaited_once()

    async def test_auto_reply_delete_rechecks_group_admin(self):
        namespace = _common_namespace()
        namespace["is_authorized_in_group"] = AsyncMock(return_value=False)
        namespace["StateManager"] = SimpleNamespace(clear=Mock())
        namespace["DB"] = SimpleNamespace(execute=AsyncMock())
        async def ensure_lang(update, context):
            return "ar"
        namespace["_ensure_lang"] = ensure_lang
        handler = _load_method(
            "handlers/handlers_message.py",
            "MessageHandlers",
            "_handle_wait_auto_del_text",
            namespace,
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=7006),
            effective_message=SimpleNamespace(text="keyword"),
        )
        context = SimpleNamespace(
            user_data={"auto_chat": -100126},
            bot=object(),
        )

        await handler(update, context)

        namespace["DB"].execute.assert_not_awaited()
        self.assertNotIn("auto_chat", context.user_data)
        namespace["StateManager"].clear.assert_called_once_with(7006)

    async def test_penalty_duration_text_rechecks_developer_permission(self):
        namespace = _common_namespace()
        namespace["_is_dev_user"] = lambda user_id: False
        namespace["StateManager"] = SimpleNamespace(clear=Mock())
        namespace["DB"] = SimpleNamespace(set_setting=AsyncMock())
        async def ensure_lang(update, context):
            return "ar"
        namespace["_ensure_lang"] = ensure_lang
        handler = _load_method(
            "handlers/handlers_message.py",
            "MessageHandlers",
            "_handle_wait_penalty_duration_text",
            namespace,
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=7007),
            effective_message=SimpleNamespace(text="3600"),
        )
        context = SimpleNamespace(
            user_data={"penalty_type": "mute"},
            bot=object(),
        )

        await handler(update, context)

        namespace["DB"].set_setting.assert_not_awaited()
        self.assertNotIn("penalty_type", context.user_data)
        namespace["StateManager"].clear.assert_called_once_with(7007)

    async def test_invalid_penalty_duration_keeps_state_for_retry(self):
        namespace = _common_namespace()
        namespace["_is_dev_user"] = lambda user_id: True
        namespace["StateManager"] = SimpleNamespace(clear=Mock())
        namespace["DB"] = SimpleNamespace(set_setting=AsyncMock())
        async def ensure_lang(update, context):
            return "ar"
        namespace["_ensure_lang"] = ensure_lang
        handler = _load_method(
            "handlers/handlers_message.py",
            "MessageHandlers",
            "_handle_wait_penalty_duration_text",
            namespace,
        )
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=7008),
            effective_message=SimpleNamespace(text="not-a-number"),
        )
        context = SimpleNamespace(
            user_data={"penalty_type": "mute", "pending_action": "pen_mute"},
            bot=object(),
        )

        await handler(update, context)

        namespace["DB"].set_setting.assert_not_awaited()
        namespace["StateManager"].clear.assert_not_called()
        self.assertEqual(context.user_data["penalty_type"], "mute")
        self.assertEqual(context.user_data["pending_action"], "pen_mute")


if __name__ == "__main__":
    unittest.main()
