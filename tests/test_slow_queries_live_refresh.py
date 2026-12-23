"""Behavioral regression test for live slow-query report refresh."""
import ast
import asyncio
import html
import logging
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace


class SlowQueryReportRefreshTest(unittest.TestCase):
    def test_each_report_render_reads_fresh_ring_buffer_snapshot(self):
        source = Path("handlers_analytics.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        function = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "show_slow_queries"
        )
        isolated = ast.Module(body=[function], type_ignores=[])
        ast.fix_missing_locations(isolated)

        snapshots = [
            [{"query": "SELECT first", "elapsed": 0.8}],
            [{"query": "SELECT newly recorded", "elapsed": 1.2}],
        ]
        calls = []

        class FakeDB:
            async def get_slowest_queries(self, limit):
                calls.append(limit)
                return snapshots.pop(0)

        rendered = []

        async def quick_answer(*args):
            return None

        async def safe_edit(query, text, keyboard):
            rendered.append(text)

        namespace = {
            "Update": object,
            "ContextTypes": SimpleNamespace(DEFAULT_TYPE=object),
            "DB": FakeDB(),
            "_quick_answer": quick_answer,
            "_safe_get_chat_id": lambda *args: 1,
            "_get_safe_user_id": lambda *args: 7,
            "_check_developer": lambda user_id: True,
            "_reject_non_dev": quick_answer,
            "_back_refresh_keyboard": lambda **kwargs: None,
            "_safe_edit": safe_edit,
            "_html_mod": html,
            "_fmt_elapsed": str,
            "datetime": datetime,
            "logger": logging.getLogger(__name__),
            "_err_detail": str,
            "_back_keyboard": lambda *args: None,
        }
        exec(compile(isolated, "handlers_analytics.py", "exec"), namespace)
        report = namespace["show_slow_queries"]

        update = SimpleNamespace(callback_query=SimpleNamespace())
        context = SimpleNamespace(bot=SimpleNamespace())

        async def exercise():
            await report(update, context)
            await report(update, context)

        asyncio.run(exercise())

        self.assertEqual(calls, [15, 15])
        self.assertEqual(len(rendered), 2)
        self.assertIn("SELECT first", rendered[0])
        self.assertIn("SELECT newly recorded", rendered[1])


if __name__ == "__main__":
    unittest.main()
