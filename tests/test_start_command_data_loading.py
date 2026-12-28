"""Behavioral regression tests for the lightweight /start user-data path."""

import ast
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock


ROOT = Path(__file__).resolve().parents[1]


def _load_start_data_block(namespace):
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

    begin = next(
        i for i, node in enumerate(start.body)
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "user_data"
            for target in node.targets
        )
        and isinstance(node.value, ast.Dict)
        and not node.value.keys
    )
    end = next(
        i for i in range(begin + 1, len(start.body))
        if isinstance(start.body[i], ast.Expr)
        and any(
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and "[START] user_cache:" in child.value
            for child in ast.walk(start.body[i])
        )
    )

    fn = ast.AsyncFunctionDef(
        name="_run_start_data_block",
        args=ast.arguments(
            posonlyargs=[], args=[], kwonlyargs=[], kw_defaults=[], defaults=[]
        ),
        body=start.body[begin:end] + [ast.Return(value=ast.Name(
            id="user_data", ctx=ast.Load()
        ))],
        decorator_list=[],
    )
    isolated = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "handlers/handlers_command.py", "exec"), namespace)
    return namespace["_run_start_data_block"]


class StartCommandDataLoadingTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, cached, compact):
        user_cache = SimpleNamespace(
            get=AsyncMock(return_value=cached),
            get_or_load=AsyncMock(return_value={"language": "ar", "full": True}),
        )
        db = SimpleNamespace(get_start_data=AsyncMock(return_value=compact))
        namespace = {
            "user_cache": user_cache,
            "DB": db,
            "user_id": 7001,
            "logger": logging.getLogger(__name__),
        }
        run = _load_start_data_block(namespace)
        result = await run()
        return result, user_cache, db

    async def test_cache_hit_avoids_database_and_full_loader(self):
        cached = {"language": "en", "groups_count": 3}
        result, cache, db = await self._run(cached, None)

        self.assertEqual(result, cached)
        cache.get.assert_awaited_once_with(7001)
        db.get_start_data.assert_not_awaited()
        cache.get_or_load.assert_not_awaited()

    async def test_cache_miss_uses_compact_snapshot_without_full_lists(self):
        compact = {
            "language": "ar",
            "has_subscription": True,
            "auto_publish": True,
            "auto_recycle": False,
            "groups_count": 2,
            "unpublished_posts": 4,
            "channel_info": None,
        }
        result, cache, db = await self._run(None, compact)

        self.assertEqual(result, compact)
        db.get_start_data.assert_awaited_once_with(7001)
        cache.get_or_load.assert_not_awaited()

    async def test_compact_snapshot_failure_keeps_previous_full_loader_fallback(self):
        result, cache, db = await self._run(None, None)

        self.assertEqual(result, {"language": "ar", "full": True})
        db.get_start_data.assert_awaited_once_with(7001)
        cache.get_or_load.assert_awaited_once_with(7001, db)


if __name__ == "__main__":
    unittest.main()
