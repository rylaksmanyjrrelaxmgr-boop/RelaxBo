"""Regression tests for moderation DB failures.

A database outage must never fabricate a strike or erase strikes because a
penalty-rule lookup failed. These tests exercise the real moderation handler
while mocking Telegram and database boundaries.
"""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from handlers.handlers_message import MessageHandlers
import handlers.handlers_message as message_handlers


class ModerationDatabaseFailureSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.update = SimpleNamespace(
            effective_message=SimpleNamespace(
                message_id=77, text="blocked content", caption=None,
            ),
            effective_user=SimpleNamespace(
                first_name="Test", username="tester",
            ),
        )
        self.context = SimpleNamespace(
            bot=SimpleNamespace(),
        )

    async def _run_handler(self, *, count_result=1, count_error=None,
                           resolution_result=("mute", 60),
                           resolution_error=None):
        count_mock = AsyncMock(return_value=count_result)
        if count_error is not None:
            count_mock.side_effect = count_error
        resolution_mock = AsyncMock(return_value=resolution_result)
        if resolution_error is not None:
            resolution_mock.side_effect = resolution_error
        warning_mock = AsyncMock()
        claim_mock = AsyncMock(return_value="claim-token")
        reset_mock = AsyncMock()

        with (
            patch.object(message_handlers, "_ensure_lang",
                         new=AsyncMock(return_value="en")),
            patch.object(message_handlers, "_check_bot_can_delete",
                         new=AsyncMock(return_value=False)),
            patch.object(message_handlers, "_HAS_AUTO_BLOCK", False),
            patch.object(message_handlers, "FEATURE_LOG_DELETIONS", False),
            patch.object(MessageHandlers, "_send_user_warning",
                         new=warning_mock),
            patch.object(MessageHandlers, "_resolve_penalty",
                         new=resolution_mock),
            patch.object(message_handlers.DB, "increment_violation_count",
                         new=count_mock),
            patch.object(message_handlers.DB, "claim_violation_penalty",
                         new=claim_mock),
            patch.object(message_handlers.DB, "reset_violation_count",
                         new=reset_mock),
        ):
            await MessageHandlers._delete_and_warn(
                self.update, self.context, -100123, 456,
                "banned_word", {"violation_strikes": 1},
            )

        return count_mock, resolution_mock, warning_mock, claim_mock, reset_mock

    async def test_count_db_failure_never_fabricates_threshold_strike(self):
        _, _, warning, claim, reset = await self._run_handler(
            count_error=RuntimeError("database unavailable"),
        )

        warning.assert_awaited_once()
        self.assertIsNone(warning.await_args.args[-1])
        claim.assert_not_awaited()
        reset.assert_not_awaited()

    async def test_zero_or_invalid_count_does_not_become_first_strike(self):
        _, _, warning, claim, reset = await self._run_handler(
            count_result=0,
        )

        warning.assert_awaited_once()
        self.assertIsNone(warning.await_args.args[-1])
        claim.assert_not_awaited()
        reset.assert_not_awaited()

    async def test_penalty_rule_lookup_failure_does_not_reset_strikes(self):
        _, _, warning, claim, reset = await self._run_handler(
            count_result=1,
            resolution_error=RuntimeError("penalty table unavailable"),
        )

        warning.assert_awaited_once()
        self.assertEqual(warning.await_args.args[-1], 1)
        claim.assert_not_awaited()
        reset.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
