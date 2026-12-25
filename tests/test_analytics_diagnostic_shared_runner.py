"""Regression tests for shared analytics diagnostic serialization."""

import ast
import asyncio
import unittest
from pathlib import Path
from unittest.mock import patch

import diagnostic_runner


ROOT = Path(__file__).resolve().parents[1]


class SharedAnalyticsDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lock_patch = patch.object(
            diagnostic_runner, "_DIAGNOSTIC_LOCK", asyncio.Lock()
        )
        self.active_patch = patch.object(
            diagnostic_runner, "_ACTIVE_DIAGNOSTIC_TASK", None
        )
        self.lock_patch.start()
        self.active_patch.start()
        self.addCleanup(self.active_patch.stop)
        self.addCleanup(self.lock_patch.stop)

    async def _wait_until_idle(self):
        deadline = asyncio.get_running_loop().time() + 1.0
        while (
            diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK is not None
            or diagnostic_runner._DIAGNOSTIC_LOCK.locked()
        ):
            if asyncio.get_running_loop().time() >= deadline:
                self.fail("shared diagnostic runner did not become idle")
            await asyncio.sleep(0.005)

    async def test_timeout_keeps_lock_until_underlying_probe_finishes(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()

        async def slow_probe():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return "finished"

        with self.assertRaises(asyncio.TimeoutError):
            await diagnostic_runner.run_bounded_diagnostic(
                "analytics", slow_probe, timeout=0.02
            )

        await asyncio.wait_for(started.wait(), timeout=1.0)
        await asyncio.wait_for(cancelled.wait(), timeout=1.0)
        self.assertTrue(diagnostic_runner._DIAGNOSTIC_LOCK.locked())
        with self.assertRaises(diagnostic_runner.DiagnosticBusyError):
            await diagnostic_runner.run_bounded_diagnostic(
                "db_diag", lambda: asyncio.sleep(0), timeout=0.1
            )

        release.set()
        await diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK
        await self._wait_until_idle()

    def test_all_slow_analytics_views_use_shared_runner(self):
        source = (ROOT / "handlers_analytics.py").read_text(
            encoding="utf-8"
        )
        module = ast.parse(source)
        expected = {
            "show_full_health", "show_latency", "show_databases"
        }
        found = set()
        for node in ast.walk(module):
            if isinstance(node, ast.AsyncFunctionDef) and node.name in expected:
                if any(
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Name)
                    and child.func.id == "run_bounded_diagnostic"
                    for child in ast.walk(node)
                ):
                    found.add(node.name)
        self.assertEqual(found, expected)


if __name__ == "__main__":
    unittest.main()
