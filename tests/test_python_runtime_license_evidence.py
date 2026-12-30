from __future__ import annotations

import hashlib
import io
import tarfile
import tempfile
import unittest
from pathlib import Path
import importlib.util

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "collect_python_runtime_license.py"
SPEC = importlib.util.spec_from_file_location("collect_python_runtime_license", MODULE_PATH)
assert SPEC and SPEC.loader
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)
collect = collector.collect


class PythonRuntimeLicenseEvidenceTests(unittest.TestCase):
    def make_archive(self, path: Path, member_type: bytes = tarfile.REGTYPE) -> str:
        payload = b"Python Software Foundation License - test fixture\n"
        with tarfile.open(path, mode="w:xz") as archive:
            member = tarfile.TarInfo("Python-3.12.16/LICENSE")
            member.type = member_type
            member.size = len(payload) if member_type == tarfile.REGTYPE else 0
            if member_type == tarfile.REGTYPE:
                archive.addfile(member, io.BytesIO(payload))
            else:
                member.linkname = "../outside"
                archive.addfile(member)
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_collects_license_and_records_source_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "Python-3.12.16.tar.xz"
            checksum = self.make_archive(archive)
            output = root / "evidence"
            manifest = collect(
                archive, "3.12.16", checksum, output,
                "python:3.12-slim-bookworm", "python@sha256:" + "a" * 64,
            )
            self.assertEqual((output / "LICENSE").read_bytes(),
                             b"Python Software Foundation License - test fixture\n")
            self.assertEqual(manifest["source_archive_sha256"], checksum)
            self.assertEqual(
                manifest["source_archive_url"],
                "https://www.python.org/ftp/python/3.12.16/Python-3.12.16.tar.xz",
            )
            self.assertEqual(manifest["base_image_digest"], "python@sha256:" + "a" * 64)
            self.assertTrue((output / "manifest.json").is_file())

    def test_rejects_source_archive_checksum_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "Python-3.12.16.tar.xz"
            self.make_archive(archive)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                collect(archive, "3.12.16", "0" * 64, root / "out",
                        "python:3.12-slim-bookworm", "python@sha256:" + "a" * 64)

    def test_rejects_symlink_license_member(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "Python-3.12.16.tar.xz"
            checksum = self.make_archive(archive, tarfile.SYMTYPE)
            with self.assertRaisesRegex(ValueError, "not a regular file"):
                collect(archive, "3.12.16", checksum, root / "out",
                        "python:3.12-slim-bookworm", "python@sha256:" + "a" * 64)

    def test_rejects_unexpected_python_version(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            archive = root / "Python-3.12.16.tar.xz"
            checksum = self.make_archive(archive)
            with self.assertRaisesRegex(ValueError, "unsupported"):
                collect(archive, "3.13.0", checksum, root / "out",
                        "python:3.12-slim-bookworm", "python@sha256:" + "a" * 64)


if __name__ == "__main__":
    unittest.main()
