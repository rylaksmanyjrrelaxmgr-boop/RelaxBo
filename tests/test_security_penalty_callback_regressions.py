"""Regression coverage for group penalty callback routing and validation."""
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
_handlers_package = types.ModuleType("handlers")
_handlers_package.__path__ = [str(ROOT / "handlers")]
_previous_handlers_modules = {
    name: module for name, module in sys.modules.items()
    if name == "handlers" or name.startswith("handlers.")
}
sys.modules["handlers"] = _handlers_package
try:
    from handlers.callback_security import SecurityCallbacks
    _callback_module = sys.modules["handlers.callback_security"]
finally:
    for name in list(sys.modules):
        if name == "handlers" or name.startswith("handlers."):
            if name not in _previous_handlers_modules:
                sys.modules.pop(name, None)
    sys.modules.update(_previous_handlers_modules)


class SecurityPenaltyCallbackRegressionTests(
    unittest.IsolatedAsyncioTestCase
):
    async def _dispatch(self, data):
        update = SimpleNamespace()
        context = SimpleNamespace(bot=object())
        query = SimpleNamespace(data=data)
        return await SecurityCallbacks._handle_parameterized_inner(
            update, context, query, 77, "en", data
        )

    async def test_penalty_hub_callback_reports_handled(self):
        with patch.object(
            _callback_module, "_require_sec_auth",
            new=AsyncMock(return_value=True),
        ), patch.object(
            SecurityCallbacks, "_show_penalty_hub",
            new=AsyncMock(),
        ) as show_hub:
            handled = await self._dispatch("sec_penalty_hub:-100123")

        self.assertIs(handled, True)
        show_hub.assert_awaited_once()

    async def test_violation_strike_count_rejects_out_of_range_values(self):
        invalid_data = [
            "set_violation_strikes:-100123:0",
            "set_violation_strikes:-100123:101",
            "set_violation_strikes:-100123:-1",
            "set_violation_strikes:-100123:abc",
            "set_violation_strikes:-100123",
        ]
        for data in invalid_data:
            with self.subTest(data=data), patch.object(
                _callback_module, "_invalid_data",
                new=AsyncMock(return_value=True),
            ) as invalid, patch.object(
                _callback_module, "_require_sec_auth",
                new=AsyncMock(return_value=True),
            ), patch.object(
                _callback_module, "_save_security_setting_or_error",
                new=AsyncMock(return_value=True),
            ) as save:
                handled = await self._dispatch(data)

            self.assertIs(handled, True)
            invalid.assert_awaited_once()
            save.assert_not_awaited()

    async def test_violation_strike_count_accepts_supported_boundaries(self):
        for count in (1, 100):
            data = f"set_violation_strikes:-100123:{count}"
            with self.subTest(count=count), patch.object(
                _callback_module, "_require_sec_auth",
                new=AsyncMock(return_value=True),
            ), patch.object(
                _callback_module, "_save_security_setting_or_error",
                new=AsyncMock(return_value=True),
            ) as save, patch.object(
                _callback_module, "_safe_answer", new=AsyncMock()
            ), patch.object(
                SecurityCallbacks, "_show_penalty_hub",
                new=AsyncMock(),
            ):
                handled = await self._dispatch(data)

            self.assertIs(handled, True)
            save.assert_awaited_once()
            self.assertEqual(
                save.await_args.kwargs["violation_strikes"], count
            )

    def test_all_supported_locales_have_penalty_hub_translation_keys(self):
        required_keys = {
            "sec_links", "sec_mentions", "sec_warn", "sec_del_pen",
            "sec_flood", "sec_night", "sec_penalty_durations",
            "sec_violation_settings", "sec_penalty", "sec_penalty_mute",
            "sec_penalty_ban", "sec_penalty_kick",
            "sec_penalty_restrict", "act_warn", "sec_penalty_none",
            "duration_permanent", "group_unlocked", "unit_days", "unit_hours",
            "unit_minutes", "unit_seconds",
        }
        for locale_file in sorted((ROOT / "locales").glob("*.json")):
            if locale_file.name == "translations.json":
                continue
            with self.subTest(locale=locale_file.name):
                import json
                locale = json.loads(
                    locale_file.read_text(encoding="utf-8")
                )
                self.assertFalse(required_keys - locale.keys())

    async def test_penalty_hub_back_returns_to_group_security_settings(self):
        settings = {}
        async def translate(key, lang, fallback=None):
            return fallback or key

        with patch.object(
            SecurityCallbacks, "_get_security_settings_cached",
            new=AsyncMock(return_value=settings),
        ), patch.object(
            _callback_module, "_trans", side_effect=translate
        ), patch.object(
            _callback_module, "_safe_edit", new=AsyncMock()
        ) as safe_edit:
            await SecurityCallbacks._show_penalty_hub(
                object(), SimpleNamespace(bot=object()), -100123, "en"
            )

        keyboard = safe_edit.await_args.kwargs["reply_markup"].inline_keyboard
        back_button = keyboard[-1][0]
        self.assertEqual(back_button.callback_data, "grp_set:-100123")

    async def test_penalty_hub_uses_localized_labels_and_preserves_routes(self):
        settings = {
            "auto_penalty": "mute",
            "auto_mute_duration": 3600,
            "warn_penalty": "warn",
            "warn_penalty_duration": 1800,
            "delete_penalty": "none",
            "antiflood_penalty": "ban",
            "night_mode_action": "restrict",
        }
        translated = {
            "sec_penalty_mute": "Mute",
            "sec_penalty_ban": "Ban",
            "sec_penalty_kick": "Kick",
            "sec_penalty_restrict": "Restrict",
            "act_warn": "Warn",
            "sec_penalty_none": "No penalty",
            "sec_links": "Links",
            "sec_mentions": "Mentions",
            "sec_warn": "Warnings",
            "sec_del_pen": "Delete",
            "sec_flood": "Flood",
            "sec_night": "Night",
            "sec_penalty_durations": "Penalty durations",
            "sec_violation_settings": "Violations",
            "sec_penalty": "Penalties",
            "unit_hours": "h",
            "unit_minutes": "m",
        }

        async def translate(key, lang, fallback=None):
            return translated.get(key, fallback or key)

        with patch.object(
            SecurityCallbacks, "_get_security_settings_cached",
            new=AsyncMock(return_value=settings),
        ), patch.object(
            _callback_module, "_trans", side_effect=translate
        ), patch.object(
            _callback_module, "_safe_edit", new=AsyncMock()
        ) as safe_edit:
            await SecurityCallbacks._show_penalty_hub(
                object(), SimpleNamespace(bot=object()), -100123, "en"
            )

        args, kwargs = safe_edit.await_args
        self.assertEqual(args[1], "Penalties")
        keyboard = kwargs["reply_markup"].inline_keyboard
        labels = [button.text for row in keyboard for button in row]
        callbacks = [
            button.callback_data for row in keyboard for button in row
        ]
        self.assertTrue(any("Links / Mentions" in label for label in labels))
        self.assertTrue(any("Warnings: Warn (30m)" in label for label in labels))
        self.assertTrue(any("Delete: No penalty" in label for label in labels))
        self.assertTrue(any("Flood: Ban" in label for label in labels))
        self.assertTrue(any("Night: Restrict" in label for label in labels))
        self.assertNotIn("الروابط", " ".join(labels))
        self.assertIn("sec_penalty:-100123", callbacks)
        self.assertIn("sec_warn_penalty:-100123", callbacks)
        self.assertIn("sec_del_pen:-100123", callbacks)
        self.assertIn("sec_antiflood_settings:-100123", callbacks)
        self.assertIn("sec_night_settings:-100123", callbacks)
        self.assertIn("sec_penalty_durations:-100123", callbacks)
        self.assertIn("sec_violation_settings:-100123", callbacks)


if __name__ == "__main__":
    unittest.main()
