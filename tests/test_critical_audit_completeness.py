"""Regression tests for honest critical-audit completeness reporting."""

import ast
import html
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import List


ROOT = Path(__file__).resolve().parents[1]


def _load_formatter():
    source = (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_format_critical_audit_result"
    )
    namespace = {
        "List": List,
        "_AuditReport": object,
        "Path": Path,
        "_html_mod": html,
        "_SEVERITY_ICONS": {"CRITICAL": "🔴", "HIGH": "🟠"},
    }
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "handlers_analytics.py", "exec"), namespace)
    return namespace["_format_critical_audit_result"]


class CriticalAuditCompletenessTests(unittest.TestCase):
    def setUp(self):
        self.format_result = _load_formatter()

    def test_incomplete_scan_never_reports_clean_project(self):
        reports = [
            SimpleNamespace(file="one.py", parse_error=None, findings=[]),
            SimpleNamespace(file="two.py", parse_error="timeout", findings=[]),
        ]

        text = self.format_result(reports)

        self.assertIn("الفحص غير مكتمل", text)
        self.assertIn("1 من 2", text)
        self.assertNotIn("لا توجد مشاكل CRITICAL/HIGH", text)

    def test_complete_scan_can_report_no_critical_or_high_findings(self):
        reports = [
            SimpleNamespace(file="one.py", parse_error=None, findings=[]),
            SimpleNamespace(file="two.py", parse_error=None, findings=[]),
        ]

        text = self.format_result(reports)

        self.assertIn("لا توجد مشاكل CRITICAL/HIGH", text)
        self.assertNotIn("الفحص غير مكتمل", text)

    def test_findings_are_shown_with_incomplete_coverage_warning(self):
        finding = SimpleNamespace(
            severity="HIGH", line=12, rule_id="SEC-TEST",
            message="unsafe permission check",
        )
        reports = [
            SimpleNamespace(
                file="handlers.py", parse_error=None,
                findings=[finding],
            ),
            SimpleNamespace(file="slow.py", parse_error="timeout", findings=[]),
        ]

        text = self.format_result(reports)

        self.assertIn("الفحص غير مكتمل", text)
        self.assertIn("SEC-TEST", text)
        self.assertIn("unsafe permission check", text)

    def test_empty_file_collection_is_not_reported_as_clean(self):
        text = self.format_result([])

        self.assertIn("لم يتم فحص أي ملف", text)
        self.assertNotIn("لا توجد مشاكل CRITICAL/HIGH", text)


if __name__ == "__main__":
    unittest.main()
