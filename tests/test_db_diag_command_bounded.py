"""Regression tests for bounded and single-flight /db_diag execution."""

import ast
import asyncio
import logging
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def _load_db_diag(namespace):
    source = (ROOT / "handlers/handlers_command.py").read_text(
        encoding="utf-8"
    )
    module = ast.parse(source)
    owner = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "CommandHandlers"
    )
    method = next(
        node for node in owner.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "db_diag"
    )
    method.decorator_list = []
    isolated = ast.Module(body=[method], type_ignores=[])
    ast.fix_missing_locations(isolated)
    exec(compile(isolated, "handlers/handlers_command.py", "exec"), namespace)
    return namespace["db_diag"]


def _namespace(timeout=0.1):
    return {
        "asyncio": asyncio,
        "Update": type("Update", (), {}),
        "ContextTypes": SimpleNamespace(DEFAULT_TYPE=object),
        "CONFIG": SimpleNamespace(is_developer=lambda user_id: True),
        "_resolve_target_id": lambda update, context, prefer_chat: 9001,
        "_safe_edit_or_send": AsyncMock(return_value=True),
        "_safe_send_message": AsyncMock(),
        "_send_long_report": AsyncMock(return_value=1),
        "TELEGRAM_MESSAGE_LIMIT": 4096,
        "DB_DIAG_SPLIT_DELAY": 0,
        "_DB_DIAG_TIMEOUT_SEC": timeout,
        "_DB_DIAG_LOCK": asyncio.Lock(),
        "logger": logging.getLogger(__name__),
        "escape": lambda value: value,
    }


class DBCommandBoundedDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def _update_context(self):
        update = SimpleNamespace(
            effective_user=SimpleNamespace(id=7001)
        )
        context = SimpleNamespace(bot=object())
        return update, context

    async def test_db_diag_uses_lightweight_probe_mode(self):
        namespace = _namespace()
        handler = _load_db_diag(namespace)
        diagnostic_module = types.ModuleType("db_diagnostics")
        diagnostic_module.diagnose_db_split = AsyncMock(
            return_value=["section one", "section two"]
        )
        update, context = self._update_context()

        with patch.dict(sys.modules, {"db_diagnostics": diagnostic_module}):
            await handler(update, context)

        diagnostic_module.diagnose_db_split.assert_awaited_once_with(
            include_probes=False
        )
        namespace["_send_long_report"].assert_awaited_once()

    async def test_db_diag_returns_timeout_instead_of_running_heavy_fallback(self):
        namespace = _namespace(timeout=0.01)
        handler = _load_db_diag(namespace)
        diagnostic_module = types.ModuleType("db_diagnostics")

        async def slow_diagnostic(*, include_probes=True):
            await asyncio.sleep(1)
            return ["late report"]

        diagnostic_module.diagnose_db_split = slow_diagnostic
        diagnostic_module.diagnose_db = AsyncMock(return_value="fallback")
        update, context = self._update_context()

        with patch.dict(sys.modules, {"db_diagnostics": diagnostic_module}):
            await handler(update, context)

        diagnostic_module.diagnose_db.assert_not_awaited()
        namespace["_safe_send_message"].assert_awaited_once()
        message = namespace["_safe_send_message"].await_args.args[2]
        self.assertIn("انتهت مهلة التشخيص", message)

    async def test_operational_failure_does_not_trigger_second_full_diagnostic(self):
        namespace = _namespace()
        handler = _load_db_diag(namespace)
        diagnostic_module = types.ModuleType("db_diagnostics")
        diagnostic_module.diagnose_db_split = AsyncMock(
            side_effect=RuntimeError("database unavailable")
        )
        diagnostic_module.diagnose_db = AsyncMock(return_value="fallback")
        update, context = self._update_context()

        with patch.dict(sys.modules, {"db_diagnostics": diagnostic_module}):
            await handler(update, context)

        diagnostic_module.diagnose_db_split.assert_awaited_once_with(
            include_probes=False
        )
        diagnostic_module.diagnose_db.assert_not_awaited()
        namespace["_safe_send_message"].assert_awaited_once()
        message = namespace["_safe_send_message"].await_args.args[2]
        self.assertIn("فشل التشخيص", message)

    async def test_second_db_diag_is_rejected_while_first_is_running(self):
        namespace = _namespace()
        await namespace["_DB_DIAG_LOCK"].acquire()
        handler = _load_db_diag(namespace)
        diagnostic_module = types.ModuleType("db_diagnostics")
        diagnostic_module.diagnose_db_split = AsyncMock(return_value=["report"])
        update, context = self._update_context()

        try:
            with patch.dict(sys.modules, {"db_diagnostics": diagnostic_module}):
                await handler(update, context)
        finally:
            namespace["_DB_DIAG_LOCK"].release()

        diagnostic_module.diagnose_db_split.assert_not_awaited()
        namespace["_safe_send_message"].assert_awaited_once()
        message = namespace["_safe_send_message"].await_args.args[2]
        self.assertIn("قيد التنفيذ", message)


if __name__ == "__main__":
    unittest.main()
