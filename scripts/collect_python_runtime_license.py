#!/usr/bin/env python3
"""Capture the CPython runtime license from the checksum-pinned source archive.

The official Python image removes its source tree after building CPython. This
helper extracts only the top-level LICENSE from the exact source archive whose
SHA-256 is carried by the image, and records provenance for manual review.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import tarfile
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect(
    archive: Path,
    version: str,
    expected_sha256: str,
    output_dir: Path,
    base_image_ref: str,
    base_image_digest: str,
) -> dict:
    if not re.fullmatch(r"3\.12\.\d+", version):
        raise ValueError(f"unsupported or invalid CPython version: {version!r}")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
        raise ValueError("expected SHA-256 must contain exactly 64 hexadecimal characters")
    if not base_image_ref.strip() or not base_image_digest.strip():
        raise ValueError("base image reference and digest are required")

    actual_archive_sha256 = sha256_file(archive)
    if actual_archive_sha256.lower() != expected_sha256.lower():
        raise ValueError(
            f"Python source archive SHA-256 mismatch: expected {expected_sha256}, "
            f"got {actual_archive_sha256}"
        )

    member_name = f"Python-{version}/LICENSE"
    with tarfile.open(archive, mode="r:xz") as bundle:
        try:
            member = bundle.getmember(member_name)
        except KeyError as exc:
            raise ValueError(f"source archive is missing {member_name}") from exc
        if not member.isfile() or member.issym() or member.islnk():
            raise ValueError(f"{member_name} is not a regular file")
        if member.size <= 0 or member.size > 1024 * 1024:
            raise ValueError(f"{member_name} has an unexpected size: {member.size}")
        source = bundle.extractfile(member)
        if source is None:
            raise ValueError(f"could not read {member_name}")
        license_bytes = source.read(1024 * 1024 + 1)
        if len(license_bytes) != member.size:
            raise ValueError("extracted Python LICENSE size does not match archive metadata")

    output_dir.mkdir(parents=True, exist_ok=True)
    license_path = output_dir / "LICENSE"
    license_path.write_bytes(license_bytes)
    manifest = {
        "component": "CPython",
        "version": version,
        "license_file": "python-runtime/LICENSE",
        "license_sha256": hashlib.sha256(license_bytes).hexdigest(),
        "source_archive_url": (
            f"https://www.python.org/ftp/python/{version.rsplit('.', 1)[0]}/"
            f"Python-{version}.tar.xz"
        ),
        "source_archive_sha256": actual_archive_sha256,
        "source_archive_checksum_origin": "PYTHON_SHA256 inherited from the official Python base image",
        "base_image_reference": base_image_ref,
        "base_image_digest": base_image_digest,
        "evidence_scope": (
            "The source archive checksum is verified against the value carried by "
            "the base image. This records the upstream CPython LICENSE text; it is "
            "not a legal compliance conclusion."
        ),
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--python-version", required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--base-image-ref", required=True)
    parser.add_argument("--base-image-digest", required=True)
    args = parser.parse_args()
    manifest = collect(
        args.archive, args.python_version, args.expected_sha256,
        args.output_dir, args.base_image_ref, args.base_image_digest,
    )
    print(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
