"""Regression tests for plan-bound destructive maintenance confirmation."""

import ast
import asyncio
import hashlib
import json
import logging
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, Mock


ROOT = Path(__file__).resolve().parents[1]


def _load_function(path, function_name, namespace):
    source = (ROOT / path).read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == function_name
    )
    function.decorator_list = []
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, path, "exec"), namespace)
    return namespace[function_name]


def _load_sync_function(path, function_name, namespace):
    source = (ROOT / path).read_text(encoding="utf-8")
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef)
        and node.name == function_name
    )
    function.decorator_list = []
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, path, "exec"), namespace)
    return namespace[function_name]


def _load_fingerprint():
    source = (ROOT / "db_maintenance_commands.py").read_text(
        encoding="utf-8"
    )
    module = ast.parse(source)
    function = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_maintenance_plan_fingerprint"
    )
    namespace = {
        "Dict": Dict,
        "Any": Any,
        "json": json,
        "hashlib": hashlib,
    }
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "db_maintenance_commands.py", "exec"), namespace)
    return namespace["_maintenance_plan_fingerprint"]


def _preview():
    return {
        "db_type": "POSTGRES",
        "vacuum_scope": "tables",
        "total_deletions": 4,
        "has_errors": False,
        "protected_tables": ["users"],
        "vacuum_tables": ["posts", "users"],
        "plan": [
            {
                "name": "posts",
                "column": "created_at",
                "days": 30,
                "max_mb": 10,
                "size_display": "20 MB",
                "over_limit": True,
                "count": 4,
                "error": None,
                "skip_reason": None,
            },
            {
                "name": "comments",
                "column": "created_at",
                "days": 30,
                "max_mb": 10,
                "size_display": "1 MB",
                "over_limit": False,
                "count": 0,
                "error": None,
                "skip_reason": "within_limit",
            },
        ],
    }


class MaintenanceFingerprintTests(unittest.TestCase):
    def test_fingerprint_is_stable_when_unordered_vacuum_list_changes_order(self):
        fingerprint = _load_fingerprint()
        first = _preview()
        second = _preview()
        second["vacuum_tables"] = list(reversed(second["vacuum_tables"]))

        self.assertEqual(fingerprint(first), fingerprint(second))

    def test_fingerprint_changes_when_destructive_plan_changes(self):
        fingerprint = _load_fingerprint()
        first = _preview()
        second = _preview()
        second["plan"][0]["count"] = 5
        second["total_deletions"] = 5

        self.assertNotEqual(fingerprint(first), fingerprint(second))

    def test_fingerprint_changes_when_vacuum_scope_changes(self):
        fingerprint = _load_fingerprint()
        first = _preview()
        second = _preview()
        second["vacuum_scope"] = "database"

        self.assertNotEqual(fingerprint(first), fingerprint(second))


class NonPostgresMaintenancePreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_preview_includes_expired_row_counts_for_non_postgres(self):
        class FakeDB:
            async def fetchone(self, sql):
                if "FROM posts " in sql:
                    return {"cnt": 2}
                return {"cnt": 0}

        namespace = {
            "Dict": Dict,
            "Any": Any,
            "asyncio": asyncio,
            "logger": logging.getLogger(__name__),
            "_get_db": lambda: FakeDB(),
            "_get_db_type": lambda: "SQLITE",
            "_is_postgres": lambda: False,
            "_CLEANUP_POLICY": {
                "posts": {
                    "protected": False, "date_column": "created_at",
                    "retention": 30, "max_mb": 10,
                },
                "comments": {
                    "protected": False, "date_column": "created_at",
                    "retention": 30, "max_mb": 10,
                },
            },
            "_build_cleanup_where": lambda *args: "created_at < cutoff",
            "_validate_col": lambda name: name,
            "_get_all_table_names": AsyncMock(
                return_value=["posts", "comments"]
            ),
        }
        preview = _load_function(
            "db_diagnostics.py", "preview_maintenance", namespace
        )
        result = await preview()

        self.assertEqual(result["total_deletions"], 2)
        self.assertFalse(result["has_errors"])
        self.assertEqual(
            [item["name"] for item in result["plan"]],
            ["posts", "comments"],
        )
        self.assertTrue(result["plan"][0]["over_limit"])
        self.assertEqual(result["plan"][0]["count"], 2)
        self.assertFalse(result["plan"][1]["over_limit"])
        self.assertEqual(result["plan"][1]["count"], 0)
        self.assertEqual(result["vacuum_scope"], "database")


class PostgresSizePreviewFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_size_query_failure_marks_preview_incomplete(self):
        class FakeDB:
            async def fetchall(self, sql, params=()):
                raise RuntimeError("size metadata unavailable")

        namespace = {
            "Dict": Dict,
            "Any": Any,
            "logger": logging.getLogger(__name__),
            "_get_db": lambda: FakeDB(),
            "_get_db_type": lambda: "POSTGRES",
            "_is_postgres": lambda: True,
            "_CLEANUP_POLICY": {
                "posts": {
                    "protected": False, "date_column": "created_at",
                    "retention": 30, "max_mb": 10,
                },
            },
            "_SQL_TABLE_TOTAL_SIZE": "size-query",
            "_fmt_bytes": lambda value: str(value),
            "_get_all_table_names": AsyncMock(return_value=["posts"]),
        }
        preview = _load_function(
            "db_diagnostics.py", "preview_maintenance", namespace
        )
        result = await preview()

        self.assertTrue(result["has_errors"])
        self.assertIn("size metadata unavailable", result["size_error"])
        self.assertEqual(result["plan"][0]["skip_reason"], "within_limit")

        preview_has_errors = _load_sync_function(
            "db_maintenance_commands.py", "_preview_has_errors", {}
        )
        self.assertTrue(preview_has_errors(result))


class MaintenanceAllowedTablesTests(unittest.IsolatedAsyncioTestCase):
    async def test_run_maintenance_only_deletes_confirmed_tables(self):
        executed = []

        class FakeDB:
            async def fetchall(self, sql, params=()):
                return [
                    {"table_name": "posts", "total_bytes": 2048 * 1024},
                    {"table_name": "comments", "total_bytes": 2048 * 1024},
                ]

            async def fetchone(self, sql):
                return {"cnt": 4}

            async def execute(self, sql):
                executed.append(sql)
                return 4

        policy = {
            "posts": {
                "protected": False, "date_column": "created_at",
                "retention": 30, "max_mb": 1,
            },
            "comments": {
                "protected": False, "date_column": "created_at",
                "retention": 30, "max_mb": 1,
            },
        }
        namespace = {
            "Dict": Dict,
            "Any": Any,
            "List": List,
            "Optional": Optional,
            "asyncio": asyncio,
            "time": time,
            "logger": logging.getLogger(__name__),
            "_get_db": lambda: FakeDB(),
            "_get_db_type": lambda: "POSTGRES",
            "_CLEANUP_POLICY": policy,
            "_SQL_TABLE_TOTAL_SIZE": "size-query",
            "_is_postgres": lambda: True,
            "_build_cleanup_where": lambda *args: "created_at < cutoff",
            "_validate_col": lambda name: name,
            "_fmt_bytes": lambda value: str(value),
            "_get_all_table_names": AsyncMock(return_value=[]),
            "_invalidate_cache": Mock(),
        }
        run_maintenance = _load_function(
            "db_diagnostics.py", "run_maintenance", namespace
        )

        result = await run_maintenance(allowed_tables=["posts"], expected_counts={"posts": 4})

        self.assertEqual(len(executed), 1)
        self.assertIn("WITH candidates", executed[0])
        self.assertIn("LIMIT 4", executed[0])
        self.assertEqual(result["deletions"], {"posts": 4})
        self.assertIn(
            {"name": "comments", "reason": "not_in_confirmed_plan"},
            result["skipped"],
        )


class MaintenanceConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def _namespace(self, preview, run_maintenance):
        fingerprint = _load_fingerprint()

        async def safe_send(*args, **kwargs):
            return None

        status_message = SimpleNamespace(edit_text=AsyncMock())
        message = SimpleNamespace(reply_text=AsyncMock(return_value=status_message))
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=9001),
            message=message,
        )
        context = SimpleNamespace(
            args=["confirm"],
            user_data={
                "_maint_pending": {
                    "user_id": 9001,
                    "created_at": time.monotonic(),
                    "preview": _preview(),
                    "fingerprint": fingerprint(_preview()),
                }
            },
            bot=object(),
        )
        namespace = {
            "Update": object,
            "ContextTypes": SimpleNamespace(DEFAULT_TYPE=object),
            "_is_authorized": lambda user_id: True,
            "_cleanup_stale_pending": Mock(),
            "_CONFIRMATION_TIMEOUT_SEC": 300,
            "_MANUAL_MAINTENANCE_LOCK": asyncio.Lock(),
            "_preview_has_errors": lambda value: bool(value.get("has_errors")),
            "_maintenance_plan_fingerprint": fingerprint,
            "preview_maintenance": AsyncMock(return_value=preview),
            "run_maintenance": run_maintenance,
            "format_maintenance_result": lambda result: "maintenance complete",
            "format_maintenance_preview": lambda value: "preview",
            "time": time,
            "logger": logging.getLogger(__name__),
            "_esc": lambda value: value,
            "DB": SimpleNamespace(get_dev_log_channel=AsyncMock(return_value=None)),
            "safe_send": safe_send,
        }
        handler = _load_function(
            "db_maintenance_commands.py",
            "db_maintenance_command",
            namespace,
        )
        return handler, update, context, namespace, status_message

    async def test_changed_preview_aborts_without_running_maintenance(self):
        fresh = _preview()
        fresh["plan"][0]["count"] = 9
        fresh["total_deletions"] = 9
        run = AsyncMock()
        handler, update, context, namespace, _ = self._namespace(fresh, run)

        await handler(update, context)

        run.assert_not_awaited()
        self.assertNotIn("_maint_pending", context.user_data)
        self.assertIn("تغيّرت خطة الصيانة", update.message.reply_text.await_args.args[0])

    async def test_overlapping_confirmation_is_rejected(self):
        fresh = _preview()
        run = AsyncMock()
        handler, update, context, namespace, _ = self._namespace(fresh, run)
        await namespace["_MANUAL_MAINTENANCE_LOCK"].acquire()

        try:
            await handler(update, context)
        finally:
            namespace["_MANUAL_MAINTENANCE_LOCK"].release()

        namespace["preview_maintenance"].assert_not_awaited()
        run.assert_not_awaited()
        self.assertIn(
            "قيد التنفيذ",
            update.message.reply_text.await_args.args[0],
        )

    async def test_matching_preview_passes_only_over_limit_tables(self):
        fresh = _preview()
        run = AsyncMock(return_value={"duration_sec": 0, "deletions": {}})
        handler, update, context, namespace, status_message = self._namespace(fresh, run)

        await handler(update, context)

        run.assert_awaited_once_with(
            allowed_tables=["posts"],
            expected_counts={"posts": 4},
            allowed_vacuum_tables=["posts", "users"],
            allow_sqlite_database_vacuum=False,
        )
        status_message.edit_text.assert_awaited_once()
        self.assertNotIn("_maint_pending", context.user_data)



