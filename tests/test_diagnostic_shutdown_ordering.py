"""Regression coverage for diagnostic worker shutdown ordering."""
import ast
import asyncio
import logging
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load_shutdown_helper():
    source = (ROOT / "bot.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    selected = [
        node for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_shutdown_main_application_and_group_log"
    ]
    if len(selected) != 1:
        raise AssertionError("shutdown helper not found exactly once")
    module = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {
        "asyncio": asyncio,
        "logger": logging.getLogger(__name__),
    }
    exec(compile(module, "bot.py", "exec"), namespace)
    return namespace["_shutdown_main_application_and_group_log"]


class DiagnosticShutdownOrderingTests(unittest.IsolatedAsyncioTestCase):
    async def test_diagnostics_drain_between_application_stop_and_group_log(self):
        events = []
        helper = _load_shutdown_helper()

        class Updater:
            running = True

            async def stop(self):
                events.append("updater_stop")
                self.running = False

        class App:
            running = True
            updater = Updater()

            async def stop(self):
                events.append("app_stop")
                self.running = False

            async def shutdown(self):
                events.append("app_shutdown")

        async def drain_diagnostics(timeout=3.0):
            events.append("diagnostics")
            return True

        async def shutdown_group_log():
            events.append("group_log")
            return True

        async def shutdown_detectors():
            events.append("detectors")
            return True

        fake_runner = SimpleNamespace(shutdown_diagnostics=drain_diagnostics)
        with patch.dict(sys.modules, {"diagnostic_runner": fake_runner}):
            stopped = await helper(
                App(),
                shutdown_group_log,
                shutdown_detectors=shutdown_detectors,
                dependencies_drained=True,
            )

        self.assertTrue(stopped)
        self.assertEqual(
            events,
            [
                "updater_stop",
                "app_stop",
                "diagnostics",
                "group_log",
                "detectors",
                "app_shutdown",
            ],
        )

    async def test_incomplete_diagnostic_drain_blocks_group_log_and_finalization(self):
        events = []
        helper = _load_shutdown_helper()

        class Updater:
            running = True

            async def stop(self):
                events.append("updater_stop")
                self.running = False

        class App:
            running = True
            updater = Updater()

            async def stop(self):
                events.append("app_stop")
                self.running = False

            async def shutdown(self):
                events.append("app_shutdown")

        async def drain_diagnostics(timeout=3.0):
            events.append("diagnostics")
            return False

        async def shutdown_group_log():
            events.append("group_log")
            return True

        async def shutdown_detectors():
            events.append("detectors")
            return True

        fake_runner = SimpleNamespace(shutdown_diagnostics=drain_diagnostics)
        with patch.dict(sys.modules, {"diagnostic_runner": fake_runner}):
            stopped = await helper(
                App(),
                shutdown_group_log,
                shutdown_detectors=shutdown_detectors,
                dependencies_drained=True,
            )

        self.assertFalse(stopped)
        self.assertEqual(events, ["updater_stop", "app_stop", "diagnostics"])

    async def test_missing_diagnostic_runner_blocks_group_log_and_finalization(self):
        events = []
        helper = _load_shutdown_helper()

        class Updater:
            running = True

            async def stop(self):
                events.append("updater_stop")
                self.running = False

        class App:
            running = True
            updater = Updater()

            async def stop(self):
                events.append("app_stop")
                self.running = False

            async def shutdown(self):
                events.append("app_shutdown")

        async def shutdown_group_log():
            events.append("group_log")
            return True

        async def shutdown_detectors():
            events.append("detectors")
            return True

        with patch.dict(sys.modules, {"diagnostic_runner": None}):
            stopped = await helper(
                App(),
                shutdown_group_log,
                shutdown_detectors=shutdown_detectors,
                dependencies_drained=True,
            )

        self.assertFalse(stopped)
        self.assertEqual(events, ["updater_stop", "app_stop"])


if __name__ == "__main__":
    unittest.main()
