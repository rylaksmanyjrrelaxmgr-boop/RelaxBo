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

# Preserve unittest's standard CLI, e.g. "discover -s tests -v".
main(module=None)