class MaintenanceBoundedExecutionTests(unittest.IsolatedAsyncioTestCase):
    def _namespace(self, current_count, executed, db_type="POSTGRES"):
        class FakeDB:
            async def fetchall(self, sql, params=()):
                return [{"table_name": "posts", "total_bytes": 20 * 1024 * 1024}]

            async def fetchone(self, sql):
                if "COUNT(*)" in sql:
                    return {"cnt": current_count}
                return {"cnt": 0}

            async def execute(self, sql):
                executed.append(sql)
                return 5

        return {
            "Dict": Dict,
            "Any": Any,
            "List": List,
            "Optional": Optional,
            "asyncio": asyncio,
            "time": time,
            "logger": logging.getLogger(__name__),
            "_get_db": lambda: FakeDB(),
            "_get_db_type": lambda: db_type,
            "_CLEANUP_POLICY": {
                "posts": {
                    "protected": False, "date_column": "created_at",
                    "retention": 30, "max_mb": 1,
                },
                "comments": {
                    "protected": False, "date_column": "created_at",
                    "retention": 30, "max_mb": 1,
                },
            },
            "_SQL_TABLE_TOTAL_SIZE": "size-query",
            "_is_postgres": lambda: db_type == "POSTGRES",
            "_build_cleanup_where": lambda *args: "created_at < cutoff",
            "_validate_col": lambda name: name,
            "_fmt_bytes": lambda value: str(value),
            "_get_all_table_names": AsyncMock(return_value=["posts", "comments"]),
            "_invalidate_cache": Mock(),
        }

    async def test_changed_count_skips_delete_and_uses_only_confirmed_vacuum_tables(self):
        executed = []
        namespace = self._namespace(current_count=6, executed=executed)
        run = _load_function("db_diagnostics.py", "run_maintenance", namespace)

        result = await run(
            allowed_tables=["posts"],
            expected_counts={"posts": 5},
            allowed_vacuum_tables=["posts"],
        )

        self.assertFalse(any(sql.startswith("DELETE") or "DELETE FROM" in sql for sql in executed))
        self.assertIn(
            {"name": "posts", "reason": "plan_count_changed", "expected": 5, "actual": 6},
            result["skipped"],
        )
        self.assertEqual(executed, ['VACUUM ANALYZE "posts"'])

    async def test_mysql_and_sqlite_deletes_are_bounded(self):
        for db_type, expected_fragment in (
            ("MYSQL", "DELETE FROM posts WHERE created_at < cutoff LIMIT 5"),
            ("SQLITE", "DELETE FROM posts WHERE rowid IN"),
        ):
            with self.subTest(db_type=db_type):
                executed = []
                namespace = self._namespace(
                    current_count=5, executed=executed, db_type=db_type
                )
                run = _load_function(
                    "db_diagnostics.py", "run_maintenance", namespace
                )

                await run(
                    allowed_tables=["posts"],
                    expected_counts={"posts": 5},
                    allowed_vacuum_tables=["posts"],
                    allow_sqlite_database_vacuum=(db_type == "SQLITE"),
                )

                delete_sql = next(
                    sql for sql in executed if "DELETE FROM" in sql
                )
                self.assertIn(expected_fragment, delete_sql)
                if db_type == "SQLITE":
                    self.assertIn("LIMIT 5", delete_sql)
                    self.assertIn("VACUUM", executed)
                else:
                    self.assertIn("ANALYZE TABLE `posts`", executed)
                    self.assertIn("OPTIMIZE TABLE `posts`", executed)

    async def test_postgres_delete_is_atomically_bounded_to_confirmed_count(self):
        executed = []
        namespace = self._namespace(current_count=5, executed=executed)
        run = _load_function("db_diagnostics.py", "run_maintenance", namespace)

        await run(
            allowed_tables=["posts"],
            expected_counts={"posts": 5},
            allowed_vacuum_tables=["posts"],
        )

        delete_sql = next(sql for sql in executed if "DELETE FROM" in sql)
        self.assertIn("LIMIT 5", delete_sql)
        self.assertIn("ctid", delete_sql)
        self.assertEqual(
            [sql for sql in executed if "VACUUM ANALYZE" in sql],
            ['VACUUM ANALYZE "posts"'],
        )

    async def test_sqlite_database_vacuum_is_skipped_without_explicit_approval(self):
        executed = []
        namespace = self._namespace(
            current_count=5, executed=executed, db_type="SQLITE"
        )
        run = _load_function(
            "db_diagnostics.py", "run_maintenance", namespace
        )

        result = await run(
            allowed_tables=[],
            expected_counts={},
            allowed_vacuum_tables=["posts", "comments"],
        )

        self.assertNotIn("VACUUM", executed)
        self.assertEqual(result["vacuum"]["success"], 0)
        self.assertIn(
            "not explicitly confirmed",
            result["vacuum"]["details"][0][2],
        )

    async def test_sqlite_scoped_call_without_vacuum_list_fails_closed(self):
        executed = []
        namespace = self._namespace(
            current_count=5, executed=executed, db_type="SQLITE"
        )
        run = _load_function(
            "db_diagnostics.py", "run_maintenance", namespace
        )

        result = await run(allowed_tables=[], expected_counts={})

        self.assertNotIn("VACUUM", executed)
        self.assertEqual(result["vacuum"]["success"], 0)
        self.assertIn(
            "not explicitly confirmed",
            result["vacuum"]["details"][0][2],
        )


if __name__ == "__main__":
    unittest.main()
