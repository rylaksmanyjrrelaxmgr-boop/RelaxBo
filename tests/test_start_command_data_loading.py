"""Behavioral regression tests for the lightweight /start user-data path."""

import ast
import asyncio
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cache import TTLCache, UserDataCache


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
    async def _run(self, compact):
        user_cache = SimpleNamespace(
            get_start_data_or_load=AsyncMock(return_value=compact),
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

    async def test_start_uses_compact_snapshot_provider(self):
        compact = {
            "language": "ar",
            "has_subscription": True,
            "auto_publish": True,
            "auto_recycle": False,
            "groups_count": 2,
            "unpublished_posts": 4,
            "channel_info": None,
        }
        result, cache, db = await self._run(compact)

        self.assertEqual(result, compact)
        cache.get_start_data_or_load.assert_awaited_once_with(7001, db)
        cache.get_or_load.assert_not_awaited()
        db.get_start_data.assert_not_awaited()

    async def test_unavailable_compact_snapshot_keeps_full_loader_fallback(self):
        result, cache, db = await self._run(None)

        self.assertEqual(result, {"language": "ar", "full": True})
        cache.get_start_data_or_load.assert_awaited_once_with(7001, db)
        cache.get_or_load.assert_awaited_once_with(7001, db)

    async def test_start_without_user_cache_uses_database_snapshot(self):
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
        calls = {
            ast.unparse(node.func)
            for node in ast.walk(start)
            if isinstance(node, ast.Call)
        }
        self.assertIn("DB.get_start_data", calls)
        self.assertNotIn("DB.get_user_channels", calls)
        self.assertNotIn("DB.get_user_groups", calls)


class UserDataCacheStartSingleFlightTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_start_loads_share_one_database_call(self):
        cache = UserDataCache()
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def load(user_id):
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return {"language": "ar", "groups_count": 2}

        db = SimpleNamespace(get_start_data=load)
        tasks = [
            asyncio.create_task(cache.get_start_data_or_load(7002, db))
            for _ in range(6)
        ]
        await asyncio.wait_for(entered.wait(), timeout=1)
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(*tasks)

        self.assertEqual(calls, 1)
        self.assertTrue(all(item == results[0] for item in results))
        self.assertEqual(
            await cache.get_start_data_or_load(7002, db), results[0]
        )
        self.assertEqual(calls, 1)

    async def test_full_loader_waits_for_inflight_compact_start_load(self):
        cache = UserDataCache()
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def get_start_data(user_id):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                await release.wait()
            return {"language": "ar", "groups_count": 1}

        async def get_user_channels(user_id):
            return []

        async def get_user_groups(user_id):
            return []

        db = SimpleNamespace(
            get_start_data=get_start_data,
            get_user_channels=get_user_channels,
            get_user_groups=get_user_groups,
        )
        compact_task = asyncio.create_task(
            cache.get_start_data_or_load(7004, db)
        )
        await asyncio.wait_for(entered.wait(), timeout=1)
        full_task = asyncio.create_task(cache.get_or_load(7004, db))
        await asyncio.sleep(0)

        # The full loader must wait on the compact loader, not race it.
        self.assertEqual(calls, 1)
        release.set()
        compact = await compact_task
        full = await full_task

        self.assertEqual(compact["language"], "ar")
        self.assertEqual(full["language"], "ar")
        self.assertEqual(full["groups"], [])
        self.assertEqual(calls, 2)

    async def test_compact_loader_reuses_inflight_full_loader_result(self):
        cache = UserDataCache()
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def get_start_data(user_id):
            nonlocal calls
            calls += 1
            entered.set()
            await release.wait()
            return {"language": "ar", "groups_count": 1}

        async def get_user_channels(user_id):
            return []

        async def get_user_groups(user_id):
            return [{"chat_id": -1001}]

        db = SimpleNamespace(
            get_start_data=get_start_data,
            get_user_channels=get_user_channels,
            get_user_groups=get_user_groups,
        )
        full_task = asyncio.create_task(cache.get_or_load(7005, db))
        await asyncio.wait_for(entered.wait(), timeout=1)
        compact_task = asyncio.create_task(
            cache.get_start_data_or_load(7005, db)
        )
        await asyncio.sleep(0)

        self.assertEqual(calls, 1)
        release.set()
        full = await full_task
        compact = await compact_task

        self.assertEqual(full["groups"], [{"chat_id": -1001}])
        self.assertEqual(compact["groups"], [{"chat_id": -1001}])
        self.assertEqual(calls, 1)

    async def test_full_loader_write_is_atomic_with_invalidation(self):
        cache = UserDataCache()
        entered_write = asyncio.Event()
        release_write = asyncio.Event()
        class _DelayedTTLCache(TTLCache):
            async def set(self, key, value, ttl=None):
                if key == "user_7006":
                    entered_write.set()
                    await release_write.wait()
                await super().set(key, value, ttl)

        cache.cache = _DelayedTTLCache(maxsize=1000, ttl=60)

        async def get_start_data(user_id):
            return {"language": "ar", "groups_count": 1}

        async def get_user_channels(user_id):
            return []

        async def get_user_groups(user_id):
            return []

        db = SimpleNamespace(
            get_start_data=get_start_data,
            get_user_channels=get_user_channels,
            get_user_groups=get_user_groups,
        )
        load_task = asyncio.create_task(cache.get_or_load(7006, db))
        await asyncio.wait_for(entered_write.wait(), timeout=1)

        invalidate_task = asyncio.create_task(cache.invalidate(7006))
        # Give invalidation a scheduling turn. It must wait for the in-flight
        # atomic cache write, then delete that entry before returning.
        await asyncio.sleep(0)
        release_write.set()

        await load_task
        await invalidate_task

        self.assertIsNone(await cache.get(7006))

    async def test_invalidation_during_load_prevents_stale_cache_write(self):
        cache = UserDataCache()
        entered = asyncio.Event()
        release = asyncio.Event()
        calls = 0

        async def load(user_id):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                await release.wait()
            return {"language": "ar", "version": calls}

        db = SimpleNamespace(get_start_data=load)
        task = asyncio.create_task(cache.get_start_data_or_load(7003, db))
        await asyncio.wait_for(entered.wait(), timeout=1)
        await cache.invalidate(7003)
        release.set()

        first = await task
        self.assertEqual(first["version"], 1)
        second = await cache.get_start_data_or_load(7003, db)
        self.assertEqual(second["version"], 2)
        self.assertEqual(calls, 2)


if __name__ == "__main__":
    unittest.main()
