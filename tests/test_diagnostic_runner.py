"""Tests for the shared single-flight diagnostic runner."""

import ast
import asyncio
import unittest
from pathlib import Path
from unittest.mock import patch

import diagnostic_runner


ROOT = Path(__file__).resolve().parents[1]


class SharedDiagnosticRunnerTests(unittest.IsolatedAsyncioTestCase):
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
                self.fail("diagnostic lock did not release after task completion")
            await asyncio.sleep(0.005)

    async def test_timeout_keeps_shared_lock_until_underlying_work_finishes(self):
        started = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()

        async def slow_diagnostic():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
                return "finished after cancellation"

        with self.assertRaises(asyncio.TimeoutError):
            await diagnostic_runner.run_bounded_diagnostic(
                "slow", slow_diagnostic, timeout=0.02
            )

        await asyncio.wait_for(started.wait(), timeout=1.0)
        await asyncio.wait_for(cancelled.wait(), timeout=1.0)
        self.assertTrue(diagnostic_runner._DIAGNOSTIC_LOCK.locked())
        self.assertIsNotNone(diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK)

        with self.assertRaises(diagnostic_runner.DiagnosticBusyError):
            await diagnostic_runner.run_bounded_diagnostic(
                "overlap", lambda: asyncio.sleep(0), timeout=0.1
            )

        release.set()
        await diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK
        await self._wait_until_idle()

    async def test_successful_diagnostic_releases_shared_lock(self):
        result = await diagnostic_runner.run_bounded_diagnostic(
            "fast", lambda: asyncio.sleep(0, result={"ok": True}),
            timeout=1.0,
        )
        self.assertEqual(result, {"ok": True})
        await self._wait_until_idle()
        self.assertIsNone(diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK)
        self.assertFalse(diagnostic_runner._DIAGNOSTIC_LOCK.locked())

    async def test_caller_cancellation_retains_lock_until_task_exits(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_diagnostic():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()

        caller = asyncio.create_task(
            diagnostic_runner.run_bounded_diagnostic(
                "cancelled", slow_diagnostic, timeout=2.0
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1.0)
        caller.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller

        self.assertTrue(diagnostic_runner._DIAGNOSTIC_LOCK.locked())
        self.assertIsNotNone(diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK)
        release.set()
        await diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK
        await self._wait_until_idle()

    def test_db_diag_and_analytics_views_share_the_same_runner(self):
        checks = {
            "handlers/handlers_command.py": {"db_diag"},
            "handlers_analytics.py": {
                "show_full_health", "show_latency", "show_databases"
            },
        }
        for path, expected in checks.items():
            module = ast.parse((ROOT / path).read_text(encoding="utf-8"))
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
            self.assertEqual(found, expected, path)


if __name__ == "__main__":
    unittest.main()
