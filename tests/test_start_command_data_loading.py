"""Regression checks for the lightweight /start user-data path."""

import ast
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class StartCommandDataLoadingTests(unittest.TestCase):
    def test_start_prefers_compact_snapshot_and_keeps_safe_fallback(self):
        source = (ROOT / "handlers" / "handlers_command.py").read_text(
            encoding="utf-8"
        )
        module = ast.parse(source)
        owner = next(
            node for node in module.body
            if isinstance(node, ast.ClassDef) and node.name == "CommandHandlers"
        )
        start = next(
            node for node in owner.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "start"
        )

        calls = [
            (node.lineno, ast.unparse(node.func))
            for node in ast.walk(start)
            if isinstance(node, ast.Call)
        ]
        call_names = {name for _, name in calls}

        self.assertIn("user_cache.get", call_names)
        self.assertIn("DB.get_start_data", call_names)
        self.assertIn("user_cache.get_or_load", call_names)

        compact_line = min(
            line for line, name in calls if name == "DB.get_start_data"
        )
        full_fallback_line = max(
            line for line, name in calls if name == "user_cache.get_or_load"
        )
        self.assertLess(compact_line, full_fallback_line)

        # The normal /start path must not fetch the complete related lists.
        self.assertNotIn("DB.get_user_channels", call_names)
        self.assertNotIn("DB.get_user_groups", call_names)


if __name__ == "__main__":
    unittest.main()
