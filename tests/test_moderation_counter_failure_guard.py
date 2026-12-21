"""Regression guard: a failed durable strike counter must never trigger a penalty."""
import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "handlers" / "handlers_message.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def _find_delete_and_warn():
    for node in ast.walk(TREE):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_delete_and_warn":
            return node
    raise AssertionError("_delete_and_warn was not found")


class ModerationCounterFailureGuardTests(unittest.TestCase):
    def test_database_failure_marks_count_unavailable_not_one(self):
        function = _find_delete_and_warn()
        assignments = [
            node for node in ast.walk(function)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "violation_count"
                for target in node.targets
            )
        ]
        self.assertTrue(any(
            isinstance(node.value, ast.Constant) and node.value.value is None
            for node in assignments
        ), "DB failure must mark violation_count as unavailable")

    def test_penalty_branch_returns_before_penalty_when_count_unavailable(self):
        function = _find_delete_and_warn()
        penalty_branch = next(
            node for node in ast.walk(function)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_penalty_branch"
        )
        statements = penalty_branch.body
        guard_index = next(
            index for index, node in enumerate(statements)
            if isinstance(node, ast.Try)
            and any(
                isinstance(child, ast.If)
                and isinstance(child.test, ast.Compare)
                and isinstance(child.test.left, ast.Name)
                and child.test.left.id == "violation_count"
                and any(
                    isinstance(op, ast.Is)
                    for op in child.test.ops
                )
                and any(
                    isinstance(value, ast.Constant) and value.value is None
                    for value in child.test.comparators
                )
                and any(isinstance(item, ast.Return) for item in child.body)
                for child in ast.walk(node)
            )
        )
        apply_calls = [
            node for node in ast.walk(penalty_branch)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "apply_violation_penalty"
        ]
        self.assertTrue(apply_calls, "penalty call must remain covered")
        guard = statements[guard_index]
        self.assertTrue(
            any(
                isinstance(item, ast.Return)
                for child in ast.walk(guard)
                if isinstance(child, ast.If)
                for item in child.body
            ),
            "unavailable counter guard must return without applying penalty",
        )

    def test_warning_branch_still_receives_the_counter_value(self):
        function = _find_delete_and_warn()
        warning_calls = [
            node for node in ast.walk(function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_send_user_warning"
        ]
        self.assertTrue(warning_calls)
        self.assertTrue(any(
            isinstance(arg, ast.Name) and arg.id == "violation_count"
            for call in warning_calls for arg in call.args
        ), "warning branch must still receive count/None and continue")


if __name__ == "__main__":
    unittest.main()
