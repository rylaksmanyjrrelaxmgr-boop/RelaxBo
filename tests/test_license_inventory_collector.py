from __future__ import annotations

import importlib.util
from email.message import Message
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "collect_license_inventory.py"
SPEC = importlib.util.spec_from_file_location("collect_license_inventory", MODULE_PATH)
assert SPEC and SPEC.loader
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)


class LicenseInventoryCoverageTests(unittest.TestCase):
    def test_ffmpeg_version_uses_single_dash_flag(self) -> None:
        result = type("Result", (), {
            "stdout": "ffmpeg version 5.1.9\\n",
            "stderr": "",
            "returncode": 0,
        })()
        with patch.object(collector.subprocess, "run", return_value=result) as run:
            evidence = collector.capture_executable_version("/usr/bin/ffmpeg", "ffmpeg")

        self.assertEqual(evidence["version_output"], "ffmpeg version 5.1.9\\n")
        self.assertEqual(evidence["version_returncode"], 0)
        run.assert_called_once_with(
            ["/usr/bin/ffmpeg", "-version"],
            capture_output=True, text=True, timeout=10, check=False,
        )

    def test_non_ffmpeg_version_uses_double_dash_flag(self) -> None:
        result = type("Result", (), {
            "stdout": "tesseract 5.3.0\\n",
            "stderr": "",
            "returncode": 0,
        })()
        with patch.object(collector.subprocess, "run", return_value=result) as run:
            evidence = collector.capture_executable_version("/usr/bin/tesseract", "tesseract")

        self.assertEqual(evidence["version_output"], "tesseract 5.3.0\\n")
        run.assert_called_once_with(
            ["/usr/bin/tesseract", "--version"],
            capture_output=True, text=True, timeout=10, check=False,
        )

    def test_executable_version_timeout_is_recorded(self) -> None:
        with patch.object(
            collector.subprocess, "run",
            side_effect=collector.subprocess.TimeoutExpired(cmd="ffmpeg", timeout=10),
        ):
            evidence = collector.capture_executable_version("/usr/bin/ffmpeg", "ffmpeg")

        self.assertIn("version_error", evidence)


    def test_ffmpeg_build_configuration_is_captured(self) -> None:
        result = type("Result", (), {
            "stdout": "configuration: --enable-gpl --enable-libx264\\n",
            "stderr": "",
            "returncode": 0,
        })()
        with patch.object(collector.subprocess, "run", return_value=result) as run:
            evidence = collector.capture_ffmpeg_build_configuration("/usr/bin/ffmpeg")

        self.assertIn("--enable-gpl", evidence["build_configuration_output"])
        self.assertEqual(evidence["build_configuration_returncode"], 0)
        run.assert_called_once_with(
            ["/usr/bin/ffmpeg", "-buildconf"],
            capture_output=True, text=True, timeout=10, check=False,
        )

    def test_ffmpeg_build_configuration_records_timeout(self) -> None:
        with patch.object(
            collector.subprocess, "run",
            side_effect=collector.subprocess.TimeoutExpired(cmd="ffmpeg", timeout=10),
        ):
            evidence = collector.capture_ffmpeg_build_configuration("/usr/bin/ffmpeg")

        self.assertIn("build_configuration_error", evidence)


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
        self.assertEqual(report["scan_error_count"], 0)
        self.assertEqual(report["scan_errors"], [])

    def test_debian_audit_distinguishes_source_and_copy_status(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            doc_root = Path(temporary)
            (doc_root / "present").mkdir()
            (doc_root / "present" / "copyright").write_text("license", encoding="utf-8")
            records = collector.audit_debian_copyright_coverage(
                ["present\t1.0", "missing\t2.0"],
                doc_root,
                {f"debian-copyright/present-{__import__('hashlib').sha256(b'present').hexdigest()[:10]}.copyright"},
            )

        self.assertEqual(records[0]["source_status"], "found")
        self.assertEqual(records[0]["copy_status"], "copied")
        self.assertEqual(records[1]["source_status"], "missing")
        self.assertEqual(records[1]["copy_status"], "not_applicable")



    def test_debian_copy_failure_is_recorded_with_error_details(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            doc_root = root / "doc"
            output = root / "output"
            copyright_root = output / "debian-copyright"
            (doc_root / "pkg").mkdir(parents=True)
            (doc_root / "pkg" / "copyright").write_text("license", encoding="utf-8")
            copyright_root.mkdir(parents=True)
            with patch.object(collector.shutil, "copyfile", side_effect=PermissionError("permission denied")):
                copied, errors = collector.copy_debian_copyright_files(
                    doc_root, copyright_root, output
                )
            records = collector.audit_debian_copyright_coverage(
                ["pkg\t1.0"], doc_root, set(copied), {"pkg": errors[0]}
            )

        self.assertEqual(copied, [])
        self.assertEqual(errors[0]["stage"], "copyright_copy")
        self.assertEqual(errors[0]["error"], "permission denied")
        self.assertEqual(records[0]["copy_status"], "copy_failed")
        self.assertEqual(records[0]["copy_error"], "permission denied")

    def test_debian_copy_missing_root_is_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            copied, errors = collector.copy_debian_copyright_files(
                root / "missing-doc-root", root / "output", root
            )
        self.assertEqual(copied, [])
        self.assertEqual(errors[0]["stage"], "root_check")
        self.assertEqual(errors[0]["errno"], collector.errno.ENOENT)

    def test_debian_copy_non_directory_root_is_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            not_a_directory = root / "not-a-directory"
            not_a_directory.write_text("file", encoding="utf-8")
            copied, errors = collector.copy_debian_copyright_files(
                not_a_directory, root / "output", root
            )
        self.assertEqual(copied, [])
        self.assertEqual(errors[0]["stage"], "root_check")
        self.assertEqual(errors[0]["errno"], collector.errno.ENOTDIR)

    def test_sha256_file_hashes_file_contents(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "evidence.txt"
            path.write_bytes(b"RelaxBo license evidence")
            expected = hashlib.sha256(b"RelaxBo license evidence").hexdigest()
            self.assertEqual(collector.sha256_file(path), expected)

    def test_collect_python_rejects_absolute_and_traversal_paths(self) -> None:
        class FakeDistribution:
            def __init__(self) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Unsafe-Paths"
                self.metadata["Version"] = "1.0"
                self.metadata["License-File"] = "/outside/LICENSE"
                self.version = "1.0"
                self.files = [Path("/outside/LICENSE"), Path("../escape/LICENSE")]

            def locate_file(self, entry: Path) -> Path:
                raise AssertionError("unsafe package paths must not be resolved")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "output"
            with patch.object(collector.metadata, "distributions", return_value=[FakeDistribution()]):
                records, copied, scan_errors = collector.collect_python(output)

        self.assertEqual(copied, [])
        self.assertEqual(len(scan_errors), 2)
        self.assertTrue(all(item["stage"] == "invalid_package_path" for item in scan_errors))
        self.assertEqual(
            {item["path"] for item in scan_errors},
            {"/outside/LICENSE", "../escape/LICENSE"},
        )
        self.assertEqual(records[0]["collected_license_files"], [])
        self.assertEqual(records[0]["missing_declared_license_files"], ["/outside/LICENSE"])

    def test_collect_python_ignores_external_non_license_record_paths(self) -> None:
        class FakeDistribution:
            def __init__(self) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "External-Entry-Point"
                self.metadata["Version"] = "1.0"
                self.version = "1.0"
                self.files = [Path("../../../bin/example-command")]

            def locate_file(self, entry):
                raise AssertionError("external non-license paths must not be resolved")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "output"
            with patch.object(collector.metadata, "distributions", return_value=[FakeDistribution()]):
                records, copied, scan_errors = collector.collect_python(output)

        self.assertEqual(copied, [])
        self.assertEqual(scan_errors, [])
        self.assertEqual(records[0]["package_file_count"], 0)
        self.assertEqual(records[0]["collected_license_files"], [])

    def test_collect_python_rejects_symlinked_license_outside_distribution(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Symlinked-License"
                self.metadata["Version"] = "1.0"
                self.metadata["License-File"] = "LICENSE"
                self.version = "1.0"
                self.files = [Path("LICENSE")]
                self.root = root

            def locate_file(self, entry):
                if str(entry) == "":
                    return self.root
                return self.root / str(entry)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package_root = root / "package"
            package_root.mkdir()
            outside = root / "outside-license.txt"
            outside.write_text("must not be copied", encoding="utf-8")
            try:
                (package_root / "LICENSE").symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks are unavailable on this platform")

            output = root / "output"
            distribution = FakeDistribution(package_root)
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                records, copied, scan_errors = collector.collect_python(output)

        self.assertEqual(copied, [])
        self.assertEqual(len(scan_errors), 1)
        self.assertEqual(scan_errors[0]["stage"], "unsafe_package_path")
        self.assertIn("symbolic links", scan_errors[0]["error"])
        self.assertEqual(records[0]["collected_license_files"], [])

    def test_collect_python_matches_license_file_metadata_under_dist_info(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Dist-Info-License"
                self.metadata["Version"] = "1.0"
                self.metadata["License-File"] = "LICENSE"
                self.version = "1.0"
                self.files = [Path("dist_info/licenses/LICENSE")]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                return self.root / str(entry)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            license_path = root / "dist_info" / "licenses" / "LICENSE"
            license_path.parent.mkdir(parents=True)
            license_path.write_text("license text", encoding="utf-8")
            output = root / "output"
            distribution = FakeDistribution(root)
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                records, copied, scan_errors = collector.collect_python(output)

        self.assertEqual(scan_errors, [])
        self.assertEqual(records[0]["missing_declared_license_files"], [])
        self.assertEqual(records[0]["declared_license_file_audit"], [{
            "path": "LICENSE",
            "source_status": "found",
            "copy_status": "copied",
        }])
        self.assertEqual(len(copied), 1)

    def test_collect_python_matches_license_file_metadata_at_dist_info_root(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Dist-Info-Root-License"
                self.metadata["Version"] = "1.0"
                self.metadata["License-File"] = "LICENSE.txt"
                self.version = "1.0"
                self.files = [Path("example-1.0.dist-info/LICENSE.txt")]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                return self.root / str(entry)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            license_path = root / "example-1.0.dist-info" / "LICENSE.txt"
            license_path.parent.mkdir(parents=True)
            license_path.write_text("license text", encoding="utf-8")
            output = root / "output"
            distribution = FakeDistribution(root)
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                records, copied, scan_errors = collector.collect_python(output)

        self.assertEqual(scan_errors, [])
        self.assertEqual(records[0]["missing_declared_license_files"], [])
        self.assertEqual(records[0]["declared_license_file_audit"], [{
            "path": "LICENSE.txt",
            "source_status": "found",
            "copy_status": "copied",
        }])
        self.assertEqual(len(copied), 1)

    def test_collect_python_copies_declared_license_file(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Example-Package"
                self.metadata["Version"] = "1.2.3"
                self.metadata["License"] = "MIT"
                self.metadata["License-Expression"] = "MIT"
                self.metadata["License-File"] = "LICENSE"
                self.version = "1.2.3"
                self.files = [Path("LICENSE")]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                return self.root / str(entry)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "LICENSE").write_text("MIT license text", encoding="utf-8")
            distribution = FakeDistribution(root)
            output = root / "output"
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                records, copied, scan_errors = collector.collect_python(output)

            self.assertEqual(records[0]["license_file_metadata"], ["LICENSE"])
            self.assertEqual(records[0]["license_expression_spdx"], "MIT")
            self.assertEqual(records[0]["matched_declared_license_files"], ["LICENSE"])
            self.assertEqual(records[0]["missing_declared_license_files"], [])
            self.assertEqual(len(copied), 1)
            self.assertEqual(
                (output / copied[0]).read_text(encoding="utf-8"), "MIT license text"
            )

    def test_collect_python_reports_declared_license_copy_failure(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Example-Package"
                self.metadata["Version"] = "1.2.3"
                self.metadata["License-File"] = "LICENSE"
                self.version = "1.2.3"
                self.files = [Path("LICENSE")]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                return self.root / str(entry)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "LICENSE").write_text("license text", encoding="utf-8")
            output = root / "output"
            distribution = FakeDistribution(root)
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                with patch.object(collector.shutil, "copyfile", side_effect=OSError("read-only")):
                    records, copied, scan_errors = collector.collect_python(output)

        audit = records[0]["declared_license_file_audit"]
        self.assertEqual(audit, [{
            "path": "LICENSE",
            "source_status": "found",
            "copy_status": "copy_failed",
        }])
        self.assertEqual(records[0]["missing_declared_license_files"], [])
        self.assertEqual(records[0]["failed_license_file_copies"], ["LICENSE"])
        self.assertEqual(copied, [])

    def test_collect_python_records_license_directory_creation_failure(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Example-Package"
                self.metadata["Version"] = "1.2.3"
                self.metadata["License-File"] = "LICENSE"
                self.version = "1.2.3"
                self.files = [Path("LICENSE")]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                return self.root / str(entry)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "LICENSE").write_text("license text", encoding="utf-8")
            output = root / "output"
            distribution = FakeDistribution(root)
            original_mkdir = Path.mkdir

            def fail_package_directory(path: Path, *args, **kwargs):
                if path.name.startswith("Example-Package-1.2.3-"):
                    raise PermissionError("directory creation denied")
                return original_mkdir(path, *args, **kwargs)

            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                with patch.object(Path, "mkdir", fail_package_directory):
                    records, copied, scan_errors = collector.collect_python(output)

        self.assertEqual(copied, [])
        self.assertEqual(records[0]["declared_license_file_audit"][0]["copy_status"], "copy_failed")
        self.assertEqual(records[0]["failed_license_file_copies"], ["LICENSE"])
        self.assertEqual(scan_errors[0]["stage"], "license_copy")
        self.assertEqual(scan_errors[0]["error"], "directory creation denied")

    def test_collect_python_records_unreadable_package_files(self) -> None:
        class FakeDistribution:
            def __init__(self) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Unreadable-Package"
                self.metadata["Version"] = "1.0"
                self.metadata["License-File"] = "LICENSE"
                self.version = "1.0"
                self.files = [Path("LICENSE")]

            def locate_file(self, entry: Path) -> Path:
                return Path("/definitely-missing-relaxbo-license-file")

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "output"
            with patch.object(collector.metadata, "distributions", return_value=[FakeDistribution()]):
                records, copied, scan_errors = collector.collect_python(output)
            report = json.loads((output / "python-scan-errors.json").read_text(encoding="utf-8"))

        self.assertEqual(copied, [])
        self.assertEqual(len(scan_errors), 1)
        self.assertEqual(scan_errors[0]["stage"], "source_stat")
        self.assertEqual(report["scan_error_count"], 1)
        self.assertEqual(records[0]["missing_declared_license_files"], ["LICENSE"])

    def test_binary_scan_records_missing_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            collector.scan_system_binaries(output, (root / "missing",))
            report = json.loads((output / "system-binary-inventory.json").read_text(encoding="utf-8"))
        self.assertEqual(report["scan_error_count"], 1)
        self.assertEqual(report["scan_errors"][0]["stage"], "root_check")
        self.assertEqual(report["scan_errors"][0]["errno"], collector.errno.ENOENT)

    def test_binary_scan_records_non_directory_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            not_a_directory = root / "not-a-directory"
            not_a_directory.write_text("file", encoding="utf-8")
            collector.scan_system_binaries(output, (not_a_directory,))
            report = json.loads((output / "system-binary-inventory.json").read_text(encoding="utf-8"))
        self.assertEqual(report["scan_error_count"], 1)
        self.assertEqual(report["scan_errors"][0]["stage"], "root_check")
        self.assertEqual(report["scan_errors"][0]["errno"], collector.errno.ENOTDIR)

    def test_safe_component_collisions_do_not_overwrite_python_license_files(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path, name: str, license_text: str) -> None:
                self.metadata = Message()
                self.metadata["Name"] = name
                self.metadata["Version"] = "1.0"
                self.metadata["License-File"] = "LICENSE"
                self.version = "1.0"
                self.files = [Path("LICENSE")]
                self.root = root
                self.license_text = license_text

            def locate_file(self, entry: Path) -> Path:
                path = self.root / self.license_text
                path.write_text(self.license_text, encoding="utf-8")
                return path

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            first = FakeDistribution(root, "A/B", "license-one")
            second = FakeDistribution(root, "A_B", "license-two")
            with patch.object(collector.metadata, "distributions", return_value=[first, second]):
                records, copied, scan_errors = collector.collect_python(output)
            contents = {(output / item).read_text(encoding="utf-8") for item in copied}
        self.assertEqual(contents, {"license-one", "license-two"})
        self.assertEqual(len(copied), 2)

    def test_sanitized_license_path_components_do_not_collide(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Path-Component-Collision"
                self.metadata["Version"] = "1.0"
                self.version = "1.0"
                long_prefix = "x" * 125
                self.files = [
                    Path("licenses/a:b.txt"),
                    Path("licenses/a?b.txt"),
                    Path(f"licenses/{long_prefix}a.txt"),
                    Path(f"licenses/{long_prefix}b.txt"),
                ]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                if not str(entry):
                    return self.root
                path = self.root / str(entry)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(str(entry), encoding="utf-8")
                return path

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            distribution = FakeDistribution(root)
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                records, copied, scan_errors = collector.collect_python(output)
            contents = {(output / item).read_text(encoding="utf-8") for item in copied}

        self.assertEqual(scan_errors, [])
        self.assertEqual(len(copied), 4)
        self.assertEqual(len(set(copied)), 4)
        self.assertEqual(contents, {str(item) for item in distribution.files})
        self.assertEqual(len(records[0]["collected_license_files"]), 4)


    def test_flac_license_notice_is_not_misclassified_as_binary(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Flac-Notice-Check"
                self.metadata["Version"] = "1.0"
                self.version = "1.0"
                self.files = [Path("LICENSE-FLAC.txt"), Path("flac-linux-x86")]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                if not str(entry):
                    return self.root
                path = self.root / str(entry)
                path.write_text("fixture text", encoding="utf-8")
                return path

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            distribution = FakeDistribution(root)
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                records, copied, scan_errors = collector.collect_python(root / "output")

        self.assertEqual(scan_errors, [])
        self.assertEqual(records[0]["binary_candidates"][0]["path"], "flac-linux-x86")
        self.assertEqual(len(records[0]["binary_candidates"]), 1)
        self.assertTrue(any(item.endswith("LICENSE-FLAC.txt") for item in copied))


    def test_binary_signature_read_errors_are_recorded_by_system_scan(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            binary = root / "candidate.bin"
            binary.write_bytes(b"candidate")
            with patch.object(collector, "binary_signature", side_effect=OSError("read denied")):
                collector.scan_system_binaries(output, (root,))
            report = json.loads((output / "system-binary-inventory.json").read_text(encoding="utf-8"))

        self.assertEqual(report["scan_error_count"], 1)
        self.assertEqual(report["scan_errors"][0]["stage"], "file_scan")
        self.assertEqual(report["scan_errors"][0]["path"], str(binary))

    def test_non_binary_regular_file_is_not_in_binary_inventory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "output"
            output.mkdir()
            (root / "notes.txt").write_text("ordinary text", encoding="utf-8")
            candidates = collector.scan_system_binaries(output, (root,))
        self.assertEqual(candidates, [])


    def test_binary_scan_does_not_follow_symlinked_files_or_directories(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scan_root = root / "scan"
            outside = root / "outside"
            scan_root.mkdir()
            outside.mkdir()
            external_file = outside / "external-tool"
            external_file.write_text("#!/bin/sh\\nexit 0\\n", encoding="utf-8")
            external_file.chmod(0o755)
            external_dir_link = scan_root / "linked-dir"
            external_dir_link.symlink_to(outside, target_is_directory=True)
            external_file_link = scan_root / "linked-tool"
            external_file_link.symlink_to(external_file)
            output = root / "output"
            output.mkdir()

            candidates = collector.scan_system_binaries(output, (scan_root,))

        self.assertEqual(candidates, [])

    def test_debian_copy_accepts_internal_symlinked_copyright_file(self) -> None:
        import hashlib

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            doc_root = root / "doc"
            shared = doc_root / "shared"
            package_root = doc_root / "pkg"
            shared.mkdir(parents=True)
            package_root.mkdir()
            target = shared / "copyright"
            target.write_text("shared Debian license text", encoding="utf-8")
            (package_root / "copyright").symlink_to(Path("../shared/copyright"))
            output = root / "output"
            copyright_root = output / "debian-copyright"
            copyright_root.mkdir(parents=True)

            copied, errors = collector.copy_debian_copyright_files(
                doc_root, copyright_root, output
            )
            suffix = hashlib.sha256(b"pkg").hexdigest()[:10]
            destination = copyright_root / f"pkg-{suffix}.copyright"
            expected_copies = {
                destination.relative_to(output).as_posix(),
                (copyright_root / f"shared-{hashlib.sha256(b'shared').hexdigest()[:10]}.copyright")
                .relative_to(output).as_posix(),
            }
            copied_contents = destination.read_text(encoding="utf-8")

        self.assertEqual(errors, [])
        self.assertEqual(set(copied), expected_copies)
        self.assertEqual(copied_contents, "shared Debian license text")

    def test_debian_copy_rejects_symlinked_copyright_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            doc_root = root / "doc"
            package_root = doc_root / "pkg"
            package_root.mkdir(parents=True)
            outside = root / "outside-copyright"
            outside.write_text("outside license text", encoding="utf-8")
            (package_root / "copyright").symlink_to(outside)
            output = root / "output"
            copyright_root = output / "debian-copyright"
            copyright_root.mkdir(parents=True)

            copied, errors = collector.copy_debian_copyright_files(
                doc_root, copyright_root, output
            )

        self.assertEqual(copied, [])
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["stage"], "unsafe_copyright_path")
        self.assertIn("not in the subpath", errors[0]["error"])

    def test_debian_copy_rejects_symlinked_package_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            doc_root = root / "doc"
            doc_root.mkdir()
            outside_package = root / "outside-package"
            outside_package.mkdir()
            (outside_package / "copyright").write_text("outside", encoding="utf-8")
            (doc_root / "pkg").symlink_to(outside_package, target_is_directory=True)
            output = root / "output"
            copyright_root = output / "debian-copyright"
            copyright_root.mkdir(parents=True)

            copied, errors = collector.copy_debian_copyright_files(
                doc_root, copyright_root, output
            )

        self.assertEqual(copied, [])
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]["stage"], "unsafe_copyright_path")
        self.assertIn("not in the subpath", errors[0]["error"])

    def test_license_directory_ignores_python_bytecode(self) -> None:
        class FakeDistribution:
            def __init__(self, root: Path) -> None:
                self.metadata = Message()
                self.metadata["Name"] = "Bytecode-License"
                self.metadata["Version"] = "1.0"
                self.version = "1.0"
                self.files = [
                    Path("licenses/NOTICE.txt"),
                    Path("licenses/__pycache__/notice.pyc"),
                    Path("licenses/notice.pyo"),
                ]
                self.root = root

            def locate_file(self, entry: Path) -> Path:
                return self.root / str(entry)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "licenses" / "__pycache__").mkdir(parents=True)
            (root / "licenses" / "NOTICE.txt").write_text("license notice", encoding="utf-8")
            (root / "licenses" / "__pycache__" / "notice.pyc").write_bytes(b"bytecode")
            (root / "licenses" / "notice.pyo").write_bytes(b"bytecode")
            output = root / "output"
            distribution = FakeDistribution(root)
            with patch.object(collector.metadata, "distributions", return_value=[distribution]):
                records, copied, errors = collector.collect_python(output)

        self.assertEqual(errors, [])
        self.assertEqual(len(copied), 1)
        self.assertTrue(copied[0].endswith("NOTICE.txt"))
        self.assertEqual(records[0]["collected_license_files"], copied)

    def test_docker_build_pins_the_python_base_image_digest(self) -> None:
        root = Path(__file__).resolve().parents[1]
        dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
        workflow = (root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("ARG PYTHON_BASE_IMAGE=python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2", dockerfile)
        self.assertIn("FROM ${PYTHON_BASE_IMAGE}", dockerfile)
        self.assertIn('python-version: "3.12.16"', workflow)
        self.assertIn("sed -n 's/^ARG PYTHON_BASE_IMAGE=//p' Dockerfile", workflow)
        self.assertIn('docker pull "$BASE_IMAGE_REFERENCE"', workflow)
        self.assertIn("docker build --pull --tag relaxbo-ci:pr .", workflow)
        self.assertIn('RELAXBO_BASE_IMAGE_REFERENCE=$BASE_IMAGE_REFERENCE', workflow)
        self.assertNotIn('PYTHON_BASE_IMAGE=$BASE_IMAGE_DIGEST', workflow)
        self.assertIn(
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
            workflow,
        )
        self.assertIn(
            "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0 # v7.1.0",
            workflow,
        )
        self.assertIn(
            "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2",
            workflow,
        )
        self.assertNotIn("actions/upload-artifact@v", workflow)
        self.assertNotIn("actions/checkout@v", workflow)
        self.assertNotIn("actions/setup-python@v", workflow)
        self.assertIn('SYFT_VERSION="1.58.0"', workflow)
        self.assertIn(
            "8bf6b1b9f1cd0b9eaca595f8f4b45f5d2815850a5b0f78d31fac0023772d24e8",
            workflow,
        )


if __name__ == "__main__":
    unittest.main()
