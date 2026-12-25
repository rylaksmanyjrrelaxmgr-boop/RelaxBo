"""Structural regression test for startup cancellation cleanup coverage."""

import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class StartupShutdownGuardTests(unittest.TestCase):
    def test_staggered_background_startup_is_inside_main_shutdown_guard(self):
        source = (ROOT / "bot.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        main = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "main"
        )

        shutdown_guard = None
        for node in ast.walk(main):
            if not isinstance(node, ast.Try):
                continue
            has_db_shutdown = any(
                isinstance(child, ast.Await)
                and isinstance(child.value, ast.Call)
                and isinstance(child.value.func, ast.Name)
                and child.value.func.id == "_shutdown_db_pool"
                for child in ast.walk(ast.Module(body=node.finalbody, type_ignores=[]))
            )
            if has_db_shutdown:
                shutdown_guard = node
                break

        self.assertIsNotNone(
            shutdown_guard,
            "main() must have a try/finally that closes the DB pool",
        )
        self.assertTrue(
            any(
                isinstance(child, ast.Await)
                and isinstance(child.value, ast.Call)
                and isinstance(child.value.func, ast.Attribute)
                and isinstance(child.value.func.value, ast.Name)
                and child.value.func.value.id == "asyncio"
                and child.value.func.attr == "sleep"
                for child in ast.walk(
                    ast.Module(body=shutdown_guard.body, type_ignores=[])
                )
            ),
            "staggered startup sleeps must be protected by the shutdown guard",
        )

        assignments = [
            node for node in main.body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
        ]
        tasks_assignment = next(
            node for node in assignments
            if any(
                isinstance(target, ast.Name) and target.id == "tasks"
                for target in (
                    node.targets if isinstance(node, ast.Assign)
                    else [node.target]
                )
            )
        )
        self.assertLess(tasks_assignment.lineno, shutdown_guard.lineno)


if __name__ == "__main__":
    unittest.main()
