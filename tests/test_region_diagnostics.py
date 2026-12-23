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


if __name__ == "__main__":
    unittest.main()
