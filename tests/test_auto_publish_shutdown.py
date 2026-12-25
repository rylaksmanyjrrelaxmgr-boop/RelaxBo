"""Regression tests for auto-publish shutdown task retention."""

import ast
import asyncio
import logging
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _load_shutdown():
    source = (ROOT / "utils.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "BackgroundTasks"
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "shutdown_auto_publish"
    )
    isolated_owner = ast.ClassDef(
        name="BackgroundTasks",
        bases=[],
        keywords=[],
        body=[method],
        decorator_list=[],
    )
    isolated = ast.Module(body=[isolated_owner], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {"asyncio": asyncio, "logger": logging.getLogger(__name__)}
    exec(compile(isolated, "utils.py", "exec"), namespace)
    return namespace["BackgroundTasks"]


class AutoPublishShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_keeps_references_to_children_still_running(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_child():
            try:
                started.set()
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                while not release.is_set():
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        continue
                raise

        background_tasks = _load_shutdown()
        task = asyncio.create_task(slow_child())
        background_tasks._auto_publish_tasks = {123: task}
        await started.wait()

        stopped = await background_tasks.shutdown_auto_publish(timeout=0.02)

        self.assertFalse(stopped)
        self.assertIs(background_tasks._auto_publish_tasks.get(123), task)
        self.assertFalse(task.done())

        release.set()
        done, pending = await asyncio.wait({task}, timeout=1.0)
        self.assertFalse(pending)
        self.assertIn(task, done)

        stopped = await background_tasks.shutdown_auto_publish(timeout=1.0)
        self.assertTrue(stopped)
        self.assertFalse(background_tasks._auto_publish_tasks)

    async def test_completed_children_are_removed(self):
        background_tasks = _load_shutdown()
        task = asyncio.create_task(asyncio.sleep(0))
        await task
        background_tasks._auto_publish_tasks = {123: task}

        stopped = await background_tasks.shutdown_auto_publish(timeout=1.0)

        self.assertTrue(stopped)
        self.assertFalse(background_tasks._auto_publish_tasks)


if __name__ == "__main__":
    unittest.main()
