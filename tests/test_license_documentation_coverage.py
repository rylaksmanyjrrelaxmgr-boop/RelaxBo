from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def direct_requirement_names() -> set[str]:
    names = set()
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        if match:
            names.add(normalize_name(match.group(1)))
    return names


def direct_requirement_versions() -> dict[str, str]:
    versions = {}
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)(.*)", line)
        if match:
            specifier = match.group(2).strip()
            versions[normalize_name(match.group(1))] = (
                specifier[2:] if specifier.startswith("==") else specifier
            )
    return versions


def documented_requirement_versions(
    path: Path, section_heading: str, linked_names: bool
) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    section_start = text.find(section_heading)
    if section_start < 0:
        raise AssertionError(f"Missing documentation section: {section_heading}")
    section = text[section_start + len(section_heading):]
    next_heading = re.search(r"\n## ", section)
    if next_heading:
        section = section[:next_heading.start()]

    versions = {}
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        cells = line.split("|")
        if len(cells) < 4:
            continue
        first_cell = cells[1].strip()
        version = cells[2].strip()
        if first_cell.lower() in {"component", "---"} or not first_cell:
            continue
        if linked_names:
            match = re.match(r"\[([^\]]+)\]", first_cell)
            if not match:
                continue
            first_cell = match.group(1)
        versions[normalize_name(first_cell)] = version
    return versions


def documented_names(path: Path, section_heading: str, linked_names: bool) -> set[str]:
    text = path.read_text(encoding="utf-8")
    section_start = text.find(section_heading)
    if section_start < 0:
        raise AssertionError(f"Missing documentation section: {section_heading}")
    section = text[section_start + len(section_heading):]
    next_heading = re.search(r"\n## ", section)
    if next_heading:
        section = section[:next_heading.start()]

    names = set()
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        first_cell = line.split("|", 2)[1].strip()
        if first_cell.lower() in {"component", "---"} or not first_cell:
            continue
        if linked_names:
            match = re.match(r"\[([^\]]+)\]", first_cell)
            if not match:
                continue
            first_cell = match.group(1)
        names.add(normalize_name(first_cell))
    return names


