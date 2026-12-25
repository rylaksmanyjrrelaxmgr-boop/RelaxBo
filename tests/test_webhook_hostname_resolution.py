import ast
import os
import unittest
from pathlib import Path
from typing import Optional
from unittest import mock
from unittest.mock import Mock
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
BOT_SOURCE = ROOT / "bot.py"


def load_hostname_resolver():
    tree = ast.parse(BOT_SOURCE.read_text(encoding="utf-8"))
    wanted = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if "_FALLBACK_HOSTNAME" in targets:
                wanted.append(node)
        elif isinstance(node, ast.FunctionDef) and node.name == "_resolve_hostname":
            wanted.append(node)
    if len(wanted) != 2:
        raise AssertionError("Could not isolate hostname fallback and resolver")
    module = ast.Module(body=wanted, type_ignores=[])
    namespace = {
        "os": os,
        "urlparse": urlparse,
        "Optional": Optional,
        "logger": Mock(),
    }
    exec(compile(module, str(BOT_SOURCE), "exec"), namespace)
    return namespace["_resolve_hostname"], namespace["_FALLBACK_HOSTNAME"]


class WebhookHostnameResolutionTests(unittest.TestCase):
    def test_render_external_hostname_wins_over_explicit_fallback(self):
        with mock.patch.dict(
            os.environ,
            {
                "RENDER_EXTERNAL_HOSTNAME": "relaxbo-z8l9.onrender.com",
                "FALLBACK_HOSTNAME": "manual.example.com",
            },
            clear=True,
        ):
            resolve, fallback = load_hostname_resolver()
            self.assertEqual(fallback, "manual.example.com")
            self.assertEqual(resolve(), "relaxbo-z8l9.onrender.com")

    def test_render_external_url_is_parsed(self):
        with mock.patch.dict(
            os.environ,
            {"RENDER_EXTERNAL_URL": "https://relaxbo-z8l9.onrender.com"},
            clear=True,
        ):
            resolve, _ = load_hostname_resolver()
            self.assertEqual(resolve(), "relaxbo-z8l9.onrender.com")

    def test_explicit_fallback_is_used_when_provider_hostname_is_absent(self):
        with mock.patch.dict(
            os.environ,
            {"FALLBACK_HOSTNAME": "operator.example.com"},
            clear=True,
        ):
            resolve, fallback = load_hostname_resolver()
            self.assertEqual(fallback, "operator.example.com")
            self.assertEqual(resolve(), "operator.example.com")

    def test_missing_hostname_does_not_use_retired_hardcoded_domain(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            resolve, fallback = load_hostname_resolver()
            self.assertEqual(fallback, "")
            self.assertIsNone(resolve())


if __name__ == "__main__":
    unittest.main()
