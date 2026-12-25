"""Regression tests for cached Telegram delete-permission checks."""
import asyncio
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

_handlers_package = types.ModuleType("handlers")
_handlers_package.__path__ = [
    str(Path(__file__).resolve().parents[1] / "handlers")
]
_previous_handlers_modules = {
    name: module for name, module in sys.modules.items()
    if name == "handlers" or name.startswith("handlers.")
}
sys.modules["handlers"] = _handlers_package
try:
    import handlers.handlers_message as handlers_message
finally:
    for name in list(sys.modules):
        if name == "handlers" or name.startswith("handlers."):
            if name not in _previous_handlers_modules:
                sys.modules.pop(name, None)
    sys.modules.update(_previous_handlers_modules)


class DeletePermissionCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        handlers_message._bot_delete_perm_cache.clear()
        handlers_message._bot_delete_perm_global_generation = 0
        handlers_message._bot_delete_perm_chat_generation.clear()
        for task in handlers_message._bot_delete_perm_inflight.values():
            if not task.done():
                task.cancel()
        handlers_message._bot_delete_perm_inflight.clear()

    async def test_concurrent_checks_share_one_telegram_request(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def get_member(chat_id, user_id):
            started.set()
            await release.wait()
            return SimpleNamespace(
                status="administrator", can_delete_messages=True
            )

        bot = SimpleNamespace(id=77, get_chat_member=AsyncMock(
            side_effect=get_member
        ))
        checks = [
            asyncio.create_task(
                handlers_message._check_bot_can_delete(bot, -100123)
            )
            for _ in range(8)
        ]
        await started.wait()
        await asyncio.sleep(0)
        self.assertEqual(bot.get_chat_member.await_count, 1)
        release.set()
        self.assertEqual(await asyncio.gather(*checks), [True] * 8)
        self.assertEqual(bot.get_chat_member.await_count, 1)

    async def test_transient_failure_is_not_cached_and_next_check_recovers(self):
        bot = SimpleNamespace(
            id=77,
            get_chat_member=AsyncMock(side_effect=RuntimeError("network down")),
        )
        first = await handlers_message._check_bot_can_delete(bot, -100124)
        self.assertIsNone(first)
        self.assertNotIn(-100124, handlers_message._bot_delete_perm_cache)

        bot.get_chat_member.side_effect = None
        bot.get_chat_member.return_value = SimpleNamespace(
            status="administrator", can_delete_messages=True
        )
        second = await handlers_message._check_bot_can_delete(bot, -100124)
        self.assertIs(second, True)
        self.assertEqual(bot.get_chat_member.await_count, 2)

    async def test_confirmed_no_permission_is_cached(self):
        bot = SimpleNamespace(
            id=77,
            get_chat_member=AsyncMock(return_value=SimpleNamespace(
                status="member", can_delete_messages=False
            )),
        )
        self.assertIs(
            await handlers_message._check_bot_can_delete(bot, -100125),
            False,
        )
        self.assertIs(
            await handlers_message._check_bot_can_delete(bot, -100125),
            False,
        )
        self.assertEqual(bot.get_chat_member.await_count, 1)

    async def test_timeout_is_unknown_not_a_cached_denial(self):
        bot = SimpleNamespace(
            id=77,
            get_chat_member=AsyncMock(side_effect=asyncio.TimeoutError()),
        )
        result = await handlers_message._check_bot_can_delete(bot, -100126)
        self.assertIsNone(result)
        self.assertNotIn(-100126, handlers_message._bot_delete_perm_cache)

    async def test_invalidation_is_scoped_to_the_requested_chat(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def get_member(chat_id, user_id):
            started.set()
            await release.wait()
            return SimpleNamespace(
                status="administrator", can_delete_messages=True
            )

        bot = SimpleNamespace(id=77, get_chat_member=AsyncMock(
            side_effect=get_member
        ))
        first = asyncio.create_task(
            handlers_message._check_bot_can_delete(bot, -100128)
        )
        second = asyncio.create_task(
            handlers_message._check_bot_can_delete(bot, -100129)
        )
        await started.wait()
        await asyncio.sleep(0)
        handlers_message.invalidate_bot_delete_perm_cache(-100128)
        release.set()
        self.assertIsNone(await first)
        self.assertIs(await second, True)
        self.assertIn(-100129, handlers_message._bot_delete_perm_cache)

    async def test_invalidation_cancels_inflight_result(self):
        started = asyncio.Event()

        async def get_member(chat_id, user_id):
            started.set()
            await asyncio.Event().wait()

        bot = SimpleNamespace(id=77, get_chat_member=AsyncMock(
            side_effect=get_member
        ))
        check = asyncio.create_task(
            handlers_message._check_bot_can_delete(bot, -100127)
        )
        await started.wait()
        handlers_message.invalidate_bot_delete_perm_cache(-100127)
        self.assertIsNone(await check)
        self.assertNotIn(-100127, handlers_message._bot_delete_perm_cache)
        self.assertNotIn(-100127, handlers_message._bot_delete_perm_inflight)


if __name__ == "__main__":
    unittest.main()
