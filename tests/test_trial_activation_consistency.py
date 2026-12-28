import asyncio
import json
import re
import unicodedata
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import database_subscriptions
from database_subscriptions import SubscriptionMixin
from handlers.handlers_callback_base import _trans as callback_trial_translation
from handlers.handlers_command import _trans as command_trial_translation


ROOT = Path(__file__).resolve().parents[1]
EXPECTED_LOCALES = {
    "ar", "de", "en", "es", "fa", "fr", "hi", "it", "ja",
    "ko", "nl", "pl", "pt", "ru", "tr", "ur", "zh",
}

# Reject both the new duration and the legacy duration. Normalize Unicode
# digits first so Arabic/Persian numerals cannot bypass the assertion.
_NUMERIC_DURATION = re.compile(
    r"(?:20|30)\s*(?:days?|días?|jours?|tage|giorni|dagen|dni|dias?|"
    r"дн(?:я|ей|и)?|gün|روز|دن|يوم(?:اً|ا|ًا)?|दिन|日|天|일)",
    re.IGNORECASE,
)
_WRITTEN_DURATION = re.compile(
    r"(?:twenty|zwanzig|veinte|vingt|venti|twintig|dwadzieścia|"
    r"vinte|двадцать|yirmi)\s*(?:days?|tage|días?|jours?|giorni|"
    r"dagen|dni|dias?|дней|gün)",
    re.IGNORECASE,
)
_OTHER_WRITTEN_DURATION = (
    "عشرين يوم", "عشرون يوما", "بیست روز", "بیس دن", "बीस दिन",
    "二十日", "二十天", "스무 일", "اسبوعين", "دو روز",
)


def _normalized_message(value):
    value = unicodedata.normalize("NFKC", value).casefold()
    return "".join(
        str(unicodedata.digit(char)) if char.isdigit() else char
        for char in value
    )


def _assert_no_trial_duration(test_case, message):
    normalized = _normalized_message(message)
    test_case.assertFalse(_NUMERIC_DURATION.search(normalized), message)
    test_case.assertFalse(_WRITTEN_DURATION.search(normalized), message)
    for phrase in _OTHER_WRITTEN_DURATION:
        test_case.assertNotIn(phrase, normalized, message)
    test_case.assertNotIn("{days}", normalized, message)


class _TrialActivationHarness(SubscriptionMixin):
    """Minimal collaborators around the real SubscriptionMixin.activate_trial."""

    def __init__(self, *, trial_used=0, current_end=None):
        self.trial_used = trial_used
        self.current_end = current_end
        self.lock = asyncio.Lock()
        self.executed = []
        self.inserted_subscription = None

    def _is_dev_user(self, user_id):
        return False

    async def _get_user_lock(self, user_id):
        return self.lock

    @asynccontextmanager
    async def transaction(self):
        yield object()

    async def _fetchval_with_conn(self, conn, query, *params, default=None):
        if "SELECT trial_used" in query:
            return self.trial_used
        if "SELECT id FROM plans" in query:
            return 77
        raise AssertionError(f"Unexpected query: {query}")

    async def _get_current_end(self, conn, user_id):
        return self.current_end

    async def _execute_with_conn(self, conn, query, *params):
        self.executed.append((query, params))
        return 1

    async def _insert_subscription_simple(
        self, conn, user_id, plan_id, end_date, provider
    ):
        self.inserted_subscription = (
            user_id, plan_id, end_date, provider
        )

    async def _refresh_user_subscription_end(self, conn, user_id):
        return None


