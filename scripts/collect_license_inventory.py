#!/usr/bin/env python3
"""Collect license metadata and license texts from the built RelaxBo image.

This creates an evidence bundle for human review. It does not decide whether
redistribution or deployment complies with any license.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import errno
import stat
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from importlib import metadata


SYSTEM_BINARY_SCAN_ROOTS = (
    Path("/usr/local"), Path("/usr/bin"), Path("/usr/sbin"),
    Path("/usr/lib"), Path("/lib"), Path("/opt"), Path("/app"),
)
BINARY_SUFFIXES = {".so", ".dll", ".dylib", ".exe", ".pyd", ".bin", ".o", ".a"}


def sha256_file(path: Path) -> str:
    """Hash large files incrementally to keep memory use bounded."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def binary_signature(path: Path) -> bool:
    """Recognize common executable/object formats independent of filename suffix."""
    with path.open("rb") as stream:
        header = stream.read(4)
    return (
        header.startswith(b"\x7fELF")
        or header[:2] == b"MZ"
        or header in {
            b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
            b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
        }
        or header[:4] in {b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"}
    )


def safe_component(value: str) -> str:
    """Create a bounded path component without collapsing distinct source names."""
    original = str(value)
    sanitized = re.sub(r"[^A-Za-z0-9._+-]+", "_", original).strip("._")
    if not sanitized:
        sanitized = "unknown"
    if sanitized != original or len(original) > 120:
        suffix = hashlib.sha256(original.encode("utf-8")).hexdigest()[:16]
        sanitized = f"{sanitized[:103]}-{suffix}"
    return sanitized[:120]


def collect_python(output: Path) -> tuple[list[dict], list[str], list[dict]]:
    records: list[dict] = []
    copied: list[str] = []
    scan_errors: list[dict] = []
    license_root = output / "python-license-files"
    license_root.mkdir(parents=True, exist_ok=True)
    distributions = sorted(
        metadata.distributions(),
        key=lambda dist: ((dist.metadata.get("Name") or "unknown").lower(), dist.version or ""),
    )
    for dist in distributions:
        name = dist.metadata.get("Name") or "unknown"
        version = dist.version or "unknown"
        package_key = f"{name}=={version}"
        package_suffix = hashlib.sha256(package_key.encode("utf-8")).hexdigest()[:10]
        target = license_root / f"{safe_component(name)}-{safe_component(version)}-{package_suffix}"
        files: list[str] = []
        binary_candidates: list[dict] = []
        declared = dist.metadata.get_all("License-File") or []
        declared_normalized = {PurePosixPath(item).as_posix() for item in declared}
        matched_declared: set[str] = set()
        found_declared: set[str] = set()
        copied_declared: set[str] = set()
        failed_declared: set[str] = set()
        failed_license_copies: list[str] = []
        package_file_count = 0
        executable_file_count = 0
        for entry in dist.files or ():
            rel = PurePosixPath(str(entry))
            upper_name = rel.name.upper()
            in_license_dir = any(part.lower() in {"licenses", "license"} for part in rel.parts[:-1])
            in_dist_info_dir = any(part.lower().endswith(".dist-info") for part in rel.parts[:-1])
            non_text_code_suffixes = {".py", ".pyc", ".pyo"}
            looks_like_license = (
                upper_name.startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT"))
                and rel.suffix.lower() not in non_text_code_suffixes
            )
            unsafe_relative_path = rel.is_absolute() or any(
                part in {"..", "."} for part in rel.parts
            )
            matched_metadata_items = {
                item for item in declared_normalized
                if rel.as_posix() == item
                or (
                    (in_license_dir or in_dist_info_dir)
                    and rel.name == PurePosixPath(item).name
                )
            }
            is_declared = bool(matched_metadata_items)
            if unsafe_relative_path:
                # Distribution RECORD files may legitimately reference scripts or
                # integration assets outside the package root. Ignore those entries
                # unless they are license candidates; never resolve them.
                if is_declared or in_license_dir or looks_like_license:
                    scan_errors.append({
                        "package": package_key, "path": rel.as_posix(),
                        "stage": "invalid_package_path",
                        "error": "absolute paths and parent-directory traversal are not allowed",
                    })
                continue
            try:
                distribution_root = Path(dist.locate_file("")).absolute()
                source = Path(dist.locate_file(entry)).absolute()
                try:
                    relative_source = source.relative_to(distribution_root)
                except ValueError as exc:
                    raise ValueError("package file resolves outside its distribution root") from exc
                current = distribution_root
                for part in relative_source.parts:
                    current = current / part
                    if current.is_symlink():
                        raise ValueError("symbolic links are not followed when collecting package files")
                resolved_root = distribution_root.resolve(strict=True)
                resolved_source = source.resolve(strict=True)
                resolved_source.relative_to(resolved_root)
                source_stat = source.stat()
            except (OSError, ValueError) as exc:
                scan_errors.append({
                    "package": package_key, "path": rel.as_posix(),
                    "stage": "unsafe_package_path" if isinstance(exc, ValueError) else "source_stat",
                    "errno": getattr(exc, "errno", None), "error": str(exc),
                })
                continue
            if not stat.S_ISREG(source_stat.st_mode):
                continue
            package_file_count += 1
            try:
                is_executable = bool(source_stat.st_mode & 0o111)
                executable_file_count += int(is_executable)
                binary_like = (
                    binary_signature(source) or re.match(r"^flac(?:[-_.]|$)", rel.name.lower()) is not None
                    or rel.suffix.lower() in BINARY_SUFFIXES
                    or rel.name.lower() in {"ffmpeg", "tesseract"}
                )
                if binary_like:
                    binary_candidates.append({
                        "path": rel.as_posix(), "size_bytes": source_stat.st_size,
                        "executable": is_executable, "sha256": sha256_file(source),
                        "detection": "binary_signature_or_filename_or_extension",
                    })
            except OSError as exc:
                scan_errors.append({
                    "package": package_key, "path": rel.as_posix(),
                    "stage": "binary_inspection", "errno": exc.errno, "error": str(exc),
                })
            if is_declared:
                found_declared.update(matched_metadata_items)
            if not (
                is_declared or looks_like_license
                or (in_license_dir and rel.suffix.lower() not in non_text_code_suffixes)
            ):
                continue
            destination = target.joinpath(*[safe_component(part) for part in rel.parts])
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, destination)
            except OSError as exc:
                failed_license_copies.append(rel.as_posix())
                failed_declared.update(matched_metadata_items)
                scan_errors.append({
                    "package": package_key, "path": rel.as_posix(),
                    "stage": "license_copy", "errno": exc.errno, "error": str(exc),
                })
                continue
            relative = destination.relative_to(output).as_posix()
            files.append(relative)
            copied.append(relative)
            if is_declared:
                matched_declared.add(rel.as_posix())
                copied_declared.update(matched_metadata_items)
        records.append({
            "name": name, "version": version,
            "license_expression_or_text": dist.metadata.get("License"),
            "license_expression_spdx": dist.metadata.get("License-Expression"),
            "license_classifiers": [
                item for item in (dist.metadata.get_all("Classifier") or [])
                if item.startswith("License ::")
            ],
            "license_file_metadata": declared,
            "matched_declared_license_files": sorted(matched_declared),
            "declared_license_file_audit": [
                {
                    "path": item,
                    "source_status": "found" if item in found_declared else "missing",
                    "copy_status": (
                        "copied" if item in copied_declared
                        else "copy_failed" if item in failed_declared
                        else "not_applicable" if item not in found_declared
                        else "not_copied"
                    ),
                }
                for item in sorted(declared_normalized)
            ],
            "missing_declared_license_files": sorted(declared_normalized - found_declared),
            "failed_license_file_copies": sorted(failed_license_copies),
            "collected_license_files": sorted(files),
            "package_file_count": package_file_count,
            "executable_file_count": executable_file_count,
            "binary_candidates": binary_candidates,
        })
    (output / "python-packages.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output / "python-scan-errors.json").write_text(
        json.dumps({"scan_error_count": len(scan_errors), "scan_errors": scan_errors},
                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return records, copied, scan_errors


def parse_debian_package_line(line: str) -> tuple[str, str]:
    fields = line.split("\t", 1)
    return (fields[0].strip(), fields[1].strip()) if len(fields) == 2 else (line.strip(), "")


def audit_debian_copyright_coverage(
    packages: list[str], doc_root: Path, copied_files: set[str] | None = None,
    copy_errors: dict[str, dict] | None = None,
) -> list[dict]:
    """Report source availability separately from successful evidence copying."""
    records = []
    for line in packages:
        package, version = parse_debian_package_line(line)
        doc_package = package.split(":", 1)[0]
        copyright_path = doc_root / doc_package / "copyright"
        source_found = copyright_path.is_file()
        suffix = hashlib.sha256(doc_package.encode("utf-8")).hexdigest()[:10]
        copied_name = f"debian-copyright/{safe_component(doc_package)}-{suffix}.copyright"
        copied = copied_name in copied_files if copied_files is not None else None
        copy_error = (copy_errors or {}).get(doc_package)
        records.append({
            "package": package, "version": version,
            "copyright_file": str(copyright_path) if source_found else None,
            "source_status": "found" if source_found else "missing",
            "copy_status": (
                "copied" if copied else "copy_failed"
                if copied_files is not None and source_found
                else "not_applicable" if copied_files is not None
                else "not_checked"
            ),
            "copy_error": copy_error.get("error") if copy_error else None,
            "status": "found" if source_found else "missing",
        })
    return records


def scan_system_binaries(
    output: Path, roots: tuple[Path, ...] = SYSTEM_BINARY_SCAN_ROOTS
) -> list[dict]:
    """Inventory binaries under selected roots; this is intentionally bounded."""
    candidates: dict[str, dict] = {}
    scan_errors: list[dict] = []

    def record_walk_error(exc: OSError) -> None:
        scan_errors.append({"path": getattr(exc, "filename", None), "stage": "walk", "errno": exc.errno, "error": str(exc)})

    for root in roots:
        try:
            root_stat = root.stat()
            if not stat.S_ISDIR(root_stat.st_mode):
                raise NotADirectoryError(errno.ENOTDIR, "scan root is not a directory", str(root))
        except OSError as exc:
            scan_errors.append({"path": str(root), "stage": "root_check", "errno": exc.errno, "error": str(exc)})
            continue
        for current, dirs, filenames in os.walk(root, followlinks=False, onerror=record_walk_error):
            dirs[:] = sorted(
                name for name in dirs
                if name not in {".git", "__pycache__", "node_modules"}
                and not (Path(current) / name).is_symlink()
            )
            for filename in filenames:
                path = Path(current) / filename
                try:
                    if path.is_symlink() or not path.is_file():
                        continue
                    file_stat = path.stat()
                    executable = bool(file_stat.st_mode & 0o111)
                    suffix_match = path.suffix.lower() in BINARY_SUFFIXES
                    signature_match = binary_signature(path)
                    name_match = filename.lower() in {"ffmpeg", "flac", "tesseract"}
                    if not (executable or suffix_match or signature_match or name_match):
                        continue
                    key = str(path)
                    if key in candidates:
                        continue
                    candidates[key] = {
                        "path": key, "size_bytes": file_stat.st_size,
                        "executable": executable, "sha256": sha256_file(path),
                        "detection": [
                            label for matched, label in (
                                (executable, "executable_mode"),
                                (suffix_match, "binary_extension"),
                                (signature_match, "binary_signature"),
                                (name_match, "known_binary_name"),
                            ) if matched
                        ],
                    }
                except OSError as exc:
                    scan_errors.append({"path": str(path), "stage": "file_scan", "errno": exc.errno, "error": str(exc)})
                    continue
    result = sorted(candidates.values(), key=lambda item: item["path"])
    (output / "system-binary-inventory.json").write_text(
        json.dumps({
            "scan_roots": [str(root) for root in roots],
            "candidate_count": len(result),
            "scan_error_count": len(scan_errors),
            "scan_errors": scan_errors,
            "coverage_note": (
                "Candidates are executable-mode files, recognized binary signatures, "
                "known binary extensions, or selected tool names. This bounded scan "
                "does not prove that all binaries in the image were found."
            ),
            "candidates": result,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return result


def copy_debian_copyright_files(
    doc_root: Path, copyright_root: Path, output: Path
) -> tuple[list[str], list[dict]]:
    """Copy Debian copyright files and preserve discovery/copy errors."""
    copied: list[str] = []
    scan_errors: list[dict] = []
    try:
        doc_stat = doc_root.stat()
        if not stat.S_ISDIR(doc_stat.st_mode):
            raise NotADirectoryError(errno.ENOTDIR, "Debian copyright root is not a directory", str(doc_root))
    except OSError as exc:
        return copied, [{
            "path": str(doc_root), "stage": "root_check",
            "errno": exc.errno, "error": str(exc),
        }]
    try:
        sources = sorted(doc_root.glob("*/copyright"))
    except OSError as exc:
        return copied, [{
            "path": str(doc_root), "stage": "copyright_discovery",
            "errno": exc.errno, "error": str(exc),
        }]
    root_absolute = doc_root.absolute()
    root_resolved = doc_root.resolve(strict=True)
    for source in sources:
        try:
            relative_source = source.absolute().relative_to(root_absolute)
            current = root_absolute
            for part in relative_source.parts:
                current = current / part
            # Debian commonly uses internal symlinks to share copyright files
            # between binary packages. Accept them only when the final target
            # remains inside /usr/share/doc; external targets remain forbidden.
            resolved_source = source.resolve(strict=True)
            resolved_source.relative_to(root_resolved)
            if not resolved_source.is_file():
                continue
            package_doc_name = source.parent.name
            suffix = hashlib.sha256(package_doc_name.encode("utf-8")).hexdigest()[:10]
            destination = copyright_root / f"{safe_component(package_doc_name)}-{suffix}.copyright"
            shutil.copyfile(resolved_source, destination)
            copied.append(destination.relative_to(output).as_posix())
        except ValueError as exc:
            scan_errors.append({
                "path": str(source), "stage": "unsafe_copyright_path",
                "errno": None, "error": str(exc),
            })
        except OSError as exc:
            scan_errors.append({
                "path": str(source), "stage": "copyright_copy",
                "errno": exc.errno, "error": str(exc),
            })
    return copied, scan_errors


def capture_executable_version(executable: str, command: str) -> dict:
    """Capture version output using the command-specific version flag."""
    version_flag = "-version" if command == "ffmpeg" else "--version"
    try:
        result = subprocess.run(
            [executable, version_flag], capture_output=True, text=True,
            timeout=10, check=False,
        )
        return {
            "version_output": (result.stdout + result.stderr)[:12000],
            "version_returncode": result.returncode,
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"version_error": str(exc)}


def capture_ffmpeg_build_configuration(executable: str) -> dict:
    """Capture the exact FFmpeg build flags from the image under review."""
    try:
        result = subprocess.run(
            [executable, "-buildconf"], capture_output=True, text=True,
            timeout=10, check=False,
        )
        return {
            "build_configuration_output": (result.stdout + result.stderr)[:20000],
            "build_configuration_returncode": result.returncode,
        }
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"build_configuration_error": str(exc)}


def collect_debian(output: Path) -> tuple[list[str], list[str], list[dict]]:
    query = subprocess.run(
        ["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\n"],
        check=True, capture_output=True, text=True,
    )
    packages = sorted(line for line in query.stdout.splitlines() if line.strip())
    (output / "debian-packages.tsv").write_text(
        "package\tversion\n" + "\n".join(packages) + "\n", encoding="utf-8"
    )
    copyright_root = output / "debian-copyright"
    copyright_root.mkdir(parents=True, exist_ok=True)
    doc_root = Path("/usr/share/doc")
    copied, debian_scan_errors = copy_debian_copyright_files(
        doc_root, copyright_root, output
    )

    (output / "debian-scan-errors.json").write_text(
        json.dumps({
            "scan_error_count": len(debian_scan_errors),
            "scan_errors": debian_scan_errors,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    copy_errors_by_package = {
        Path(item["path"]).parent.name: item
        for item in debian_scan_errors
        if item["stage"] in {"copyright_copy", "unsafe_copyright_path"}
    }
    coverage = audit_debian_copyright_coverage(
        packages, doc_root, set(copied), copy_errors_by_package
    )
    (output / "debian-package-copyright-audit.json").write_text(
        json.dumps({
            "package_count": len(coverage),
            "matched_package_count": sum(item["source_status"] == "found" for item in coverage),
            "missing_package_count": sum(item["source_status"] == "missing" for item in coverage),
            "copied_package_count": sum(item["copy_status"] == "copied" for item in coverage),
            "copy_failed_package_count": sum(item["copy_status"] == "copy_failed" for item in coverage),
            "packages": coverage,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    executable_evidence = []
    for command in ("flac", "ffmpeg", "tesseract"):
        executable = shutil.which(command)
        if not executable:
            continue
        binary = Path(executable).resolve()
        record = {"command": command, "path": str(binary)}
        try:
            record["size_bytes"] = binary.stat().st_size
            record["sha256"] = sha256_file(binary)
        except OSError as exc:
            record["hash_error"] = str(exc)
        record.update(capture_executable_version(executable, command))
        if command == "ffmpeg":
            record.update(capture_ffmpeg_build_configuration(executable))
        if command == "ffmpeg" and shutil.which("ldd"):
            try:
                linked = subprocess.run(
                    ["ldd", executable], capture_output=True, text=True,
                    timeout=10, check=False,
                )
                record["linked_libraries"] = (linked.stdout + linked.stderr)[:20000]
            except (OSError, subprocess.TimeoutExpired) as exc:
                record["ldd_error"] = str(exc)
        executable_evidence.append(record)
    (output / "system-executables.json").write_text(
        json.dumps(executable_evidence, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return packages, copied, coverage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    python_records, python_files, python_scan_errors = collect_python(output)
    debian_packages, debian_files, debian_coverage = collect_debian(output)
    system_binaries = scan_system_binaries(output)
    system_binary_report = json.loads(
        (output / "system-binary-inventory.json").read_text(encoding="utf-8")
    )
    debian_scan_report = json.loads(
        (output / "debian-scan-errors.json").read_text(encoding="utf-8")
    )
    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_commit": os.environ.get("GITHUB_SHA") or os.environ.get("RELAXBO_GIT_COMMIT"),
        "github_run_id": os.environ.get("GITHUB_RUN_ID") or os.environ.get("RELAXBO_GITHUB_RUN_ID"),
        "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT") or os.environ.get("RELAXBO_GITHUB_RUN_ATTEMPT"),
        "docker_image_reference": os.environ.get("RELAXBO_IMAGE_REFERENCE"),
        "docker_image_id": os.environ.get("RELAXBO_IMAGE_ID"),
        "python_distribution_count": len(python_records),
        "python_license_files_copied": len(python_files),
        "python_scan_error_count": len(python_scan_errors),
        "debian_package_count": len(debian_packages),
        "debian_copyright_files_copied": len(debian_files),
        "debian_packages_with_copyright": sum(item["source_status"] == "found" for item in debian_coverage),
        "debian_packages_missing_copyright": sum(item["source_status"] == "missing" for item in debian_coverage),
        "debian_copyright_files_copied_for_packages": sum(item["copy_status"] == "copied" for item in debian_coverage),
        "debian_copyright_copy_failures": sum(item["copy_status"] == "copy_failed" for item in debian_coverage),
        "system_binary_candidate_count": len(system_binaries),
        "system_binary_scan_error_count": system_binary_report["scan_error_count"],
        "debian_scan_error_count": debian_scan_report["scan_error_count"],
        "total_scan_error_count": (
            len(python_scan_errors) + debian_scan_report["scan_error_count"]
            + system_binary_report["scan_error_count"]
        ),
        "interpretation": (
            "Evidence inventory only. Missing metadata or files require manual "
            "upstream review; binary scanning is bounded to listed roots and "
            "detection rules. This report is not a legal compliance verdict."
        ),
    }
    (output / "SUMMARY.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output / "README.txt").write_text(
        "RelaxBo license evidence bundle\n"
        "================================\n"
        "Collected from the exact Docker image built by this CI run.\n"
        "Includes Python distribution license metadata and discovered license "
        "files, Debian package versions and per-package copyright-file coverage, "
        "system executable details, and a bounded filesystem inventory of binary "
        "candidates with paths, sizes, and SHA-256 hashes.\n\n"
        "The binary scan covers selected application and OS roots and uses "
        "executable mode, binary signatures, known extensions, and selected "
        "tool names. It is not a proof that every binary in the image was found.\n\n"
        "This is evidence for manual review, not a legal opinion or a "
        "certification of compliance. Check upstream terms and the actual "
        "distribution/deployment model before release.\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
