"""Tests for durable webhook worker processing outcomes."""
import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import webhook_inbox
from test_webhook_inbox_storage import _SQLiteDatabase


class _PTBLikeApplication:
    """Mimic PTB: route handler errors to error handlers and return normally."""

    def __init__(self, *, fail=False):
        self.bot = object()
        self.fail = fail

    async def process_update(self, update):
        if self.fail:
            # This is what the registered ErrorHandler does for PTB errors.
            webhook_inbox.mark_current_update_failed(
                update, RuntimeError("simulated handler failure")
            )
        # Deliberately do not raise: PTB process_update can return normally.


class WebhookInboxWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = _SQLiteDatabase()
        await webhook_inbox.ensure_webhook_inbox_table(self.db, "sqlite")

    async def asyncTearDown(self):
        self.db.close()

    async def _claim(self, update_id):
        payload = {"update_id": update_id, "message": {"text": "test"}}
        await webhook_inbox.enqueue_update(
            self.db, update_id, payload, now=1000.0
        )
        claim = await webhook_inbox.claim_next_update(
            self.db, now=1001.0, lease_seconds=60
        )
        self.assertEqual(claim["update_id"], update_id)
        return claim

    async def test_stop_retains_worker_reference_until_task_finishes(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_shutdown():
            started.set()
            await release.wait()

        worker = webhook_inbox.WebhookInboxWorker(
            _PTBLikeApplication(), self.db, "sqlite"
        )
        task = asyncio.create_task(slow_shutdown())
        worker._task = task
        await started.wait()

        stopped = await worker.stop(timeout=0.02)
        self.assertFalse(stopped)
        self.assertIs(worker._task, task)
        self.assertFalse(task.done())

        release.set()
        done, pending = await asyncio.wait({task}, timeout=1.0)
        self.assertFalse(pending)
        self.assertIn(task, done)

        stopped = await worker.stop(timeout=1.0)
        self.assertTrue(stopped)
        self.assertIsNone(worker._task)

    async def test_start_refuses_while_prior_processing_task_is_active(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_processing():
            started.set()
            await release.wait()

        worker = webhook_inbox.WebhookInboxWorker(
            _PTBLikeApplication(), self.db, "sqlite"
        )
        task = asyncio.create_task(slow_processing())
        worker._track_inflight(task)
        await started.wait()

        stopped = await worker.stop(timeout=0.02)
        self.assertFalse(stopped)
        with self.assertRaisesRegex(
            RuntimeError, "previous update tasks remain active"
        ):
            await worker.start()

        release.set()
        done, pending = await asyncio.wait({task}, timeout=1.0)
        self.assertFalse(pending)
        self.assertIn(task, done)
        self.assertTrue(await worker.stop(timeout=1.0))

    async def test_global_start_refuses_duplicate_worker_after_stop_timeout(self):
        old_worker = SimpleNamespace(stop=AsyncMock(return_value=False))
        previous = webhook_inbox._WEBHOOK_INBOX_WORKER
        webhook_inbox._WEBHOOK_INBOX_WORKER = old_worker
        try:
            with patch.object(
                webhook_inbox, "WebhookInboxWorker"
            ) as worker_factory:
                with self.assertRaisesRegex(
                    RuntimeError, "refusing duplicate start"
                ):
                    await webhook_inbox.start_webhook_inbox_worker(
                        _PTBLikeApplication(), self.db, "sqlite"
                    )
                worker_factory.assert_not_called()
            self.assertIs(webhook_inbox._WEBHOOK_INBOX_WORKER, old_worker)
        finally:
            webhook_inbox._WEBHOOK_INBOX_WORKER = previous

    async def test_global_stop_keeps_worker_registered_after_timeout(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_shutdown():
            started.set()
            await release.wait()

        worker = webhook_inbox.WebhookInboxWorker(
            _PTBLikeApplication(), self.db, "sqlite"
        )
        task = asyncio.create_task(slow_shutdown())
        worker._task = task
        await started.wait()
        previous = webhook_inbox._WEBHOOK_INBOX_WORKER
        webhook_inbox._WEBHOOK_INBOX_WORKER = worker
        try:
            stopped = await webhook_inbox.stop_webhook_inbox_worker(timeout=0.02)
            self.assertFalse(stopped)
            self.assertIs(webhook_inbox._WEBHOOK_INBOX_WORKER, worker)

            release.set()
            done, pending = await asyncio.wait({task}, timeout=1.0)
            self.assertFalse(pending)
            self.assertIn(task, done)

            stopped = await webhook_inbox.stop_webhook_inbox_worker(timeout=1.0)
            self.assertTrue(stopped)
            self.assertIsNone(webhook_inbox._WEBHOOK_INBOX_WORKER)
        finally:
            release.set()
            webhook_inbox._WEBHOOK_INBOX_WORKER = previous

    async def test_stop_drains_active_update_before_returning(self):
        started = asyncio.Event()
        release = asyncio.Event()

        class SlowApplication(_PTBLikeApplication):
            async def process_update(self, update):
                started.set()
                await release.wait()

        worker = webhook_inbox.WebhookInboxWorker(
            SlowApplication(),
            self.db,
            "sqlite",
            poll_interval=0.1,
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )
        await webhook_inbox.enqueue_update(
            self.db, 7013, {"update_id": 7013}, now=1000.0
        )
        await worker.start()
        await asyncio.wait_for(started.wait(), timeout=1.0)

        stopped = await worker.stop(timeout=0.02)
        self.assertFalse(stopped)
        self.assertIsNotNone(worker._task)
        self.assertFalse(worker._task.done())
        row = self.db.conn.execute(
            "SELECT status, attempts FROM telegram_update_inbox WHERE update_id = ?",
            (7013,),
        ).fetchone()
        self.assertEqual(row["status"], "processing")
        self.assertEqual(row["attempts"], 1)

        release.set()
        stopped = await worker.stop(timeout=1.0)
        self.assertTrue(stopped)
        row = self.db.conn.execute(
            "SELECT status, attempts FROM telegram_update_inbox WHERE update_id = ?",
            (7013,),
        ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["attempts"], 1)

    async def test_restart_drain_waits_until_active_update_is_completed(self):
        started = asyncio.Event()
        release = asyncio.Event()

        class SlowApplication(_PTBLikeApplication):
            async def process_update(self, update):
                started.set()
                await release.wait()

        worker = webhook_inbox.WebhookInboxWorker(
            SlowApplication(),
            self.db,
            "sqlite",
            poll_interval=0.1,
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )
        await webhook_inbox.enqueue_update(
            self.db, 7014, {"update_id": 7014}, now=1000.0
        )
        await worker.start()
        await asyncio.wait_for(started.wait(), timeout=1.0)

        stop_task = asyncio.create_task(worker.stop(timeout=None))
        await asyncio.sleep(0.02)
        self.assertFalse(stop_task.done())
        self.assertFalse(worker._task.done())

        release.set()
        stopped = await asyncio.wait_for(stop_task, timeout=1.0)
        self.assertTrue(stopped)
        row = self.db.conn.execute(
            "SELECT status, attempts FROM telegram_update_inbox WHERE update_id = ?",
            (7014,),
        ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["attempts"], 1)

    async def test_ptb_error_handler_failure_is_retried_not_completed(self):
        claim = await self._claim(7001)
        app = _PTBLikeApplication(fail=True)
        worker = webhook_inbox.WebhookInboxWorker(
            app,
            self.db,
            "sqlite",
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )

        await worker._process_claim(claim)

        row = self.db.conn.execute(
            "SELECT status, attempts, last_error FROM telegram_update_inbox "
            "WHERE update_id = ?",
            (7001,),
        ).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["attempts"], 1)
        self.assertIn("simulated handler failure", row["last_error"])

    async def test_successful_processing_is_completed(self):
        claim = await self._claim(7002)
        app = _PTBLikeApplication(fail=False)
        worker = webhook_inbox.WebhookInboxWorker(
            app,
            self.db,
            "sqlite",
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )

        await worker._process_claim(claim)

        row = self.db.conn.execute(
            "SELECT status, attempts FROM telegram_update_inbox "
            "WHERE update_id = ?",
            (7002,),
        ).fetchone()
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["attempts"], 1)

    async def test_failed_update_is_retried_then_completed_on_second_attempt(self):
        claim = await self._claim(7004)
        app = _PTBLikeApplication(fail=True)
        worker = webhook_inbox.WebhookInboxWorker(
            app,
            self.db,
            "sqlite",
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )

        await worker._process_claim(claim)
        first_row = self.db.conn.execute(
            "SELECT status, attempts FROM telegram_update_inbox "
            "WHERE update_id = ?",
            (7004,),
        ).fetchone()
        self.assertEqual(first_row["status"], "pending")
        self.assertEqual(first_row["attempts"], 1)

        # The worker schedules the first retry with a one-second backoff.
        await asyncio.sleep(1.1)
        retry_claim = await webhook_inbox.claim_next_update(self.db)
        self.assertIsNotNone(retry_claim)
        self.assertEqual(retry_claim["update_id"], 7004)
        self.assertEqual(retry_claim["attempts"], 2)

        app.fail = False
        await worker._process_claim(retry_claim)
        final_row = self.db.conn.execute(
            "SELECT status, attempts, last_error FROM telegram_update_inbox "
            "WHERE update_id = ?",
            (7004,),
        ).fetchone()
        self.assertEqual(final_row["status"], "completed")
        self.assertEqual(final_row["attempts"], 2)
        self.assertIsNone(final_row["last_error"])

    async def test_successful_payment_update_retries_beyond_normal_limit(self):
        claim = await self._claim(7005)
        claim["attempts"] = 8
        claim["payload"] = json.dumps({
            "update_id": 7005,
            "message": {"successful_payment": {"invoice_payload": "test"}},
        })
        app = _PTBLikeApplication(fail=True)
        worker = webhook_inbox.WebhookInboxWorker(
            app,
            self.db,
            "sqlite",
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )

        await worker._process_claim(claim)

        row = self.db.conn.execute(
            "SELECT status, last_error FROM telegram_update_inbox "
            "WHERE update_id = ?",
            (7005,),
        ).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertIn("simulated handler failure", row["last_error"])

    async def test_successful_payment_payload_detection_is_strict(self):
        self.assertTrue(webhook_inbox._is_successful_payment_update({
            "update_id": 7006,
            "message": {"successful_payment": {"total_amount": 10}},
        }))
        self.assertFalse(webhook_inbox._is_successful_payment_update({
            "update_id": 7007,
            "message": {"text": "ordinary update"},
        }))
        self.assertFalse(webhook_inbox._is_successful_payment_update({
            "update_id": 7008,
            "edited_message": {"successful_payment": {"total_amount": 10}},
        }))

    async def test_invoice_purchase_callback_retries_beyond_normal_limit(self):
        claim = await self._claim(7009)
        # A claim at attempt 9 must already have its attempt counter persisted
        # by claim_update(); retry_update only changes status/lease metadata.
        self.db.conn.execute(
            "UPDATE telegram_update_inbox SET attempts = 9 WHERE update_id = ?",
            (7009,),
        )
        self.db.conn.commit()
        claim["attempts"] = 9
        claim["payload"] = json.dumps({
            "update_id": 7009,
            "callback_query": {
                "id": "callback-7009",
                "data": "buy_sub_30",
                "from": {"id": 12345},
            },
        })
        app = _PTBLikeApplication(fail=True)
        worker = webhook_inbox.WebhookInboxWorker(
            app,
            self.db,
            "sqlite",
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )

        await worker._process_claim(claim)

        row = self.db.conn.execute(
            "SELECT status, attempts, last_error FROM telegram_update_inbox "
            "WHERE update_id = ?",
            (7009,),
        ).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["attempts"], 9)
        self.assertIn("simulated handler failure", row["last_error"])

    async def test_invoice_purchase_callback_detection_is_strict(self):
        self.assertTrue(webhook_inbox._is_invoice_purchase_callback_update({
            "callback_query": {"data": "buy_sub_30"},
        }))
        self.assertTrue(webhook_inbox._is_invoice_purchase_callback_update({
            "callback_query": {"data": "buy_gift:22"},
        }))
        self.assertFalse(webhook_inbox._is_invoice_purchase_callback_update({
            "callback_query": {"data": "buy_plan:30"},
        }))
        self.assertFalse(webhook_inbox._is_invoice_purchase_callback_update({
            "message": {"text": "buy_sub_30"},
        }))

    async def test_raised_processing_exception_is_retried(self):
        claim = await self._claim(7003)

        class RaisingApplication(_PTBLikeApplication):
            async def process_update(self, update):
                raise RuntimeError("process_update crashed")

        worker = webhook_inbox.WebhookInboxWorker(
            RaisingApplication(),
            self.db,
            "sqlite",
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )

        await worker._process_claim(claim)

        row = self.db.conn.execute(
            "SELECT status, last_error FROM telegram_update_inbox "
            "WHERE update_id = ?",
            (7003,),
        ).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertIn("process_update crashed", row["last_error"])


    async def test_two_worker_instances_process_distinct_updates_concurrently(self):
        # Exercise two real worker polling loops against one shared inbox.
        started = asyncio.Event()
        release = asyncio.Event()
        active = 0
        max_active = 0
        processed = {}
        both_processed = asyncio.Event()

        class ConcurrentApplication(_PTBLikeApplication):
            async def process_update(self, update):
                nonlocal active, max_active
                active += 1
                max_active = max(max_active, active)
                if active >= 2:
                    started.set()
                try:
                    await asyncio.wait_for(release.wait(), timeout=3.0)
                    processed[update.update_id] = processed.get(update.update_id, 0) + 1
                    if len(processed) == 2:
                        both_processed.set()
                finally:
                    active -= 1

        app = ConcurrentApplication()
        update_factory = lambda payload, bot: SimpleNamespace(
            update_id=payload["update_id"]
        )
        workers = [
            webhook_inbox.WebhookInboxWorker(
                app, self.db, "sqlite", poll_interval=0.1,
                lease_seconds=30, update_factory=update_factory,
            )
            for _ in range(2)
        ]
        for update_id in (7010, 7011):
            await webhook_inbox.enqueue_update(
                self.db, update_id, {"update_id": update_id}, now=1000.0
            )

        try:
            await asyncio.gather(*(worker.start() for worker in workers))
            await asyncio.wait_for(started.wait(), timeout=3.0)
            self.assertEqual(max_active, 2)
        finally:
            release.set()
            await asyncio.wait_for(both_processed.wait(), timeout=3.0)
            deadline = asyncio.get_running_loop().time() + 3.0
            while asyncio.get_running_loop().time() < deadline:
                completed = self.db.conn.execute(
                    "SELECT COUNT(*) FROM telegram_update_inbox "
                    "WHERE update_id IN (7010, 7011) AND status = 'completed'"
                ).fetchone()[0]
                if completed == 2:
                    break
                await asyncio.sleep(0.01)
            await asyncio.gather(*(worker.stop() for worker in workers))

        rows = self.db.conn.execute(
            "SELECT update_id, status, attempts FROM telegram_update_inbox "
            "WHERE update_id IN (7010, 7011) ORDER BY update_id"
        ).fetchall()
        self.assertEqual([row["status"] for row in rows], ["completed", "completed"])
        self.assertEqual(sorted(processed), [7010, 7011])
        self.assertEqual(processed, {7010: 1, 7011: 1})


    async def test_persistent_payment_retry_sends_throttled_developer_alert(self):
        claim = await self._claim(7012)
        self.db.conn.execute(
            "UPDATE telegram_update_inbox SET attempts = 5 WHERE update_id = ?",
            (7012,),
        )
        self.db.conn.commit()
        claim["attempts"] = 5
        claim["payload"] = json.dumps({
            "update_id": 7012,
            "message": {"successful_payment": {"invoice_payload": "test"}},
        })

        class _AlertBot:
            def __init__(self):
                self.messages = []

            async def send_message(self, *, chat_id, text):
                self.messages.append((chat_id, text))

        app = _PTBLikeApplication(fail=True)
        app.bot = _AlertBot()
        worker = webhook_inbox.WebhookInboxWorker(
            app, self.db, "sqlite",
            update_factory=lambda payload, bot: SimpleNamespace(
                update_id=payload["update_id"]
            ),
        )
        original_resolver = webhook_inbox._retry_alert_chat_ids
        webhook_inbox._retry_alert_chat_ids = lambda: {12345, 67890}
        try:
            await worker._process_claim(claim)
        finally:
            webhook_inbox._retry_alert_chat_ids = original_resolver

        row = self.db.conn.execute(
            "SELECT status, attempts FROM telegram_update_inbox WHERE update_id = ?",
            (7012,),
        ).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["attempts"], 5)
        self.assertEqual([item[0] for item in app.bot.messages], [12345, 67890])
        self.assertTrue(all("retry automatically" in item[1] for item in app.bot.messages))
        self.assertTrue(all("Update ID: 7012" in item[1] for item in app.bot.messages))

    async def test_retry_alert_milestones_are_sparse(self):
        self.assertFalse(webhook_inbox._retry_alert_milestone(4))
        self.assertTrue(webhook_inbox._retry_alert_milestone(5))
        self.assertTrue(webhook_inbox._retry_alert_milestone(10))
        self.assertTrue(webhook_inbox._retry_alert_milestone(25))
        self.assertTrue(webhook_inbox._retry_alert_milestone(50))
        self.assertFalse(webhook_inbox._retry_alert_milestone(99))
        self.assertTrue(webhook_inbox._retry_alert_milestone(100))
        self.assertFalse(webhook_inbox._retry_alert_milestone(101))

if __name__ == "__main__":
    unittest.main()
