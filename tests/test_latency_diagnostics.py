import unittest

import db_diagnostics as diag


class DatabaseLatencyDiagnosticsTests(unittest.TestCase):
    def test_tcp_connect_is_not_subtracted_from_warm_query_time(self):
        result = {
            "tcp_connect_ms": 44.0,
            "warm_median_ms": 42.0,
            "first_query_ms": 87.0,
            "pk_select_ms": 42.0,
            "used_pool": True,
            "cross_region": {"cross_region": None},
        }
        verdict, diagnosis, recommendation = diag._compute_latency_verdict(result)
        self.assertEqual(verdict, "good")
        self.assertIn("42ms", diagnosis)
        self.assertNotIn("المسافة الجغرافية", diagnosis)
        self.assertNotIn("لكل استعلام", diagnosis)

    def test_tcp_connect_does_not_create_network_bottleneck(self):
        data = {
            "database": {"warm_median_ms": 42.0},
            "network_db": {"tcp_ms": 44.0},
            "event_loop": {},
            "filesystem": {},
            "system": {},
            "network_telegram": {},
        }
        result = diag._identify_bottleneck(data)
        names = [item["component"] for item in result["ranked"]]
        self.assertNotIn("network_db", names)
        self.assertIn("database_query", names)
        self.assertEqual(result["primary"], "database_query")

    def test_connection_timing_never_proves_geography(self):
        result = diag._infer_region_from_rtt(300.0, {}, {})
        self.assertIsNone(result["cross_region"])
        self.assertFalse(result["inferred"])


if __name__ == "__main__":
    unittest.main()
