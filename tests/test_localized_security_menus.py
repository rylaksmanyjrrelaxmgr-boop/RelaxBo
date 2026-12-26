"""Ensure all localized group security menus use the same deduplicated layout."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LANGUAGES = (
    "ar", "de", "en", "es", "fa", "fr", "hi", "it",
    "ja", "ko", "nl", "pl", "pt", "ru", "tr", "ur", "zh",
)
OBSOLETE = {
    "sec_warn_count",
    "sec_warn_penalty",
    "sec_warn_penalty_duration",
    "sec_violation_penalties",
    "sec_penalty",
    "sec_del_pen",
    "sec_penalty_durations",
    "sec_antiflood_settings",
    "sec_night_settings",
}


class LocalizedSecurityMenuTests(unittest.TestCase):
    def _config(self, language):
        path = ROOT / f"buttons_config_{language}.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_all_languages_share_the_same_security_menu(self):
        reference = self._config("ar")["menus"]["security"]["rows"]
        for language in LANGUAGES:
            with self.subTest(language=language):
                self.assertEqual(
                    self._config(language)["menus"]["security"]["rows"],
                    reference,
                )

    def test_no_duplicate_or_obsolete_security_buttons(self):
        for language in LANGUAGES:
            with self.subTest(language=language):
                rows = self._config(language)["menus"]["security"]["rows"]
                items = [item for row in rows for item in row]
                self.assertEqual(len(items), len(set(items)))
                self.assertFalse(OBSOLETE.intersection(items))
                self.assertEqual(items.count("sec_warn"), 1)
                self.assertEqual(items.count("sec_penalty_hub"), 1)

    def test_penalty_hub_has_a_localized_label(self):
        for language in LANGUAGES:
            with self.subTest(language=language):
                label = self._config(language)["texts"].get("sec_penalty_hub")
                self.assertIsInstance(label, str)
                self.assertTrue(label.strip())


if __name__ == "__main__":
    unittest.main()
