import unittest

import db_diagnostics as diag


class RegionDiagnosticsTests(unittest.TestCase):
    def test_aiven_aws_cloud_name_normalizes_to_region(self):
        self.assertEqual(
            diag._normalize_aiven_cloud_region("aws-ap-southeast-1"),
            "ap-southeast-1",
        )

    def test_non_aws_aiven_cloud_is_not_compared_to_render_region(self):
        self.assertIsNone(
            diag._normalize_aiven_cloud_region("google-europe-west3")
        )

    def test_unknown_cloud_name_stays_unknown(self):
        self.assertIsNone(
            diag._normalize_aiven_cloud_region("unknown-cloud-location")
        )

    def test_rtt_never_proves_geographic_region(self):
        bot = {"provider": "render", "region": "ap-southeast-1",
               "verified": False}
        db = {"provider": "aiven", "region": "eu-central-1",
              "verified": False}
        result = diag._detect_cross_region(bot, db, tcp_ms=1.0)
        self.assertIsNone(result["cross_region"])
        self.assertFalse(result["inferred_from_rtt"])

    def test_verified_provider_metadata_can_confirm_different_regions(self):
        bot = {"provider": "render", "region": "ap-southeast-1",
               "verified": True}
        db = {"provider": "aiven", "region": "eu-central-1",
              "verified": True}
        result = diag._detect_cross_region(bot, db, tcp_ms=1.0)
        self.assertIs(result["cross_region"], True)
        self.assertEqual(result["confidence"], "high")
        self.assertFalse(result["inferred_from_rtt"])

    def test_verified_provider_metadata_can_confirm_same_region(self):
        bot = {"provider": "render", "region": "ap-southeast-1",
               "verified": True}
        db = {"provider": "aiven", "region": "ap-southeast-1",
              "verified": True}
        result = diag._detect_cross_region(bot, db, tcp_ms=300.0)
        self.assertIs(result["cross_region"], False)
        self.assertFalse(result["inferred_from_rtt"])

    def test_db_region_environment_hint_is_not_treated_as_verified(self):
        result = diag._guess_db_region("pg-example.aivencloud.com")
        self.assertEqual(result["region"], "unknown")
        self.assertFalse(result["verified"])


    def test_tcp_connect_is_not_ranked_as_per_query_latency(self):
        result = diag._identify_bottleneck({
            "database": {"warm_median_ms": 42.0,
                         "cross_region": {"cross_region": None}},
            "network_db": {"tcp_ms": 44.0},
            "event_loop": {}, "filesystem": {}, "system": {},
            "network_telegram": {},
        })
        names = [item["component"] for item in result["ranked"]]
        self.assertIn("database_query", names)
        self.assertNotIn("network_db", names)
        query = next(item for item in result["ranked"]
                     if item["component"] == "database_query")
        self.assertEqual(query["value"], 42.0)
        self.assertEqual(result["primary"], "database_query")
        self.assertIn("لا يفصل بينهما", result["explanation"])

    def test_tcp_connect_does_not_get_subtracted_from_warm_query(self):
        result = diag._identify_bottleneck({
            "database": {"warm_median_ms": 42.0},
            "network_db": {"tcp_ms": 44.0},
            "event_loop": {}, "filesystem": {}, "system": {},
            "network_telegram": {},
        })
        query = next(item for item in result["ranked"]
                     if item["component"] == "database_query")
        self.assertEqual(query["value"], 42.0)


    def test_latency_verdict_does_not_subtract_tcp_connect_from_warm_query(self):
        verdict, diagnosis, recommendation = diag._compute_latency_verdict({
            "tcp_connect_ms": 44.0,
            "warm_median_ms": 42.0,
            "used_pool": True,
            "cross_region": {"cross_region": None},
        })
        self.assertEqual(verdict, "acceptable")
        self.assertIn("42ms", diagnosis)
        self.assertIn("شامل للشبكة والخادم", diagnosis)
        self.assertNotIn("44ms لكل استعلام", diagnosis)
        self.assertIn("لا يُضاف تلقائياً لكل استعلام", recommendation)

    def test_high_tcp_connect_does_not_make_fast_warm_query_slow(self):
        verdict, diagnosis, _ = diag._compute_latency_verdict({
            "tcp_connect_ms": 320.0,
            "warm_median_ms": 12.0,
            "used_pool": True,
        })
        self.assertEqual(verdict, "good")
        self.assertIn("12ms", diagnosis)

if __name__ == "__main__":
    unittest.main()
