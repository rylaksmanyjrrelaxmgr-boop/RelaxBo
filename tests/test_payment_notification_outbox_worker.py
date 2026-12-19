import asyncio
import importlib
import sys
import types
import unittest
from unittest.mock import patch

# The worker's send function is patched in every test. Stub utils before
# importing the worker so this focused unit test does not require Telegram SDK.
_previous_utils = sys.modules.get("utils")
_utils_stub = types.ModuleType("utils")

async def _unused_safe_send(*args, **kwargs):
    raise AssertionError("safe_send should be patched by the test")

_utils_stub.safe_send = _unused_safe_send
sys.modules["utils"] = _utils_stub
try:
    worker = importlib.import_module("payment_notification_outbox")
finally:
    if _previous_utils is None:
        sys.modules.pop("utils", None)
    else:
        sys.modules["utils"] = _previous_utils


class PaymentNotificationOutboxWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_heartbeat_renews_lease_while_send_is_pending(self):
        renewed = asyncio.Event()
        release_send = asyncio.Event()

        async def fake_renew(row_id, claim_token, lease_seconds):
            renewed.set()
            return True

        async def fake_send(bot, user_id, message, **kwargs):
            await release_send.wait()
            return True

        with patch.object(worker, "_LEASE_HEARTBEAT_SECONDS", 0.01), \
             patch.object(worker.DB, "renew_payment_notification_lease",
                          side_effect=fake_renew), \
             patch.object(worker, "safe_send", side_effect=fake_send):
            task = asyncio.create_task(
                worker._send_with_lease_heartbeat(
                    object(), 42, "paid", {}, 7, "claim-a"
                )
            )
            await asyncio.wait_for(renewed.wait(), timeout=1)
            self.assertFalse(task.done())
            release_send.set()
            self.assertTrue(await asyncio.wait_for(task, timeout=1))

    async def test_lost_lease_cancels_send_and_does_not_report_success(self):
        cancelled = asyncio.Event()
        send_started = asyncio.Event()

        async def fake_renew(row_id, claim_token, lease_seconds):
            return False

        async def fake_send(bot, user_id, message, **kwargs):
            send_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

        with patch.object(worker, "_LEASE_HEARTBEAT_SECONDS", 0.01), \
             patch.object(worker.DB, "renew_payment_notification_lease",
                          side_effect=fake_renew), \
             patch.object(worker, "safe_send", side_effect=fake_send):
            task = asyncio.create_task(
                worker._send_with_lease_heartbeat(
                    object(), 42, "paid", {}, 8, "claim-b"
                )
            )
            await asyncio.wait_for(send_started.wait(), timeout=1)
            with self.assertRaisesRegex(RuntimeError, "lease lost"):
                await asyncio.wait_for(task, timeout=1)
            self.assertTrue(cancelled.is_set())


if __name__ == "__main__":
    unittest.main()
