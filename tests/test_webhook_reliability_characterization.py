"""Characterization tests for the current Telegram webhook delivery path.

These tests intentionally document the existing fire-and-forget semantics. They
do not claim durable delivery: the failure/retry test demonstrates the current
loss window so a future durable-inbox implementation can replace this harness
with positive recovery guarantees.
"""
import ast
import asyncio
import logging
import time
import unittest
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
UTILS_PATH = ROOT / "utils.py"


class FakeResponse:
    def __init__(self, status=200, text="OK"):
        self.status = status
        self.text = text


class FakeWeb:
    @staticmethod
    def Response(status=200, text="OK"):
        return FakeResponse(status=status, text=text)


class FakeUpdate:
    @staticmethod
    def de_json(data, _bot):
        return SimpleNamespace(update_id=data["update_id"])


class FakeRequest:
    def __init__(self, update_id, headers=None, content_type="application/json"):
        self._data = {"update_id": update_id}
        self.headers = headers or {}
        self.content_type = content_type
        self.remote = "127.0.0.1"

    async def json(self):
        return self._data


class FakeTelegramApp:
    def __init__(self, process_update):
        self.bot = object()
        self._process_update = process_update

    async def process_update(self, update):
        await self._process_update(update)


class WebhookReliabilityCharacterizationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        source = UTILS_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(UTILS_PATH))
        handler = next(
            node for node in tree.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "webhook_handler"
        )
        module = ast.Module(body=[handler], type_ignores=[])
        ast.fix_missing_locations(module)
        cls.handler_code = compile(module, str(UTILS_PATH), "exec")

    def setUp(self):
        self.processed = OrderedDict()
        self.inflight = {}
        self.lock = asyncio.Lock()
        self.namespace = {
            "asyncio": asyncio,
            "time": time,
            "OrderedDict": OrderedDict,
            "Dict": dict,
            "Update": FakeUpdate,
            "web": FakeWeb,
            "CONFIG": SimpleNamespace(WEBHOOK_SECRET=None),
            "_telegram_app": None,
            "_WEBHOOK_PROCESSED": self.processed,
            "_WEBHOOK_INFLIGHT": self.inflight,
            "_WEBHOOK_PROCESSED_MAX": 2000,
            "_WEBHOOK_PROCESSED_TTL": 180.0,
            "_webhook_lock": self.lock,
            "_NON_RETRYABLE_WEBHOOK_ERRORS": set(),
            "logger": logging.getLogger("webhook-characterization-tests"),
        }
        exec(self.handler_code, self.namespace)

    async def test_webhook_acknowledges_before_background_processing_finishes(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def process(_update):
            entered.set()
            await release.wait()

        self.namespace["_telegram_app"] = FakeTelegramApp(process)
        response = await self.namespace["webhook_handler"](FakeRequest(101))
        await asyncio.wait_for(entered.wait(), timeout=1)

        self.assertEqual(response.status, 200)
        self.assertFalse(release.is_set())
        self.assertIn(101, self.processed)

        release.set()
        task = self.inflight[101]
        await asyncio.wait_for(task, timeout=1)

    async def test_failed_background_processing_is_still_suppressed_as_duplicate(self):
        calls = []

        async def process(_update):
            calls.append(1)
            raise RuntimeError("simulated handler pipeline failure")

        self.namespace["_telegram_app"] = FakeTelegramApp(process)
        first = await self.namespace["webhook_handler"](FakeRequest(202))
        task = self.inflight[202]
        await asyncio.wait_for(task, timeout=1)

        second = await self.namespace["webhook_handler"](FakeRequest(202))

        self.assertEqual(first.status, 200)
        self.assertEqual(second.status, 200)
        self.assertEqual(len(calls), 1)
        self.assertIn(202, self.processed)

    async def test_invalid_secret_is_rejected_before_update_parsing(self):
        self.namespace["CONFIG"].WEBHOOK_SECRET = "expected"
        self.namespace["_telegram_app"] = FakeTelegramApp(
            lambda _update: asyncio.sleep(0)
        )

        response = await self.namespace["webhook_handler"](
            FakeRequest(303, headers={
                "X-Telegram-Bot-Api-Secret-Token": "wrong"
            })
        )

        self.assertEqual(response.status, 403)
        self.assertNotIn(303, self.processed)

    async def test_non_json_request_is_rejected(self):
        self.namespace["_telegram_app"] = FakeTelegramApp(
            lambda _update: asyncio.sleep(0)
        )

        response = await self.namespace["webhook_handler"](
            FakeRequest(404, content_type="text/plain")
        )

        self.assertEqual(response.status, 400)
        self.assertNotIn(404, self.processed)


if __name__ == "__main__":
    unittest.main()
