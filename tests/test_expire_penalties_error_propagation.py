"""Regression guard: expire_penalties must not hide database failures."""
import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ExpirePenaltiesErrorPropagationTests(unittest.TestCase):
    def test_outer_error_handler_reraises_original_failure(self):
        source = (ROOT / "database.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "expire_penalties"
        )
        handlers = [
            handler for node in ast.walk(method)
            if isinstance(node, ast.Try)
            for handler in node.handlers
            if handler.type is not None
            and isinstance(handler.type, ast.Name)
            and handler.type.id == "Exception"
        ]
        self.assertTrue(handlers, "outer Exception handler must exist")
        outer_handler = max(handlers, key=lambda item: item.lineno)
        self.assertTrue(
            any(isinstance(node, ast.Raise) and node.exc is None
                for node in ast.walk(outer_handler)),
            "the caught exception must be re-raised unchanged",
        )
        self.assertFalse(
            any(isinstance(node, ast.Return)
                for node in ast.walk(outer_handler)),
            "the error handler must not return a partial success count",
        )
        self.assertIn("type(e).__name__", source)


if __name__ == "__main__":
    unittest.main()
