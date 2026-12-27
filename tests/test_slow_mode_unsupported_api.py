"""Regression tests for Telegram's unsupported slow-mode Bot API method."""
import ast
import copy
import logging
import os
from pathlib import Path
import re
import sys
import time
import types
import unittest
from unittest.mock import Mock, patch


class _FakeSession:
    instances = []

    def __init__(self, *args, **kwargs):
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


class SlowModeUnsupportedApiTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        source_path = (
            Path(__file__).resolve().parents[1]
            / "handlers"
            / "handlers_message.py"
        )
        source = ast.parse(source_path.read_text(encoding="utf-8"))
        handlers_class = next(
            node for node in source.body
            if isinstance(node, ast.ClassDef)
            and node.name == "MessageHandlers"
        )
        method = next(
            node for node in handlers_class.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_apply_slow_mode"
        )
        isolated_class = ast.ClassDef(
            name="MessageHandlers",
            bases=[],
            keywords=[],
            body=[copy.deepcopy(method)],
            decorator_list=[],
        )
        isolated_module = ast.fix_missing_locations(
            ast.Module(body=[isolated_class], type_ignores=[])
        )
        cls.namespace = {
            "staticmethod": staticmethod,
            "time": time,
            "os": os,
            "re": re,
            "logger": Mock(),
            "_as_bool": lambda value, default=False: (
                bool(value) if value is not None else default
            ),
            "_SLOW_MODE_AUTO": True,
            "_SLOW_MODE_UNSUPPORTED": False,
            "_SLOW_MODE_LAST_WARN_TS": 0.0,
            "_BOT_DATA_SLOW_MODE_PRUNE_THRESHOLD": 100000,
            "_BOT_DATA_SLOW_MODE_PRUNE_COOLDOWN": 60.0,
        }
        exec(
            compile(isolated_module, str(source_path), "exec"),
            cls.namespace,
        )

    def setUp(self):
        self.namespace["_SLOW_MODE_UNSUPPORTED"] = False
        self.namespace["_SLOW_MODE_LAST_WARN_TS"] = 0.0
        self.namespace["logger"] = Mock()
        _FakeSession.instances.clear()

    def _context(self, bot):
        return types.SimpleNamespace(bot=bot, bot_data={})

    async def test_missing_bot_method_disables_without_raw_http_fallback(self):
        fake_aiohttp = types.ModuleType("aiohttp")
        fake_aiohttp.ClientSession = _FakeSession
        fake_aiohttp.ClientTimeout = lambda total: total
        bot = types.SimpleNamespace(token="test-token")
        handlers = self.namespace["MessageHandlers"]
        settings = {"slow_mode": True, "slow_mode_seconds": 30}

        with patch.dict(sys.modules, {"aiohttp": fake_aiohttp}):
            await handlers._apply_slow_mode(
                self._context(bot), -100123, settings
            )
            await handlers._apply_slow_mode(
                self._context(bot), -100123, settings
            )

        self.assertTrue(self.namespace["_SLOW_MODE_UNSUPPORTED"])
        self.assertEqual(
            _FakeSession.instances,
            [],
            "unsupported method must not trigger a raw HTTP fallback",
        )

    async def test_not_found_error_disables_repeated_method_calls(self):
        calls = []

        async def unsupported_method(*, chat_id, slow_mode_delay):
            calls.append((chat_id, slow_mode_delay))
            raise RuntimeError("setChatSlowModeDelay: Not Found")

        bot = types.SimpleNamespace(
            token="test-token",
            set_chat_slow_mode_delay=unsupported_method,
        )
        handlers = self.namespace["MessageHandlers"]
        settings = {"slow_mode": True, "slow_mode_seconds": 30}

        await handlers._apply_slow_mode(
            self._context(bot), -100456, settings
        )
        await handlers._apply_slow_mode(
            self._context(bot), -100456, settings
        )

        self.assertTrue(self.namespace["_SLOW_MODE_UNSUPPORTED"])
        self.assertEqual(calls, [(-100456, 30)])


if __name__ == "__main__":
    unittest.main()
