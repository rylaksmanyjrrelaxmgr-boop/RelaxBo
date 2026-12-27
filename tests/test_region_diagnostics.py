import unittest

import db_diagnostics as diag
import unittest


class TelegramProbeSampleAgeTests(unittest.TestCase):
    def test_missing_sample_timestamp_is_reported_as_unavailable(self):
        self.assertEqual(
            diag._telegram_sample_freshness({}, now=100.0),
            "عمر العينة غير متاح",
        )

    def test_recent_telegram_sample_is_marked_fresh(self):
        result = diag._telegram_sample_freshness(
            {"sampled_at": 98.0}, now=100.0
        )
        self.assertIn("عمر العينة: 2s", result)
        self.assertIn("قياس حديث", result)

    def test_cached_telegram_sample_age_is_reported_without_changing_latency(self):
        result = diag._telegram_sample_freshness(
            {"sampled_at": 40.0}, now=100.0
        )
        self.assertIn("عمر العينة: 60s", result)
        self.assertIn("مخزنة مؤقتاً", result)
        self.assertIn("TTL=300s", result)

    def test_sample_older_than_cache_ttl_is_marked_stale(self):
        result = diag._telegram_sample_freshness(
            {"sampled_at": 1.0}, now=400.0
        )
        self.assertIn("أقدم من مدة التخزين", result)

    def test_invalid_or_non_finite_timestamp_is_safe(self):
        for value in ("not-a-time", float("nan"), float("inf"), None):
            with self.subTest(value=value):
                self.assertEqual(
                    diag._telegram_sample_freshness(
                        {"sampled_at": value}, now=100.0
                    ),
                    "عمر العينة غير متاح",
                )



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


    def test_active_db_summary_does_not_override_verified_region_lookup(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        fake_db = SimpleNamespace(
            DATABASE_URL="postgresql://user:pass@pg-example.aivencloud.com:25673/defaultdb",
            DB_TYPE="postgres",
            USE_POSTGRES=True,
            USE_MYSQL=False,
            _pool=None,
        )
        with patch.dict("os.environ", {"DB_REGION": "ap-southeast-1"}):
            result = diag._detect_active_db_source(fake_db)
        self.assertEqual(result["region"], "unknown")
        self.assertNotEqual(result.get("region_source"), "environment_hint")

    def test_active_db_line_displays_valid_aiven_region_hint_as_unverified(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        fake_db = SimpleNamespace(
            DATABASE_URL="postgresql://user:pass@pg-example.aivencloud.com:25673/defaultdb",
            DB_TYPE="postgres",
            USE_POSTGRES=True,
            USE_MYSQL=False,
            _pool=None,
        )
        with patch.dict("os.environ", {"DB_REGION": "ap-southeast-1"}):
            with patch.object(diag, "_get_db", return_value=fake_db):
                line = diag.format_active_db_line()

        self.assertIn("ap-southeast-1", line)
        self.assertIn("إعداد بيئي غير مؤكّد", line)

    def test_active_db_line_ignores_invalid_aiven_region_hint(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        fake_db = SimpleNamespace(
            DATABASE_URL="postgresql://user:pass@pg-example.aivencloud.com:25673/defaultdb",
            DB_TYPE="postgres",
            USE_POSTGRES=True,
            USE_MYSQL=False,
            _pool=None,
        )
        with patch.dict("os.environ", {"DB_REGION": "singapore"}):
            with patch.object(diag, "_get_db", return_value=fake_db):
                line = diag.format_active_db_line()

        self.assertIn("unknown", line)
        self.assertNotIn("إعداد بيئي غير مؤكّد", line)

    def test_valid_db_region_environment_hint_is_unverified(self):
        result = diag._apply_aiven_region_hint(
            {"provider": "aiven", "region": "unknown",
             "verified": False, "confidence": "none",
             "source": "aiven_api_not_configured"},
            "ap-southeast-1",
        )
        self.assertEqual(result["region"], "ap-southeast-1")
        self.assertFalse(result["verified"])
        self.assertEqual(result["source"], "environment_hint")

    def test_aws_prefixed_db_region_is_normalized(self):
        result = diag._normalize_aiven_region_hint("aws-ap-southeast-1")
        self.assertEqual(result, "ap-southeast-1")

    def test_ambiguous_or_invalid_db_region_hint_is_ignored(self):
        self.assertIsNone(diag._normalize_aiven_region_hint("europe"))
        self.assertIsNone(diag._normalize_aiven_region_hint("unknown"))
        self.assertIsNone(diag._normalize_aiven_region_hint("https://example.com"))

    def test_verified_aiven_api_region_overrides_environment_hint(self):
        api = {"provider": "aiven", "region": "eu-central-1",
               "verified": True, "confidence": "high", "source": "aiven_api"}
        result = diag._apply_aiven_region_hint(api, "ap-southeast-1")
        self.assertIs(result, api)
        self.assertEqual(result["region"], "eu-central-1")
        self.assertTrue(result["verified"])

    def test_environment_hint_never_confirms_cross_region(self):
        db = diag._apply_aiven_region_hint(
            {"provider": "aiven", "region": "unknown",
             "verified": False, "source": "aiven_api_not_configured"},
            "ap-southeast-1",
        )
        bot = {"provider": "render", "region": "ap-southeast-1",
               "verified": True}
        result = diag._detect_cross_region(bot, db)
        self.assertIsNone(result["cross_region"])
        self.assertFalse(result["db_verified"])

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



class LatencyRegionContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_latency_context_uses_db_region_hint_from_region_lookup(self):
        from unittest.mock import AsyncMock, patch

        region_info = {
            "bot": {"provider": "render", "region": "ap-southeast-1",
                    "verified": False, "source": "render_api_not_configured"},
            "db": {"provider": "aiven", "region": "ap-southeast-1",
                   "verified": False, "confidence": "configured",
                   "source": "environment_hint"},
        }
        bot_hint = {"provider": "render", "region": "ap-southeast-1",
                    "confidence": "high"}
        with patch.object(diag, "get_region_info",
                          new=AsyncMock(return_value=region_info)):
            with patch.object(diag, "_detect_bot_cloud", return_value=bot_hint):
                bot, db = await diag._get_latency_region_context(
                    "pg-example.aivencloud.com"
                )

        self.assertEqual(db["region"], "ap-southeast-1")
        self.assertEqual(db["source"], "environment_hint")
        self.assertFalse(db["verified"])
        self.assertEqual(bot["region"], "ap-southeast-1")

    async def test_latency_context_prefers_verified_provider_metadata(self):
        from unittest.mock import AsyncMock, patch

        verified_bot = {"provider": "render", "region": "ap-southeast-1",
                        "verified": True, "source": "render_api"}
        verified_db = {"provider": "aiven", "region": "eu-central-1",
                       "verified": True, "source": "aiven_api"}
        with patch.object(
            diag, "get_region_info",
            new=AsyncMock(return_value={"bot": verified_bot, "db": verified_db}),
        ):
            with patch.object(diag, "_detect_bot_cloud") as detect_bot:
                bot, db = await diag._get_latency_region_context(
                    "pg-example.aivencloud.com"
                )

        self.assertIs(bot, verified_bot)
        self.assertIs(db, verified_db)
        detect_bot.assert_not_called()

    async def test_latency_context_falls_back_to_unverified_db_region_hint(self):
        from unittest.mock import AsyncMock, patch

        bot_hint = {"provider": "render", "region": "ap-southeast-1"}
        with patch.object(
            diag, "get_region_info",
            new=AsyncMock(side_effect=RuntimeError("provider lookup unavailable")),
        ):
            with patch.object(diag, "_detect_bot_cloud", return_value=bot_hint):
                with patch.dict("os.environ", {"DB_REGION": "ap-southeast-1"}):
                    bot, db = await diag._get_latency_region_context(
                        "pg-example.aivencloud.com"
                    )

        self.assertEqual(db["region"], "ap-southeast-1")
        self.assertEqual(db["source"], "environment_hint")
        self.assertFalse(db["verified"])
        self.assertEqual(bot, bot_hint)


if __name__ == "__main__":
    unittest.main()
