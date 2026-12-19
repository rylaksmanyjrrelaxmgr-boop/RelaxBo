import ast
import unittest
from pathlib import Path


class TelegramPendingUpdatesSafetyTests(unittest.TestCase):
    def test_startup_never_discards_pending_telegram_updates(self):
        source = Path(__file__).resolve().parents[1] / "bot.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))

        checked_methods = {"delete_webhook", "set_webhook", "start_polling"}
        destructive_calls = []

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            method = func.attr if isinstance(func, ast.Attribute) else None
            if method not in checked_methods:
                continue
            for keyword in node.keywords:
                if (keyword.arg == "drop_pending_updates"
                        and isinstance(keyword.value, ast.Constant)
                        and keyword.value.value is True):
                    destructive_calls.append((method, node.lineno))

        self.assertEqual(
            destructive_calls,
            [],
            "Startup must preserve Telegram updates pending during restarts.",
        )


if __name__ == "__main__":
    unittest.main()
