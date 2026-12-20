"""Regression guard for bot delete-permission cache invalidation."""

import ast
from pathlib import Path


def test_bot_membership_updates_invalidate_delete_permission_cache():
    source_path = (
        Path(__file__).resolve().parents[1]
        / "handlers"
        / "chat_member.py"
    )
    tree = ast.parse(source_path.read_text(encoding="utf-8"))

    handler = next(
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "on_my_chat_member_update"
    )

    calls = [
        node
        for node in ast.walk(handler)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "invalidate_bot_delete_perm_cache"
    ]
    assert len(calls) == 1

    call = calls[0]
    assert len(call.args) == 1
    assert isinstance(call.args[0], ast.Attribute)
    assert isinstance(call.args[0].value, ast.Name)
    assert call.args[0].value.id == "chat"
    assert call.args[0].attr == "id"

    # Invalidation must happen before status-specific early returns/branches.
    old_status_assignments = [
        node.lineno
        for node in ast.walk(handler)
        if isinstance(node, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "old_status"
            for target in node.targets
        )
    ]
    assert old_status_assignments
    assert call.lineno < min(old_status_assignments)
