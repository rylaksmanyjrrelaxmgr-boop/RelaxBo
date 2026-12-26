"""Regression test that /health never blocks the event loop for CPU sampling."""

import ast
import asyncio
import logging
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]


def _load_health(namespace):
    source = (ROOT / "handlers/handlers_command.py").read_text(
        encoding="utf-8"
    )
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "CommandHandlers"
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "health"
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "handlers/handlers_command.py", "exec"), namespace)
    return namespace["health"]


class HealthCpuNonBlockingTests(unittest.IsolatedAsyncioTestCase):
    async def test_cpu_sampling_runs_outside_event_loop(self):
        called = []

        class FakeProcess:
            def memory_info(self):
                return SimpleNamespace(rss=1024 * 1024)

            def cpu_percent(self, interval=0.5):
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    called.append("worker-thread")
                    return 12.5
                called.append("event-loop")
                raise AssertionError("blocking CPU sampler ran on event loop")

        psutil_module = types.ModuleType("psutil")
        psutil_module.Process = FakeProcess

        namespace = {
            "asyncio": asyncio,
            "Update": object,
            "ContextTypes": SimpleNamespace(DEFAULT_TYPE=object),
            "CONFIG": SimpleNamespace(is_developer=lambda user_id: True),
            "_BOT_METRICS": {"started_at": 1.0},
            "DB": SimpleNamespace(_pool=None),
            "safe_send": AsyncMock(),
            "logger": logging.getLogger(__name__),
        }
        handler = _load_health(namespace)
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=9001),
            effective_chat=SimpleNamespace(id=9001),
        )
        context = SimpleNamespace(bot=object())

        with patch.dict(sys.modules, {"psutil": psutil_module}):
            await handler(update, context)

        self.assertEqual(called, ["worker-thread"])
        namespace["safe_send"].assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
