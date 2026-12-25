"""Regression coverage for post recycle eligibility."""
import ast
import asyncio
import unittest
from pathlib import Path
from typing import Dict, Optional, Tuple
from unittest.mock import patch

import database


def _load_get_next_post():
    source = Path("database_channels_posts.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    mixin = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef)
        and node.name == "ChannelsPostsMixin"
    )
    method = next(
        node for node in mixin.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "get_next_post"
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {
        "Tuple": Tuple,
        "Optional": Optional,
        "Dict": Dict,
    }
    exec(compile(isolated, "database_channels_posts.py", "exec"), namespace)
    return namespace["get_next_post"]


class _RecycleDB:
    def __init__(self):
        self.selects = []
        self.updates = []

    async def _get_channel_lock(self, channel_db_id):
        return asyncio.Lock()

    async def fetchone(self, query, params):
        self.selects.append(query)
        return None

    async def fetchval(self, query, params, default=0):
        return 1

    async def execute(self, query, params):
        self.updates.append((query, params))
        return 1


class PublishRecycleRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_recycle_does_not_reselect_posts_at_failure_limit(self):
        db = _RecycleDB()
        get_next_post = _load_get_next_post()

        with patch.object(database, "CACHE_AVAILABLE", False):
            result = await get_next_post(db, 44)

        self.assertEqual(result, (None, False))
        self.assertEqual(len(db.selects), 2)
        failure_guard = "(p.fail_count IS NULL OR p.fail_count < 3)"
        self.assertIn(failure_guard, db.selects[0])
        self.assertIn(failure_guard, db.selects[1])
        self.assertEqual(len(db.updates), 1)
        self.assertIn(
            "WHERE channel_db_id = ? AND published = 1",
            db.updates[0][0],
        )


if __name__ == "__main__":
    unittest.main()
