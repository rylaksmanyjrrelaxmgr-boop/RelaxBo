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


class _FakeResponse:
    status = 404

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def json(self):
        return {"ok": False, "description": "Not Found"}


class _FakeSession:
    instances = []

    def __init__(self, timeout=None):
        self.timeout = timeout
        self.post_calls = []
        self.__class__.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def post(self, url, json):
        self.post_calls.append((url, json))
        return _FakeResponse()


class SlowMode404RegressionTests(unittest.IsolatedAsyncioTestCase):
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
            "_as_bool": lambda value, default=False: (bool(value) if value is not None else default),
            "_SLOW_MODE_AUTO": True,
            "_SLOW_MODE_UNSUPPORTED": False,
            "_SLOW_MODE_LAST_WARN_TS": 0.0,
            "_BOT_DATA_SLOW_MODE_PRUNE_THRESHOLD": 100000,
            "_BOT_DATA_SLOW_MODE_PRUNE_COOLDOWN": 60.0,
        }
        exec(compile(isolated_module, str(source_path), "exec"), cls.namespace)

    async def test_404_disables_repeated_unsupported_api_requests(self):
        _FakeSession.instances.clear()
        handlers = self.namespace["MessageHandlers"]
        context = types.SimpleNamespace(
            bot=types.SimpleNamespace(token="test-token"),
            bot_data={},
        )
        settings = {"slow_mode": True, "slow_mode_seconds": 30}

        fake_aiohttp = types.ModuleType("aiohttp")
        fake_aiohttp.ClientTimeout = lambda total: total
        fake_aiohttp.ClientSession = _FakeSession
        with patch.dict(sys.modules, {"aiohttp": fake_aiohttp}):
            await handlers._apply_slow_mode(context, -100123, settings)

        self.assertTrue(
            self.namespace["_SLOW_MODE_UNSUPPORTED"],
            f"slow mode failed before 404 handling: "
            f"{self.namespace['logger'].debug.call_args_list!r}",
        )
        self.assertEqual(len(_FakeSession.instances), 1)
        self.assertEqual(len(_FakeSession.instances[0].post_calls), 1)

        await handlers._apply_slow_mode(context, -100123, settings)

        self.assertEqual(
            len(_FakeSession.instances),
            1,
            "a 404 response must prevent another HTTP session",
        )
        self.assertEqual(len(_FakeSession.instances[0].post_calls), 1)


if __name__ == "__main__":
    unittest.main()
