"""Regression tests for forwarded-message versus inline-button moderation priority."""
import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "handlers" / "handlers_message.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "_resolve_forwarded_or_button_violation"
)
namespace = {}
module = ast.Module(body=[FUNCTION], type_ignores=[])
exec(compile(ast.fix_missing_locations(module), "<forward-priority-test>", "exec"), namespace)
resolve_violation = namespace["_resolve_forwarded_or_button_violation"]

class ForwardedMessagePriorityTests(unittest.TestCase):
    def test_forwarded_channel_post_with_buttons_uses_forwarded_rule(self):
        reason = resolve_violation(
            delete_forwarded=True,
            is_forwarded=True,
            is_auto_forwarded=False,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=True,
            has_button_link=True,
        )
        self.assertEqual(reason, "forwarded")

    def test_automatic_forward_with_buttons_uses_forwarded_rule(self):
        reason = resolve_violation(
            delete_forwarded=True,
            is_forwarded=False,
            is_auto_forwarded=True,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=True,
            has_button_link=True,
        )
        self.assertEqual(reason, "forwarded")

    def test_button_link_rule_still_applies_when_forward_rule_is_off(self):
        reason = resolve_violation(
            delete_forwarded=False,
            is_forwarded=True,
            is_auto_forwarded=False,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=True,
            has_button_link=True,
        )
        self.assertEqual(reason, "button_link")

    def test_forwarded_rule_does_not_delete_non_forwarded_message(self):
        reason = resolve_violation(
            delete_forwarded=True,
            is_forwarded=False,
            is_auto_forwarded=False,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=False,
            has_button_link=True,
        )
        self.assertIsNone(reason)

    def test_protected_forward_fallback_uses_forwarded_rule(self):
        reason = resolve_violation(
            delete_forwarded=True,
            is_forwarded=False,
            is_auto_forwarded=False,
            is_protected_forward=True,
            is_protected_any_forward=False,
            button_links_enabled=True,
            has_button_link=True,
        )
        self.assertEqual(reason, "forwarded")

if __name__ == "__main__":
    unittest.main()
