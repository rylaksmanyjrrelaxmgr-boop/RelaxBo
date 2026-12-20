"""Regression tests: failed Telegram pre-checkout answers must propagate.

The durable webhook worker relies on PTB's registered ErrorHandler to mark a
handler failure for retry. Swallowing query.answer() errors incorrectly marks
the update complete and can strand the user's payment flow.
"""
import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
BOT_SOURCE = (ROOT / "bot.py").read_text(encoding="utf-8")
TREE = ast.parse(BOT_SOURCE, filename=str(ROOT / "bot.py"))
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.AsyncFunctionDef) and node.name == "pre_checkout"
)


class _Logger:
    def error(self, *args, **kwargs):
        pass

    def exception(self, *args, **kwargs):
        pass


class _Database:
    async def claim_invoice_pre_checkout(self, *_args, **_kwargs):
        return True


def _load_pre_checkout(validate_result):
    namespace = {
        "_validate_invoice_for_payment": _validate_invoice(validate_result),
        "DB": _Database(),
        "_amounts_match": lambda expected, actual: expected == actual,
        "logger": _Logger(),
    }
    module = ast.Module(body=[FUNCTION], type_ignores=[])
    exec(
        compile(ast.fix_missing_locations(module), "<pre-checkout-test>", "exec"),
        namespace,
    )
    return namespace["pre_checkout"]


def _validate_invoice(result):
    async def validate(_user_id, _payload):
        return result
    return validate


class _Query:
    def __init__(self, *, fail_answer, currency="XTR", total_amount=100):
        self.id = "query-retry-1"
        self.from_user = SimpleNamespace(id=123)
        self.invoice_payload = "invoice-payload"
        self.currency = currency
        self.total_amount = total_amount
        self.fail_answer = fail_answer
        self.answers = []

    async def answer(self, **kwargs):
        self.answers.append(kwargs)
        if self.fail_answer(kwargs):
            raise RuntimeError("simulated Telegram answer failure")


class PreCheckoutAnswerErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_success_answer_propagates_for_worker_retry(self):
        invoice = {"number": "INV-1", "currency": "XTR", "amount": 100}
        query = _Query(fail_answer=lambda answer: answer.get("ok") is True)
        handler = _load_pre_checkout((invoice, {"id": 1}, {}, None))

        with self.assertRaisesRegex(RuntimeError, "Telegram answer failure"):
            await handler(SimpleNamespace(pre_checkout_query=query), None)

        self.assertEqual(query.answers, [{"ok": True}])

    async def test_failed_rejection_answer_propagates_for_worker_retry(self):
        query = _Query(fail_answer=lambda answer: answer.get("ok") is False)
        handler = _load_pre_checkout((None, None, None, "db_error"))

        with self.assertRaisesRegex(RuntimeError, "Telegram answer failure"):
            await handler(SimpleNamespace(pre_checkout_query=query), None)

        self.assertEqual(len(query.answers), 1)
        self.assertIs(query.answers[0]["ok"], False)

    async def test_successful_answer_still_completes_normally(self):
        invoice = {"number": "INV-2", "currency": "XTR", "amount": 100}
        query = _Query(fail_answer=lambda _answer: False)
        handler = _load_pre_checkout((invoice, {"id": 1}, {}, None))

        await handler(SimpleNamespace(pre_checkout_query=query), None)

        self.assertEqual(query.answers, [{"ok": True}])


if __name__ == "__main__":
    unittest.main()
