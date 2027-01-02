"""Regression tests for immediate automatic-publisher schedule refresh."""

import ast
import logging
import unittest
from pathlib import Path
from unittest.mock import Mock


def _load_cache_invalidator(cache, trigger):
    source = Path("utils.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "invalidate_publish_channels_cache"
    )
    function.decorator_list = []
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {
        "_channels_publish_cache": cache,
        "logger": logging.getLogger(__name__),
        "trigger_auto_publish": trigger,
    }
    exec(compile(isolated, "utils.py", "exec"), namespace)
    return namespace["invalidate_publish_channels_cache"]


class PublishScheduleWakeupTests(unittest.TestCase):
    def test_invalidation_clears_cached_channels_and_wakes_publisher(self):
        cache = {"result": ([{"id": 17}], 123.0)}
        trigger = Mock()
        invalidate = _load_cache_invalidator(cache, trigger)

        invalidate("test_schedule_change")

        self.assertEqual(cache, {})
        trigger.assert_called_once_with()

    def test_invalidation_still_wakes_publisher_if_cache_clear_fails(self):
        class _BrokenCache:
            def clear(self):
                raise RuntimeError("cache unavailable")

        trigger = Mock()
        invalidate = _load_cache_invalidator(_BrokenCache(), trigger)

        invalidate("test_cache_failure")

        trigger.assert_called_once_with()

    def test_auto_publisher_does_not_hold_channel_task_for_global_interval(self):
        source = Path("utils.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        background_tasks = next(
            node for node in module.body
            if isinstance(node, ast.ClassDef)
            and node.name == "BackgroundTasks"
        )
        method = next(
            node for node in background_tasks.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "auto_publish"
        )

        sleep_seconds_calls = [
            node for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "asyncio"
            and node.func.attr == "sleep"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "sleep_seconds"
        ]
        self.assertEqual(sleep_seconds_calls, [])
        ambiguous_cooldown_calls = [
            node for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "asyncio"
            and node.func.attr == "sleep"
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "_PUBLISH_AMBIGUOUS_RECHECK_SECONDS"
        ]
        self.assertEqual(len(ambiguous_cooldown_calls), 1)
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get_channels_to_publish"
            for node in ast.walk(method)
        ))
        self.assertTrue(any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "invalidate_publish_channels_cache"
            for node in ast.walk(method)
        ))

    def test_subscription_db_retry_invalidates_due_channel_cache(self):
        source = Path("utils.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        background_tasks = next(
            node for node in module.body
            if isinstance(node, ast.ClassDef)
            and node.name == "BackgroundTasks"
        )
        method = next(
            node for node in background_tasks.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "auto_publish"
        )
        retry_branch = next(
            node for node in ast.walk(method)
            if isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Name)
            and node.left.id == "success"
            and any(
                isinstance(op, ast.Eq) for op in node.ops
            )
            and any(
                isinstance(value, ast.Constant)
                and value.value == "db_retry"
                for value in node.comparators
            )
        )
        parent = next(
            node for node in ast.walk(method)
            if isinstance(node, ast.If) and node.test is retry_branch
        )
        calls = [
            node for node in ast.walk(parent)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "invalidate_publish_channels_cache"
        ]
        self.assertTrue(calls)
        self.assertTrue(any(
            node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "subscription_database_retry"
            for node in calls
        ))
        retry_sleep_index = next(
            index for index, node in enumerate(parent.body)
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Await)
            and isinstance(node.value.value, ast.Call)
            and isinstance(node.value.value.func, ast.Attribute)
            and isinstance(node.value.value.func.value, ast.Name)
            and node.value.value.func.value.id == "asyncio"
            and node.value.value.func.attr == "sleep"
            and node.value.value.args
            and isinstance(node.value.value.args[0], ast.Constant)
            and node.value.value.args[0].value == 15
        )
        wake_index = next(
            index for index, node in enumerate(parent.body)
            if index > retry_sleep_index
            and isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "trigger_auto_publish"
        )
        self.assertGreater(wake_index, retry_sleep_index)

    def test_schedule_handlers_check_next_publish_update_and_wake_worker(self):
        channel_handler = Path(
            "handlers/handlers_channels_list.py"
        ).read_text(encoding="utf-8")
        command_handler = Path(
            "handlers/handlers_command.py"
        ).read_text(encoding="utf-8")

        self.assertIn("if not next_publish_updated:", channel_handler)
        self.assertIn(
            "invalidate_publish_channels_cache(\"channel_schedule_updated\")",
            channel_handler,
        )
        self.assertGreaterEqual(
            command_handler.count("if not next_publish_updated:"),
            2,
        )
        self.assertIn(
            "invalidate_publish_channels_cache(\"text_schedule_updated\")",
            command_handler,
        )
        self.assertIn(
            "invalidate_publish_channels_cache(\"text_publish_time_updated\")",
            command_handler,
        )


if __name__ == "__main__":
    unittest.main()
