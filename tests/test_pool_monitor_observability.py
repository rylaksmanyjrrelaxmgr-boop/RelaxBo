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


class PoolMonitorAsyncBehaviorTests(unittest.IsolatedAsyncioTestCase):
    """Exercise the real async monitor functions without importing bot.py."""

    @classmethod
    def setUpClass(cls):
        import ast
        source = Path("bot.py").read_text(encoding="utf-8")
        tree = ast.parse(source, filename="bot.py")
        wanted = {"_fetch_pg_activity_cached", "pool_health_monitor"}
        nodes = [
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef) and node.name in wanted
        ]
        if {node.name for node in nodes} != wanted:
            raise AssertionError("Could not isolate PostgreSQL monitor functions")
        module = ast.Module(body=nodes, type_ignores=[])
        ast.fix_missing_locations(module)
        cls.code = compile(module, "bot.py", "exec")

    def _load_fetcher(self, db, logger, clock, initial_ts=0.0, initial_result=None):
        import asyncio
        from typing import Any, Dict
        namespace = {
            "asyncio": asyncio, "Any": Any, "Dict": Dict,
            "DB": db, "logger": logger, "time": clock,
            "_PM_QUERY_TTL": 30.0,
            "_pm_last_query_ts": initial_ts,
            "_pm_last_query_result": initial_result,
        }
        exec(self.code, namespace)
        return namespace

    async def test_fetcher_returns_valid_then_stale_after_refresh_failure(self):
        from unittest.mock import AsyncMock
        import time
        db = Mock()
        db.fetchone = AsyncMock(side_effect=[
            {"total": 12, "idle_in_tx": 2},
            RuntimeError("database temporarily unavailable"),
        ])
        logger = Mock()
        clock = Mock()
        clock.monotonic.side_effect = [100.0, 100.0, 140.0, 145.0]
        ns = self._load_fetcher(db, logger, clock)
        first = await ns["_fetch_pg_activity_cached"]()
        self.assertEqual(first["_status"], "VALID")
        self.assertEqual(first["total"], 12)
        second = await ns["_fetch_pg_activity_cached"]()
        self.assertEqual(second["_status"], "STALE")
        self.assertEqual(second["_age_sec"], 45.0)
        self.assertEqual(second["total"], 12)

    async def test_fetcher_returns_unknown_without_prior_sample(self):
        from unittest.mock import AsyncMock
        db = Mock()
        db.fetchone = AsyncMock(side_effect=RuntimeError("offline"))
        logger = Mock()
        clock = Mock()
        clock.monotonic.return_value = 100.0
        ns = self._load_fetcher(db, logger, clock)
        result = await ns["_fetch_pg_activity_cached"]()
        self.assertEqual(result["_status"], "UNKNOWN")
        self.assertIsNone(result["_age_sec"])
        logger.error.assert_called_once()

    async def test_fetcher_uses_fresh_cache_without_extra_query(self):
        from unittest.mock import AsyncMock
        db = Mock()
        db.fetchone = AsyncMock()
        logger = Mock()
        clock = Mock()
        clock.monotonic.return_value = 115.0
        ns = self._load_fetcher(
            db, logger, clock, initial_ts=100.0,
            initial_result={"total": 8, "idle_in_tx": 0},
        )
        result = await ns["_fetch_pg_activity_cached"]()
        self.assertEqual(result["_status"], "VALID")
        self.assertEqual(result["_age_sec"], 15.0)
        db.fetchone.assert_not_awaited()

    async def test_monitor_reports_effective_pool_limit(self):
        from unittest.mock import AsyncMock
        import asyncio
        from types import SimpleNamespace
        from typing import Any, Dict
        db = Mock()
        db.DB_TYPE = "postgres"
        db._max_connections = 7
        db.fetchone = AsyncMock(side_effect=[
            {"v": 100},
        ])
        logger = Mock()
        sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])
        isolated_asyncio = SimpleNamespace(
            sleep=sleep, CancelledError=asyncio.CancelledError,
        )
        ns = {
            "asyncio": isolated_asyncio, "Any": Any, "Dict": Dict,
            "DB": db, "logger": logger, "os": __import__("os"),
            "_PM_INITIAL_DELAY_SEC": 0, "_PM_QUERY_TTL": 30,
            "_PM_IDLE_TX_ERROR_THRESHOLD": 5, "_PM_UTIL_CRITICAL_PCT": 90,
            "_PM_UTIL_WARN_PCT": 75, "_PM_QUERY_TTL": 30,
            "_fetch_pg_activity_cached": AsyncMock(return_value={
                "total": 10, "idle_in_tx": 0, "_status": "VALID", "_age_sec": 0,
            }),
        }
        exec(self.code, ns)
        # The compiled module also defines the real fetcher; replace it after
        # exec so this test isolates the monitor's reporting branch.
        ns["_fetch_pg_activity_cached"] = AsyncMock(return_value={
            "total": 10, "idle_in_tx": 0, "_status": "VALID", "_age_sec": 0,
        })
        with self.assertRaises(asyncio.CancelledError):
            await ns["pool_health_monitor"]()
        calls = logger.info.call_args_list + logger.warning.call_args_list + logger.error.call_args_list
        self.assertTrue(
            any(
                call.args
                and "pool_max=%d" in str(call.args[0])
                and len(call.args) > 3
                and call.args[3] == 7
                for call in calls
            ),
            f"effective pool limit was not logged as 7: {calls!r}",
        )


if __name__ == "__main__":
    unittest.main()
