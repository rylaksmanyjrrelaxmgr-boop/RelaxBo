"""Tests for the shared single-flight diagnostic runner."""

import asyncio
import ast
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import diagnostic_runner


ROOT = Path(__file__).resolve().parents[1]


class SharedDiagnosticRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lock_patch = patch.object(diagnostic_runner, "_DIAGNOSTIC_LOCK", asyncio.Lock())
        self.active_patch = patch.object(diagnostic_runner, "_ACTIVE_DIAGNOSTIC_TASK", None)
        self.children_patch = patch.object(diagnostic_runner, "_ACTIVE_DIAGNOSTIC_CHILD_TASKS", set())
        self.lock_patch.start()
        self.active_patch.start()
        self.children_patch.start()
        self.addCleanup(self.children_patch.stop)
        self.addCleanup(self.active_patch.stop)
        self.addCleanup(self.lock_patch.stop)

    async def _wait_until_idle(self):
        deadline = asyncio.get_running_loop().time() + 2.0
        while diagnostic_runner._DIAGNOSTIC_LOCK.locked():
            if asyncio.get_running_loop().time() >= deadline:
                self.fail("diagnostic lock did not release after all work completed")
            await asyncio.sleep(0.005)

    async def test_timed_out_thread_keeps_lock_until_worker_finishes(self):
        started = threading.Event()
        release = threading.Event()

        def slow_worker():
            started.set()
            release.wait(2.0)
            return "finished"

        async def diagnostic():
            return await diagnostic_runner.run_diagnostic_thread(
                slow_worker, name="slow-thread-test"
            )

        with self.assertRaises(asyncio.TimeoutError):
            await diagnostic_runner.run_bounded_diagnostic(
                "thread-timeout", diagnostic, timeout=0.02
            )

        self.assertTrue(started.wait(1.0))
        self.assertTrue(diagnostic_runner._DIAGNOSTIC_LOCK.locked())
        self.assertEqual(len(diagnostic_runner._ACTIVE_DIAGNOSTIC_CHILD_TASKS), 1)

        with self.assertRaises(diagnostic_runner.DiagnosticBusyError):
            await diagnostic_runner.run_bounded_diagnostic(
                "overlap", lambda: asyncio.sleep(0), timeout=0.1
            )

        release.set()
        await self._wait_until_idle()
        self.assertFalse(diagnostic_runner._ACTIVE_DIAGNOSTIC_CHILD_TASKS)

    async def test_orphaned_thread_worker_blocks_new_diagnostic(self):
        started = threading.Event()
        release = threading.Event()

        def slow_worker():
            started.set()
            release.wait(2.0)
            return "finished"

        worker = asyncio.create_task(
            diagnostic_runner.run_diagnostic_thread(
                slow_worker, name="orphan-thread-test"
            )
        )
        self.assertTrue(await asyncio.to_thread(started.wait, 1.0))

        with self.assertRaises(diagnostic_runner.DiagnosticBusyError):
            await diagnostic_runner.run_bounded_diagnostic(
                "must-wait-for-orphan", lambda: asyncio.sleep(0), timeout=0.1
            )

        release.set()
        self.assertEqual(await worker, "finished")
        await self._wait_until_idle()
        self.assertFalse(diagnostic_runner._ACTIVE_DIAGNOSTIC_CHILD_TASKS)

    async def test_successful_diagnostic_releases_lock(self):
        result = await diagnostic_runner.run_bounded_diagnostic(
            "fast", lambda: asyncio.sleep(0, result={"ok": True}), timeout=1.0
        )
        self.assertEqual(result, {"ok": True})
        await self._wait_until_idle()

    async def test_caller_cancellation_does_not_cancel_active_diagnostic(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_diagnostic():
            started.set()
            await release.wait()
            return "done"

        caller = asyncio.create_task(
            diagnostic_runner.run_bounded_diagnostic("caller-cancel", slow_diagnostic, timeout=2.0)
        )
        await asyncio.wait_for(started.wait(), timeout=1.0)
        caller.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller

        self.assertTrue(diagnostic_runner._DIAGNOSTIC_LOCK.locked())
        active = diagnostic_runner._ACTIVE_DIAGNOSTIC_TASK
        self.assertIsNotNone(active)
        self.assertFalse(active.cancelled())
        self.assertFalse(
            await diagnostic_runner.shutdown_diagnostics(timeout=0.02)
        )
        release.set()
        await active
        await self._wait_until_idle()
        self.assertTrue(
            await diagnostic_runner.shutdown_diagnostics(timeout=0.1)
        )

    def test_user_facing_diagnostic_handlers_use_shared_runner(self):
        analytics = ast.parse(
            (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
        )
        expected = {"show_full_health", "show_latency", "show_databases"}
        found = {}
        for node in ast.walk(analytics):
            if isinstance(node, ast.AsyncFunctionDef) and node.name in expected:
                found[node.name] = {
                    child.func.id
                    for child in ast.walk(node)
                    if isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Name)
                }
        self.assertEqual(set(found), expected)
        for name in expected:
            self.assertIn("run_bounded_diagnostic", found[name], name)

        commands = ast.parse(
            (ROOT / "handlers" / "handlers_command.py").read_text(
                encoding="utf-8"
            )
        )
        db_diag = next(
            node for node in ast.walk(commands)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "db_diag"
        )
        calls = {
            child.func.id
            for child in ast.walk(db_diag)
            if isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
        }
        self.assertIn("run_bounded_diagnostic", calls)

    def test_db_diagnostics_routes_blocking_threads_through_tracker(self):
        source = (ROOT / "db_diagnostics.py").read_text(encoding="utf-8")
        self.assertIn("from diagnostic_runner import run_diagnostic_thread", source)
        self.assertNotIn("asyncio.to_thread(", source)


if __name__ == "__main__":
    unittest.main()
