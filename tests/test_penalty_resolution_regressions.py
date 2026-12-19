import unittest
from unittest.mock import AsyncMock, patch

import database
from handlers.handlers_message import MessageHandlers


class PenaltyResolutionRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_specific_rule_is_not_replaced_by_auto_penalty(self):
        with patch.object(database.DB, "fetchone", new=AsyncMock(return_value=None)), patch.object(
            database.DB,
            "get_security_settings",
            new=AsyncMock(return_value={"auto_penalty": "ban", "auto_mute_duration": 900}),
        ):
            result = await database.DB.get_violation_penalty(-100123, "violation")

        self.assertIsNone(result)

    async def test_explicit_none_in_violation_setting_disables_penalty(self):
        with patch("handlers.handlers_message.DB.get_violation_penalty", new=AsyncMock(return_value=None)):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "violation",
                {"violation_penalty": "none", "auto_penalty": "ban"},
            )

        self.assertEqual(result, (None, 0))

    async def test_database_error_is_distinguished_from_no_specific_rule(self):
        with patch(
            "handlers.handlers_message.DB.get_violation_penalty",
            new=AsyncMock(side_effect=RuntimeError("database unavailable")),
        ):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "violation",
                {"violation_penalty": "mute", "auto_penalty": "ban"},
            )

        self.assertEqual(result, (None, None))

    async def test_violation_penalty_uses_its_configured_duration(self):
        with patch("handlers.handlers_message.DB.get_violation_penalty", new=AsyncMock(return_value=None)):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "violation",
                {
                    "violation_penalty": "mute",
                    "violation_penalty_duration": 1800,
                    "auto_mute_duration": 7200,
                },
            )

        self.assertEqual(result, ("mute", 1800))

    async def test_zero_violation_duration_remains_permanent(self):
        result = MessageHandlers._get_penalty_duration(
            {"violation_penalty_duration": 0, "auto_mute_duration": 7200},
            "violation",
        )

        self.assertEqual(result, 0)


if __name__ == "__main__":
    unittest.main()
