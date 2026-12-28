#!/usr/bin/env python3
"""Collect license metadata and license texts from the built RelaxBo image.

This creates an evidence bundle for human review. It does not decide whether
redistribution or deployment complies with any license.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from importlib import metadata


def safe_component(value: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._+-]+", "_", value).strip("._")
    return value[:120] or "unknown"


def collect_python(output: Path) -> tuple[list[dict], list[str]]:
    records: list[dict] = []
    copied: list[str] = []
    license_root = output / "python-license-files"
    license_root.mkdir(parents=True, exist_ok=True)

    distributions = sorted(
        metadata.distributions(),
        key=lambda dist: (
            (dist.metadata.get("Name") or "unknown").lower(),
            dist.version or "",
        ),
    )
    for dist in distributions:
        name = dist.metadata.get("Name") or "unknown"
        version = dist.version or "unknown"
        target = license_root / f"{safe_component(name)}-{safe_component(version)}"
        files: list[str] = []
        binary_candidates: list[dict] = []
        package_file_count = 0
        executable_file_count = 0
        for entry in dist.files or ():
            rel = PurePosixPath(str(entry))
            upper_name = rel.name.upper()
            in_license_dir = any(part.lower() in {"licenses", "license"} for part in rel.parts[:-1])
            looks_like_license = upper_name.startswith(
                ("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT")
            )
            if any(part in {"..", "."} for part in rel.parts):
                continue
            source = Path(dist.locate_file(entry))
            if not source.is_file():
                continue
            package_file_count += 1
            try:
                is_executable = bool(source.stat().st_mode & 0o111)
                if is_executable:
                    executable_file_count += 1
                if ("flac" in rel.name.lower() or rel.suffix.lower() in {".so", ".dll", ".dylib"}
                        or rel.name.lower() in {"ffmpeg", "tesseract"}):
                    binary_candidates.append({
                        "path": rel.as_posix(),
                        "size_bytes": source.stat().st_size,
                        "executable": is_executable,
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    })
            except OSError:
                pass
            if not (in_license_dir or looks_like_license):
                continue
            destination = target.joinpath(*[safe_component(part) for part in rel.parts])
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(source, destination)
            except OSError:
                continue
            relative = destination.relative_to(output).as_posix()
            files.append(relative)
            copied.append(relative)

        records.append(
            {
                "name": name,
                "version": version,
                "license_expression_or_text": dist.metadata.get("License"),
                "license_classifiers": [
                    item for item in (dist.metadata.get_all("Classifier") or [])
                    if item.startswith("License ::")
                ],
                "license_file_metadata": dist.metadata.get_all("License-File") or [],
                "collected_license_files": sorted(files),
                "package_file_count": package_file_count,
                "executable_file_count": executable_file_count,
                "binary_candidates": binary_candidates,
            }
        )

    (output / "python-packages.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return records, copied


def collect_debian(output: Path) -> tuple[list[str], list[str]]:
    query = subprocess.run(
        ["dpkg-query", "-W", "-f=${binary:Package}\t${Version}\n"],
        check=True,
        capture_output=True,
        text=True,
    )
    packages = sorted(line for line in query.stdout.splitlines() if line.strip())
    (output / "debian-packages.tsv").write_text(
        "package\tversion\n" + "\n".join(packages) + "\n",
        encoding="utf-8",
    )

    copyright_root = output / "debian-copyright"
    copyright_root.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    doc_root = Path("/usr/share/doc")
    if doc_root.exists():
        for source in sorted(doc_root.glob("*/copyright")):
            if not source.is_file():
                continue
            package = safe_component(source.parent.name)
            destination = copyright_root / f"{package}.copyright"
            try:
                shutil.copyfile(source, destination)
            except OSError:
                continue
            copied.append(destination.relative_to(output).as_posix())
    executable_evidence = []
    for command in ("flac", "ffmpeg", "tesseract"):
        executable = shutil.which(command)
        if not executable:
            continue
        binary = Path(executable).resolve()
        record = {"command": command, "path": str(binary)}
        try:
            record["size_bytes"] = binary.stat().st_size
            record["sha256"] = hashlib.sha256(binary.read_bytes()).hexdigest()
        except OSError as exc:
            record["hash_error"] = str(exc)
        try:
            version = subprocess.run(
                [executable, "--version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            record["version_output"] = (version.stdout + version.stderr)[:12000]
        except (OSError, subprocess.TimeoutExpired) as exc:
            record["version_error"] = str(exc)
        if command == "ffmpeg" and shutil.which("ldd"):
            try:
                linked = subprocess.run(
                    ["ldd", executable],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                record["linked_libraries"] = (linked.stdout + linked.stderr)[:20000]
            except (OSError, subprocess.TimeoutExpired) as exc:
                record["ldd_error"] = str(exc)
        executable_evidence.append(record)
    (output / "system-executables.json").write_text(
        json.dumps(executable_evidence, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return packages, copied


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)

    python_records, python_files = collect_python(output)
    debian_packages, debian_files = collect_debian(output)
    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "python_distribution_count": len(python_records),
        "python_license_files_copied": len(python_files),
        "debian_package_count": len(debian_packages),
        "debian_copyright_files_copied": len(debian_files),
        "interpretation": (
            "Evidence inventory only. Missing metadata or files require manual "
            "upstream review; this report is not a legal compliance verdict."
        ),
    }
    (output / "SUMMARY.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (output / "README.txt").write_text(
        "RelaxBo license evidence bundle\n"
        "================================\n"
        "Collected from the exact Docker image built by this CI run.\n"
        "Includes Python distribution license metadata, discovered Python "
        "license files, candidate binary paths and hashes, Debian package versions, "
        "system executable versions/build details, and available Debian "
        "copyright files.\n\n"
        "This is evidence for manual review, not a legal opinion or a "
        "certification of compliance. Check upstream terms and the actual "
        "distribution/deployment model before release.\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
