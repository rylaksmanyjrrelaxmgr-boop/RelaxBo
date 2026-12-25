"""Regression tests for dependency-aware application and DB shutdown."""

import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _walk(node):
    return ast.walk(node)


class ShutdownDependencyGatingTests(unittest.TestCase):
    def test_db_and_application_close_are_gated_on_all_dependents(self):
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        main = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "main"
        )

        dependency_assignment = next(
            node for node in _walk(main)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name)
                and target.id == "_shutdown_dependencies_stopped"
                for target in node.targets
            )
        )
        dependency_names = {
            node.id for node in _walk(dependency_assignment.value)
            if isinstance(node, ast.Name)
        }
        self.assertTrue({
            "_webhook_inbox_stopped",
            "_background_tasks_stopped",
            "_auto_publish_stopped",
        }.issubset(dependency_names))

        guarded_shutdown = [
            node for node in _walk(main)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "_shutdown_dependencies_stopped"
        ]
        self.assertTrue(guarded_shutdown)
        guarded_calls = {
            node.func.id for guard in guarded_shutdown
            for node in _walk(guard)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        self.assertIn("_shutdown_db_pool", guarded_calls)

    def test_final_event_loop_drain_uses_a_bounded_wait(self):
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        main_guard = next(
            node for node in module.body
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and any(
                isinstance(part, ast.Constant) and part.value == "__main__"
                for part in node.test.comparators
            )
        )
        calls = [
            node for node in _walk(module)
            if isinstance(node, ast.Call)
        ]
        finalizer_calls = [
            node for node in _walk(main_guard)
            if isinstance(node, ast.Call)
        ]
        bounded_wait = any(
            isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "asyncio"
            and call.func.attr == "wait"
            and any(
                keyword.arg == "timeout"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value == 5.0
                for keyword in call.keywords
            )
            for call in calls
        )
        self.assertTrue(bounded_wait)
        unbounded_pending_gather = any(
            isinstance(call.func, ast.Attribute)
            and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "asyncio"
            and call.func.attr == "gather"
            and any(
                isinstance(arg, ast.Starred)
                and isinstance(arg.value, ast.Name)
                and arg.value.id == "pending"
                for arg in call.args
            )
            for call in finalizer_calls
        )
        self.assertFalse(unbounded_pending_gather)


if __name__ == "__main__":
    unittest.main()
