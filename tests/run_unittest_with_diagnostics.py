"""Run unittest discovery with periodic thread dumps if process shutdown hangs.

The CI suite can print its final OK summary while Python remains alive.
This watchdog helps identify non-daemon threads or blocked worker tasks.
"""
import faulthandler
import signal
import sys
from unittest import main

faulthandler.enable()
faulthandler.dump_traceback_later(30, repeat=True)

# Preserve unittest's standard CLI, e.g. "discover -s tests -v".
main(module=None)
