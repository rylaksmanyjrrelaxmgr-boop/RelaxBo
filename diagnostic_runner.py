"""Shared single-flight runner for expensive read-only DB diagnostics."""

import asyncio
import logging

logger = logging.getLogger(__name__)

_DIAGNOSTIC_LOCK = asyncio.Lock()
_ACTIVE_DIAGNOSTIC_TASK = None


class DiagnosticBusyError(RuntimeError):
    """Raised when a previous diagnostic is still draining."""


async def run_bounded_diagnostic(name, coro_factory, timeout=20.0):
    """Return on deadline while retaining the global lock until work exits."""
    global _ACTIVE_DIAGNOSTIC_TASK

    if _DIAGNOSTIC_LOCK.locked() or _ACTIVE_DIAGNOSTIC_TASK is not None:
        raise DiagnosticBusyError("another database diagnostic is still running")

    await _DIAGNOSTIC_LOCK.acquire()
    try:
        task = asyncio.create_task(
            coro_factory(), name=f"db-diagnostic-{name}"
        )
    except BaseException:
        _DIAGNOSTIC_LOCK.release()
        raise

    _ACTIVE_DIAGNOSTIC_TASK = task

    def _finished(done):
        global _ACTIVE_DIAGNOSTIC_TASK
        try:
            error = done.exception()
            if error is not None:
                logger.warning(
                    "DB-DIAGNOSTIC-BACKGROUND-ERROR name=%s: %s",
                    name, error,
                    exc_info=(type(error), error, error.__traceback__),
                )
        except asyncio.CancelledError:
            pass
        if _ACTIVE_DIAGNOSTIC_TASK is done:
            _ACTIVE_DIAGNOSTIC_TASK = None
            if _DIAGNOSTIC_LOCK.locked():
                _DIAGNOSTIC_LOCK.release()

    task.add_done_callback(_finished)
    try:
        return await asyncio.wait_for(
            asyncio.shield(task), timeout=max(0.1, float(timeout))
        )
    except asyncio.TimeoutError:
        logger.warning(
            "DB-DIAGNOSTIC-TIMEOUT name=%s timeout=%.1fs "
            "task_retained_until_done=1",
            name, timeout,
        )
        task.cancel()
        raise
    except asyncio.CancelledError:
        task.cancel()
        raise
