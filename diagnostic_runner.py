"""Shared single-flight runner for expensive read-only DB diagnostics."""

import asyncio
import logging

logger = logging.getLogger(__name__)

_DIAGNOSTIC_LOCK = asyncio.Lock()
_ACTIVE_DIAGNOSTIC_TASK = None
_ACTIVE_DIAGNOSTIC_CHILD_TASKS = set()


class DiagnosticBusyError(RuntimeError):
    """Raised when a previous diagnostic or its worker is still draining."""


def _release_if_idle():
    if (
        _ACTIVE_DIAGNOSTIC_TASK is None
        and not _ACTIVE_DIAGNOSTIC_CHILD_TASKS
        and _DIAGNOSTIC_LOCK.locked()
    ):
        _DIAGNOSTIC_LOCK.release()


def _track_child_task(task):
    """Keep the shared lock while thread-backed work outlives its awaiter."""
    _ACTIVE_DIAGNOSTIC_CHILD_TASKS.add(task)

    def _finished(done):
        _ACTIVE_DIAGNOSTIC_CHILD_TASKS.discard(done)
        try:
            done.exception()
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("DB-DIAGNOSTIC-CHILD-ERROR")
        _release_if_idle()

    task.add_done_callback(_finished)
    return task


async def run_diagnostic_thread(func, *args, timeout=None, name=None):
    """Run a blocking diagnostic operation without losing track on timeout.

    asyncio cannot stop a running thread. Shielding the worker Future and
    retaining it in the shared registry prevents a timed-out thread from
    overlapping a later diagnostic.
    """
    task = _track_child_task(
        asyncio.create_task(asyncio.to_thread(func, *args),
                            name=name or "db-diagnostic-thread")
    )
    if timeout is None:
        return await asyncio.shield(task)
    return await asyncio.wait_for(asyncio.shield(task), timeout=max(0.1, float(timeout)))


async def run_bounded_diagnostic(name, coro_factory, timeout=20.0):
    """Return on deadline while retaining the lock until all work exits."""
    global _ACTIVE_DIAGNOSTIC_TASK

    if (
        _DIAGNOSTIC_LOCK.locked()
        or _ACTIVE_DIAGNOSTIC_TASK is not None
        or _ACTIVE_DIAGNOSTIC_CHILD_TASKS
    ):
        raise DiagnosticBusyError("another database diagnostic is still running")

    await _DIAGNOSTIC_LOCK.acquire()
    try:
        task = asyncio.create_task(coro_factory(), name=f"db-diagnostic-{name}")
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
        _release_if_idle()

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
        # Do not cancel: nested thread-backed operations cannot be stopped.
        raise
    except asyncio.CancelledError:
        # The caller stops waiting; the diagnostic continues under the lock.
        raise
