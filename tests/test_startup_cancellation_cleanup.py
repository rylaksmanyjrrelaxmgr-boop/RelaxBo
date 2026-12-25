"""Regression tests for cancellation during staggered background startup."""

import ast
import asyncio
import logging
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _load_startup_helper():
    source = (ROOT / "bot.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    helper = next(
        node for node in module.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_start_staggered_background_tasks"
    )
    helper.decorator_list = []
    async def run_task_with_retry(task_func, *args, task_name=""):
        await task_func(*args, task_name=task_name)

    namespace = {
        "asyncio": asyncio,
        "logger": logging.getLogger(__name__),
        "_BG_TASKS_SHUTDOWN_TIMEOUT": 0.1,
        "run_task_with_retry": run_task_with_retry,
    }
    isolated = ast.Module(body=[helper], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "bot.py", "exec"), namespace)
    return namespace["_start_staggered_background_tasks"]


class StartupCancellationCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_during_stagger_cancels_already_started_tasks(self):
        helper = _load_startup_helper()
        started = asyncio.Event()
        never = asyncio.Event()
        tasks = []

        async def long_running_task(*, task_name=""):
            started.set()
            await never.wait()

        specs = [
            ("first", long_running_task, ()),
            ("second", long_running_task, ()),
        ]
        startup = asyncio.create_task(helper(specs, tasks, 30.0))
        await asyncio.wait_for(started.wait(), timeout=1.0)
        startup.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await startup

        self.assertEqual(len(tasks), 1)
        self.assertTrue(tasks[0].done())
        self.assertTrue(tasks[0].cancelled())

    async def test_normal_start_creates_all_tasks(self):
        helper = _load_startup_helper()
        tasks = []

        async def idle_task(*, task_name=""):
            await asyncio.Event().wait()

        specs = [
            ("first", idle_task, ()),
            ("second", idle_task, ()),
        ]
        await helper(specs, tasks, 0.001)

        self.assertEqual(len(tasks), 2)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def test_main_shutdown_finally_covers_task_distribution(self):
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        main = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "main"
        )

        protected = False
        for node in ast.walk(main):
            if not isinstance(node, ast.Try):
                continue
            starts_tasks = any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "_start_staggered_background_tasks"
                for statement in node.body
                for child in ast.walk(statement)
            )
            closes_db = any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "_shutdown_db_pool"
                for statement in node.finalbody
                for child in ast.walk(statement)
            )
            if starts_tasks and closes_db:
                protected = True
                break

        self.assertTrue(
            protected,
            "staggered task startup must be inside the try/finally "
            "that closes the DB pool",
        )


if __name__ == "__main__":
    unittest.main()
