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
PRIMARY_FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "_resolve_primary_moderation_violation"
)
namespace = {}
module = ast.Module(body=[FUNCTION, PRIMARY_FUNCTION], type_ignores=[])
exec(compile(ast.fix_missing_locations(module), "<forward-priority-test>", "exec"), namespace)
resolve_violation = namespace["_resolve_forwarded_or_button_violation"]
resolve_primary_violation = namespace["_resolve_primary_moderation_violation"]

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


    def test_forwarded_rule_precedes_button_link_and_postbot_hard_block(self):
        reason = resolve_primary_violation(
            delete_forwarded=True,
            is_forwarded=True,
            is_auto_forwarded=False,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=True,
            has_button_link=True,
            postbot_hard_block=True,
        )
        self.assertEqual(reason, "forwarded")

    def test_button_link_keeps_precedence_over_postbot_hard_block(self):
        reason = resolve_primary_violation(
            delete_forwarded=False,
            is_forwarded=False,
            is_auto_forwarded=False,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=True,
            has_button_link=True,
            postbot_hard_block=True,
        )
        self.assertEqual(reason, "button_link")

    def test_postbot_hard_block_applies_when_no_forward_or_button_rule_matches(self):
        reason = resolve_primary_violation(
            delete_forwarded=False,
            is_forwarded=False,
            is_auto_forwarded=False,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=False,
            has_button_link=False,
            postbot_hard_block=True,
        )
        self.assertEqual(reason, "postbot_pattern")

    def test_no_primary_violation_returns_none(self):
        reason = resolve_primary_violation(
            delete_forwarded=False,
            is_forwarded=False,
            is_auto_forwarded=False,
            is_protected_forward=False,
            is_protected_any_forward=False,
            button_links_enabled=False,
            has_button_link=False,
            postbot_hard_block=False,
        )
        self.assertIsNone(reason)

class ModerationDispatchRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.message_source = (
            ROOT / "handlers" / "handlers_message.py"
        ).read_text(encoding="utf-8")
        cls.message_tree = ast.parse(cls.message_source)

    def test_primary_dispatch_uses_explicit_priority_order(self):
        resolver_dispatch = self.message_source.index(
            "_primary_moderation_violation = _resolve_primary_moderation_violation("
        )
        hard_block_dispatch = self.message_source.index(
            'if _primary_moderation_violation == "postbot_pattern":'
        )
        self.assertLess(resolver_dispatch, hard_block_dispatch)

    def test_forwarded_and_button_routes_keep_distinct_violation_types(self):
        resolver_assignment = next(
            node for node in ast.walk(self.message_tree)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name)
                and target.id == "_primary_moderation_violation"
                for target in node.targets
            )
        )
        dispatch_function = next(
            node for node in ast.walk(self.message_tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(
                isinstance(child, ast.Assign)
                and any(
                    isinstance(target, ast.Name)
                    and target.id == "_primary_moderation_violation"
                    for target in child.targets
                )
                for child in ast.walk(node)
            )
        )
        calls = [
            node for node in ast.walk(dispatch_function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_delete_and_warn"
        ]
        violation_types = {
            arg.value
            for call in calls
            for arg in call.args
            if isinstance(arg, ast.Constant)
            and isinstance(arg.value, str)
        }
        self.assertIn("forwarded", violation_types)
        self.assertIn("button_link", violation_types)
        self.assertIsNotNone(resolver_assignment)

    def test_delete_and_warn_uses_durable_violation_counter(self):
        moderation_method = next(
            node for node in ast.walk(self.message_tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "_delete_and_warn"
        )
        counter_calls = [
            node for node in ast.walk(moderation_method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "increment_violation_count"
        ]
        self.assertTrue(
            counter_calls,
            "_delete_and_warn must increment the durable DB counter",
        )

if __name__ == "__main__":
    unittest.main()
