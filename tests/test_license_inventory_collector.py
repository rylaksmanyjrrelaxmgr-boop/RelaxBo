from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "collect_license_inventory.py"
SPEC = importlib.util.spec_from_file_location("collect_license_inventory", MODULE_PATH)
assert SPEC and SPEC.loader
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)


class LicenseInventoryCoverageTests(unittest.TestCase):
    def test_debian_copyright_audit_matches_arch_qualified_packages(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            doc_root = Path(temporary)
            (doc_root / "libc6").mkdir()
            (doc_root / "libc6" / "copyright").write_text("license text", encoding="utf-8")
            records = collector.audit_debian_copyright_coverage(
                ["libc6:amd64\t2.36-9", "missing-pkg\t1.0"], doc_root
            )

        self.assertEqual(records[0]["status"], "found")
        self.assertTrue(records[0]["copyright_file"].endswith("libc6/copyright"))
        self.assertEqual(records[0]["version"], "2.36-9")
        self.assertEqual(records[1]["status"], "missing")
        self.assertIsNone(records[1]["copyright_file"])

    def test_binary_scan_finds_signature_and_executable_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            binary = root / "mystery-file"
            binary.write_bytes(b"\x7fELF" + b"\x00" * 24)
            binary.chmod(0o755)
            script = root / "plain-executable"
            script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            script.chmod(0o755)

            candidates = collector.scan_system_binaries(output, (root,))
            report = json.loads((output / "system-binary-inventory.json").read_text(encoding="utf-8"))

        by_name = {Path(item["path"]).name: item for item in candidates}
        self.assertIn("binary_signature", by_name["mystery-file"]["detection"])
        self.assertIn("executable_mode", by_name["plain-executable"]["detection"])
        self.assertEqual(report["candidate_count"], 2)
        self.assertIn("does not prove", report["coverage_note"])

    def test_non_binary_regular_file_is_not_in_binary_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            (root / "notes.txt").write_text("ordinary text", encoding="utf-8")
            candidates = collector.scan_system_binaries(output, (root,))
        self.assertEqual(candidates, [])


if __name__ == "__main__":
    unittest.main()