class TrialActivationConsistencyTests(unittest.IsolatedAsyncioTestCase):
    def test_all_seventeen_locale_files_are_present_and_valid(self):
        locale_dir = ROOT / "locales"
        locale_files = {
            path.stem: path
            for path in locale_dir.glob("*.json")
            if path.stem in EXPECTED_LOCALES
        }
        self.assertEqual(set(locale_files), EXPECTED_LOCALES)
        for locale, path in locale_files.items():
            with self.subTest(locale=locale):
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertIn("trial_activated", data)
                self.assertIsInstance(data["trial_activated"], str)
                self.assertTrue(data["trial_activated"].strip())
                _assert_no_trial_duration(self, data["trial_activated"])

    async def test_final_command_and_callback_messages_are_duration_free_in_all_locales(self):
        for locale in sorted(EXPECTED_LOCALES):
            with self.subTest(locale=locale):
                command_message = await command_trial_translation(
                    "trial_activated", locale, "🎉 تم تفعيل التجربة المجانية"
                )
                callback_message = await callback_trial_translation(
                    "trial_activated", locale, "🎉 تم تفعيل التجربة المجانية"
                )
                self.assertTrue(command_message.strip())
                self.assertTrue(callback_message.strip())
                _assert_no_trial_duration(self, command_message)
                _assert_no_trial_duration(self, callback_message)

    async def test_command_and_callback_fallback_outputs_are_nonempty_and_duration_free(self):
        fallback = "🎉 تم تفعيل التجربة المجانية"
        command_message = await command_trial_translation(
            "trial_activated", "off", fallback
        )
        callback_message = await callback_trial_translation(
            "trial_activated", "off", fallback
        )
        self.assertEqual(command_message, fallback)
        self.assertEqual(callback_message, fallback)
        _assert_no_trial_duration(self, command_message)
        _assert_no_trial_duration(self, callback_message)

    async def test_real_activate_trial_returns_twenty_and_sets_twenty_day_end(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        harness = _TrialActivationHarness(
            trial_used=0,
            current_end=now + timedelta(days=5),
        )
        expected_end = now + timedelta(days=20)

        with patch.object(database_subscriptions, "USE_POSTGRES", False), \
             patch.object(database_subscriptions, "USE_MYSQL", False), \
             patch.object(database_subscriptions.TimeUtils, "utc_now", return_value=now), \
             patch.object(database_subscriptions.user_cache, "invalidate", new=AsyncMock()):
            result = await harness.activate_trial(501)

        self.assertEqual(result, 20)
        self.assertEqual(
            harness.inserted_subscription,
            (501, 77, expected_end, "trial"),
        )
        end_updates = [
            params for query, params in harness.executed
            if "SET subscription_end" in query
        ]
        self.assertEqual(len(end_updates), 1)
        self.assertEqual(
            end_updates[0][0],
            expected_end.strftime("%Y-%m-%d %H:%M:%S"),
        )

    async def test_real_activate_trial_does_not_shorten_existing_thirty_day_subscription(self):
        now = datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc)
        existing_end = now + timedelta(days=30)
        harness = _TrialActivationHarness(
            trial_used=0,
            current_end=existing_end,
        )

        with patch.object(database_subscriptions, "USE_POSTGRES", False), \
             patch.object(database_subscriptions, "USE_MYSQL", False), \
             patch.object(database_subscriptions.TimeUtils, "utc_now", return_value=now), \
             patch.object(database_subscriptions.user_cache, "invalidate", new=AsyncMock()):
            result = await harness.activate_trial(502)

        self.assertEqual(result, -1)
        self.assertIsNone(harness.inserted_subscription)
        end_updates = [
            params for query, params in harness.executed
            if "SET subscription_end" in query
        ]
        self.assertEqual(
            end_updates[0][0],
            existing_end.strftime("%Y-%m-%d %H:%M:%S"),
        )

    async def test_real_activate_trial_does_not_reactivate_used_trial(self):
        harness = _TrialActivationHarness(trial_used=1)
        with patch.object(database_subscriptions, "USE_POSTGRES", False), \
             patch.object(database_subscriptions, "USE_MYSQL", False), \
             patch.object(database_subscriptions.user_cache, "invalidate", new=AsyncMock()):
            result = await harness.activate_trial(503)

        self.assertEqual(result, 0)
        self.assertEqual(harness.executed, [])
        self.assertIsNone(harness.inserted_subscription)


if __name__ == "__main__":
    unittest.main()
