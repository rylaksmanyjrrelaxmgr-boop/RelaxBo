"""Characterize python-telegram-bot's internal handler-error behavior.

Application.process_update routes handler exceptions to registered error
handlers. If an error handler returns normally, process_update itself can
complete normally; callers must not treat that as proof of successful update
processing.
"""
import unittest
from types import SimpleNamespace

from telegram.ext import Application, TypeHandler


class ProcessUpdateErrorSemanticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_handler_failure_is_reported_to_error_handler_not_raised(self):
        seen_errors = []

        async def failing_handler(_update, _context):
            raise RuntimeError("simulated handler failure")

        async def capture_error(_update, context):
            seen_errors.append(context.error)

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

        # PTB handles the callback exception internally and invokes the
        # registered error handler. It does not re-raise in this path.
        await application.process_update(update)

        self.assertEqual(len(seen_errors), 1)
        self.assertIsInstance(seen_errors[0], RuntimeError)
        self.assertEqual(str(seen_errors[0]), "simulated handler failure")


if __name__ == "__main__":
    unittest.main()
