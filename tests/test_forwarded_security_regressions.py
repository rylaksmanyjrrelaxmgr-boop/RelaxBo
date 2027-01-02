"""Regression tests for the explicit forwarded-message security toggle.

The test extracts the production function so it can run without importing the
the bot's full Telegram/database dependency graph.
"""
import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "utils.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.AsyncFunctionDef)
    and node.name == "should_delete_by_security"
)

def _build_checker(settings):
    async def get_settings(_chat_id):
        return settings

    async def load_detectors():
        return {}

    namespace = {
        "Any": Any,
        "asyncio": asyncio,
        "get_security_settings": get_settings,
        "_lazy_import_detectors_async": load_detectors,
        "_try_detector_call": lambda *_args, **_kwargs: False,
        "logger": SimpleNamespace(error=lambda *_a, **_k: None),
    }
    module = ast.Module(body=[FUNCTION], type_ignores=[])
    exec(
        compile(ast.fix_missing_locations(module), "<forward-security-test>", "exec"),
        namespace,
    )
    return namespace["should_delete_by_security"]

def _message():
    return SimpleNamespace(chat=SimpleNamespace(id=-100123, type="supergroup"))

class ForwardedSecurityRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_forwarded_channel_post_with_inline_buttons_is_deleted(self):
        check = _build_checker({"delete_forwarded": 1, "delete_button_links": 0})
        # Channel forwards may carry URLs in the source post keyboard,
        # even when the forwarded message text itself contains no URL.
        ctx = SimpleNamespace(
            is_forwarded=True,
            is_auto_fwd=True,
            button_link_urls=["https://example.org/channel-post"],
        )
        should_delete, reason = await check(_message(), ctx)
        self.assertTrue(should_delete)
        self.assertEqual(reason, "forwarded")

    async def test_forwarded_toggle_off_preserves_existing_behavior(self):
        check = _build_checker({"delete_forwarded": 0, "delete_button_links": 0})
        ctx = SimpleNamespace(
            is_forwarded=True,
            is_auto_fwd=False,
            button_link_urls=["https://example.org/channel-post"],
        )
        self.assertEqual(await check(_message(), ctx), (False, None))

    async def test_non_forwarded_message_is_not_deleted_by_forward_toggle(self):
        check = _build_checker({"delete_forwarded": 1, "delete_button_links": 0})
        ctx = SimpleNamespace(
            is_forwarded=False,
            is_auto_fwd=False,
            button_link_urls=[],
        )
        self.assertEqual(await check(_message(), ctx), (False, None))

if __name__ == "__main__":
    unittest.main()