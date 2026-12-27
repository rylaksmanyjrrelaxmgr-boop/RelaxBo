"""Focused worker-loop regression tests for payment notification delivery.

These tests use the real worker orchestration with mocked database and Telegram
boundaries. They never contact Telegram or a production database.
"""
import asyncio
import unittest
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

import payment_notification_outbox as worker


class PaymentNotificationOutboxLoopTests(unittest.IsolatedAsyncioTestCase):
    def _row(self, attempts=0):
        return {
            "id": 901,
            "claim_token": "claim-901",
            "user_id": 42001,
            "message": "Payment confirmed",
            "parse_mode": "HTML",
            "attempts": attempts,
        }

    async def _run_until_next_sleep(self, patches):
        """Run one worker pass; stop at its next sleep without leaking tasks."""
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            stack.enter_context(patch.object(
                worker.asyncio, "sleep", side_effect=asyncio.CancelledError
            ))
            with self.assertRaises(asyncio.CancelledError):
                await worker.payment_notification_outbox_loop(object())

    async def test_successful_delivery_is_acknowledged_once(self):
        row = self._row()
        claim = AsyncMock(side_effect=[row, None])
        mark_sent = AsyncMock(return_value=True)
        retry = AsyncMock()
        send = AsyncMock(return_value=True)

        patches = (
            patch.object(worker.DB, "claim_payment_notification", claim),
            patch.object(worker.DB, "mark_payment_notification_sent", mark_sent),
            patch.object(worker.DB, "retry_payment_notification", retry),
            patch.object(worker, "_send_with_lease_heartbeat", send),
        )
        await self._run_until_next_sleep(patches)

        claim.assert_has_awaits([
            unittest.mock.call(lease_seconds=worker._LEASE_SECONDS),
            unittest.mock.call(lease_seconds=worker._LEASE_SECONDS),
        ])
        send.assert_awaited_once_with(
            unittest.mock.ANY, 42001, "Payment confirmed",
            {"parse_mode": "HTML"}, 901, "claim-901",
        )
        mark_sent.assert_awaited_once_with(901, "claim-901")
        retry.assert_not_awaited()

    async def test_none_from_safe_send_schedules_retry(self):
        row = self._row()
        claim = AsyncMock(side_effect=[row, None])
        retry = AsyncMock(return_value=True)

        patches = (
            patch.object(worker.DB, "claim_payment_notification", claim),
            patch.object(worker.DB, "mark_payment_notification_sent", AsyncMock()),
            patch.object(worker.DB, "retry_payment_notification", retry),
            patch.object(
                worker, "_send_with_lease_heartbeat",
                AsyncMock(return_value=None),
            ),
        )
        await self._run_until_next_sleep(patches)

        retry.assert_awaited_once()
        args, kwargs = retry.await_args
        self.assertEqual(args[:3], (901, "claim-901", 1))
        self.assertIn("safe_send returned None", args[3])
        self.assertEqual(kwargs, {"max_attempts": worker._MAX_ATTEMPTS})

    async def test_exception_on_final_attempt_moves_to_dead_letter_and_alerts(self):
        row = self._row(attempts=worker._MAX_ATTEMPTS)
        claim = AsyncMock(side_effect=[row, None])
        retry = AsyncMock(return_value=True)
        alert = AsyncMock()

        patches = (
            patch.object(worker.DB, "claim_payment_notification", claim),
            patch.object(worker.DB, "mark_payment_notification_sent", AsyncMock()),
            patch.object(worker.DB, "retry_payment_notification", retry),
            patch.object(
                worker, "_send_with_lease_heartbeat",
                AsyncMock(side_effect=RuntimeError("Telegram unavailable")),
            ),
            patch.object(worker, "_alert_payment_notification_dead_letter", alert),
        )
        await self._run_until_next_sleep(patches)

        retry.assert_awaited_once()
        self.assertEqual(retry.await_args.args[:3], (
            901, "claim-901", worker._MAX_ATTEMPTS,
        ))
        alert.assert_awaited_once_with(
            unittest.mock.ANY, 901, 42001,
            worker._MAX_ATTEMPTS, "Telegram unavailable",
        )

    async def test_expired_worker_leases_consume_attempt_budget_without_resending(self):
        row = self._row(attempts=worker._MAX_ATTEMPTS + 1)
        claim = AsyncMock(side_effect=[row, None])
        retry = AsyncMock(return_value=True)
        alert = AsyncMock()
        send = AsyncMock()

        patches = (
            patch.object(worker.DB, "claim_payment_notification", claim),
            patch.object(worker.DB, "mark_payment_notification_sent", AsyncMock()),
            patch.object(worker.DB, "retry_payment_notification", retry),
            patch.object(worker, "_send_with_lease_heartbeat", send),
            patch.object(worker, "_alert_payment_notification_dead_letter", alert),
        )
        await self._run_until_next_sleep(patches)

        send.assert_not_awaited()
        retry.assert_awaited_once()
        self.assertEqual(
            retry.await_args.args[:3],
            (901, "claim-901", worker._MAX_ATTEMPTS + 1),
        )
        alert.assert_awaited_once_with(
            unittest.mock.ANY, 901, 42001,
            worker._MAX_ATTEMPTS + 1,
            "delivery attempt budget exhausted after an expired worker lease",
        )

    async def test_dead_letter_alert_is_not_sent_when_database_rejects_retry(self):
        row = self._row(attempts=worker._MAX_ATTEMPTS)
        claim = AsyncMock(side_effect=[row, None])
        retry = AsyncMock(return_value=False)
        alert = AsyncMock()

        patches = (
            patch.object(worker.DB, "claim_payment_notification", claim),
            patch.object(worker.DB, "mark_payment_notification_sent", AsyncMock()),
            patch.object(worker.DB, "retry_payment_notification", retry),
            patch.object(
                worker, "_send_with_lease_heartbeat",
                AsyncMock(side_effect=RuntimeError("lease expired")),
            ),
            patch.object(worker, "_alert_payment_notification_dead_letter", alert),
        )
        await self._run_until_next_sleep(patches)

        retry.assert_awaited_once()
        alert.assert_not_awaited()

    async def test_lost_acknowledgement_does_not_schedule_retry(self):
        row = self._row()
        claim = AsyncMock(side_effect=[row, None])
        mark_sent = AsyncMock(return_value=False)
        retry = AsyncMock()

        patches = (
            patch.object(worker.DB, "claim_payment_notification", claim),
            patch.object(worker.DB, "mark_payment_notification_sent", mark_sent),
            patch.object(worker.DB, "retry_payment_notification", retry),
            patch.object(
                worker, "_send_with_lease_heartbeat",
                AsyncMock(return_value=True),
            ),
        )
        with self.assertLogs(worker.logger, level="WARNING") as captured:
            await self._run_until_next_sleep(patches)

        mark_sent.assert_awaited_once_with(901, "claim-901")
        retry.assert_not_awaited()
        self.assertIn("claim was lost before ack", "\n".join(captured.output))

    async def test_cancellation_does_not_schedule_retry_or_acknowledge(self):
        row = self._row()
        claim = AsyncMock(side_effect=[row])
        mark_sent = AsyncMock()
        retry = AsyncMock()

        patches = (
            patch.object(worker.DB, "claim_payment_notification", claim),
            patch.object(worker.DB, "mark_payment_notification_sent", mark_sent),
            patch.object(worker.DB, "retry_payment_notification", retry),
            patch.object(
                worker, "_send_with_lease_heartbeat",
                AsyncMock(side_effect=asyncio.CancelledError),
            ),
        )
        await self._run_until_next_sleep(patches)

        mark_sent.assert_not_awaited()
        retry.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
