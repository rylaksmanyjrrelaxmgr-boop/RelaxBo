""""Runtime regression test for moderation counter failures."""
import asyncio
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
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
        # Successful-cycle tests do not exercise residual-strike scheduling
        # unless they explicitly provide a counter snapshot.
        self._counter_snapshot_patch = patch.object(
            database.DB, "get_violation_counter_snapshot",
            new=AsyncMock(return_value=None),
        )
        self._counter_snapshot_patch.start()
        self.addCleanup(self._counter_snapshot_patch.stop)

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

    async def test_completion_schedules_late_threshold_without_polling(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        # The first handler captured cycle 0 at three strikes. Three more
        # strikes arrive while its Telegram action is in flight. Completion
        # consumes the first three and schedules cycle 3 immediately.
        snapshots = AsyncMock(side_effect=[(3, 6, 0), (0, 6, 3)])
        claim = AsyncMock(return_value=True)
        apply = AsyncMock(return_value=(True, "muted"))
        complete = AsyncMock(return_value=True)
        context = _FakeContext()
        context.bot = SimpleNamespace(id=900)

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
            patch.object(database.DB, "get_violation_counter_snapshot",
                         new=snapshots),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 3600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()),
            patch.object(_message_module, "_get_mute_expiry_snapshot",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_notify_group_log_penalty",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(_message_module, "_trans",
                         new=AsyncMock(return_value="{msg}")),
            patch.object(_message_module, "safe_send",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), context, -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )
            # Follow-up completion tasks may enqueue another task. Drain the
            # dynamically growing list to verify both cycles end to end.
            task_index = 0
            while task_index < len(spawned):
                await spawned[task_index]
                task_index += 1

        self.assertEqual(claim.await_count, 2)
        self.assertEqual(claim.await_args_list[0].kwargs["expected_count"], 3)
        self.assertEqual(claim.await_args_list[0].kwargs["expected_generation"], 3)
        self.assertEqual(claim.await_args_list[1].kwargs["expected_count"], 3)
        self.assertEqual(claim.await_args_list[1].kwargs["expected_generation"], 6)
        self.assertEqual(claim.await_args_list[1].kwargs["threshold"], 3)
        self.assertEqual(apply.await_count, 2)
        self.assertEqual(complete.await_count, 2)
        self.assertEqual(
            [call.kwargs["expected_cycle_id"] for call in complete.await_args_list],
            [0, 3],
        )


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


    async def test_mute_verification_uses_request_time_after_slow_response(self):
        requested_at = 1000.0
        member = SimpleNamespace(
            status="restricted",
            is_member=True,
            can_send_messages=False,
            # The mute expiry is 5 seconds before request_started_at+600.
            # It is no longer 600 seconds ahead when the timeout is checked.
            until_date=datetime.fromtimestamp(1595.0, timezone.utc),
        )
        bot = SimpleNamespace(
            get_chat_member=AsyncMock(return_value=member)
        )

        confirmed = await _message_module._verify_ambiguous_mute_outcome(
            bot, -100123, 77, 600, requested_at=requested_at,
            baseline_expiry=0.0,
        )

        self.assertTrue(confirmed)
        bot.get_chat_member.assert_awaited_once_with(
            chat_id=-100123, user_id=77
        )

    async def test_ambiguous_mute_is_reconciled_when_telegram_confirms_restriction(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        member = SimpleNamespace(
            status="restricted",
            is_member=True,
            can_send_messages=False,
            until_date=datetime.now(timezone.utc) + timedelta(minutes=20),
        )
        baseline = SimpleNamespace(status="member", is_member=True)
        get_member = AsyncMock(side_effect=[baseline, member])
        context = _FakeContext()
        context.bot = SimpleNamespace(id=900, get_chat_member=get_member)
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
                         new=AsyncMock(side_effect=RuntimeError(
                             "response timed out after request"))),
            patch.object(_message_module, "_trans",
                         new=AsyncMock(return_value="{msg}")),
            patch.object(_message_module, "safe_send",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
            patch.object(_message_module.logger, "warning") as log_warning,
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), context, -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )
            self.assertEqual(len(spawned), 1)
            await asyncio.gather(*spawned)

        self.assertEqual(get_member.await_count, 2)
        self.assertEqual(
            get_member.await_args_list[0].kwargs,
            {"chat_id": -100123, "user_id": 77},
        )
        self.assertEqual(
            get_member.await_args_list[1].kwargs,
            {"chat_id": -100123, "user_id": 77},
        )
        complete.assert_awaited_once_with(
            77, -100123, expected_cycle_id=0, threshold=3
        )
        self.assertTrue(any(
            "MODERATION-PENALTY-OUTCOME-RECONCILED" in call.args[0]
            for call in log_warning.call_args_list
        ))

    async def test_ambiguous_mute_without_matching_telegram_state_keeps_claim(self):
        member = SimpleNamespace(
            status="restricted",
            is_member=False,
            can_send_messages=False,
            until_date=datetime.now(timezone.utc) + timedelta(minutes=20),
        )
        baseline = SimpleNamespace(status="member", is_member=True)
        get_member = AsyncMock(side_effect=[baseline, member])
        context = _FakeContext()
        context.bot = SimpleNamespace(id=900, get_chat_member=get_member)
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
                         new=AsyncMock(side_effect=RuntimeError(
                             "response timed out after request"))),
            patch.object(_message_module, "_spawn_tracked_task") as spawn,
            patch.object(_message_module.logger, "exception") as log_exception,
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), context, -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        self.assertEqual(get_member.await_count, 2)
        complete.assert_not_awaited()
        spawn.assert_not_called()
        self.assertTrue(any(
            "MODERATION-PENALTY-OUTCOME-UNCERTAIN" in call.args[0]
            for call in log_exception.call_args_list
        ))

    async def test_preexisting_mute_is_not_mistaken_for_new_penalty(self):
        existing_expiry = datetime.now(timezone.utc) + timedelta(minutes=30)
        member_before = SimpleNamespace(
            status="restricted", is_member=True, can_send_messages=False,
            until_date=existing_expiry,
        )
        member_after = SimpleNamespace(
            status="restricted", is_member=True, can_send_messages=False,
            until_date=existing_expiry,
        )
        get_member = AsyncMock(side_effect=[member_before, member_after])
        context = _FakeContext()
        context.bot = SimpleNamespace(id=900, get_chat_member=get_member)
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
                         new=AsyncMock(side_effect=RuntimeError(
                             "response timed out after request"))),
            patch.object(_message_module, "_spawn_tracked_task") as spawn,
            patch.object(_message_module.logger, "exception"),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), context, -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        self.assertEqual(get_member.await_count, 2)
        complete.assert_not_awaited()
        spawn.assert_not_called()


    async def test_ambiguous_non_mute_penalty_is_never_reconciled_as_mute(self):
        get_member = AsyncMock()
        context = _FakeContext()
        context.bot = SimpleNamespace(id=900, get_chat_member=get_member)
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
                         new=AsyncMock(return_value=(3, 3))),
            patch.object(database.DB, "claim_violation_penalty",
                         new=AsyncMock(return_value=True)),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("ban", 0))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=AsyncMock(side_effect=RuntimeError(
                             "response timed out after request"))),
            patch.object(_message_module, "_spawn_tracked_task") as spawn,
            patch.object(_message_module.logger, "exception"),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), context, -100123, 77,
                "banned_word", {"violation_strikes": 3},
            )

        get_member.assert_not_awaited()
        complete.assert_not_awaited()
        spawn.assert_not_called()


    async def test_cancelled_mute_baseline_releases_claim_before_penalty_request(self):
        get_member = AsyncMock(side_effect=asyncio.CancelledError())
        context = _FakeContext()
        context.bot = SimpleNamespace(id=900, get_chat_member=get_member)
        release = AsyncMock(return_value=True)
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
                         new=AsyncMock(return_value=True)),
            patch.object(database.DB, "release_violation_penalty",
                         new=release),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await MessageHandlers._delete_and_warn(
                    _FakeUpdate(), context, -100123, 77,
                    "banned_word", {"violation_strikes": 3},
                )

        get_member.assert_awaited_once_with(chat_id=-100123, user_id=77)
        release.assert_awaited_once_with(
            77, -100123, expected_cycle_id=0
        )
        apply.assert_not_awaited()



    async def test_forwarded_violation_at_threshold_claims_and_applies_penalty(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        claim = AsyncMock(return_value=True)
        apply = AsyncMock(return_value=(True, "muted"))
        complete = AsyncMock(return_value=True)
        with (
            patch.object(_message_module, "extract_forward_info",
                         return_value=None),
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(return_value=(3, 3))) as increment,
            patch.object(database.DB, "claim_violation_penalty", new=claim),
            patch.object(database.DB, "complete_violation_penalty",
                         new=complete),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()) as send_warning,
            patch.object(_message_module, "_get_mute_expiry_snapshot",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_notify_group_log_penalty",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=apply),
            patch.object(_message_module, "_trans",
                         new=AsyncMock(return_value="{msg}")),
            patch.object(_message_module, "safe_send",
                         new=AsyncMock(return_value=None)),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
            patch.object(_message_module.logger, "info") as info_log,
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "forwarded", {"violation_strikes": 3},
            )
            self.assertEqual(len(spawned), 1)
            await asyncio.gather(*spawned)

        increment.assert_awaited_once_with(77, -100123, return_generation=True)
        send_warning.assert_awaited_once()
        info_messages = [str(call.args[0]) for call in info_log.call_args_list]
        self.assertTrue(any("MODERATION-STRIKE-RECORDED" in msg for msg in info_messages))
        self.assertTrue(any("MODERATION-PENALTY-RESOLVED" in msg for msg in info_messages))
        claim.assert_awaited_once_with(
            77, -100123, expected_count=3, expected_generation=3,
            threshold=3,
        )
        apply.assert_awaited_once()
        complete.assert_awaited_once_with(
            77, -100123, expected_cycle_id=0, threshold=3
        )

    async def test_forwarded_violation_counter_failure_never_applies_penalty(self):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        apply = AsyncMock(return_value=(True, "muted"))
        with (
            patch.object(_message_module, "extract_forward_info",
                         return_value=None),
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
                         new=apply),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "forwarded", {"violation_strikes": 3},
            )

        send_warning.assert_awaited_once()
        self.assertIsNone(send_warning.await_args.args[-1])
        apply.assert_not_awaited()
        self.assertEqual(spawned, [])

if __name__ == "__main__":
    unittest.main()
