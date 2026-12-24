"""Regression tests for publication DB confirmation and channel ownership."""
import ast
import asyncio
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]


def _function(source, name, *, class_name=None):
    tree = ast.parse(source)
    if class_name:
        cls = next(
            node for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == class_name
        )
        return next(
            node for node in cls.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == name
        )
    return next(
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == name
    )


class PublishPersistenceConfirmationTest(unittest.TestCase):
    def test_auto_publish_confirmation_requires_literal_true(self):
        source = (ROOT / "utils.py").read_text(encoding="utf-8")
        method = _function(
            source, "_confirm_publish_persisted",
            class_name="BackgroundTasks")
        # The method is compiled as a standalone function, so remove its
        # class-level @staticmethod decorator before compiling it at module scope.
        method.decorator_list = []
        isolated = ast.Module(body=[method], type_ignores=[])
        ast.fix_missing_locations(isolated)

        class FakeDB:
            def __init__(self, results):
                self.results = list(results)
                self.calls = 0

            async def mark_published_and_advance(self, channel_id, post_id):
                self.calls += 1
                result = self.results.pop(0)
                if isinstance(result, Exception):
                    raise result
                return result

        async def run_case(results):
            fake_db = FakeDB(results)

            async def no_sleep(_delay):
                return None

            namespace = {
                "DB": fake_db,
                "asyncio": SimpleNamespace(sleep=no_sleep),
                "logger": logging.getLogger(__name__),
            }
            exec(compile(isolated, "utils.py", "exec"), namespace)
            return await namespace["_confirm_publish_persisted"](12, 34), fake_db.calls

        async def exercise():
            self.assertEqual(await run_case([True]), (True, 1))
            self.assertEqual(await run_case([False, True]), (False, 1))
            self.assertEqual(
                await run_case([
                    RuntimeError("temporary"), RuntimeError("temporary"),
                    RuntimeError("temporary"),
                ]),
                (False, 3),
            )
            self.assertEqual(
                await run_case([RuntimeError("temporary"), True]),
                (True, 2),
            )

        asyncio.run(exercise())

    def test_auto_publish_defers_retry_after_uncertain_db_confirmation(self):
        source = (ROOT / "utils.py").read_text(encoding="utf-8")
        method = _function(
            source, "_publish_single_channel",
            class_name="BackgroundTasks")
        body = ast.unparse(method)
        self.assertIn("persistence_failure_delay", body)
        self.assertIn(
            "await asyncio.sleep(max(1.0, persistence_failure_delay))",
            body,
        )

    def test_database_mark_update_is_scoped_to_channel(self):
        source = (ROOT / "database.py").read_text(encoding="utf-8")
        method = _function(
            source, "mark_published_and_advance", class_name="Database")
        body = ast.unparse(method)
        self.assertIn("WHERE id = ? AND channel_db_id = ?", body)
        self.assertNotIn("except Exception as e", body)

    def test_manual_mark_requires_same_channel_and_is_checked_before_schedule(self):
        source = (ROOT / "database_channels_posts.py").read_text(encoding="utf-8")
        method = _function(
            source, "mark_post_published", class_name="ChannelsPostsMixin")
        self.assertIn("AND channel_db_id = ?", ast.unparse(method))

        callback_source = (
            ROOT / "handlers" / "handlers_callback.py"
        ).read_text(encoding="utf-8")
        callback = _function(
            callback_source, "_publish_single",
            class_name="CallbackHandlers")
        calls = [
            node for node in ast.walk(callback)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "mark_post_published"
        ]
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0].args), 2)
        body = ast.unparse(callback)
        self.assertIn("if marked is not True", body)
        self.assertLess(
            body.index("if marked is not True"),
            body.index("await DB.update_last_publish"),
        )
        self.assertIn("if post_id is None", body)


if __name__ == "__main__":
    unittest.main()
