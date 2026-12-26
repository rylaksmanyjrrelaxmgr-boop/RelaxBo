"""Regression tests for bounded single-flight health diagnostics."""

import ast
import asyncio
import logging
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _load_helper():
    source = (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    selected = []
    for node in module.body:
        if isinstance(node, ast.ClassDef) and node.name == "_AnalyticsDiagnosticBusy":
            selected.append(node)
        elif (
            isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_run_bounded_analytics_diagnostic"
        ):
            selected.append(node)

    namespace = {
        "asyncio": asyncio,
        "logger": logging.getLogger(__name__),
        "_ANALYTICS_DIAG_TIMEOUT_SEC": 0.05,
        "_ANALYTICS_DIAG_LOCK": asyncio.Lock(),
        "_ANALYTICS_DIAG_ACTIVE_TASK": None,
    }
    isolated = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "handlers_analytics.py", "exec"), namespace)
    return namespace["_run_bounded_analytics_diagnostic"], namespace


async def _wait_until_idle(namespace):
    async def check():
        while (
            namespace["_ANALYTICS_DIAG_ACTIVE_TASK"] is not None
            or namespace["_ANALYTICS_DIAG_LOCK"].locked()
        ):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(check(), timeout=1.0)


class BoundedAnalyticsDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_keeps_lock_until_cancelled_work_finishes(self):
        run, namespace = _load_helper()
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

        with self.assertRaises(asyncio.TimeoutError):
            await run("slow", slow_diagnostic)

        self.assertTrue(started.is_set())
        await asyncio.wait_for(cancelled.wait(), timeout=1.0)
        self.assertTrue(cancelled.is_set())
        self.assertTrue(namespace["_ANALYTICS_DIAG_LOCK"].locked())
        self.assertIsNotNone(namespace["_ANALYTICS_DIAG_ACTIVE_TASK"])

        with self.assertRaises(namespace["_AnalyticsDiagnosticBusy"]):
            await run("overlap", lambda: asyncio.sleep(0))

        release.set()
        task = namespace["_ANALYTICS_DIAG_ACTIVE_TASK"]
        await task
        await _wait_until_idle(namespace)
        self.assertFalse(namespace["_ANALYTICS_DIAG_LOCK"].locked())

    async def test_successful_diagnostic_releases_single_flight_lock(self):
        run, namespace = _load_helper()

        result = await run("fast", lambda: asyncio.sleep(0, result={"ok": True}))

        self.assertEqual(result, {"ok": True})
        await _wait_until_idle(namespace)
        self.assertIsNone(namespace["_ANALYTICS_DIAG_ACTIVE_TASK"])
        self.assertFalse(namespace["_ANALYTICS_DIAG_LOCK"].locked())

    def test_all_heavy_analytics_views_use_the_bounded_runner(self):
        source = (ROOT / "handlers_analytics.py").read_text(
            encoding="utf-8"
        )
        module = ast.parse(source)
        expected = {"show_full_health", "show_latency", "show_databases"}
        found = set()
        for node in module.body:
            if isinstance(node, ast.AsyncFunctionDef) and node.name in expected:
                if any(
                    isinstance(child, ast.Call)
                    and isinstance(child.func, ast.Name)
                    and child.func.id == "_run_bounded_analytics_diagnostic"
                    for child in ast.walk(node)
                ):
                    found.add(node.name)

        self.assertEqual(found, expected)


if __name__ == "__main__":
    unittest.main()
