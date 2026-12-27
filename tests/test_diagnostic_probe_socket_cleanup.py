"""A timed-out TCP probe must close its socket when the worker finishes."""
import ast
import asyncio
import ssl
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict, Optional

import diagnostic_runner

ROOT = Path(__file__).resolve().parents[1]


def _load_probe(socket_module):
    source = (ROOT / "db_diagnostics.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    selected = [
        node for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_probe_network_to"
    ]
    if len(selected) != 1:
        raise AssertionError("_probe_network_to not found exactly once")
    module = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {
        "asyncio": asyncio,
        "ssl": ssl,
        "socket": socket_module,
        "time": time,
        "Optional": Optional,
        "Dict": Dict,
        "Any": Any,
        "run_diagnostic_thread": diagnostic_runner.run_diagnostic_thread,
    }
    exec(compile(module, "db_diagnostics.py", "exec"), namespace)
    return namespace["_probe_network_to"]


class DiagnosticProbeSocketCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_tcp_socket_closes_in_worker_after_probe_timeout(self):
        closed = threading.Event()

        class FakeSocket:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                closed.set()

        class FakeSocketModule:
            @staticmethod
            def gethostbyname(host):
                return "127.0.0.1"

            @staticmethod
            def create_connection(address, timeout):
                time.sleep(1.2)
                return FakeSocket()

        probe = _load_probe(FakeSocketModule)
        result = await probe("example.test", 443, timeout=0.1)

        self.assertFalse(result["ok"])
        self.assertIn("TCP: TimeoutError", result["error"])
        self.assertTrue(await asyncio.to_thread(closed.wait, 2.0))
        self.assertTrue(closed.is_set())
        deadline = asyncio.get_running_loop().time() + 1.0
        while diagnostic_runner._ACTIVE_DIAGNOSTIC_CHILD_TASKS:
            if asyncio.get_running_loop().time() >= deadline:
                self.fail("diagnostic worker task did not finish after socket close")
            await asyncio.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
