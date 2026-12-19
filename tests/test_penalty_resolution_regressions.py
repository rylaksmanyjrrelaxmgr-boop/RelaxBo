import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import database

# Load only the two target modules. Importing the handlers package normally
# eagerly imports every command/callback handler, which is unrelated here.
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
    from handlers.callback_security import _persist_security_setting
    _handlers_message_module = sys.modules["handlers.handlers_message"]
    _callback_security_module = sys.modules["handlers.callback_security"]
finally:
    # Restore every handlers module so this isolated import cannot affect
    # other test modules during unittest discovery.
    for name in list(sys.modules):
        if name == "handlers" or name.startswith("handlers."):
            if name not in _previous_handlers_modules:
                sys.modules.pop(name, None)
    sys.modules.update(_previous_handlers_modules)


class PenaltyResolutionRegressionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # _resolve_penalty may consult the global duration override setting.
        # Keep this unit suite isolated from a live/uninitialized database.
        self._duration_override_patch = patch.object(
            _handlers_message_module,
            "_get_penalty_duration_override",
            new=AsyncMock(return_value=None),
        )
        self._duration_override_patch.start()

    def tearDown(self):
        self._duration_override_patch.stop()

    async def test_missing_specific_rule_is_not_replaced_by_auto_penalty(self):
        with patch.object(database.DB, "fetchone", new=AsyncMock(return_value=None)), patch.object(
            database.DB,
            "get_security_settings",
            new=AsyncMock(return_value={"auto_penalty": "ban", "auto_mute_duration": 900}),
        ):
            result = await database.DB.get_violation_penalty(-100123, "violation")

        self.assertIsNone(result)

    async def test_explicit_none_in_violation_setting_disables_penalty(self):
        with patch.object(_handlers_message_module.DB, "get_violation_penalty", new=AsyncMock(return_value=None)):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "violation",
                {"violation_penalty": "none", "auto_penalty": "ban"},
            )

        self.assertEqual(result, (None, 0))

    async def test_database_error_is_distinguished_from_no_specific_rule(self):
        with patch.object(
            _handlers_message_module.DB, "get_violation_penalty",
            new=AsyncMock(side_effect=RuntimeError("database unavailable")),
        ):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "violation",
                {"violation_penalty": "mute", "auto_penalty": "ban"},
            )

        self.assertEqual(result, (None, None))

    async def test_violation_penalty_uses_its_configured_duration(self):
        with patch.object(_handlers_message_module.DB, "get_violation_penalty", new=AsyncMock(return_value=None)):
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

    async def test_unset_violation_duration_keeps_legacy_fallback(self):
        result = MessageHandlers._get_penalty_duration(
            {"violation_penalty_duration": None, "auto_mute_duration": 7200},
            "violation",
        )

        self.assertEqual(result, 7200)

    async def test_failed_setting_write_is_not_reported_as_success(self):
        with patch.object(
            _callback_security_module.DB, "update_security_settings",
            new=AsyncMock(return_value=False),
        ):
            saved = await _persist_security_setting(
                -100123, violation_penalty="ban"
            )

        self.assertFalse(saved)

    async def test_setting_write_exception_is_reported_as_failure(self):
        with patch.object(
            _callback_security_module.DB, "update_security_settings",
            new=AsyncMock(side_effect=RuntimeError("write failed")),
        ):
            saved = await _persist_security_setting(
                -100123, violation_penalty="ban"
            )

        self.assertFalse(saved)

    async def test_real_banned_word_violation_uses_group_penalty_setting(self):
        with patch.object(
            _handlers_message_module.DB, "get_violation_penalty",
            new=AsyncMock(return_value=None),
        ):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "banned_word",
                {
                    "violation_penalty": "warn",
                    "auto_penalty": "ban",
                    "violation_penalty_duration": 1200,
                    "auto_mute_duration": 7200,
                },
            )

        self.assertEqual(result, ("warn", 1200))

    async def test_real_violation_none_does_not_fall_back_to_mute(self):
        with patch.object(
            _handlers_message_module.DB, "get_violation_penalty",
            new=AsyncMock(return_value=None),
        ):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "banned_word",
                {"violation_penalty": "none", "auto_penalty": "mute"},
            )

        self.assertEqual(result, (None, 0))

    async def test_real_violation_uses_violation_duration_and_zero_is_permanent(self):
        duration = MessageHandlers._get_penalty_duration(
            {
                "violation_penalty_duration": 0,
                "auto_mute_duration": 7200,
            },
            "banned_word",
        )

        self.assertEqual(duration, 0)

    async def test_specific_banned_word_rule_has_priority(self):
        with patch.object(
            _handlers_message_module.DB, "get_violation_penalty",
            new=AsyncMock(return_value={
                "penalty_type": "warn",
                "duration_seconds": 75,
            }),
        ):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "banned_word",
                {"violation_penalty": "ban", "auto_penalty": "mute"},
            )

        self.assertEqual(result, ("warn", 75))

    async def test_flood_keeps_antiflood_specific_setting(self):
        with patch.object(
            _handlers_message_module.DB, "get_violation_penalty",
            new=AsyncMock(return_value=None),
        ):
            result = await MessageHandlers._resolve_penalty(
                -100123,
                "flood",
                {
                    "antiflood_penalty": "warn",
                    "antiflood_penalty_duration": 300,
                    "violation_penalty": "ban",
                    "auto_penalty": "mute",
                },
            )

        self.assertEqual(result, ("warn", 300))


if __name__ == "__main__":
    unittest.main()
