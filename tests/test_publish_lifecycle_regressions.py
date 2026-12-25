"""Regression tests for post selection and recycle eligibility."""
import ast
import asyncio
import unittest
from pathlib import Path
from typing import Dict, Optional, Tuple
from unittest.mock import patch

import database


def _extract_get_next_post():
    source = Path("database_channels_posts.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef)
        and node.name == "ChannelsPostsMixin"
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "get_next_post"
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    return compile(isolated, "database_channels_posts.py", "exec")


class PublishLifecycleRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_auto_recycle_keeps_three_failure_limit(self):
        code = _extract_get_next_post()
        queries = []
        statements = []

        class FakeDB:
            async def _get_channel_lock(self, channel_db_id):
                return asyncio.Lock()

            async def fetchone(self, query, params):
                queries.append(query)
                return None

            async def fetchval(self, query, params, default=0):
                return 1

            async def execute(self, query, params):
                statements.append((query, params))
                return 1

        namespace = {
            "Tuple": Tuple,
            "Optional": Optional,
            "Dict": Dict,
        }
        exec(code, namespace)

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await namespace["get_next_post"](FakeDB(), 44)

        self.assertEqual(result, (None, False))
        self.assertEqual(len(queries), 2)
        failure_guard = (
            "(p.fail_count IS NULL OR p.fail_count < 3)"
        )
        self.assertIn(failure_guard, queries[0])
        self.assertIn(failure_guard, queries[1])
        self.assertEqual(len(statements), 1)
        self.assertIn(
            "WHERE channel_db_id = ? AND published = 1",
            statements[0][0],
        )


if __name__ == "__main__":
    unittest.main()
