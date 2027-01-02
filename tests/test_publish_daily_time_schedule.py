"""Tests for daily wall-clock channel publish scheduling."""

import ast
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional


ROOT = Path(__file__).resolve().parents[1]
DATABASE_SOURCE = (ROOT / "database.py").read_text(encoding="utf-8")
COMMAND_SOURCE = (
    ROOT / "handlers" / "handlers_command.py"
).read_text(encoding="utf-8")


class _TimeUtils:
    @staticmethod
    def utc_now():
        return datetime(2027, 1, 2, 5, 30)

    @staticmethod
    def utc_to_mecca(value):
        return value + timedelta(hours=3)

    @staticmethod
    def mecca_to_utc(value):
        return value - timedelta(hours=3)


def _load_daily_schedule_helper():
    tree = ast.parse(DATABASE_SOURCE)
    node = next(
        item for item in tree.body
        if isinstance(item, ast.FunctionDef)
        and item.name == "_compute_next_daily_publish_utc"
    )
    isolated = ast.Module(body=[node], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {
        "datetime": datetime,
        "timedelta": timedelta,
        "Optional": Optional,
        "TimeUtils": _TimeUtils,
    }
    exec(compile(isolated, "database.py", "exec"), namespace)
    return namespace["_compute_next_daily_publish_utc"]


class DailyPublishScheduleTests(unittest.TestCase):
    def setUp(self):
        self.compute = _load_daily_schedule_helper()

    def test_uses_same_day_when_configured_time_is_still_ahead(self):
        result = self.compute(
            "09:00",
            now_utc=datetime(2027, 1, 2, 5, 30),
        )
        self.assertEqual(result, datetime(2027, 1, 2, 6, 0))

    def test_rolls_to_tomorrow_when_configured_time_has_passed(self):
        result = self.compute(
            "09:00",
            now_utc=datetime(2027, 1, 2, 6, 30),
        )
        self.assertEqual(result, datetime(2027, 1, 3, 6, 0))

    def test_never_schedules_before_last_successful_publish(self):
        result = self.compute(
            "09:00",
            now_utc=datetime(2027, 1, 2, 5, 0),
            last_publish_utc=datetime(2027, 1, 2, 7, 0),
        )
        self.assertEqual(result, datetime(2027, 1, 3, 6, 0))

    def test_rejects_invalid_24_hour_times(self):
        for value in ("24:00", "09:60", "9:99", "bad"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.compute(value, now_utc=datetime(2027, 1, 2, 5, 30))

    def test_database_uses_daily_time_for_specific_dates_schedule(self):
        method_start = DATABASE_SOURCE.index(
            "async def update_next_publish(self, channel_db_id: int)"
        )
        method_end = DATABASE_SOURCE.index(
            "def _compute_publish_interval(", method_start
        )
        method = DATABASE_SOURCE[method_start:method_end]
        self.assertIn('if schedule_type == "specific_dates":', method)
        self.assertIn("_compute_next_daily_publish_utc(", method)
        self.assertIn('schedule.get("publish_time")', method)

    def test_successful_publish_keeps_daily_schedule(self):
        start = DATABASE_SOURCE.index("async def mark_published_and_advance(")
        end = DATABASE_SOURCE.index("async def _verify_pairs_belong(", start)
        method = DATABASE_SOURCE[start:end]
        self.assertIn("interval_days, publish_time", method)
        self.assertIn('if row.get("schedule_type") == "specific_dates":', method)
        self.assertIn("_compute_next_daily_publish_utc(", method)

    def test_batch_publish_keeps_daily_schedule(self):
        start = DATABASE_SOURCE.index("async def mark_published_batch(")
        end = DATABASE_SOURCE.index("async def update_last_publish(", start)
        method = DATABASE_SOURCE[start:end]
        self.assertIn("interval_days, publish_time", method)
        self.assertIn('if row.get("schedule_type") == "specific_dates":', method)
        self.assertIn("_compute_next_daily_publish_utc(", method)

    def test_text_handler_rejects_invalid_clock_values(self):
        self.assertIn(
            're.match(r"^(?:[01]?\\d|2[0-3]):[0-5]\\d$", text)',
            COMMAND_SOURCE,
        )


if __name__ == "__main__":
    unittest.main()
