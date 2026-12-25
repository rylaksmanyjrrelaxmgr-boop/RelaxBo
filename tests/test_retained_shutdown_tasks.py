"""Regression tests for retaining unfinished webhook and publish tasks."""

import ast
import asyncio
import logging
import unittest
from pathlib import Path
from typing import Any
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock


ROOT = Path(__file__).resolve().parents[1]


def _load_class_method(path, class_name, method_name, namespace):
    source = (ROOT / path).read_text(encoding="utf-8")
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == method_name
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, path, "exec"), namespace)
    return namespace[method_name]


def _load_function(path, function_name, namespace):
    namespace.setdefault("Any", Any)
    source = (ROOT / path).read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == function_name
    )
    function.decorator_list = []
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, path, "exec"), namespace)
    return namespace[function_name]


class EventLoopExitBoundTests(unittest.TestCase):
    def test_pending_task_cleanup_has_a_hard_deadline(self):
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        helper = next(
            node for node in module.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_cancel_pending_tasks"
        )
        namespace = {
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
        }
        isolated = ast.Module(body=[helper], type_ignores=[])
        ast.fix_missing_locations(isolated)
        exec(compile(isolated, "bot.py", "exec"), namespace)
        cancel_pending = namespace["_cancel_pending_tasks"]

        loop = asyncio.new_event_loop()
        started = asyncio.Event()
        cancelled = asyncio.Event()
        release = asyncio.Event()

        async def stubborn_task():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()

        try:
            task = loop.create_task(stubborn_task())
            loop.run_until_complete(started.wait())

            remaining = cancel_pending(loop, timeout=0.01)

            self.assertEqual(remaining, 1)
            self.assertTrue(cancelled.is_set())
            self.assertFalse(task.done())

            release.set()
            loop.run_until_complete(task)
            self.assertTrue(task.done())
        finally:
            if not loop.is_closed():
                loop.close()


class RetainedWorkerTaskTests(unittest.IsolatedAsyncioTestCase):
    async def test_webhook_stop_timeout_keeps_reference_until_task_finishes(self):
        stop = _load_class_method(
            "webhook_inbox.py",
            "WebhookInboxWorker",
            "stop",
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        cancel_seen = asyncio.Event()
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_worker():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancel_seen.set()
                await release.wait()

        task = asyncio.create_task(slow_worker())
        worker = SimpleNamespace(_stopping=False, _task=task)
        await asyncio.wait_for(started.wait(), timeout=1.0)

        stopped = await stop(worker, timeout=0.01)
        self.assertFalse(stopped)
        self.assertIs(worker._task, task)
        self.assertTrue(cancel_seen.is_set())

        release.set()
        await task
        self.assertTrue(await stop(worker, timeout=0.1))
        self.assertIsNone(worker._task)

    async def test_global_webhook_worker_reference_is_retained_on_timeout(self):
        worker = SimpleNamespace(stop=AsyncMock(return_value=False))
        namespace = {"_WEBHOOK_INBOX_WORKER": worker}
        stop_global = _load_function(
            "webhook_inbox.py", "stop_webhook_inbox_worker", namespace
        )

        stopped = await stop_global(timeout=0.01)

        self.assertFalse(stopped)
        self.assertIs(namespace["_WEBHOOK_INBOX_WORKER"], worker)

        worker.stop = AsyncMock(return_value=True)
        self.assertTrue(await stop_global(timeout=0.1))
        self.assertIsNone(namespace["_WEBHOOK_INBOX_WORKER"])

    async def test_new_webhook_worker_is_not_started_before_old_worker_stops(self):
        old_worker = SimpleNamespace(stop=AsyncMock(return_value=False))
        new_worker = SimpleNamespace(start=AsyncMock())
        factory = Mock(return_value=new_worker)
        namespace = {
            "_WEBHOOK_INBOX_WORKER": old_worker,
            "WebhookInboxWorker": factory,
        }
        start_global = _load_function(
            "webhook_inbox.py", "start_webhook_inbox_worker", namespace
        )

        with self.assertRaisesRegex(RuntimeError, "still processing"):
            await start_global(object(), object(), "postgres")

        factory.assert_not_called()
        new_worker.start.assert_not_awaited()
        self.assertIs(namespace["_WEBHOOK_INBOX_WORKER"], old_worker)

    async def test_auto_publish_timeout_keeps_active_task_reference(self):
        shutdown = _load_class_method(
            "utils.py",
            "BackgroundTasks",
            "shutdown_auto_publish",
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        cancel_seen = asyncio.Event()
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_publish():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancel_seen.set()
                await release.wait()

        task = asyncio.create_task(slow_publish())
        await asyncio.wait_for(started.wait(), timeout=1.0)
        active = {"channel-1": task}
        namespace = SimpleNamespace(_auto_publish_tasks=active)
        shutdown_globals = shutdown.__globals__
        shutdown_globals["BackgroundTasks"] = SimpleNamespace(
            _auto_publish_tasks=active
        )

        await shutdown(timeout=0.01)

        self.assertTrue(cancel_seen.is_set())
        self.assertIs(active.get("channel-1"), task)

        release.set()
        await task
        await shutdown(timeout=0.1)
        self.assertNotIn("channel-1", active)


if __name__ == "__main__":
    unittest.main()
