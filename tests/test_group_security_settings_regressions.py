"""Regression tests for group security setting persistence and text states."""

import ast
import asyncio
import logging
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock


ROOT = Path(__file__).resolve().parents[1]


def _load_function(path, name, namespace):
    source = (ROOT / path).read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name
    )
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, str(ROOT / path), "exec"), namespace)
    return namespace[name]


def _translation():
    async def trans(key, lang, default):
        return default
    return trans


class SecurityCallbackSaveTests(unittest.IsolatedAsyncioTestCase):
    async def test_persist_helper_returns_false_when_db_returns_false(self):
        namespace = {
            "DB": SimpleNamespace(
                update_security_settings=AsyncMock(return_value=False)
            ),
            "logger": logging.getLogger(__name__),
        }
        persist = _load_function(
            "handlers/callback_security.py",
            "_persist_security_setting",
            namespace,
        )

        self.assertFalse(await persist(-100123, warn_enabled=1))
        namespace["DB"].update_security_settings.assert_awaited_once_with(
            -100123, warn_enabled=1
        )

    async def test_persist_helper_returns_false_on_database_exception(self):
        db = AsyncMock(side_effect=RuntimeError("db unavailable"))
        namespace = {
            "DB": SimpleNamespace(update_security_settings=db),
            "logger": logging.getLogger(__name__),
        }
        persist = _load_function(
            "handlers/callback_security.py",
            "_persist_security_setting",
            namespace,
        )

        self.assertFalse(await persist(-100124, warn_enabled=1))

    async def test_save_wrapper_does_not_invalidate_or_claim_success_on_false(self):
        invalidate = AsyncMock()
        show_error = AsyncMock()
        namespace = {
            "_persist_security_setting": AsyncMock(return_value=False),
            "_show_error": show_error,
            "SecurityCallbacks": SimpleNamespace(
                _invalidate_security_settings_cache=invalidate
            ),
        }
        save = _load_function(
            "handlers/callback_security.py",
            "_save_security_setting_or_error",
            namespace,
        )

        result = await save(
            SimpleNamespace(), SimpleNamespace(), -100125, "ar",
            warn_enabled=1,
        )

        self.assertFalse(result)
        show_error.assert_awaited_once()
        invalidate.assert_not_awaited()

    async def test_save_wrapper_invalidates_only_after_success(self):
        invalidate = AsyncMock()
        show_error = AsyncMock()
        persist = AsyncMock(return_value=True)
        namespace = {
            "_persist_security_setting": persist,
            "_show_error": show_error,
            "SecurityCallbacks": SimpleNamespace(
                _invalidate_security_settings_cache=invalidate
            ),
        }
        save = _load_function(
            "handlers/callback_security.py",
            "_save_security_setting_or_error",
            namespace,
        )

        result = await save(
            SimpleNamespace(), SimpleNamespace(), -100126, "ar",
            warn_enabled=1,
        )

        self.assertTrue(result)
        persist.assert_awaited_once_with(-100126, warn_enabled=1)
        invalidate.assert_awaited_once_with(-100126)
        show_error.assert_not_awaited()


class GroupSecurityTextStateTests(unittest.IsolatedAsyncioTestCase):
    def _load(self, *, authorized=True, saved=True):
        self.invalidate = AsyncMock()
        self.db_update = AsyncMock(return_value=saved)
        self.auth = AsyncMock(return_value=authorized)
        self.send = AsyncMock()
        self.clear = Mock()
        fake_callback_module = SimpleNamespace(
            SecurityCallbacks=SimpleNamespace(
                _invalidate_security_settings_cache=self.invalidate
            )
        )
        namespace = {
            "StateManager": SimpleNamespace(clear=self.clear),
            "is_authorized_in_group": self.auth,
            "DB": SimpleNamespace(update_security_settings=self.db_update),
            "_safe_edit_or_send": self.send,
            "_trans": _translation(),
            "logger": logging.getLogger(__name__),
            "re": re,
            "Any": object,
        }
        helper = _load_function(
            "handlers/handlers_command.py",
            "_persist_group_security_text_setting",
            namespace,
        )
        return helper, fake_callback_module

    async def test_revoked_admin_is_denied_before_database_write(self):
        helper, fake_module = self._load(authorized=False)
        update = SimpleNamespace()
        context = SimpleNamespace(
            bot=object(), user_data={"security_chat_id": -100201}
        )
        with unittest.mock.patch.dict(
            sys.modules, {"callback_security": fake_module}
        ):
            result = await helper(
                update, context, 7001, "ar", -100201,
                "antiflood_messages", "5",
            )

        self.assertFalse(result)
        self.auth.assert_awaited_once_with(context.bot, -100201, 7001)
        self.db_update.assert_not_awaited()
        self.clear.assert_called_once_with(7001)
        self.send.assert_awaited_once()

    async def test_invalid_numeric_value_keeps_state_for_retry(self):
        helper, fake_module = self._load()
        update = SimpleNamespace()
        context = SimpleNamespace(
            bot=object(), user_data={"security_chat_id": -100202}
        )
        with unittest.mock.patch.dict(
            sys.modules, {"callback_security": fake_module}
        ):
            result = await helper(
                update, context, 7002, "ar", -100202,
                "antiflood_messages", "five",
            )

        self.assertFalse(result)
        self.db_update.assert_not_awaited()
        self.clear.assert_not_called()
        self.send.assert_awaited_once()

    async def test_invalid_night_time_keeps_state_for_retry(self):
        helper, fake_module = self._load()
        update = SimpleNamespace()
        context = SimpleNamespace(
            bot=object(), user_data={"security_chat_id": -100203}
        )
        with unittest.mock.patch.dict(
            sys.modules, {"callback_security": fake_module}
        ):
            result = await helper(
                update, context, 7003, "ar", -100203,
                "night_mode_start", "25:90",
            )

        self.assertFalse(result)
        self.db_update.assert_not_awaited()
        self.clear.assert_not_called()

    async def test_database_false_keeps_state_and_does_not_report_saved(self):
        helper, fake_module = self._load(saved=False)
        update = SimpleNamespace()
        context = SimpleNamespace(
            bot=object(), user_data={"security_chat_id": -100204}
        )
        with unittest.mock.patch.dict(
            sys.modules, {"callback_security": fake_module}
        ):
            result = await helper(
                update, context, 7004, "ar", -100204,
                "antiflood_messages", "5",
            )

        self.assertFalse(result)
        self.db_update.assert_awaited_once_with(
            -100204, antiflood_messages=5
        )
        self.clear.assert_not_called()
        self.invalidate.assert_not_awaited()
        self.send.assert_awaited_once()

    async def test_success_saves_invalidates_and_clears_state(self):
        helper, fake_module = self._load(saved=True)
        update = SimpleNamespace()
        context = SimpleNamespace(
            bot=object(), user_data={"security_chat_id": -100205}
        )
        with unittest.mock.patch.dict(
            sys.modules, {"callback_security": fake_module}
        ):
            result = await helper(
                update, context, 7005, "ar", -100205,
                "night_mode_start", "22:30",
            )

        self.assertTrue(result)
        self.db_update.assert_awaited_once_with(
            -100205, night_mode_start="22:30"
        )
        self.invalidate.assert_awaited_once_with(-100205)
        self.clear.assert_called_once_with(7005)
        self.assertNotIn("security_chat_id", context.user_data)
        self.send.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
