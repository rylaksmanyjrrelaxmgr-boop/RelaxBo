"""Verify the durable worker can observe PTB-routed handler failures."""
import unittest
from types import SimpleNamespace

from telegram.ext import Application, TypeHandler

import webhook_inbox


class WebhookInboxPTBIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_process_update_normal_return_still_marks_handler_failure(self):
        state = {"update_id": 987654, "error": None}
        token = webhook_inbox._CURRENT_UPDATE_FAILURE.set(state)
        seen = []

        async def failing_handler(_update, _context):
            raise RuntimeError("simulated PTB handler failure")

        async def capture_error(update, context):
            seen.append(context.error)
            webhook_inbox.mark_current_update_failed(update, context.error)

        application = (
            Application.builder()
            .token("123456:TEST_TOKEN_FOR_UNIT_TESTS")
            .build()
        )
        application.add_handler(TypeHandler(object, failing_handler))
        application.add_error_handler(capture_error)
        update = SimpleNamespace(
            update_id=987654,
            effective_chat=None,
            effective_user=None,
        )

        application._initialized = True
        try:
            # PTB handles the exception through its error handler and returns
            # normally; the durable worker must still see the recorded error.
            await application.process_update(update)
        finally:
            application._initialized = False
            await application.bot.shutdown()
            webhook_inbox._CURRENT_UPDATE_FAILURE.reset(token)

        self.assertEqual(len(seen), 1)
        self.assertIsInstance(state["error"], RuntimeError)
        self.assertEqual(str(state["error"]), "simulated PTB handler failure")


if __name__ == "__main__":
    unittest.main()
