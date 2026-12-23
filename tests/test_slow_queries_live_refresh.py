"""Regression test for the developer slow-query report cache bypass.

The report reads a process-local ring buffer, so caching its snapshot makes
newly recorded slow queries invisible until the cache TTL expires.
"""
import ast
from pathlib import Path


def test_slow_query_report_reads_live_ring_buffer_without_analytics_cache():
    source = Path("handlers_analytics.py").read_text(encoding="utf-8")
    module = ast.parse(source)

    function = next(
        node for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "show_slow_queries"
    )
    calls = [
        node for node in ast.walk(function)
        if isinstance(node, ast.Call)
    ]

    assert any(
        isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "DB"
        and node.func.attr == "get_slowest_queries"
        for node in calls
    )
    assert not any(
        isinstance(node.func, ast.Name)
        and node.func.id == "_cached_db_call"
        for node in calls
    )
