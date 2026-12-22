"""Behavioral regression tests for the penalty strategies.

These tests intentionally exercise the strategy layer without contacting Telegram.
They document the current contract for permanent (zero-duration) actions and
verify that failures are reported instead of being treated as successful.
"""
import unittest
from unittest.mock import AsyncMock, patch

import utils


class _FakeBot:
    id = 999

    def __init__(self):
        self.ban_chat_member = AsyncMock()
        self.unban_chat_member = AsyncMock()
        self.restrict_chat_member = AsyncMock()


class PenaltyStrategyBehaviorTests(unittest.IsolatedAsyncioTestCase):
    async def test_ban_zero_duration_is_permanent(self):
        bot = _FakeBot()

        ok, _ = await utils.BanPenalty().apply(
            bot, -100123, 456, duration=0
        )

        self.assertTrue(ok)
        bot.ban_chat_member.assert_awaited_once_with(
            -100123, 456, until_date=None
        )

    async def test_mute_zero_duration_is_permanent(self):
        bot = _FakeBot()

        ok, _ = await utils.MutePenalty().apply(
            bot, -100123, 456, duration=0
        )

        self.assertTrue(ok)
        bot.restrict_chat_member.assert_awaited_once()
        self.assertIsNone(
            bot.restrict_chat_member.await_args.kwargs["until_date"]
        )

    async def test_restrict_zero_duration_is_permanent(self):
        bot = _FakeBot()

        ok, _ = await utils.RestrictPenalty().apply(
            bot, -100123, 456, duration=0
        )

        self.assertTrue(ok)
        bot.restrict_chat_member.assert_awaited_once()
        self.assertIsNone(
            bot.restrict_chat_member.await_args.kwargs["until_date"]
        )

    async def test_kick_bans_then_unbans_to_remove_member(self):
        bot = _FakeBot()

        ok, _ = await utils.KickPenalty().apply(
            bot, -100123, 456, duration=0
        )

        self.assertTrue(ok)
        bot.ban_chat_member.assert_awaited_once_with(-100123, 456)
        bot.unban_chat_member.assert_awaited_once_with(-100123, 456)


    async def test_kick_does_not_unban_when_ban_fails(self):
        bot = _FakeBot()
        bot.ban_chat_member.side_effect = RuntimeError("ban rejected")

        ok, message = await utils.KickPenalty().apply(
            bot, -100123, 456, duration=0
        )

        self.assertFalse(ok)
        self.assertIn("ban rejected", message)
        bot.ban_chat_member.assert_awaited_once_with(-100123, 456)
        bot.unban_chat_member.assert_not_awaited()

    async def test_kick_reports_failure_when_unban_fails_after_successful_ban(self):
        bot = _FakeBot()
        bot.unban_chat_member.side_effect = RuntimeError("Telegram unavailable")

        ok, message = await utils.KickPenalty().apply(
            bot, -100123, 456, duration=0
        )

        self.assertFalse(ok)
        self.assertIn("Telegram unavailable", message)
        bot.ban_chat_member.assert_awaited_once_with(-100123, 456)
        bot.unban_chat_member.assert_awaited_once_with(-100123, 456)

    async def test_warn_records_warning_without_telegram_restriction(self):
        bot = _FakeBot()
        with patch.object(utils.DB, "add_user_warning", new=AsyncMock(return_value=2)) as add_warning:
            ok, message = await utils.WarnPenalty().apply(
                bot, -100123, 456, duration=0
            )

        self.assertTrue(ok)
        self.assertIn("2", message)
        add_warning.assert_awaited_once_with(456, -100123)
        bot.ban_chat_member.assert_not_awaited()
        bot.restrict_chat_member.assert_not_awaited()

    async def test_strategy_failure_is_not_reported_as_success(self):
        bot = _FakeBot()
        bot.ban_chat_member.side_effect = RuntimeError("Telegram unavailable")

        ok, message = await utils.BanPenalty().apply(
            bot, -100123, 456, duration=0
        )

        self.assertFalse(ok)
        self.assertIn("Telegram unavailable", message)


if __name__ == "__main__":
    unittest.main()
