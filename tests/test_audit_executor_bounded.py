"""Regression tests for bounded audit executor submissions and cancellation."""

import ast
import asyncio
import logging
import threading
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


class _Report:
    def __init__(self, file="", parse_error=None, scan_status="scanned", **kwargs):
        self.file = file
        self.parse_error = parse_error
        self.scan_status = scan_status
        for key, value in kwargs.items():
            setattr(self, key, value)


def _load_runner(executor, audit_file):
    source = (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    selected = []
    for node in module.body:
        if isinstance(node, ast.ClassDef) and node.name == "_AuditBusyError":
            selected.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name == "_audit_track_future":
            selected.append(node)
        elif isinstance(node, ast.AsyncFunctionDef) and node.name in {
            "_audit_run_reports", "_run_tracked_audit_job"
        }:
            selected.append(node)

    namespace = {
        "asyncio": asyncio,
        "Path": Path,
        "List": List,
        "Optional": Optional,
        "_AuditReport": _Report,
        "_AUDIT_SEMAPHORE_LIMIT": 2,
        "_AUDIT_TIMEOUT_SEC": 0.1,
        "_AUDIT_TOTAL_TIMEOUT_SEC": 1.0,
        "_AUDIT_RUN_LOCK": asyncio.Lock(),
        "_AUDIT_ACTIVE_FUTURES": set(),
        "_AUDIT_RUN_ACTIVE": False,
        "_get_audit_executor": lambda: executor,
        "_audit_file_sync": audit_file,
        "logger": logging.getLogger(__name__),
    }
    isolated = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "handlers_analytics.py", "exec"), namespace)
    return namespace["_audit_run_reports"], namespace


async def _wait_until_idle(namespace, timeout=2.0):
    async def check():
        while (
            namespace["_AUDIT_ACTIVE_FUTURES"]
            or namespace["_AUDIT_RUN_LOCK"].locked()
        ):
            await asyncio.sleep(0.01)
    await asyncio.wait_for(check(), timeout=timeout)


class AuditExecutorBoundedTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_does_not_submit_more_jobs_or_release_busy_lock(self):
        release = threading.Event()
        both_started = threading.Event()
        started = []
        started_lock = threading.Lock()

        def slow_audit(path):
            with started_lock:
                started.append(path.name)
                if len(started) >= 2:
                    both_started.set()
            release.wait(3.0)
            return _Report(file=str(path))

        executor = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(executor.shutdown, wait=True)
        self.addCleanup(release.set)
        runner, namespace = _load_runner(executor, slow_audit)

        files = [Path(f"slow-{index}.py") for index in range(6)]
        reports = await runner(files, timeout=0.1, overall_timeout=1.0)

        self.assertTrue(await asyncio.to_thread(both_started.wait, 1.0))
        self.assertEqual(len(started), 2)
        self.assertEqual(len(reports), len(files))
        self.assertTrue(all(report.parse_error for report in reports))
        self.assertTrue(all(report.scan_status == "timeout" for report in reports))
        self.assertTrue(namespace["_AUDIT_RUN_LOCK"].locked())

        with self.assertRaises(namespace["_AuditBusyError"]):
            await runner([Path("second-run.py")], timeout=0.1)

        release.set()
        await _wait_until_idle(namespace)
        self.assertFalse(namespace["_AUDIT_RUN_LOCK"].locked())

    async def test_files_job_and_audit_share_one_executor_guard(self):
        release = threading.Event()
        started = threading.Event()

        def slow_scan(path):
            started.set()
            release.wait(3.0)
            return "scan complete"

        executor = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(executor.shutdown, wait=True)
        self.addCleanup(release.set)
        runner, namespace = _load_runner(executor, lambda path: _Report(file=str(path)))
        tracked_job = namespace["_run_tracked_audit_job"]

        job = asyncio.create_task(
            tracked_job(
                "files", slow_scan, Path("project-root"),
                timeout=0.1,
            )
        )
        self.assertTrue(await asyncio.to_thread(started.wait, 1.0))
        with self.assertRaises(asyncio.TimeoutError):
            await job

        self.assertTrue(namespace["_AUDIT_RUN_LOCK"].locked())
        with self.assertRaises(namespace["_AuditBusyError"]):
            await runner([Path("audit.py")], timeout=0.1)

        release.set()
        await _wait_until_idle(namespace)
        self.assertFalse(namespace["_AUDIT_RUN_LOCK"].locked())

    def test_cmd_files_uses_shared_tracked_executor(self):
        source = (ROOT / "handlers_analytics.py").read_text(
            encoding="utf-8"
        )
        module = ast.parse(source)
        method = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "cmd_files"
        )
        calls = {
            child.func.id
            for child in ast.walk(method)
            if isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
        }
        self.assertIn("_run_tracked_audit_job", calls)
        self.assertNotIn("run_in_executor", calls)



    async def test_executor_initialization_failure_releases_run_lock(self):
        def fail_both_executor_paths():
            raise RuntimeError("both executor constructors failed")

        runner, namespace = _load_runner(None, lambda path: _Report(file=str(path)))
        namespace["_get_audit_executor"] = fail_both_executor_paths

        with self.assertRaisesRegex(RuntimeError, "both executor constructors failed"):
            await runner([Path("one.py")], timeout=0.1, overall_timeout=0.2)

        self.assertFalse(namespace["_AUDIT_RUN_LOCK"].locked())
        self.assertFalse(namespace["_AUDIT_ACTIVE_FUTURES"])
        self.assertFalse(namespace["_AUDIT_RUN_ACTIVE"])

    async def test_normal_run_returns_all_reports_and_releases_lock(self):
        executor = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(executor.shutdown, wait=True)
        runner, namespace = _load_runner(
            executor, lambda path: _Report(file=str(path))
        )

        files = [Path(f"ok-{index}.py") for index in range(5)]
        reports = await runner(files, timeout=1.0, overall_timeout=2.0)

        self.assertEqual([report.file for report in reports], [
            str(path) for path in files
        ])
        self.assertTrue(all(report.parse_error is None for report in reports))
        self.assertFalse(namespace["_AUDIT_RUN_LOCK"].locked())
        self.assertFalse(namespace["_AUDIT_ACTIVE_FUTURES"])

    async def test_cancellation_keeps_executor_busy_until_worker_finishes(self):
        release = threading.Event()
        started = threading.Event()

        def slow_audit(path):
            started.set()
            release.wait(3.0)
            return _Report(file=str(path))

        executor = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(release.set)
        self.addCleanup(executor.shutdown, wait=True)
        runner, namespace = _load_runner(executor, slow_audit)

        task = asyncio.create_task(
            runner([Path("slow.py")], timeout=10.0, overall_timeout=10.0)
        )
        self.assertTrue(await asyncio.to_thread(started.wait, 1.0))
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertTrue(namespace["_AUDIT_RUN_LOCK"].locked())
        with self.assertRaises(namespace["_AuditBusyError"]):
            await runner([Path("next.py")], timeout=1.0)

        release.set()
        await _wait_until_idle(namespace)
        self.assertFalse(namespace["_AUDIT_RUN_LOCK"].locked())

    async def test_overall_timeout_reports_unscanned_files_and_keeps_lock(self):
        release = threading.Event()
        started = threading.Event()

        def slow_audit(path):
            started.set()
            release.wait(3.0)
            return _Report(file=str(path))

        executor = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(release.set)
        self.addCleanup(executor.shutdown, wait=True)
        runner, namespace = _load_runner(executor, slow_audit)

        reports = await runner(
            [Path("one.py"), Path("two.py"), Path("three.py")],
            timeout=10.0,
            overall_timeout=0.05,
        )

        self.assertTrue(await asyncio.to_thread(started.wait, 1.0))
        self.assertEqual(len(reports), 3)
        self.assertTrue(any(
            "انتهاء المهلة الإجمالية" in (report.parse_error or "")
            for report in reports
        ))
        self.assertTrue(all(
            report.scan_status == "timeout"
            for report in reports if report.parse_error
        ))
        self.assertTrue(namespace["_AUDIT_RUN_LOCK"].locked())

        release.set()
        await _wait_until_idle(namespace)
        self.assertFalse(namespace["_AUDIT_RUN_LOCK"].locked())



