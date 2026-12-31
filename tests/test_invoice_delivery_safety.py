"""Behavioral regression tests for ambiguous Telegram invoice delivery.

The handlers module has substantial application-level imports.  Extracting the
two small async handler methods from its AST lets these tests execute the real
method bodies with isolated async collaborators, without importing the bot.
"""
import ast
import json
import logging
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
HANDLERS_PATH = ROOT / "handlers" / "handlers_callback.py"


class FakeDB:
    def __init__(self, *, gift=False):
        self.invoice_status = {}
        self.cancel_attempts = []
        self.gift = gift
        self.invoice_requests = {}
        self.invoice_create_calls = 0
        self.invoice_insert_calls = 0
        self.plan_active = True

    async def fetchone(self, *_args):
        if not self.plan_active:
            return None
        return {
            "id": 12,
            "price": 50,
            "name": "Monthly",
            "description": "Monthly plan",
            "duration_days": 30,
        }

    async def get_gift_plan(self, _plan_id):
        if not self.plan_active:
            return None
        return {
            "id": 22,
            "price": 25,
            "name": "Gift",
            "description": "Gift plan",
            "days": 30,
        }

    async def get_plan_by_name(self, _name):
        return None

    async def get_invoice_by_request_id(self, request_id, user_id):
        number = self.invoice_requests.get(request_id)
        if not number or not hasattr(self, "invoice_record"):
            return None
        if self.invoice_record.get("user_id") != user_id:
            return None
        return await self.get_invoice(number)

    async def get_plan_for_invoice(self, _plan_id):
        return {
            "id": 12, "price": 50, "name": "Monthly",
            "description": "Monthly plan", "duration_days": 30,
            "is_gift": 0,
        }

    async def get_gift_plan_for_invoice(self, _plan_id):
        return {
            "id": 22, "price": 25, "name": "Gift",
            "description": "Gift plan", "days": 30,
        }

    async def create_invoice(
        self, _user_id, plan_id, price, request_id=None, duration_days=None
    ):
        self.invoice_create_calls += 1
        if request_id in self.invoice_requests:
            return self.invoice_requests[request_id]
        number = "INV-TEST-1"
        self.invoice_insert_calls += 1
        self.invoice_status[number] = "pending"
        self.invoice_request_id = request_id
        self.invoice_requests[request_id] = number
        self.invoice_record = {
            "number": number,
            "user_id": _user_id,
            "plan_id": plan_id,
            "amount": price,
            "duration_days": duration_days,
            "status": "pending",
        }
        return number

    async def get_invoice(self, number):
        if number != "INV-TEST-1":
            return None
        return {**self.invoice_record, "status": self.invoice_status.get(number)}

    async def execute(self, _query, params):
        self.cancel_attempts.append(params)
        self.invoice_status[params[0]] = "cancelled"


class FakeBot:
    def __init__(self, *, error=None):
        self.error = error
        self.delivered_invoices = []

    async def send_invoice(self, **kwargs):
        # Model Telegram accepting the invoice before the response is lost.
        self.delivered_invoices.append(kwargs)
        if self.error is not None:
            raise self.error


class FakeContext:
    def __init__(self, bot):
        self.bot = bot


class FakeQuery:
    pass


class FakeUpdate:
    def __init__(self, update_id):
        self.update_id = update_id


class InvoiceDeliverySafetyTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        source = HANDLERS_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(HANDLERS_PATH))
        cls.methods = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name in {
                "_handle_buy_subscription",
                "_handle_buy_gift",
            }:
                # The extracted method is called as a plain async function.
                node.decorator_list = []
                module = ast.Module(body=[node], type_ignores=[])
                ast.fix_missing_locations(module)
                namespace = {
                    "json": json,
                    "LabeledPrice": lambda label, amount: (label, amount),
                    "logger": logging.getLogger("invoice-delivery-tests"),
                }
                exec(compile(module, str(HANDLERS_PATH), "exec"), namespace)
                cls.methods[node.name] = namespace[node.name]

        if set(cls.methods) != {"_handle_buy_subscription", "_handle_buy_gift"}:
            raise AssertionError("Could not extract both invoice handler methods")

    async def _run_handler(
        self, method_name, data, *, error, db=None, update_id=987654321,
        expect_error=False,
    ):
        db = db or FakeDB()
        bot = FakeBot(error=error)
        edits = []
        deleted = []

        async def safe_edit(_query, message, **_kwargs):
            edits.append(message)

        async def safe_delete_message(_query):
            deleted.append(True)

        async def translate(_key, _lang, fallback):
            return fallback

        namespace = {
            "DB": db,
            "_row_to_dict": lambda row: row,
            "_coerce_int": lambda value, default=0: int(value or default),
            "safe_edit": safe_edit,
            "safe_delete_message": safe_delete_message,
            "_trans": translate,
            "LabeledPrice": lambda label, amount: (label, amount),
            "json": json,
            "logger": logging.getLogger("invoice-delivery-tests"),
        }

        # Recompile with the isolated collaborators so no application globals
        # or live Telegram/database connections are touched.
        source = HANDLERS_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(HANDLERS_PATH))
        node = next(
            n for n in ast.walk(tree)
            if isinstance(n, ast.AsyncFunctionDef) and n.name == method_name
        )
        node.decorator_list = []
        module = ast.Module(body=[node], type_ignores=[])
        ast.fix_missing_locations(module)
        exec(compile(module, str(HANDLERS_PATH), "exec"), namespace)

        caught_error = None
        try:
            await namespace[method_name](
                FakeUpdate(update_id), FakeContext(bot), FakeQuery(),
                12345, data, "ar"
            )
        except Exception as exc:
            caught_error = exc
            if not expect_error:
                raise
        if expect_error and caught_error is None:
            raise AssertionError("invoice delivery error was swallowed")
        return db, bot, edits, deleted, caught_error

    async def test_subscription_remains_pending_if_telegram_accepted_but_response_was_lost(self):
        db, bot, edits, deleted, caught = await self._run_handler(
            "_handle_buy_subscription", "buy_sub_30",
            error=TimeoutError("response timed out after delivery"),
            expect_error=True,
        )
        self.assertIsInstance(caught, TimeoutError)

        self.assertEqual(len(bot.delivered_invoices), 1)
        self.assertEqual(db.invoice_status["INV-TEST-1"], "pending")
        self.assertEqual(db.cancel_attempts, [])
        self.assertTrue(any("INV-TEST-1" in message for message in edits))
        self.assertEqual(deleted, [])

    async def test_gift_remains_pending_if_telegram_accepted_but_response_was_lost(self):
        db, bot, edits, deleted, caught = await self._run_handler(
            "_handle_buy_gift", "buy_gift:22",
            error=TimeoutError("response timed out after delivery"),
            expect_error=True,
        )
        self.assertIsInstance(caught, TimeoutError)

        self.assertEqual(len(bot.delivered_invoices), 1)
        self.assertEqual(db.invoice_status["INV-TEST-1"], "pending")
        self.assertEqual(db.cancel_attempts, [])
        self.assertTrue(any("INV-TEST-1" in message for message in edits))
        self.assertEqual(deleted, [])

    async def test_subscription_plan_database_error_is_propagated_for_durable_retry(self):
        class BrokenPlanDB(FakeDB):
            async def fetchone(self, *_args):
                raise RuntimeError("temporary database outage")

        db, _bot, edits, _deleted, caught = await self._run_handler(
            "_handle_buy_subscription", "buy_sub_30",
            error=None, db=BrokenPlanDB(), expect_error=True,
        )

        self.assertIsInstance(caught, RuntimeError)
        self.assertIn("Could not load subscription plan", str(caught))
        self.assertEqual(db.invoice_create_calls, 0)
        self.assertEqual(edits, [])

    async def test_successful_subscription_delivery_deletes_original_message(self):
        db, bot, edits, deleted, _ = await self._run_handler(
            "_handle_buy_subscription", "buy_sub_30", error=None
        )

        self.assertEqual(len(bot.delivered_invoices), 1)
        self.assertEqual(db.invoice_status["INV-TEST-1"], "pending")
        self.assertEqual(edits, [])
        self.assertEqual(deleted, [True])

    async def test_successful_gift_delivery_deletes_original_message(self):
        db, bot, edits, deleted, _ = await self._run_handler(
            "_handle_buy_gift", "buy_gift:22", error=None
        )

        self.assertEqual(len(bot.delivered_invoices), 1)
        self.assertEqual(db.invoice_status["INV-TEST-1"], "pending")
        self.assertEqual(edits, [])
        self.assertEqual(deleted, [True])


    async def test_subscription_retry_reuses_invoice_after_ambiguous_delivery(self):
        db = FakeDB()
        _, first_bot, first_edits, first_deleted, _ = await self._run_handler(
            "_handle_buy_subscription", "buy_sub_30",
            error=TimeoutError("Telegram accepted request; response was lost"),
            db=db, update_id=424242, expect_error=True,
        )
        db.plan_active = False
        _, second_bot, second_edits, second_deleted, _ = await self._run_handler(
            "_handle_buy_subscription", "buy_sub_30",
            error=None, db=db, update_id=424242,
        )

        self.assertEqual(db.invoice_requests["telegram:424242"], "INV-TEST-1")
        self.assertEqual(db.invoice_create_calls, 1)
        self.assertEqual(db.invoice_insert_calls, 1)
        self.assertEqual(first_bot.delivered_invoices[0]["payload"],
                         second_bot.delivered_invoices[0]["payload"])
        self.assertEqual(
            json.loads(second_bot.delivered_invoices[0]["payload"])["invoice"],
            "INV-TEST-1",
        )
        self.assertEqual(db.invoice_status["INV-TEST-1"], "pending")
        self.assertTrue(any("INV-TEST-1" in m for m in first_edits))
        self.assertEqual(first_deleted, [])
        self.assertEqual(second_edits, [])
        self.assertEqual(second_deleted, [True])

    async def test_gift_retry_reuses_invoice_after_ambiguous_delivery(self):
        db = FakeDB()
        _, first_bot, _, _, _ = await self._run_handler(
            "_handle_buy_gift", "buy_gift:22",
            error=TimeoutError("Telegram accepted request; response was lost"),
            db=db, update_id=515151, expect_error=True,
        )
        db.plan_active = False
        _, second_bot, _, second_deleted, _ = await self._run_handler(
            "_handle_buy_gift", "buy_gift:22",
            error=None, db=db, update_id=515151,
        )

        self.assertEqual(db.invoice_requests["telegram:515151"], "INV-TEST-1")
        self.assertEqual(db.invoice_create_calls, 1)
        self.assertEqual(first_bot.delivered_invoices[0]["payload"],
                         second_bot.delivered_invoices[0]["payload"])
        self.assertEqual(
            json.loads(second_bot.delivered_invoices[0]["payload"])["invoice"],
            "INV-TEST-1",
        )
        self.assertEqual(second_deleted, [True])


class InvoiceCallbackRetryPropagationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = HANDLERS_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source, filename=str(HANDLERS_PATH))
        cls.functions = {
            node.name: node
            for node in ast.walk(cls.tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name in {"handle", "_handle_parameterized"}
        }

    def _assert_purchase_errors_reraise(self, function_name):
        node = self.functions.get(function_name)
        self.assertIsNotNone(node, f"missing callback function {function_name}")
        guarded_handlers = []
        for child in ast.walk(node):
            if not isinstance(child, ast.ExceptHandler):
                continue
            handler_source = ast.get_source_segment(self.source, child) or ""
            if 'data.startswith(("buy_sub_", "buy_gift:"))' in handler_source:
                guarded_handlers.append(child)
        self.assertTrue(
            guarded_handlers,
            f"{function_name} must explicitly guard invoice callback failures",
        )
        for handler in guarded_handlers:
            self.assertTrue(
                any(isinstance(item, ast.Raise) for item in ast.walk(handler)),
                f"{function_name} swallows an invoice callback exception",
            )

    def test_parameterized_dispatch_propagates_subscription_and_gift_errors(self):
        self._assert_purchase_errors_reraise("_handle_parameterized")

    def test_top_level_callback_dispatch_propagates_purchase_errors_to_ptb(self):
        self._assert_purchase_errors_reraise("handle")


if __name__ == "__main__":
    unittest.main()