class LicenseDocumentationCoverageTests(unittest.TestCase):
    def test_all_direct_requirements_are_in_third_party_notices(self) -> None:
        required = direct_requirement_names()
        documented = documented_names(
            ROOT / "THIRD_PARTY_NOTICES.md",
            "## Direct Python dependencies",
            linked_names=True,
        )
        self.assertEqual(required, documented, (
            f"Missing from THIRD_PARTY_NOTICES.md: {sorted(required - documented)}; "
            f"not present in requirements.txt: {sorted(documented - required)}"
        ))

    def test_all_direct_requirements_are_in_license_review_matrix(self) -> None:
        required = direct_requirement_names()
        documented = documented_names(
            ROOT / "LICENSE_REVIEW_MATRIX.md",
            "## Direct Python requirements",
            linked_names=False,
        )
        self.assertEqual(required, documented, (
            f"Missing from LICENSE_REVIEW_MATRIX.md: {sorted(required - documented)}; "
            f"not present in requirements.txt: {sorted(documented - required)}"
        ))


    def test_all_direct_requirement_versions_match_both_documents(self) -> None:
        required = direct_requirement_versions()
        for path, heading, linked_names in (
            (ROOT / "THIRD_PARTY_NOTICES.md", "## Direct Python dependencies", True),
            (ROOT / "LICENSE_REVIEW_MATRIX.md", "## Direct Python requirements", False),
        ):
            documented = documented_requirement_versions(path, heading, linked_names)
            self.assertEqual(required, documented, (
                f"Version/specifier mismatches in {path.name}: "
                f"{ {name: (required.get(name), documented.get(name)) for name in required.keys() | documented.keys() if required.get(name) != documented.get(name)} }"
            ))

    def test_review_evidence_snapshot_metadata_is_consistent(self) -> None:
        expected = (
            "CI #1210",
            "CI #1218",
            "CI #1219",
            "52965993734",
            "9b8f51496966f2bc93624d73e403890e95712159",
            "02ec8383792cdbc460aa0c5b4c618bff86200d18",
            "sha256:f510908d2a49931efa0b52a02f1066d5e3274d0bfded70ddfa9d6a3d08b0e8af",
            "18329613852",
            "17668e16ebc414bd6e19640764d1a371c23f5c4c2b3b2b7cbf8d39e5de1163bb",
            "18329299523",
            "a5ca2b4a92c76df919a982fa854cd11d71a33d94962ff690da9c704a83f0b4a2",
            "2027-03-31T12:37:55Z",
            "52865562497",
            "2d6ff02faac2e7a29d403d905476bca1e3c5c80a",
            "a695c4f3d9009565ff76e31c23e728b11a33d977",
            "sha256:3d0285185c836855004df24273987f0a22ac88f5ede5fb5441b132ed29ab3d08",
            "18288327493",
            "27eb08ef9ab9f17cd6c7c815cb3fe190f66070e789b1d2b27dbffb02dae46452",
            "18289066555",
            "ec2c76624383e32505ca7c0dc92a91961033a52797e081a2a799fa2ec611755f",
            "2027-03-30T23:52:18Z",
            "52828061453",
            "557fa031306e780a6d4193a2edf80d78372a2b24",
            "bf900419b4933e610f08514f89deece70f5f060c",
            "sha256:a56f80ff954f56794b5178fb91b40f56c85165d58d50244ea5cc89d660f9abe8",
            "18273008420",
            "fce0a93c080a777f8f803012b71026059de83511f952bbbd00f55e467c94ac3e",
            "18273686083",
            "ef4250002d691476ec18c2e78f867332b6d3215936967b143d949bd9f01982dc",
            "2027-03-30T19:54:45Z",
        )
        matrix = (ROOT / "LICENSE_REVIEW_MATRIX.md").read_text(encoding="utf-8")
        notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        for filename, content in (
            ("LICENSE_REVIEW_MATRIX.md", matrix),
            ("THIRD_PARTY_NOTICES.md", notices),
        ):
            for value in expected:
                with self.subTest(filename=filename, value=value):
                    self.assertIn(value, content)

        self.assertIn("PR verification snapshot — CI #1232", matrix)
        self.assertIn("Previous successful PR verification — CI #1219", matrix)
        self.assertIn("Previous successful PR verification — CI #1218", matrix)
        self.assertIn("Previous successful PR verification — CI #1219", notices)
        latest = (
            "CI #1232",
            "52992724251",
            "7d44f10369db7fd418d143c68b56cfc4664a7f18",
            "2825899662843589384d349e2e6387f8ed7369e1",
            "sha256:280e839ab0215d7d0d4d6e4a08e99a5bdb7da755f217e419a49372144a8d060b",
            "18340354250",
            "7ed0b6a97ced028401be6c96a318acfae21979127a6e8a3fc11ec9097e6bca85",
            "18340334351",
            "6f658fe56f3a1e040e0192e2d281d7ce06b8729f9ec85b1a2af858f5de528246",
            "2027-03-31T15:41:56Z",
        )
        for filename, content in (
            ("LICENSE_REVIEW_MATRIX.md", matrix),
            ("THIRD_PARTY_NOTICES.md", notices),
        ):
            for value in latest:
                with self.subTest(filename=filename, value=value):
                    self.assertIn(value, content)
        self.assertIn("Previous successful PR verification — CI #1218", notices)
        self.assertIn(
            "SBOM unresolved-license triage — CI #1232",
            matrix,
        )
        self.assertIn("speech_recognition/flac-win32.exe", matrix)
        self.assertIn("python-runtime/manifest.json", matrix)
        self.assertIn("OpenCV-wheel FFmpeg 5.1.4", matrix)
        # The historical unresolved-license triage is maintained in the review
        # matrix only; THIRD_PARTY_NOTICES.md intentionally contains no duplicate
        # CI #1204 section.
        self.assertNotIn(
            "Historical SBOM unresolved-license metadata — CI #1204",
            notices,
        )
        self.assertNotIn("The evidence snapshot selected for this review is CI #1208", matrix)
        self.assertNotIn("Reviewed matching CI image evidence snapshot — CI #1208", notices)
        self.assertNotIn("CI #1208 is current for the PR head", matrix)
        self.assertNotIn("CI #1210 is current for the PR head", matrix)
        self.assertIn("CI #1232 is retained above as a dated evidence snapshot", matrix)
        self.assertNotIn("Latest successful PR verification — CI #1222", matrix)
        self.assertNotIn("Superseded by CI #1208.", notices)


if __name__ == "__main__":
    unittest.main()