class CriticalAuditCompletenessRegressionTests(unittest.TestCase):
    """An incomplete scan must never be presented as a clean security result."""

    @staticmethod
    def _load_formatter():
        import html
        import re
        from types import SimpleNamespace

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
        return namespace["_format_critical_audit_result"], SimpleNamespace

    def test_incomplete_scan_never_reports_clean_project(self):
        formatter, SimpleNamespace = self._load_formatter()
        reports = [
            SimpleNamespace(file="one.py", parse_error=None, findings=[]),
            SimpleNamespace(file="two.py", parse_error="timeout", findings=[]),
        ]

        result = formatter(reports)

        self.assertIn("الفحص غير مكتمل", result)
        self.assertIn("1 من 2", result)
        self.assertNotIn("لا توجد مشاكل CRITICAL/HIGH", result)

    def test_complete_scan_can_report_no_critical_or_high_findings(self):
        formatter, SimpleNamespace = self._load_formatter()
        reports = [
            SimpleNamespace(file="one.py", parse_error=None, findings=[]),
            SimpleNamespace(file="two.py", parse_error=None, findings=[]),
        ]

        result = formatter(reports)

        self.assertIn("لا توجد مشاكل CRITICAL/HIGH", result)
        self.assertNotIn("الفحص غير مكتمل", result)

    def test_findings_remain_visible_when_coverage_is_incomplete(self):
        formatter, SimpleNamespace = self._load_formatter()
        finding = SimpleNamespace(
            severity="HIGH", line=12, rule_id="SEC-TEST",
            message="unsafe permission check",
        )
        reports = [
            SimpleNamespace(
                file="handlers.py", parse_error=None, findings=[finding]
            ),
            SimpleNamespace(file="slow.py", parse_error="timeout", findings=[]),
        ]

        result = formatter(reports)

        self.assertIn("الفحص غير مكتمل", result)
        self.assertIn("SEC-TEST", result)
        self.assertIn("unsafe permission check", result)

    def test_empty_file_collection_is_not_reported_as_clean(self):
        formatter, _ = self._load_formatter()

        result = formatter([])

        self.assertIn("لم يتم فحص أي ملف", result)
        self.assertNotIn("لا توجد مشاكل CRITICAL/HIGH", result)

    def test_critical_command_uses_completeness_formatter(self):
        source = (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        command = next(
            node for node in module.body
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "cmd_audit_critical"
        )
        calls = {
            node.func.id
            for node in ast.walk(command)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
        }

        self.assertIn("_format_critical_audit_result", calls)


    def test_syntax_error_is_analyzed_not_counted_as_incomplete(self):
        formatter, SimpleNamespace = self._load_formatter()
        syntax_finding = SimpleNamespace(
            severity="CRITICAL", line=27, rule_id="SYNTAX_ERROR",
            message="invalid syntax",
        )
        reports = [
            SimpleNamespace(
                file="broken.py",
                parse_error="SyntaxError at line 27",
                findings=[syntax_finding],
            )
        ]

        result = formatter(reports)

        self.assertIn("مشاكل CRITICAL/HIGH فقط", result)
        self.assertIn("SYNTAX_ERROR", result)
        self.assertIn("invalid syntax", result)
        self.assertNotIn("الفحص غير مكتمل", result)
        self.assertIn("فُحص 1 من 1 ملف مكتشف", result)




class AuditSummaryAccuracyRegressionTests(unittest.TestCase):
    @staticmethod
    def _load_helpers():
        import html
        import re
        from types import SimpleNamespace

        source = (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        selected = [
            node for node in module.body
            if isinstance(node, ast.FunctionDef)
            and node.name in {"_audit_summary_html", "_audit_to_markdown", "_audit_check_declared_fixes"}
        ]
        namespace = {
            "List": List,
            "Tuple": tuple,
            "datetime": __import__("datetime").datetime,
            "Optional": Optional,
            "Path": Path,
            "_html_mod": html,
            "_re_mod": re,
            "_SEVERITY_ORDER": {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4},
            "_SEVERITY_ICONS": {"CRITICAL": "🔴", "HIGH": "🟠", "MEDIUM": "🟡", "LOW": "🔵", "INFO": "⚪"},
            "_DECLARED_FIXES_V5713": {"TEST-FIX": [r"FIX_MARKER"]},
            "_AuditReport": SimpleNamespace,
            "TimeUtils": SimpleNamespace(mecca_iso=lambda: "2027-01-02T00:00:00"),
        }
        isolated = ast.Module(body=selected, type_ignores=[])
        ast.fix_missing_locations(isolated)
        exec(compile(isolated, "handlers_analytics.py", "exec"), namespace)
        return namespace, SimpleNamespace

    def test_timeout_is_not_misreported_as_syntax_error(self):
        namespace, Report = self._load_helpers()
        report = Report(
            file="handlers_command.py", scan_status="timeout",
            parse_error="overall timeout", total_lines=0, findings=[],
            fixes_found=[], fixes_missing=[], fixes_checked=False,
        )
        result = namespace["_audit_summary_html"]([report])
        self.assertIn("لم يكتمل فحصها", result)
        self.assertIn("فحص غير مكتمل", result)
        self.assertNotIn("أخطاء صياغة Python المؤكدة", result)
        self.assertIn("الفحص غير مكتمل", result)

    def test_actual_syntax_error_is_separated_from_timeout(self):
        namespace, Report = self._load_helpers()
        finding = Report(severity="CRITICAL", line=7, rule_id="SYNTAX_ERROR", message="invalid syntax")
        report = Report(
            file="broken.py", scan_status="syntax_error",
            parse_error="SyntaxError at line 7", total_lines=9,
            findings=[finding], fixes_found=[], fixes_missing=[], fixes_checked=False,
        )
        result = namespace["_audit_summary_html"]([report])
        self.assertIn("أخطاء صياغة مؤكدة: <b>1</b>", result)
        self.assertIn("أخطاء صياغة Python المؤكدة:", result)
        self.assertIn("SyntaxError at line 7", result)
        self.assertNotIn("لم يكتمل فحصها: <b>1</b>", result)

    def test_syntax_error_is_included_in_critical_highlights(self):
        namespace, Report = self._load_helpers()
        finding = Report(
            severity="CRITICAL", line=7, rule_id="SYNTAX_ERROR",
            message="invalid syntax",
        )
        report = Report(
            file="broken.py", scan_status="syntax_error",
            parse_error="SyntaxError at line 7", total_lines=9,
            findings=[finding], fixes_found=[], fixes_missing=[],
            fixes_checked=False,
        )
        result = namespace["_audit_summary_html"]([report])
        self.assertIn("broken.py", result)
        self.assertIn("(1 CRITICAL)", result)
        self.assertNotIn("لا توجد مشاكل CRITICAL في الملفات المفحوصة", result)

    def test_declared_fixes_are_only_checked_in_bot_py(self):
        namespace, Report = self._load_helpers()
        other = Report(fixes_found=[], fixes_missing=[], fixes_checked=False)
        namespace["_audit_check_declared_fixes"](Path("handlers_command.py"), "no marker", other)
        self.assertEqual(other.fixes_found, [])
        self.assertEqual(other.fixes_missing, [])
        self.assertFalse(other.fixes_checked)

        bot = Report(fixes_found=[], fixes_missing=[], fixes_checked=False)
        namespace["_audit_check_declared_fixes"](Path("bot.py"), "FIX_MARKER", bot)
        self.assertEqual(bot.fixes_found, ["TEST-FIX"])
        self.assertEqual(bot.fixes_missing, [])
        self.assertTrue(bot.fixes_checked)

    def test_summary_does_not_count_marker_absence_in_unrelated_files(self):
        namespace, Report = self._load_helpers()
        unrelated = Report(
            file="handlers_command.py", scan_status="scanned", parse_error=None, total_lines=10,
            findings=[], fixes_found=[], fixes_missing=["not evaluated"],
            fixes_checked=False,
        )
        bot = Report(
            file="bot.py", scan_status="scanned", parse_error=None, total_lines=20,
            findings=[], fixes_found=["FIX-1"], fixes_missing=["FIX-2"],
            fixes_checked=True,
        )
        result = namespace["_audit_summary_html"]([unrelated, bot])
        self.assertIn("علامات الإصلاح داخل bot.py فقط: ✅1 | ❌1", result)
        self.assertNotIn("❌2", result)


    def test_syntax_error_alone_does_not_mark_scan_incomplete(self):
        namespace, Report = self._load_helpers()
        finding = Report(
            severity="CRITICAL", line=3, rule_id="SYNTAX_ERROR",
            message="invalid syntax",
        )
        report = Report(
            file="broken.py", scan_status="syntax_error",
            parse_error="SyntaxError at line 3", total_lines=5,
            findings=[finding], fixes_found=[], fixes_missing=[],
            fixes_checked=False,
        )
        result = namespace["_audit_summary_html"]([report])
        self.assertIn("أخطاء صياغة مؤكدة: <b>1</b>", result)
        self.assertNotIn("الفحص غير مكتمل؛ لا يمكن اعتبار التقرير إثباتاً", result)
        self.assertNotIn("⏳ لم يكتمل فحصها: <b>1</b>", result)

    def test_discovery_failure_is_visible_in_html_and_markdown(self):
        namespace, Report = self._load_helpers()
        report = Report(
            file="first.py", scan_status="scanned", parse_error=None,
            total_lines=10, code_lines=8, comment_lines=1, blank_lines=1,
            file_size_bytes=100, declared_version=None, findings=[],
            fixes_found=[], fixes_missing=[], fixes_checked=False,
            coverage_total=1, coverage_omitted=0,
            coverage_discovery_error="PermissionError: directory denied",
        )
        html_result = namespace["_audit_summary_html"]([report])
        markdown_result = namespace["_audit_to_markdown"]([report])
        for result in (html_result, markdown_result):
            self.assertIn("تعذّر إكمال", result)
            self.assertIn("PermissionError", result)
            self.assertIn("الفحص غير مكتمل", result)


class AuditFileCapCoverageTests(unittest.TestCase):
    @staticmethod
    def _load_collectors():
        source = (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        selected = [
            node for node in module.body
            if isinstance(node, ast.ClassDef) and node.name == "_AuditFileList"
            or isinstance(node, ast.FunctionDef)
            and node.name in {"_audit_collect_files_sync", "_cmd_files_scan_sync"}
        ]
        namespace = {
            "Path": Path,
            "List": List,
            "Tuple": tuple,
            "Optional": Optional,
            "Dict": dict,
            "Any": object,
            "_EXCLUDED_DIRS": frozenset({
                ".git", "__pycache__", "venv", ".venv", "env", ".env",
                "node_modules", "tests", "test", ".pytest_cache",
                ".mypy_cache", ".tox", "build", "dist", ".eggs",
                "site-packages", ".idea", ".vscode", ".vscode-test",
                "migrations",
            }),
            "_SKIP_FILENAMES": frozenset({"setup.py", "conftest.py", "__init__.py"}),
            "_MAX_AUDIT_FILES": 2,
            "_MAX_FILES_SCAN": 2,
            "_audit_extract_version": lambda content: None,
            "logger": logging.getLogger(__name__),
            "__file__": str(ROOT / "handlers_analytics.py"),
        }
        isolated = ast.Module(body=selected, type_ignores=[])
        ast.fix_missing_locations(isolated)
        exec(compile(isolated, "handlers_analytics.py", "exec"), namespace)
        return namespace

    def test_audit_collector_reports_exact_coverage_at_limit_boundaries(self):
        namespace = self._load_collectors()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for count, expected_omitted in ((1, 0), (2, 0), (3, 1)):
                case = root / str(count)
                case.mkdir()
                for index in range(count):
                    (case / f"module_{index}.py").write_text("# test", encoding="utf-8")
                files = namespace["_audit_collect_files_sync"](case)
                self.assertEqual(len(files), min(count, 2))
                self.assertEqual(files.total_found, count)
                self.assertEqual(files.truncated_count, expected_omitted)
                self.assertEqual(files.truncated, expected_omitted > 0)

    def test_files_command_scanner_reports_exact_coverage_at_limit_boundaries(self):
        namespace = self._load_collectors()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for count, expected_omitted in ((1, 0), (2, 0), (3, 1)):
                case = root / str(count)
                case.mkdir()
                for index in range(count):
                    (case / f"module_{index}.py").write_text("# test", encoding="utf-8")
                loaded, no_version, failed, scanned, discovered, discovery_error = (
                    namespace["_cmd_files_scan_sync"](case)
                )
                self.assertIsNone(discovery_error)
                self.assertEqual(scanned, min(count, 2))
                self.assertEqual(discovered, count)
                self.assertEqual(scanned + expected_omitted, discovered)
                self.assertEqual(len(loaded) + len(no_version) + len(failed), scanned)

    def test_both_collectors_keep_only_alphabetically_first_files(self):
        namespace = self._load_collectors()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            candidates = []
            for name in ("zeta.py", "mu.py", "alpha.py", "beta.py", "gamma.py"):
                candidate = root / name
                candidate.write_text("# test", encoding="utf-8")
                candidates.append(candidate)

            # Simulate an unfavourable filesystem traversal order.
            def reversed_rglob(_path, _pattern):
                return iter(reversed(candidates))

            with patch.object(Path, "rglob", reversed_rglob):
                audit_files = namespace["_audit_collect_files_sync"](root)
                self.assertEqual(
                    [path.name for path in audit_files],
                    ["alpha.py", "beta.py"],
                )
                self.assertEqual(audit_files.total_found, len(candidates))
                self.assertLessEqual(len(audit_files), namespace["_MAX_AUDIT_FILES"])

                loaded, no_version, failed, scanned, discovered, discovery_error = (
                    namespace["_cmd_files_scan_sync"](root)
                )
                self.assertEqual(
                    [item["name"] for item in no_version],
                    ["alpha.py", "beta.py"],
                )
                self.assertEqual(scanned, namespace["_MAX_FILES_SCAN"])
                self.assertEqual(discovered, len(candidates))
                self.assertIsNone(discovery_error)
                self.assertLessEqual(scanned, namespace["_MAX_FILES_SCAN"])

    def test_both_collectors_report_partial_discovery_on_iteration_error(self):
        namespace = self._load_collectors()
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "first.py"
            first.write_text("# partial", encoding="utf-8")

            def failing_rglob(_path, _pattern):
                yield first
                raise PermissionError("directory denied")

            with patch.object(Path, "rglob", failing_rglob):
                audit_files = namespace["_audit_collect_files_sync"](root)
                self.assertEqual(len(audit_files), 1)
                self.assertEqual(audit_files.total_found, 1)
                self.assertFalse(audit_files.discovery_complete)
                self.assertIn("PermissionError", audit_files.discovery_error)
                self.assertEqual(audit_files.truncated_count, 0)

                loaded, no_version, failed, scanned, discovered, discovery_error = (
                    namespace["_cmd_files_scan_sync"](root)
                )
                self.assertEqual(scanned, 1)
                self.assertEqual(discovered, 1)
                self.assertIn("PermissionError", discovery_error)
                self.assertEqual(len(loaded) + len(no_version) + len(failed), 1)

    def test_discovery_error_prevents_clean_critical_audit_result(self):
        namespace = self._load_collectors()
        source = (ROOT / "handlers_analytics.py").read_text(encoding="utf-8")
        module = ast.parse(source)
        critical_fn = next(
            node for node in module.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_format_critical_audit_result"
        )
        critical_ns = {
            "List": List,
            "Path": Path,
            "_html_mod": __import__("html"),
            "_AuditReport": _Report,
            "_SEVERITY_ICONS": {"CRITICAL": "🔴", "HIGH": "🟠"},
        }
        exec(compile(ast.Module(body=[critical_fn], type_ignores=[]),
                     "handlers_analytics.py", "exec"), critical_ns)
        report = _Report(
            file="first.py", scan_status="scanned", parse_error=None,
            findings=[], coverage_total=1, coverage_omitted=0,
            coverage_discovery_error="PermissionError: directory denied",
        )
        result = critical_ns["_format_critical_audit_result"]([report])
        self.assertIn("الفحص غير مكتمل", result)
        self.assertIn("تعذّر إكمال اكتشاف الملفات", result)
        self.assertNotIn("لا توجد مشاكل CRITICAL/HIGH", result)



if __name__ == "__main__":
    unittest.main()
