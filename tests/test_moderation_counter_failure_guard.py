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
    def setUp(self):
        # These tests exercise moderation/counter behavior, not asynchronous
        # group-log delivery. Keep the real dispatcher from opening SQLite
        # connections in detached tasks that outlive the isolated event loop.
        self._dispatch_log_patch = patch.object(
            _message_module, "_dispatch_log", new=AsyncMock()
        )
        self._dispatch_log_patch.start()
        self.addCleanup(self._dispatch_log_patch.stop)

    async def test_no_penalty_configuration_uses_guarded_reset(self):
        reset = AsyncMock(return_value=True)
        complete = AsyncMock(return_value=True)
        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(return_value=(1, 1))),
            patch.object(database.DB, "reset_violation_count", new=reset),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("none", 0))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "apply_violation_penalty",
                         new=AsyncMock()) as apply,
            patch.object(_message_module.logger, "info") as log_info,
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        send_warning.assert_awaited_once()
        reset.assert_awaited_once_with(
            77, -100123, expected_count=1, expected_generation=1
        )
        complete.assert_not_awaited()
        apply.assert_not_awaited()
        self.assertTrue(any(
            "MODERATION-PENALTY-NONE-RESET" in call.args[0]
            for call in log_info.call_args_list
        ))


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


    async def test_partial_penalty_failure_does_not_complete_or_reset_cycle(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        claim = AsyncMock(return_value=True)
        apply = AsyncMock(return_value=(
            False, "kick partially applied: ban succeeded, unban failed"
        ))
        complete = AsyncMock(return_value=True)
        reset = AsyncMock(return_value=True)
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
            patch.object(database.DB, "claim_violation_penalty",
                         new=claim),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(database.DB, "reset_violation_count", new=reset),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("kick", 0))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        send_warning.assert_awaited_once()
        claim.assert_awaited_once()
        apply.assert_awaited_once()
        complete.assert_not_awaited()
        reset.assert_not_awaited()
        self.assertEqual(spawned, [])


    async def test_duplicate_cycle_claim_skips_automatic_penalty(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        claim = AsyncMock(return_value=False)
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
                         new=AsyncMock(return_value=(4, 4))),
            patch.object(database.DB, "claim_violation_penalty",
                         new=claim),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        send_warning.assert_awaited_once()
        claim.assert_awaited_once()
        self.assertEqual(claim.await_args.kwargs["expected_count"], 4)
        self.assertEqual(claim.await_args.kwargs["expected_generation"], 4)
        self.assertEqual(claim.await_args.kwargs["threshold"], 3)
        apply.assert_not_awaited()
        self.assertEqual(spawned, [])

    async def test_concurrent_handlers_apply_only_one_penalty_per_cycle(self):
        spawned = []
        claim_lock = asyncio.Lock()
        both_claims_arrived = asyncio.Event()
        claim_arrivals = 0
        cycle_claimed = False

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        async def atomic_claim(*args, **kwargs):
            nonlocal claim_arrivals, cycle_claimed
            claim_arrivals += 1
            if claim_arrivals == 2:
                both_claims_arrived.set()
            await asyncio.wait_for(both_claims_arrived.wait(), timeout=5.0)
            async with claim_lock:
                if cycle_claimed:
                    return False
                cycle_claimed = True
                return True

        apply = AsyncMock(return_value=(True, "muted"))
        complete = AsyncMock(return_value=True)
        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(side_effect=[(3, 3), (4, 4)])),
            patch.object(database.DB, "claim_violation_penalty",
                         new=AsyncMock(side_effect=atomic_claim)) as claim,
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(_message_module, "_trans",
                         new=AsyncMock(return_value="{msg}")),
            patch.object(_message_module, "safe_send",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
            patch.object(_message_module.logger, "info") as log_info,
        ):
            await asyncio.gather(*[
                MessageHandlers._delete_and_warn(
                    _FakeUpdate(), _FakeContext(), -100123, 77,
                    "banned_word", {"violation_strikes": 3},
                )
                for _ in range(2)
            ])
            self.assertEqual(len(spawned), 1)
            await asyncio.gather(*spawned)

        self.assertEqual(send_warning.await_count, 2)
        self.assertEqual(claim.await_count, 2)
        self.assertEqual(apply.await_count, 1)
        # One handler wins the atomic claim; only that handler schedules
        # the idempotent completion task (which retries internally).
        complete.assert_awaited_once_with(
            77, -100123, expected_cycle_id=0, threshold=3
        )
        logged_events = [
            call.args[0] for call in log_info.call_args_list
            if call.args
        ]
        self.assertTrue(any(
            "MODERATION-PENALTY-APPLIED" in event
            for event in logged_events
        ))
        self.assertTrue(any(
            "MODERATION-PENALTY-COMPLETE-SUCCEEDED" in event
            for event in logged_events
        ))


    async def test_claim_database_failure_skips_automatic_penalty(self):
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
            patch.object(database.DB, "claim_violation_penalty",
                         new=AsyncMock(side_effect=RuntimeError("db unavailable"))),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        send_warning.assert_awaited_once()
        apply.assert_not_awaited()


    async def test_completion_failure_is_logged_without_reapplying_penalty(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        apply = AsyncMock(return_value=(True, "muted"))
        complete = AsyncMock(side_effect=RuntimeError("db unavailable"))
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
            patch.object(database.DB, "claim_violation_penalty",
                         new=AsyncMock(return_value=True)),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(_message_module, "_trans",
                         new=AsyncMock(return_value="{msg}")),
            patch.object(_message_module, "safe_send",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
            patch.object(_message_module.logger, "exception") as log_exception,
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )
            self.assertEqual(len(spawned), 1)
            await asyncio.gather(*spawned)

        apply.assert_awaited_once()
        # Completion is an idempotent DB-only operation and retries three
        # times after persistent failure; the Telegram penalty is not retried.
        self.assertEqual(complete.await_count, 3)
        complete.assert_awaited_with(
            77, -100123, expected_cycle_id=0, threshold=3
        )
        log_exception.assert_called_once()
        self.assertIn(
            "MODERATION-PENALTY-COMPLETE-FAILED",
            log_exception.call_args.args[0],
        )
        self.assertEqual(
            log_exception.call_args.args[1:],
            (-100123, 77, "banned_word", 0, 3),
        )


    async def test_completion_retries_database_only_after_transient_failure(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        apply = AsyncMock(return_value=(True, "muted"))
        complete = AsyncMock(side_effect=[
            RuntimeError("temporary db disconnect"), True
        ])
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
            patch.object(database.DB, "claim_violation_penalty",
                         new=AsyncMock(return_value=True)),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(_message_module, "_trans",
                         new=AsyncMock(return_value="{msg}")),
            patch.object(_message_module, "safe_send",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
            patch.object(_message_module.logger, "exception") as log_exception,
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )
            self.assertEqual(len(spawned), 1)
            await asyncio.gather(*spawned)

        # The Telegram action is performed once; only its idempotent DB
        # completion is retried after the transient connection failure.
        apply.assert_awaited_once()
        self.assertEqual(complete.await_count, 2)
        complete.assert_awaited_with(
            77, -100123, expected_cycle_id=0, threshold=3
        )
        log_exception.assert_not_called()


if __name__ == "__main__":
    unittest.main()
