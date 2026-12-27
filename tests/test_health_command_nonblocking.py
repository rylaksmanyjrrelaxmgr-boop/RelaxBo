"""Regression test that /health CPU sampling does not block the event loop."""

import ast
import asyncio
import logging
import sys
import time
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


class HealthCommandNonBlockingTests(unittest.IsolatedAsyncioTestCase):
    async def test_cpu_sampling_yields_to_other_event_loop_tasks(self):
        calls = []

        class FakeProcess:
            def memory_info(self):
                return SimpleNamespace(rss=1024 * 1024)

            def cpu_percent(self, interval=0.0):
                calls.append(interval)
                time.sleep(0.15)
                return 12.5

        fake_psutil = types.ModuleType("psutil")
        fake_psutil.Process = FakeProcess

        namespace = {
            "Update": type("Update", (), {}),
            "ContextTypes": SimpleNamespace(DEFAULT_TYPE=object),
            "CONFIG": SimpleNamespace(is_developer=lambda user_id: True),
            "_BOT_METRICS": {"started_at": time.monotonic()},
            "DB": SimpleNamespace(_pool=None),
            "asyncio": asyncio,
            "safe_send": AsyncMock(),
            "logger": logging.getLogger(__name__),
        }
        handler = _load_health(namespace)
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=7001),
            effective_chat=SimpleNamespace(id=9001),
        )
        context = SimpleNamespace(bot=object())

        ticks = 0
        finished = asyncio.Event()

        async def heartbeat():
            nonlocal ticks
            while not finished.is_set():
                ticks += 1
                await asyncio.sleep(0.01)

        with patch.dict(sys.modules, {"psutil": fake_psutil}):
            ticker = asyncio.create_task(heartbeat())
            try:
                await handler(update, context)
            finally:
                finished.set()
                await ticker

        self.assertEqual(calls, [0.5])
        self.assertGreaterEqual(ticks, 5)
        namespace["safe_send"].assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
