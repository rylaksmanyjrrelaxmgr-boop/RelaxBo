import ast
import unittest
from pathlib import Path


class SlowModeApiSupportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source_path = (
            Path(__file__).resolve().parents[1]
            / "handlers"
            / "handlers_message.py"
        )
        cls.source = source_path.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.slow_mode_function = next(
            node
            for node in ast.walk(cls.tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "_apply_slow_mode"
        )
        cls.function_source = ast.unparse(cls.slow_mode_function)

    def test_unsupported_bot_api_is_not_called_over_raw_http(self):
        # Telegram Bot API does not expose setChatSlowModeDelay. Keep this
        # guard so a future edit does not reintroduce the guaranteed 404 call.
        self.assertNotIn("aiohttp", self.function_source)
        self.assertNotIn("api.telegram.org", self.function_source)
        self.assertIn("if not callable(_fn)", self.function_source)

    def test_supported_custom_method_path_is_preserved(self):
        # If a compatible Bot implementation supplies the method, retain the
        # existing call path rather than disabling it unconditionally.
        self.assertIn("await _fn(", self.function_source)
        self.assertIn("set_chat_slow_mode_delay", self.function_source)


if __name__ == "__main__":
    unittest.main()
