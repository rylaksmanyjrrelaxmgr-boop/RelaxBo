"""Behavioral regression tests for the penalty strategies.

These tests intentionally exercise the strategy layer without contacting Telegram.
They document the current contract for permanent (zero-duration) actions and
verify that failures are reported instead of being treated as successful.
"""
import unittest
from types import SimpleNamespace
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

    async def test_kick_unban_failure_is_reported_after_ban_succeeds(self):
        bot = _FakeBot()
        bot.unban_chat_member.side_effect = RuntimeError(
            "Telegram response lost during unban"
        )

        with self.assertRaises(utils.PenaltyOutcomeUnknown):
            await utils.KickPenalty().apply(
                bot, -100123, 456, duration=0
            )
        bot.ban_chat_member.assert_awaited_once_with(-100123, 456)
        bot.unban_chat_member.assert_awaited_once_with(-100123, 456)

    async def test_apply_penalty_propagates_definitive_rejection(self):
        bot = _FakeBot()
        bot.ban_chat_member.side_effect = utils.Forbidden("not enough rights")
        with self.assertRaises(utils.PenaltyRejected):
            await utils.apply_penalty(
                bot, -100123, 456, "ban", duration=0
            )

    async def test_invalid_penalty_is_a_definitive_rejection(self):
        bot = _FakeBot()
        with self.assertRaises(utils.PenaltyRejected):
            await utils.apply_penalty(
                bot, -100123, 456, "not-a-penalty", duration=0
            )

    async def test_bot_target_is_a_definitive_rejection(self):
        bot = _FakeBot()
        with self.assertRaises(utils.PenaltyRejected):
            await utils.apply_penalty(
                bot, -100123, bot.id, "ban", duration=0
            )
        bot.ban_chat_member.assert_not_awaited()

    async def test_developer_target_is_a_definitive_rejection(self):
        bot = _FakeBot()
        with patch.object(utils, "CONFIG", SimpleNamespace(is_developer=lambda _user_id: True)):
            with self.assertRaises(utils.PenaltyRejected):
                await utils.apply_penalty(
                    bot, -100123, 456, "ban", duration=0,
                    moderator=bot.id,
                )
        bot.ban_chat_member.assert_not_awaited()

    async def test_warning_database_error_is_outcome_unknown(self):
        bot = _FakeBot()
        with patch.object(
            utils.DB, "add_user_warning",
            new=AsyncMock(side_effect=RuntimeError("connection lost")),
        ):
            with self.assertRaises(utils.PenaltyOutcomeUnknown):
                await utils.apply_penalty(
                    bot, -100123, 456, "warn", duration=0
                )

    async def test_unban_forbidden_is_a_definitive_rejection(self):
        bot = _FakeBot()
        bot.unban_chat_member.side_effect = utils.Forbidden("not enough rights")
        with self.assertRaises(utils.PenaltyRejected):
            await utils.apply_penalty(
                bot, -100123, 456, "unban", duration=0
            )

    async def test_unban_timeout_is_outcome_unknown(self):
        bot = _FakeBot()
        bot.unban_chat_member.side_effect = utils.TimedOut("response timed out")
        with self.assertRaises(utils.PenaltyOutcomeUnknown):
            await utils.apply_penalty(
                bot, -100123, 456, "unban", duration=0
            )

    async def test_ban_timeout_is_reported_as_unknown(self):
        bot = _FakeBot()
        bot.ban_chat_member.side_effect = utils.TimedOut("response timed out")
        with self.assertRaises(utils.PenaltyOutcomeUnknown):
            await utils.BanPenalty().apply(bot, -100123, 456, duration=0)

    async def test_ban_forbidden_is_a_definitive_rejection(self):
        bot = _FakeBot()
        bot.ban_chat_member.side_effect = utils.Forbidden("not enough rights")
        with self.assertRaises(utils.PenaltyRejected):
            await utils.BanPenalty().apply(bot, -100123, 456, duration=0)

    async def test_kick_unban_failure_is_unknown_after_successful_ban(self):
        bot = _FakeBot()
        bot.unban_chat_member.side_effect = utils.Forbidden("unban rejected")
        with self.assertRaises(utils.PenaltyOutcomeUnknown):
            await utils.KickPenalty().apply(bot, -100123, 456, duration=0)
        bot.ban_chat_member.assert_awaited_once()
        bot.unban_chat_member.assert_awaited_once()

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

        with self.assertRaises(utils.PenaltyOutcomeUnknown):
            await utils.BanPenalty().apply(
                bot, -100123, 456, duration=0
            )


if __name__ == "__main__":
    unittest.main()
