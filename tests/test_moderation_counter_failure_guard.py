""""Runtime regression test for moderation counter failures."""
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import database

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
    from handlers.handlers_message import MessageHandlers
    _message_module = sys.modules["handlers.handlers_message"]
finally:
    for name in list(sys.modules):
        if name == "handlers" or name.startswith("handlers."):
            if name not in _previous_handlers_modules:
                sys.modules.pop(name, None)
    sys.modules.update(_previous_handlers_modules)


class _FakeMessage:
    message_id = 501
    text = "blocked phrase"
    caption = None


class _FakeUser:
    id = 77
    first_name = "Test"
    username = "test_user"


class _FakeUpdate:
    effective_message = _FakeMessage()
    effective_user = _FakeUser()


class _FakeBot:
    id = 900


class _FakeContext:
    bot = _FakeBot()


class ModerationCounterFailureRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_db_counter_failure_warns_but_never_applies_penalty(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(side_effect=RuntimeError("db unavailable"))),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "apply_violation_penalty",
                         new=AsyncMock(return_value=(True, "muted"))) as apply,
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
        ):
            # Threshold=1 makes a fabricated fallback count of 1 dangerous:
            # the handler would immediately mute if the failure guard regressed.
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 1},
            )

        send_warning.assert_awaited_once()
        self.assertIsNone(send_warning.await_args.args[-1])
        apply.assert_not_awaited()
        self.assertEqual(spawned, [])


    async def test_penalty_resolution_db_failure_preserves_strikes(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        reset = AsyncMock(return_value=True)
        apply = AsyncMock(return_value=(True, "muted"))
        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(return_value=(3, 3))),
            patch.object(database.DB, "reset_violation_count", new=reset),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(side_effect=RuntimeError("db unavailable"))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "apply_violation_penalty", new=apply),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        send_warning.assert_awaited_once()
        apply.assert_not_awaited()
        reset.assert_not_awaited()
        self.assertEqual(spawned, [])


    async def test_concurrent_threshold_handlers_can_apply_duplicate_penalties(self):
        spawned = []
        increment_calls = 0
        both_incremented = asyncio.Event()

        async def increment(*args, **kwargs):
            nonlocal increment_calls
            increment_calls += 1
            count = increment_calls + 2
            if increment_calls == 2:
                both_incremented.set()
            await both_incremented.wait()
            return count, count

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        apply = AsyncMock(return_value=(True, "muted"))
        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(side_effect=increment)),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
        ):
            await asyncio.gather(
                MessageHandlers._delete_and_warn(
                    _FakeUpdate(), _FakeContext(), -100123, 77,
                    "banned_word", {"violation_strikes": 3}),
                MessageHandlers._delete_and_warn(
                    _FakeUpdate(), _FakeContext(), -100123, 77,
                    "banned_word", {"violation_strikes": 3}),
            )

        # Both handlers observed a threshold-reaching count (3 and 4).
        # There is currently no durable per-cycle claim, so both apply.
        self.assertEqual(increment_calls, 2)
        self.assertEqual(apply.await_count, 2)
        self.assertEqual(len(spawned), 2)


if __name__ == "__main__":
    unittest.main()
