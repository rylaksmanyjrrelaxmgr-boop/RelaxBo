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
_original_connect = aiosqlite.connect
_original_close = aiosqlite.core.Connection.close


def _tracked_connect(*args, **kwargs):
    connection = _original_connect(*args, **kwargs)
    _open_aiosqlite[id(connection)] = {
        "connection": connection,
        "created_at": "".join(traceback.format_stack(limit=12)),
    }
    return connection


async def _tracked_close(connection):
    try:
        return await _original_close(connection)
    finally:
        _open_aiosqlite.pop(id(connection), None)


def _report_open_aiosqlite():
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
            f"ident={getattr(thread, 'ident', None)}",
            flush=True,
        )
        print(item["created_at"], flush=True)


aiosqlite.connect = _tracked_connect
aiosqlite.core.Connection.close = _tracked_close
# Preserve unittest's standard CLI, e.g. "discover -s tests -v".
# exit=False lets us print connection ownership BEFORE Python waits for
# non-daemon aiosqlite worker threads during interpreter shutdown.
main(module=None, exit=False)
_report_open_aiosqlite()
