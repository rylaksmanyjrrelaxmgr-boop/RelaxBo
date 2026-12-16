"""Regression guard for PostgreSQL pool startup connection pressure."""
import ast
from pathlib import Path
import unittest


class PostgresPoolMinSizeTests(unittest.TestCase):
    def test_postgres_pool_respects_configured_minimum(self):
        source = Path("database.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        factory = next(
            node for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "_pg_pool_factory"
        )
        min_size_value = None
        for node in ast.walk(factory):
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == "min_size":
                        min_size_value = value
                        break
        self.assertIsNotNone(min_size_value, "min_size must be configured")
        expression = ast.unparse(min_size_value)
        self.assertIn("self._min_connections", expression)
        self.assertIn("self._max_connections", expression)
        self.assertNotIn("max(10,", expression)


if __name__ == "__main__":
    unittest.main()
