import unittest
from unittest.mock import patch

import db_diagnostics as diag


class _SQLiteProbeDB:
    DB_TYPE = "sqlite"

    async def fetchval(self, query, default=0):
        if query != "SELECT 1":
            raise AssertionError(f"Unexpected SQLite probe query: {query}")
        return 1


class LatencyProbeMetricRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_sqlite_select_one_is_not_reported_as_pk_lookup(self):
        db = _SQLiteProbeDB()
        with patch.object(diag, "_get_db", return_value=db), \
             patch.object(diag, "_detect_active_db_source", return_value={
                 "provider": "sqlite_local", "active_source": "test",
                 "active_url": "",
             }), \
             patch.object(diag, "_cache_set"):
            result = await diag._probe_db_latency(force=True)

        self.assertTrue(result["ok"])
        self.assertIn("first_query_ms", result)
        self.assertNotIn("pk_select_ms", result)
        with patch.object(diag, "_get_db", return_value=db), \
             patch.object(diag, "_detect_active_db_source", return_value={
                 "provider": "sqlite_local", "active_source": "test",
                 "active_url": "",
             }):
            report = diag.format_latency_report(result)
        self.assertIn("أول استعلام", report)
        self.assertNotIn("PK SELECT", report)

    def test_admin_logs_fetch_is_explicitly_limited_to_six_columns(self):
        query = diag._ADMIN_LOGS_LATENCY_QUERY
        self.assertEqual(
            query,
            "SELECT chat_id, admin_id, action, target_id, reason, created_at "
            "FROM admin_logs LIMIT 100",
        )
        self.assertNotIn("SELECT *", query.upper())
        self.assertEqual(diag._ADMIN_LOGS_LATENCY_COLUMN_COUNT, 6)

    def test_latency_report_documents_the_narrower_fetch_scope(self):
        report = diag.format_latency_report({
            "ok": True,
            "active_db": {},
            "first_query_ms": 1.0,
            "warm_median_ms": 1.0,
            "bulk_fetch_ms": 12.0,
            "bulk_rows": 10,
            "bulk_fetch_columns": 6,
            "verdict": "good",
        })
        self.assertIn("fetch 100 (6 أعمدة)", report)
