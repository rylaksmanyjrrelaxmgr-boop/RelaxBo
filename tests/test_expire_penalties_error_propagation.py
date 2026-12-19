"""Regression tests: expire_penalties must not hide database failures."""
import ast
from contextlib import asynccontextmanager
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch


ROOT = Path(__file__).resolve().parents[1]


class ExpirePenaltiesErrorPropagationTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_runtime_reraises_the_same_database_exception(self):
        # Importing the module constructs its normal Database singleton but
        # does not initialize a pool or open a database connection.
        import database

        db = object.__new__(database.Database)
        original_error = TimeoutError("simulated pool/command timeout")

        @asynccontextmanager
        async def fake_transaction():
            yield object()

        with (
            patch.object(database, "USE_POSTGRES", True),
            patch.object(database, "USE_MYSQL", False),
            patch.object(db, "transaction", fake_transaction),
            patch.object(
                db, "_expire_penalties_pg",
                AsyncMock(side_effect=original_error),
            ) as expire_batch,
        ):
            with self.assertRaises(TimeoutError) as raised:
                await db.expire_penalties()

        self.assertIs(
            raised.exception, original_error,
            "expire_penalties must propagate the exact original exception",
        )
        expire_batch.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
