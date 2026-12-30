"""Regression tests for durable invoice-purchase callback failure propagation."""
import inspect
import unittest
from types import SimpleNamespace

import webhook_inbox
from handlers.handlers_callback import (
    CallbackHandlers,
    _mark_purchase_callback_failure,
)


class PurchaseCallbackRetryTests(unittest.TestCase):
    def test_matching_durable_update_is_marked_failed(self):
        update = SimpleNamespace(update_id=91001)
        error = RuntimeError("temporary database failure")
        state = {"update_id": 91001, "error": None}
        token = webhook_inbox._CURRENT_UPDATE_FAILURE.set(state)
        try:
            self.assertTrue(_mark_purchase_callback_failure(update, error))
            self.assertIs(state["error"], error)
        finally:
            webhook_inbox._CURRENT_UPDATE_FAILURE.reset(token)

    def test_unrelated_update_context_is_not_marked(self):
        update = SimpleNamespace(update_id=91002)
        state = {"update_id": 91003, "error": None}
        token = webhook_inbox._CURRENT_UPDATE_FAILURE.set(state)
        try:
            self.assertFalse(
                _mark_purchase_callback_failure(
                    update, RuntimeError("temporary failure")
                )
            )
            self.assertIsNone(state["error"])
        finally:
            webhook_inbox._CURRENT_UPDATE_FAILURE.reset(token)

    def test_parameterized_handler_propagates_only_purchase_callback_failures(self):
        source = inspect.getsource(CallbackHandlers._handle_parameterized)
        self.assertIn('data.startswith(("buy_sub_", "buy_gift:"))', source)
        self.assertIn("_mark_purchase_callback_failure(update, e)", source)


if __name__ == "__main__":
    unittest.main()
