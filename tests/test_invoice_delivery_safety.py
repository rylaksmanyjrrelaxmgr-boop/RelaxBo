from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
HANDLERS = (ROOT / "handlers" / "handlers_callback.py").read_text(encoding="utf-8")


class InvoiceDeliverySafetyTests(unittest.TestCase):
    def test_ambiguous_subscription_invoice_send_does_not_cancel_invoice(self):
        start = HANDLERS.index("async def _handle_buy_subscription")
        end = HANDLERS.index("async def _handle_buy_gift", start)
        method = HANDLERS[start:end]
        self.assertIn("keeping status=pending", method)
        self.assertIn("invoice delivery failed/unknown", method)
        self.assertNotIn("UPDATE invoices SET status='cancelled'", method)

    def test_ambiguous_gift_invoice_send_does_not_cancel_invoice(self):
        start = HANDLERS.index("async def _handle_buy_gift")
        end = HANDLERS.index("async def _handle_group_delete", start)
        method = HANDLERS[start:end]
        self.assertIn("keeping status=pending", method)
        self.assertIn("gift invoice delivery failed/unknown", method)
        self.assertNotIn("UPDATE invoices SET status='cancelled'", method)


if __name__ == "__main__":
    unittest.main()
