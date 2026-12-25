"""Regression tests for audit executor timeout and cancellation behavior."""

import asyncio
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import handlers_analytics


def _blocking_work(started, release):
    started.set()
    release.wait(timeout=5.0)
    return "finished"


class AuditExecutorTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.semaphore = asyncio.Semaphore(1)
        self.executor_patch = patch.object(
            handlers_analytics, "_get_audit_executor",
            return_value=self.executor,
        )
        self.semaphore_patch = patch.object(
            handlers_analytics, "_AUDIT_EXECUTOR_SEMAPHORE",
            self.semaphore,
        )
        self.executor_patch.start()
        self.semaphore_patch.start()

    async def asyncTearDown(self):
        self.executor_patch.stop()
        self.semaphore_patch.stop()
        self.executor.shutdown(wait=True)

    async def _wait_until_slot_released(self):
        deadline = asyncio.get_running_loop().time() + 1.0
        while self.semaphore._value == 0:
            if asyncio.get_running_loop().time() >= deadline:
                self.fail("audit executor slot was not released")
            await asyncio.sleep(0.005)

    async def test_timeout_keeps_slot_until_underlying_worker_finishes(self):
        started = threading.Event()
        release = threading.Event()
        worker = asyncio.create_task(
            handlers_analytics._run_audit_executor(
                _blocking_work, started, release, timeout=0.05
            )
        )
        self.assertTrue(await asyncio.wait_for(
            asyncio.to_thread(started.wait, 1.0), timeout=1.2
        ))

        with self.assertRaises(asyncio.TimeoutError):
            await worker

        self.assertEqual(self.semaphore._value, 0)
        second_started = threading.Event()
        with self.assertRaises(asyncio.TimeoutError):
            await handlers_analytics._run_audit_executor(
                second_started.set, timeout=0.03
            )
        self.assertFalse(second_started.is_set())

        release.set()
        await self._wait_until_slot_released()
        result = await handlers_analytics._run_audit_executor(
            lambda: "second completed", timeout=1.0
        )
        self.assertEqual(result, "second completed")

    async def test_cancellation_does_not_cancel_worker_or_release_slot_early(self):
        started = threading.Event()
        release = threading.Event()
        worker = asyncio.create_task(
            handlers_analytics._run_audit_executor(
                _blocking_work, started, release, timeout=2.0
            )
        )
        self.assertTrue(await asyncio.wait_for(
            asyncio.to_thread(started.wait, 1.0), timeout=1.2
        ))

        worker.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await worker

        self.assertEqual(self.semaphore._value, 0)
        release.set()
        await self._wait_until_slot_released()


if __name__ == "__main__":
    unittest.main()
