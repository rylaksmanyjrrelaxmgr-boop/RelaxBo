import unittest

import db_diagnostics


class PoolUtilizationFormattingTests(unittest.TestCase):
    def test_idle_connections_do_not_count_as_in_use(self):
        report = db_diagnostics._format_pool_line({
            "pool_size": 10,
            "pool_used": 0,
            "pool_idle": 4,
            "pool_current": 4,
        })

        self.assertIn("0/10", report)
        self.assertIn("idle=4, current=4, util=0%", report)
        self.assertIn("🟢", report)

    def test_utilization_uses_in_use_connections(self):
        report = db_diagnostics._format_pool_line({
            "pool_size": 10,
            "pool_used": 3,
            "pool_idle": 2,
            "pool_current": 5,
        })

        self.assertIn("3/10", report)
        self.assertIn("idle=2, current=5, util=30%", report)

    def test_utilization_and_color_at_warning_threshold(self):
        report = db_diagnostics._format_pool_line({
            "pool_size": 10,
            "pool_used": 5,
            "pool_idle": 1,
            "pool_current": 6,
        })

        self.assertIn("5/10", report)
        self.assertIn("util=50%", report)
        self.assertIn("🟡", report)

    def test_full_pool_reports_one_hundred_percent(self):
        report = db_diagnostics._format_pool_line({
            "pool_size": 10,
            "pool_used": 10,
            "pool_idle": 0,
            "pool_current": 10,
        })

        self.assertIn("util=100%", report)
        self.assertIn("🔴", report)

    def test_current_size_fallback_remains_supported(self):
        report = db_diagnostics._format_pool_line({
            "pool_size": 0,
            "pool_used": 2,
            "pool_idle": 2,
            "pool_current": 4,
        })

        self.assertIn("2/4", report)
        self.assertIn("util=50%", report)

    def test_unavailable_pool_is_reported_unchanged(self):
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
