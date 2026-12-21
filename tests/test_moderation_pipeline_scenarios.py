"""End-to-end unit coverage for the active moderation warning/penalty path.

All Telegram and database boundaries are mocked. These tests verify the
handler's decision flow without touching production data or sending messages.
"""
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


class ModerationPipelineScenarioTests(unittest.IsolatedAsyncioTestCase):
    async def _run_violation(self, count, *, penalty=("mute", 600),
                             apply_result=(True, "muted"),
                             delete_permission=True, delete_success=True,
                             warning_error=None, strikes=3,
                             claim_result="claim-token-test",
                             apply_exception=None):
        spawned = []

        def capture_task(coro, label=None):
            spawned.append(coro)
            return None

        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=delete_permission)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=delete_success)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(return_value=count)),
            patch.object(database.DB, "reset_violation_count",
                         new=AsyncMock(return_value=True)) as reset_count,
            patch.object(database.DB, "claim_violation_penalty",
                         new=AsyncMock(return_value=claim_result)) as claim,
            patch.object(database.DB, "finish_violation_penalty",
                         new=AsyncMock(return_value=True)) as finish_claim,
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=penalty)),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock(side_effect=warning_error)) as send_warning,
            patch.object(_message_module, "apply_violation_penalty",
                         new=AsyncMock(
                             side_effect=apply_exception,
                             return_value=apply_result,
                         )) as apply,
            patch.object(_message_module, "_notify_group_log_penalty",
                         new=AsyncMock()),
            patch.object(_message_module, "_spawn_tracked_task",
                         side_effect=capture_task),
            patch.object(_message_module, "_trans",
                         new=AsyncMock(return_value="Penalty: {msg}")),
            patch.object(_message_module, "safe_send",
                         new=AsyncMock(return_value=None)),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": strikes},
            )
            # Run the captured best-effort notification deterministically.
            for coro in spawned:
                await coro

            return {
                "apply": apply,
                "warning": send_warning,
                "reset": reset_count,
                "claim": claim,
                "finish_claim": finish_claim,
                "spawned": len(spawned),
            }

    async def test_first_violation_warns_without_applying_penalty(self):
        result = await self._run_violation(1)
        result["warning"].assert_awaited_once()
        self.assertEqual(result["warning"].await_args.args[-1], 1)
        result["apply"].assert_not_awaited()
        result["reset"].assert_not_awaited()

    async def test_second_violation_warns_without_applying_penalty(self):
        result = await self._run_violation(2)
        result["warning"].assert_awaited_once()
        self.assertEqual(result["warning"].await_args.args[-1], 2)
        result["apply"].assert_not_awaited()
        result["reset"].assert_not_awaited()

    async def test_third_violation_applies_mute_and_resets_after_success(self):
        result = await self._run_violation(3)
        result["warning"].assert_awaited_once()
        self.assertEqual(result["warning"].await_args.args[-1], 3)
        result["apply"].assert_awaited_once()
        self.assertEqual(result["apply"].await_args.args[5:7], ("mute", 600))
        result["finish_claim"].assert_awaited_once_with(
            77, -100123, claim_token="claim-token-test", success=True
        )
        result["reset"].assert_not_awaited()

    async def test_fourth_violation_does_not_reapply_if_counter_not_reset(self):
        # A fourth strike arriving while the third-strike claim is active
        # must not trigger a second application of the same penalty cycle.
        result = await self._run_violation(4, claim_result=False)
        result["claim"].assert_awaited_once_with(77, -100123, 3)
        result["apply"].assert_not_awaited()

    async def test_no_penalty_setting_resets_count_without_applying_penalty(self):
        result = await self._run_violation(1, penalty=(None, 0))
        result["apply"].assert_not_awaited()
        result["reset"].assert_awaited_once()

    async def test_unavailable_penalty_resolution_preserves_strikes(self):
        result = await self._run_violation(3, penalty=(None, None))
        result["apply"].assert_not_awaited()
        result["reset"].assert_not_awaited()

    async def test_failed_penalty_does_not_reset_strikes(self):
        result = await self._run_violation(
            3, apply_result=(False, "Telegram rejected restriction")
        )
        result["apply"].assert_awaited_once()
        result["finish_claim"].assert_not_awaited()
        result["reset"].assert_not_awaited()

    async def test_ambiguous_penalty_exception_retains_claim(self):
        result = await self._run_violation(
            3, apply_exception=RuntimeError("network timeout after request")
        )
        result["apply"].assert_awaited_once()
        result["finish_claim"].assert_not_awaited()
        result["reset"].assert_not_awaited()

    async def test_definitive_rejection_releases_exact_claim(self):
        from utils import PenaltyRejected
        result = await self._run_violation(
            3, apply_exception=PenaltyRejected("not enough rights")
        )
        result["apply"].assert_awaited_once()
        result["finish_claim"].assert_awaited_once_with(
            77, -100123, claim_token="claim-token-test", success=False
        )
        result["reset"].assert_not_awaited()

    async def test_anonymous_violation_does_not_increment_or_apply_user_penalty(self):
        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(MessageHandlers, "_send_anonymous_warning",
                         new=AsyncMock()) as anonymous_warning,
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock()) as increment,
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": 3},
                is_anonymous=True,
            )
        anonymous_warning.assert_awaited_once()
        increment.assert_not_awaited()


    async def test_penalty_still_runs_when_bot_cannot_delete_messages(self):
        result = await self._run_violation(3, delete_permission=False)
        result["apply"].assert_awaited_once()

    async def test_penalty_still_runs_when_telegram_delete_fails(self):
        result = await self._run_violation(3, delete_success=False)
        result["apply"].assert_awaited_once()

    async def test_warning_send_failure_does_not_block_third_strike_penalty(self):
        result = await self._run_violation(
            3, warning_error=RuntimeError("Telegram send failed")
        )
        result["apply"].assert_awaited_once()

    async def test_custom_strike_threshold_is_respected(self):
        result = await self._run_violation(2, strikes=2)
        result["apply"].assert_awaited_once()

    async def test_invalid_strike_threshold_falls_back_to_three(self):
        with (
            patch.object(_message_module, "_ensure_lang",
                         new=AsyncMock(return_value="ar")),
            patch.object(_message_module, "_check_bot_can_delete",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "_safe_delete_message",
                         new=AsyncMock(return_value=True)),
            patch.object(_message_module, "FEATURE_LOG_DELETIONS", False),
            patch.object(database.DB, "increment_violation_count",
                         new=AsyncMock(return_value=2)),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=AsyncMock(return_value=("mute", 600))),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=AsyncMock()),
            patch.object(_message_module, "apply_violation_penalty",
                         new=AsyncMock()) as apply,
        ):
            await MessageHandlers._delete_and_warn(
                _FakeUpdate(), _FakeContext(), -100123, 77,
                "banned_word", {"violation_strikes": "invalid"},
            )
        apply.assert_not_awaited()

if __name__ == "__main__":
    unittest.main()
