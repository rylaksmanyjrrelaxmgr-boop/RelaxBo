"""Regression tests for trustworthy PostgreSQL and local pool metrics."""

import unittest
from pathlib import Path
from unittest.mock import Mock

import db_diagnostics


class PoolMetricsReadStatusTests(unittest.TestCase):
    def test_complete_pool_read_is_valid(self):
        pool = Mock()
        pool.get_max_size.return_value = 10
        pool.get_size.return_value = 6
        pool.get_idle_size.return_value = 4
        metrics = db_diagnostics._read_pool_metrics(pool)
        self.assertEqual(metrics["status"], "VALID")
        self.assertEqual(metrics["in_use"], 2)

    def test_missing_idle_metric_is_partial_not_zero_health(self):
        pool = Mock()
        pool.get_max_size.return_value = 10
        pool.get_size.return_value = 6
        pool.get_idle_size.side_effect = RuntimeError("unavailable")
        metrics = db_diagnostics._read_pool_metrics(pool)
        self.assertEqual(metrics["status"], "PARTIAL")
        self.assertIn("idle_size:RuntimeError", metrics["read_errors"])

    def test_missing_pool_is_unknown(self):
        self.assertEqual(db_diagnostics._read_pool_metrics(None)["status"], "UNKNOWN")

    def test_partial_metrics_format_as_unavailable(self):
        line = db_diagnostics._format_pool_line({
            "pool_size": 0, "pool_used": 0, "pool_idle": 0, "pool_current": 0,
            "pool_metrics_status": "PARTIAL",
        })
        self.assertIn("غير مكتمل/غير متاح", line)


    def test_monitor_counts_client_connections_across_databases(self):
        source = Path("bot.py").read_text(encoding="utf-8")
        self.assertIn("WHERE backend_type = 'client backend'", source)
        self.assertNotIn("WHERE datname = current_database()", source)

    def test_monitor_distinguishes_stale_and_unknown_samples(self):
        source = Path("bot.py").read_text(encoding="utf-8")
        self.assertIn('"_status": "STALE"', source)
        self.assertIn('"_status": "UNKNOWN"', source)
        self.assertIn("last_success_age=", source)
        self.assertIn("utilization not calculated", source)
        self.assertIn("time.monotonic() - _pm_last_query_ts", source)
        self.assertIn('getattr(DB, "_max_connections", 0)', source)


    def test_docker_build_patch_does_not_overwrite_direct_monitor_fix(self):
        patch = Path("fix_pool_headroom_v9738.py").read_text(encoding="utf-8")
        targets = patch.split("    targets = [", 1)[1].split("    ]", 1)[0]
        self.assertNotIn("('bot.py', BOT_PATCHES)", targets)
        self.assertIn("('db_diagnostics.py', DIAG_PATCHES)", targets)

    def test_default_legacy_payload_remains_compatible(self):
        line = db_diagnostics._format_pool_line({
            "pool_size": 10, "pool_used": 2, "pool_idle": 4, "pool_current": 6,
        })
        self.assertIn("2/10", line)


if __name__ == "__main__":
    unittest.main()
