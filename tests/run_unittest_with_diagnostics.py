"""Run unittest discovery with periodic thread dumps if process shutdown hangs.

The CI suite can print its final OK summary while Python remains alive.
This watchdog helps identify non-daemon threads or blocked worker tasks.
"""
import faulthandler
import sys
from pathlib import Path
from unittest import main

# Running this file puts tests/ at sys.path[0]. Restore the repository root
# so discovered tests can import application modules (database, utils, etc.).
_REPOSITORY_ROOT = str(Path(__file__).resolve().parents[1])
if _REPOSITORY_ROOT not in sys.path:
    sys.path.insert(0, _REPOSITORY_ROOT)

faulthandler.enable()
faulthandler.dump_traceback_later(30, repeat=True)

# Test-only lifecycle diagnostics: identify aiosqlite connections whose
# worker threads remain alive after unittest discovery completes.
import threading
import traceback
import aiosqlite

_open_aiosqlite = {}
_original_connection_init = aiosqlite.core.Connection.__init__
_original_close = aiosqlite.core.Connection.close


def _tracked_connection_init(self, *args, **kwargs):
    # Track at the constructor, not only aiosqlite.connect(): code may retain
    # an earlier imported factory or construct Connection objects directly.
    _original_connection_init(self, *args, **kwargs)
    _open_aiosqlite[id(self)] = {
        "connection": self,
        "created_at": "".join(traceback.format_stack(limit=16)),
    }


async def _tracked_close(connection):
    item = _open_aiosqlite.get(id(connection))
    if item is not None:
        item["close_started"] = True
    try:
        result = await _original_close(connection)
        if item is not None:
            item["close_completed"] = True
        return result
    except BaseException as exc:
        if item is not None:
            item["close_error"] = repr(exc)
        raise


def _report_open_aiosqlite():
    # Keep closed connections in the registry until this report. aiosqlite.close()
    # queues worker shutdown but does not synchronously join the worker thread;
    # dropping the registry entry in close() hid workers that were still alive.
    alive = [
        item for item in _open_aiosqlite.values()
        if getattr(item["connection"], "_thread", None) is not None
        and item["connection"]._thread.is_alive()
    ]
    print(
        "AIOSQLITE-LIFECYCLE-REPORT "
        f"open_connections={len(alive)} "
        f"worker_threads={sum(1 for t in threading.enumerate() if t.name.startswith('Thread-'))}",
        flush=True,
    )
    for item in alive:
        connection = item["connection"]
        thread = getattr(connection, "_thread", None)
        print(
            "AIOSQLITE-OPEN "
            f"thread={getattr(thread, 'name', None)} "
            f"ident={getattr(thread, 'ident', None)} "
            f"close_started={item.get('close_started', False)} "
            f"close_completed={item.get('close_completed', False)} "
            f"close_error={item.get('close_error')}",
            flush=True,
        )
        print(item["created_at"], flush=True)


aiosqlite.core.Connection.__init__ = _tracked_connection_init
aiosqlite.core.Connection.close = _tracked_close
# Preserve unittest's standard CLI, e.g. "discover -s tests -v".
# exit=False lets us print connection ownership BEFORE Python waits for
# non-daemon aiosqlite worker threads during interpreter shutdown.
main(module=None, exit=False)
_report_open_aiosqlite()
