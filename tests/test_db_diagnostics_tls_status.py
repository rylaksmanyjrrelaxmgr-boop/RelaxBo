import ssl
import unittest
from unittest.mock import AsyncMock, patch, MagicMock

import db_diagnostics


class NetworkProbeTLSStatusTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.socket = MagicMock()
        self.to_thread = patch(
            "db_diagnostics.asyncio.to_thread",
            new=AsyncMock(side_effect=lambda fn, *args: fn(*args)),
        )
        self.dns = patch("db_diagnostics.socket.gethostbyname", return_value="192.0.2.10")
        self.tcp = patch("db_diagnostics.socket.create_connection", return_value=self.socket)
        self.to_thread.start()
        self.dns.start()
        self.tcp.start()
        self.addCleanup(self.to_thread.stop)
        self.addCleanup(self.dns.stop)
        self.addCleanup(self.tcp.stop)

    async def test_tls_is_not_tested_when_not_requested(self):
        result = await db_diagnostics._probe_network_to("db.example", 5432)

        self.assertTrue(result["ok"])
        self.assertEqual(result["tls_status"], "not_tested")
        self.assertIsNone(result["tls_ms"])

    async def test_success_is_reported_as_handshake_only_not_certificate_verified(self):
        writer = MagicMock()
        writer.wait_closed = AsyncMock()
        with patch(
            "db_diagnostics.asyncio.open_connection",
            new=AsyncMock(return_value=(MagicMock(), writer)),
        ):
            result = await db_diagnostics._probe_network_to(
                "db.example", 5432, with_tls=True
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["tls_status"], "handshake_only")
        self.assertFalse(result["tls_certificate_verified"])
        self.assertGreaterEqual(result["tls_ms"], 0)

    async def test_tls_failure_makes_probe_not_ok(self):
        with patch(
            "db_diagnostics.asyncio.open_connection",
            new=AsyncMock(side_effect=ssl.SSLError("handshake failed")),
        ):
            result = await db_diagnostics._probe_network_to(
                "db.example", 5432, with_tls=True
            )

        self.assertFalse(result["ok"])
        self.assertEqual(result["tls_status"], "failed")
        self.assertIn("tls_error", result)
        self.assertEqual(result["tls_ms"], -1.0)


if __name__ == "__main__":
    unittest.main()
