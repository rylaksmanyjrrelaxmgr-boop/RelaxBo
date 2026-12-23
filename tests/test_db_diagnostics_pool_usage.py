"""Regression tests for database pool utilization formatting."""

import unittest

import db_diagnostics


class PoolUtilizationFormattingTests(unittest.TestCase):
    def test_idle_pool_reports_zero_percent_utilization(self):
        line = db_diagnostics._format_pool_line({
            "pool_size": 10,
            "pool_used": 0,
            "pool_idle": 4,
            "pool_current": 4,
        })

        self.assertIn("0/10", line)
        self.assertIn("idle=4, current=4, util=0%", line)
        self.assertIn("🟢", line)

    def test_utilization_uses_in_use_connections_not_current_connections(self):
        line = db_diagnostics._format_pool_line({
            "pool_size": 10,
            "pool_used": 2,
            "pool_idle": 4,
            "pool_current": 6,
        })

        self.assertIn("2/10", line)
        self.assertIn("idle=4, current=6, util=20%", line)
        self.assertIn("🟢", line)

    def test_utilization_rounds_from_in_use_connections(self):
        line = db_diagnostics._format_pool_line({
            "pool_size": 8,
            "pool_used": 5,
            "pool_idle": 1,
            "pool_current": 6,
        })

        self.assertIn("5/8", line)
        self.assertIn("util=62%", line)
        self.assertIn("🟡", line)

    def test_current_size_is_used_as_fallback_capacity(self):
        line = db_diagnostics._format_pool_line({
            "pool_size": 0,
            "pool_used": 2,
            "pool_idle": 2,
            "pool_current": 4,
        })

        self.assertIn("2/4", line)
        self.assertIn("util=50%", line)
        self.assertIn("🟡", line)

    def test_unavailable_pool_keeps_existing_message(self):
        self.assertEqual(
            db_diagnostics._format_pool_line({
                "pool_size": 0,
                "pool_used": 0,
                "pool_idle": 0,
                "pool_current": 0,
            }),
            "🏊 Pool: — (غير متاح)",
        )


if __name__ == "__main__":
    unittest.main()
