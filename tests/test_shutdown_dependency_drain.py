import ast
import asyncio
import logging
import unittest
from pathlib import Path
from typing import Optional
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]


def _extract_functions(path, names, namespace):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    selected = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in names
    ]
    found = {node.name for node in selected}
    if found != set(names):
        raise AssertionError(f"missing functions in {path}: {set(names) - found}")
    module = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module)
    exec(compile(module, path, "exec"), namespace)
    return namespace


class ShutdownDependencyDrainTests(unittest.IsolatedAsyncioTestCase):
    def _managed_namespace(self):
        namespace = {
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "Optional": Optional,
            "Application": object,
            "RUNNING": {},
            "_STOPPING_TASKS": {},
        }
        return _extract_functions(
            "managed_bots_runner.py", {"_managed_application_is_running", "stop_one", "stop_all_managed_bots"},
            namespace,
        )

    async def test_managed_bot_running_check_requires_live_app_and_updater(self):
        ns = self._managed_namespace()

        class Updater:
            running = True

        class App:
            running = True
            updater = Updater()

        app = App()
        self.assertTrue(ns["_managed_application_is_running"](app))

        app.updater.running = False
        self.assertFalse(ns["_managed_application_is_running"](app))

        app.updater.running = True
        app.running = False
        self.assertFalse(ns["_managed_application_is_running"](app))

        source = (ROOT / "managed_bots_runner.py").read_text(encoding="utf-8")
        self.assertIn(
            "existing_token == token and _managed_application_is_running(existing)",
            source,
        )
        self.assertIn("attempting safe recovery", source)

    async def test_failed_startup_cleanup_retains_partial_application_handle(self):
        ns = self._managed_namespace()
        ns.update({"_safe_cleanup": None, "RUNNING": {}})
        _extract_functions(
            "managed_bots_runner.py",
            {"_safe_cleanup", "_retain_after_failed_cleanup"},
            ns,
        )

        class Updater:
            running = True
            attempts = 0

            async def stop(self):
                self.attempts += 1
                if self.attempts == 1:
                    raise RuntimeError("temporary updater stop failure")
                self.running = False

        class App:
            running = True

            def __init__(self):
                self.updater = Updater()
                self.shutdown_calls = 0

            async def stop(self):
                self.running = False

            async def shutdown(self):
                self.shutdown_calls += 1

        app = App()
        cleaned = await ns["_retain_after_failed_cleanup"](91, app)
        self.assertFalse(cleaned)
        self.assertIs(ns["RUNNING"][91], app)
        self.assertTrue(app.updater.running)
        # Do not tear down Application resources while polling is still active.
        self.assertEqual(app.shutdown_calls, 0)

        stopped = await ns["stop_one"](91, timeout=1.0)
        self.assertTrue(stopped)
        self.assertNotIn(91, ns["RUNNING"])
        self.assertFalse(app.updater.running)
        self.assertEqual(app.shutdown_calls, 1)

    async def test_managed_app_shutdown_is_not_called_while_app_stop_failed(self):
        ns = self._managed_namespace()
        ns.update({"_safe_cleanup": None})
        _extract_functions("managed_bots_runner.py", {"_safe_cleanup"}, ns)

        class Updater:
            running = False

        class App:
            running = True

            def __init__(self):
                self.updater = Updater()
                self.stop_attempts = 0
                self.shutdown_calls = 0

            async def stop(self):
                self.stop_attempts += 1
                if self.stop_attempts == 1:
                    raise RuntimeError("temporary application stop failure")
                self.running = False

            async def shutdown(self):
                self.shutdown_calls += 1

        app = App()
        ns["RUNNING"][93] = app

        stopped = await ns["stop_one"](93, timeout=1.0)
        self.assertFalse(stopped)
        self.assertIs(ns["RUNNING"][93], app)
        self.assertTrue(app.running)
        self.assertEqual(app.shutdown_calls, 0)

        # A second normal stop retries the application stop and then shuts down.
        stopped = await ns["stop_one"](93, timeout=1.0)
        self.assertTrue(stopped)
        self.assertNotIn(93, ns["RUNNING"])
        self.assertEqual(app.shutdown_calls, 1)

        # The startup-failure cleanup helper must also preserve a live app.
        partial = App()
        partial.stop_attempts = 0
        cleaned = await ns["_safe_cleanup"](partial)
        self.assertFalse(cleaned)
        self.assertTrue(partial.running)
        self.assertEqual(partial.shutdown_calls, 0)
        cleaned = await ns["_safe_cleanup"](partial)
        self.assertTrue(cleaned)
        self.assertFalse(partial.running)
        self.assertEqual(partial.shutdown_calls, 1)

    async def test_cancelled_partial_cleanup_keeps_application_registered(self):
        ns = self._managed_namespace()
        ns.update({"_safe_cleanup": None, "RUNNING": {}})
        _extract_functions(
            "managed_bots_runner.py",
            {"_safe_cleanup", "_retain_after_failed_cleanup"},
            ns,
        )
        updater_started = asyncio.Event()
        never_release = asyncio.Event()

        class Updater:
            running = True

            async def stop(self):
                updater_started.set()
                await never_release.wait()
                self.running = False

        class App:
            running = True

            def __init__(self):
                self.updater = Updater()
                self.shutdown_calls = 0

            async def stop(self):
                self.running = False

            async def shutdown(self):
                self.shutdown_calls += 1

        app = App()
        cleanup = asyncio.create_task(
            ns["_retain_after_failed_cleanup"](92, app)
        )
        await updater_started.wait()
        cleanup.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await cleanup

        self.assertIs(ns["RUNNING"][92], app)
        self.assertTrue(app.updater.running)
        self.assertEqual(app.shutdown_calls, 0)

    async def test_managed_bot_handle_is_retained_until_stop_finishes(self):
        ns = self._managed_namespace()
        started = asyncio.Event()
        release = asyncio.Event()

        class Updater:
            running = True

            async def stop(self):
                self.running = False

        class App:
            running = True
            updater = Updater()

            async def stop(self):
                started.set()
                await release.wait()
                self.running = False

            async def shutdown(self):
                return None

        app = App()
        ns["RUNNING"][71] = app

        first = await ns["stop_one"](71, timeout=0.02)
        self.assertFalse(first)
        await started.wait()
        self.assertIs(ns["RUNNING"][71], app)
        self.assertIn(71, ns["_STOPPING_TASKS"])
        self.assertFalse(ns["_STOPPING_TASKS"][71].done())

        release.set()
        second = await ns["stop_one"](71, timeout=1.0)
        self.assertTrue(second)
        self.assertNotIn(71, ns["RUNNING"])
        self.assertNotIn(71, ns["_STOPPING_TASKS"])

    async def test_stop_all_reports_any_bot_that_did_not_stop(self):
        ns = self._managed_namespace()
        ns["RUNNING"][1] = object()
        async def failed_stop(_bid, timeout=10.0):
            return False
        ns["stop_one"] = failed_stop
        stopped = await ns["stop_all_managed_bots"](timeout=0.01)
        self.assertFalse(stopped)
        self.assertIn(1, ns["RUNNING"])

    def _maintenance_namespace(self):
        namespace = {
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "Optional": Optional,
            "_weekly_task": None,
            "_auto_vacuum_task": None,
            "_startup_tune_task": None,
        }
        return _extract_functions(
            "db_maintenance_commands.py",
            {"_cancel_and_drain_task", "stop_weekly_diagnostic_task",
             "stop_auto_vacuum_task"},
            namespace,
        )

    async def test_maintenance_timeout_retains_task_reference(self):
        ns = self._maintenance_namespace()
        started = asyncio.Event()
        release = asyncio.Event()

        async def resistant_task():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                raise

        task = asyncio.create_task(resistant_task())
        ns["_weekly_task"] = task
        await started.wait()

        stopped = await ns["stop_weekly_diagnostic_task"](timeout=0.02)
        self.assertFalse(stopped)
        self.assertIs(ns["_weekly_task"], task)
        self.assertFalse(task.done())

        release.set()
        stopped = await ns["stop_weekly_diagnostic_task"](timeout=1.0)
        self.assertTrue(stopped)
        self.assertIsNone(ns["_weekly_task"])

    async def test_message_task_drain_retains_pending_references(self):
        ns = _extract_functions(
            "handlers/handlers_message.py", {"_drain_tracked_tasks"},
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        started = asyncio.Event()
        release = asyncio.Event()

        async def resistant_task():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                raise

        task = asyncio.create_task(resistant_task())
        tracked = {task}
        await started.wait()

        stopped = await ns["_drain_tracked_tasks"](
            tracked, 0.02, "test task"
        )
        self.assertFalse(stopped)
        self.assertIn(task, tracked)
        self.assertFalse(task.done())

        release.set()
        stopped = await ns["_drain_tracked_tasks"](
            tracked, 1.0, "test task"
        )
        self.assertTrue(stopped)
        self.assertFalse(tracked)

    async def test_group_log_shutdown_reports_worker_that_resists_cancellation(self):
        tree = ast.parse((ROOT / "group_log.py").read_text(encoding="utf-8"))
        group_log_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "GroupLog"
        )
        method = next(
            node for node in group_log_class.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "shutdown"
        )
        module = ast.Module(body=[method], type_ignores=[])
        ast.fix_missing_locations(module)
        namespace = {"asyncio": asyncio, "logger": logging.getLogger(__name__)}
        exec(compile(module, "group_log.py", "exec"), namespace)

        started = asyncio.Event()
        release = asyncio.Event()

        async def resistant_worker():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                raise

        task = asyncio.create_task(resistant_worker())
        await started.wait()

        class FakeGroupLog:
            _worker_task = task

            async def drain(self, timeout):
                return 0

            def stop(self):
                if not task.done():
                    task.cancel()

        group_log = FakeGroupLog()
        stopped = await namespace["shutdown"](group_log, drain_timeout=0.02)
        self.assertFalse(stopped)
        self.assertIs(group_log._worker_task, task)
        self.assertFalse(task.done())

        release.set()
        done, pending = await asyncio.wait({task}, timeout=1.0)
        self.assertFalse(pending)
        self.assertIn(task, done)
        stopped = await namespace["shutdown"](group_log, drain_timeout=1.0)
        self.assertTrue(stopped)

    async def test_group_log_shutdown_preserves_worker_when_queue_drain_times_out(self):
        tree = ast.parse((ROOT / "group_log.py").read_text(encoding="utf-8"))
        group_log_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "GroupLog"
        )
        method = next(
            node for node in group_log_class.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "shutdown"
        )
        module = ast.Module(body=[method], type_ignores=[])
        ast.fix_missing_locations(module)
        namespace = {"asyncio": asyncio, "logger": logging.getLogger(__name__)}
        exec(compile(module, "group_log.py", "exec"), namespace)

        worker = asyncio.create_task(asyncio.Event().wait())

        class FakeGroupLog:
            _worker_task = worker
            stop_called = False

            async def drain(self, timeout):
                return 2

            def stop(self):
                self.stop_called = True
                worker.cancel()

        group_log = FakeGroupLog()
        stopped = await namespace["shutdown"](group_log, drain_timeout=0.01)
        self.assertFalse(stopped)
        self.assertFalse(group_log.stop_called)
        self.assertFalse(worker.done())

        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)

    async def test_group_log_empty_queue_timeout_is_not_treated_as_drained(self):
        tree = ast.parse((ROOT / "group_log.py").read_text(encoding="utf-8"))
        group_log_class = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "GroupLog"
        )
        methods = [
            node for node in group_log_class.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name in {"drain", "shutdown"}
        ]
        module = ast.Module(body=methods, type_ignores=[])
        ast.fix_missing_locations(module)
        namespace = {"asyncio": asyncio, "logger": logging.getLogger(__name__)}
        exec(compile(module, "group_log.py", "exec"), namespace)

        class Queue:
            async def join(self):
                await asyncio.Event().wait()

            def qsize(self):
                return 0

        class FakeGroupLog:
            _queue = Queue()
            _worker_task = None
            stop_called = False

            async def drain(self, timeout):
                return await namespace["drain"](self, timeout)

            def stop(self):
                self.stop_called = True

        group_log = FakeGroupLog()
        stopped = await namespace["shutdown"](group_log, drain_timeout=0.01)
        self.assertFalse(stopped)
        self.assertFalse(group_log.stop_called)

    async def test_uninitialized_managed_application_skips_ptb_shutdown(self):
        ns = self._managed_namespace()
        ns.update({"_safe_cleanup": None})
        _extract_functions(
            "managed_bots_runner.py", {"_safe_cleanup"}, ns
        )

        class Updater:
            running = False

        class App:
            running = False
            _initialized = False

            def __init__(self):
                self.updater = Updater()
                self.shutdown_calls = 0

            async def shutdown(self):
                self.shutdown_calls += 1
                raise RuntimeError("This Application was not initialized")

        app = App()
        self.assertTrue(await ns["_safe_cleanup"](app))
        self.assertEqual(app.shutdown_calls, 0)

        ns["RUNNING"][94] = app
        self.assertTrue(await ns["stop_one"](94, timeout=1.0))
        self.assertNotIn(94, ns["RUNNING"])
        self.assertEqual(app.shutdown_calls, 0)

    async def test_db_pool_close_gate_is_behavioral(self):
        calls = []

        async def close_pool(timeout=5.0):
            calls.append(timeout)
            return True

        ns = _extract_functions(
            "bot.py", {"_shutdown_db_pool_if_dependencies_stopped"},
            {"logger": logging.getLogger(__name__),
             "_shutdown_db_pool": close_pool},
        )

        self.assertFalse(
            await ns["_shutdown_db_pool_if_dependencies_stopped"](
                False, timeout=0.25
            )
        )
        self.assertEqual(calls, [])

        self.assertTrue(
            await ns["_shutdown_db_pool_if_dependencies_stopped"](
                True, timeout=0.5
            )
        )
        self.assertEqual(calls, [0.5])

    def test_managed_bot_controls_abort_when_stop_is_not_confirmed(self):
        source = (ROOT / "handlers/handlers_managed_bots.py").read_text(encoding="utf-8")
        self.assertIn("if not await stop_one(bid):", source)
        self.assertIn("أُلغِي الحذف ولم تُحذف إعداداته", source)

        runner = (ROOT / "managed_bots_runner.py").read_text(encoding="utf-8")
        restart = runner.split("async def restart_one(", 1)[1].split("\n\nasync def reload_messages", 1)[0]
        self.assertIn("if not await stop_one(bid):", restart)
        self.assertIn("return False", restart)

    async def test_final_event_loop_drain_has_a_bounded_timeout(self):
        ns = _extract_functions(
            "bot.py", {"_cancel_and_drain_pending_tasks"},
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        started = asyncio.Event()
        release = asyncio.Event()

        async def cancellation_resistant():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await release.wait()
                raise

        task = asyncio.create_task(cancellation_resistant())
        await started.wait()
        drained = await ns["_cancel_and_drain_pending_tasks"](
            {task}, timeout=0.01, label="test"
        )
        self.assertFalse(drained)
        self.assertFalse(task.done())

        release.set()
        done, pending = await asyncio.wait({task}, timeout=1.0)
        self.assertFalse(pending)
        self.assertIn(task, done)

    async def test_main_application_handlers_finish_before_group_log_drain(self):
        ns = _extract_functions(
            "bot.py", {"_shutdown_main_application_and_group_log"},
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        app_stop_started = asyncio.Event()
        release_handler = asyncio.Event()
        order = []

        class Updater:
            running = False

        class FakeApplication:
            running = True
            updater = Updater()

            async def stop(self):
                order.append("application.stop.started")
                app_stop_started.set()
                await release_handler.wait()
                self.running = False
                order.append("application.stop.finished")

            async def shutdown(self):
                order.append("application.shutdown")

        async def shutdown_detectors():
            order.append("detectors.shutdown")
            return True

        async def shutdown_group_log():
            order.append("group_log.shutdown")
            return True

        app = FakeApplication()
        shutdown = asyncio.create_task(
            ns["_shutdown_main_application_and_group_log"](
                app, shutdown_group_log,
                shutdown_detectors=shutdown_detectors,
            )
        )
        await app_stop_started.wait()
        self.assertNotIn("detectors.shutdown", order)
        self.assertNotIn("group_log.shutdown", order)

        release_handler.set()
        self.assertTrue(await shutdown)
        self.assertLess(
            order.index("application.stop.finished"),
            order.index("group_log.shutdown"),
        )
        self.assertLess(
            order.index("group_log.shutdown"),
            order.index("detectors.shutdown"),
        )
        self.assertLess(
            order.index("detectors.shutdown"),
            order.index("application.shutdown"),
        )

    async def test_detector_shutdown_failure_blocks_application_shutdown(self):
        ns = _extract_functions(
            "bot.py", {"_shutdown_main_application_and_group_log"},
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        order = []

        class Updater:
            running = False

        class FakeApplication:
            running = True
            updater = Updater()

            async def stop(self):
                order.append("application.stop")
                self.running = False

            async def shutdown(self):
                order.append("application.shutdown")

        async def shutdown_detectors():
            order.append("detectors.shutdown")
            return False

        async def shutdown_group_log():
            order.append("group_log.shutdown")
            return True

        result = await ns["_shutdown_main_application_and_group_log"](
            FakeApplication(), shutdown_group_log,
            shutdown_detectors=shutdown_detectors,
        )
        self.assertFalse(result)
        self.assertEqual(
            order, ["application.stop", "group_log.shutdown", "detectors.shutdown"]
        )

    async def test_incomplete_other_dependencies_stop_app_but_skip_executor_and_group_log(self):
        ns = _extract_functions(
            "bot.py", {"_shutdown_main_application_and_group_log"},
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        order = []

        class Updater:
            running = False

        class FakeApplication:
            running = True
            updater = Updater()

            async def stop(self):
                order.append("application.stop")
                self.running = False

            async def shutdown(self):
                order.append("application.shutdown")

        async def shutdown_detectors():
            order.append("detectors.shutdown")
            return True

        async def shutdown_group_log():
            order.append("group_log.shutdown")
            return True

        result = await ns["_shutdown_main_application_and_group_log"](
            FakeApplication(), shutdown_group_log,
            shutdown_detectors=shutdown_detectors,
            dependencies_drained=False,
        )
        self.assertFalse(result)
        self.assertEqual(order, ["application.stop"])

    async def test_group_log_drain_failure_keeps_detector_executor_open(self):
        ns = _extract_functions(
            "bot.py", {"_shutdown_main_application_and_group_log"},
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        order = []

        class Updater:
            running = False

        class FakeApplication:
            running = True
            updater = Updater()

            async def stop(self):
                order.append("application.stop")
                self.running = False

            async def shutdown(self):
                order.append("application.shutdown")

        async def shutdown_group_log():
            order.append("group_log.shutdown")
            return False

        async def shutdown_detectors():
            order.append("detectors.shutdown")
            return True

        result = await ns["_shutdown_main_application_and_group_log"](
            FakeApplication(), shutdown_group_log,
            shutdown_detectors=shutdown_detectors,
        )
        self.assertFalse(result)
        self.assertEqual(
            order, ["application.stop", "group_log.shutdown"]
        )

    async def test_group_log_is_not_drained_if_application_stop_fails(self):
        ns = _extract_functions(
            "bot.py", {"_shutdown_main_application_and_group_log"},
            {"asyncio": asyncio, "logger": logging.getLogger(__name__)},
        )
        group_log_calls = []

        class Updater:
            running = False

        class FakeApplication:
            running = True
            updater = Updater()

            async def stop(self):
                raise RuntimeError("handler drain failed")

            async def shutdown(self):
                raise AssertionError("shutdown must not run")

        async def shutdown_group_log():
            group_log_calls.append(True)
            return True

        with self.assertRaisesRegex(RuntimeError, "handler drain failed"):
            await ns["_shutdown_main_application_and_group_log"](
                FakeApplication(), shutdown_group_log
            )
        self.assertEqual(group_log_calls, [])

    async def test_final_event_loop_drain_preserves_retained_detector_shutdown_task(self):
        pending_task = asyncio.create_task(asyncio.Event().wait())
        ns = _extract_functions(
            "bot.py",
            {"_cancel_and_drain_pending_tasks"},
            {
                "asyncio": asyncio,
                "logger": logging.getLogger(__name__),
            },
        )
        try:
            drained = await ns["_cancel_and_drain_pending_tasks"](
                {pending_task},
                timeout=0.01,
                label="test-finalizer",
                preserve_tasks={pending_task},
            )
            self.assertTrue(drained)
            self.assertFalse(pending_task.done())
            self.assertFalse(pending_task.cancelled())
        finally:
            pending_task.cancel()
            try:
                await pending_task
            except asyncio.CancelledError:
                pass

    async def test_pending_detector_shutdown_task_is_detected_for_loop_preservation(self):
        ns = _extract_functions(
            "bot.py",
            {"_pending_detector_executor_shutdown_task"},
            {
                "logger": logging.getLogger(__name__),
                "_DETECTORS_HAS_SHUTDOWN_HELPER": True,
                "_detectors_module": None,
            },
        )
        task = asyncio.create_task(asyncio.Event().wait())
        ns["_detectors_module"] = SimpleNamespace(
            _DEFAULT_EXECUTOR_SHUTDOWN_TASK=task
        )
        try:
            self.assertIs(
                ns["_pending_detector_executor_shutdown_task"](), task
            )
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            self.assertIsNone(
                ns["_pending_detector_executor_shutdown_task"]()
            )
        finally:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

    async def test_detector_executor_shutdown_timeout_is_retained_without_cancellation(self):
        ns = _extract_functions(
            "handlers/handlers_message_detectors.py",
            {"shutdown_default_executor"},
            {
                "asyncio": asyncio,
                "Optional": Optional,
                "logger": logging.getLogger(__name__),
                "_shutdown_shared_pool": lambda: pool_calls.append(True),
                "_DEFAULT_EXECUTOR_SHUTDOWN_TASK": None,
            },
        )
        started = asyncio.Event()
        release = asyncio.Event()
        pool_calls = []

        class FakeLoop:
            calls = 0

            def is_closed(self):
                return False

            async def shutdown_default_executor(self):
                self.calls += 1
                started.set()
                await release.wait()

        loop = FakeLoop()
        first = await ns["shutdown_default_executor"](loop, timeout=0.01)
        self.assertFalse(first)
        await started.wait()
        self.assertEqual(loop.calls, 1)
        retained = ns["_DEFAULT_EXECUTOR_SHUTDOWN_TASK"]
        self.assertIsNotNone(retained)
        self.assertFalse(retained.done())
        self.assertFalse(retained.cancelled())

        release.set()
        second = await ns["shutdown_default_executor"](loop, timeout=1.0)
        self.assertTrue(second)
        self.assertEqual(loop.calls, 1)
        self.assertIsNone(ns["_DEFAULT_EXECUTOR_SHUTDOWN_TASK"])
        self.assertEqual(len(pool_calls), 2)

    async def test_detector_executor_shutdown_rejects_pending_task_from_another_loop(self):
        ns = _extract_functions(
            "handlers/handlers_message_detectors.py",
            {"shutdown_default_executor"},
            {
                "asyncio": asyncio,
                "Optional": Optional,
                "logger": logging.getLogger(__name__),
                "_shutdown_shared_pool": lambda: pool_calls.append(True),
                "_DEFAULT_EXECUTOR_SHUTDOWN_TASK": None,
            },
        )
        pool_calls = []
        old_loop = asyncio.new_event_loop()
        old_task = old_loop.create_task(asyncio.sleep(60))
        ns["_DEFAULT_EXECUTOR_SHUTDOWN_TASK"] = old_task
        try:
            result = await ns["shutdown_default_executor"](
                asyncio.get_running_loop(), timeout=0.01
            )
            self.assertFalse(result)
            self.assertIs(ns["_DEFAULT_EXECUTOR_SHUTDOWN_TASK"], old_task)
            self.assertFalse(old_task.done())
            self.assertFalse(old_task.cancelled())
            self.assertEqual(pool_calls, [True])
        finally:
            old_task.cancel()
            try:
                await asyncio.to_thread(old_loop.run_until_complete, old_task)
            except asyncio.CancelledError:
                pass
            old_loop.close()

    async def test_detector_executor_shutdown_fails_closed_for_closed_loop(self):
        pool_calls = []
        ns = _extract_functions(
            "handlers/handlers_message_detectors.py",
            {"shutdown_default_executor"},
            {
                "asyncio": asyncio,
                "Optional": Optional,
                "logger": logging.getLogger(__name__),
                "_shutdown_shared_pool": lambda: pool_calls.append(True),
                "_DEFAULT_EXECUTOR_SHUTDOWN_TASK": None,
            },
        )
        old_loop = asyncio.new_event_loop()
        old_task = old_loop.create_task(asyncio.sleep(60))

        class ClosedLoop:
            @staticmethod
            def is_closed():
                return True

        ns["_DEFAULT_EXECUTOR_SHUTDOWN_TASK"] = old_task
        try:
            result = await ns["shutdown_default_executor"](
                ClosedLoop(), timeout=0.01
            )
            self.assertFalse(result)
            self.assertIs(ns["_DEFAULT_EXECUTOR_SHUTDOWN_TASK"], old_task)
            self.assertFalse(old_task.done())
            self.assertFalse(old_task.cancelled())
            self.assertEqual(pool_calls, [True])
        finally:
            old_task.cancel()
            try:
                await asyncio.to_thread(old_loop.run_until_complete, old_task)
            except asyncio.CancelledError:
                pass
            old_loop.close()

    async def test_detector_shutdown_false_result_blocks_dependency_completion(self):
        async def shutdown_default_executor(loop=None, timeout=3.0):
            return False

        ns = _extract_functions(
            "bot.py",
            {"_shutdown_detector_tasks"},
            {
                "asyncio": asyncio,
                "logger": logging.getLogger(__name__),
                "_detector_shutdown_task": None,
                "_SPAM_DETECTOR_AVAILABLE": True,
                "_detectors_module": object(),
                "_DETECTORS_HAS_SHUTDOWN_HELPER": True,
                "_shutdown_default_executor_fn": shutdown_default_executor,
                "_shutdown_detector_pool_fn": None,
            },
        )
        self.assertFalse(await ns["_shutdown_detector_tasks"](timeout=0.01))

    def test_main_shutdown_requires_all_dependency_results_before_db_close(self):
        tree = ast.parse((ROOT / "bot.py").read_text(encoding="utf-8"))
        main = next(
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "main"
        )
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        self.assertIn("_shutdown_dependencies_stopped = True", source)
        self.assertIn(
            "_shutdown_db_pool_if_dependencies_stopped(", source
        )
        self.assertIn("if managed_stopped is False:", source)
        self.assertIn("if stopped is False:", source)
        self.assertNotIn("if not await _shutdown_detector_tasks", source)
        self.assertIn(
            "shutdown_detectors=lambda: _shutdown_detector_tasks(timeout=3.0)",
            source,
        )
        self.assertIn("shutdown_detectors is not None", source)
        self.assertIn("if not await shutdown_group_log()", source)
        self.assertIn("_shutdown_main_application_and_group_log(", source)
        self.assertIn("Skipping DB pool close", source)
        self.assertIn("_pending_detector_executor_shutdown_task()", source)
        self.assertIn("preserve_tasks=_preserved_tasks", source)
        self.assertIn(
            "preserving event loop to avoid cancelling", source
        )
        group_log_source = (ROOT / "group_log.py").read_text(encoding="utf-8")
        self.assertIn("async def shutdown(self, drain_timeout: float = 5.0) -> bool:", group_log_source)
        self.assertIn("GroupLog worker remains active", group_log_source)

        db_close_gate_calls = [
            node for node in ast.walk(main)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_shutdown_db_pool_if_dependencies_stopped"
        ]
        self.assertEqual(len(db_close_gate_calls), 1)


if __name__ == "__main__":
    unittest.main()
