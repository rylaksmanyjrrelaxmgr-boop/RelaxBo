"""Regression tests for the consolidated group security menu."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SecurityMenuDeduplicationTests(unittest.TestCase):
    def test_arabic_security_menu_has_one_entry_per_category(self):
        config = json.loads(
            (ROOT / "buttons_config_ar.json").read_text(encoding="utf-8")
        )
        rows = config["menus"]["security"]["rows"]
        items = [item for row in rows for item in row]
        self.assertEqual(len(items), len(set(items)))
        self.assertEqual(items.count("sec_warn"), 1)
        self.assertEqual(items.count("sec_penalty_hub"), 1)
        for obsolete in (
            "sec_warn_count", "sec_warn_penalty",
            "sec_warn_penalty_duration", "sec_violation_penalties",
            "sec_penalty", "sec_del_pen", "sec_penalty_durations",
            "sec_antiflood_settings", "sec_night_settings",
        ):
            self.assertNotIn(obsolete, items)

    def test_default_security_menu_matches_single_entry_design(self):
        source = (ROOT / "utils.py").read_text(encoding="utf-8")
        start = source.index('            "security": [',
                            source.index("def _get_default_menus"))
        end = source.index('            "banned_words": [', start)
        menu_source = source[start:end]
        for expected in ('["sec_warn"]', '["sec_penalty_hub"]'):
            self.assertIn(expected, menu_source)
        for obsolete in (
            "sec_warn_count", "sec_warn_penalty_duration",
            "sec_violation_penalties", "sec_penalty_durations",
            "sec_antiflood_settings", "sec_night_settings",
        ):
            self.assertNotIn(obsolete, menu_source)

    def test_submenu_back_navigation_returns_to_penalty_hub(self):
        source = (ROOT / "handlers/callback_security.py").read_text(
            encoding="utf-8"
        )
        for signature in (
            "async def _show_all_penalty_durations_menu",
            "async def _show_violation_penalties",
            "async def _show_antiflood_settings",
            "async def _show_night_settings",
        ):
            start = source.index(signature)
            end = source.find("\n    @staticmethod", start + len(signature))
            chunk = source[start:] if end < 0 else source[start:end]
            self.assertIn('callback_data=f"sec_penalty_hub:{chat_id}"',
                          chunk)


if __name__ == "__main__":
    unittest.main()
