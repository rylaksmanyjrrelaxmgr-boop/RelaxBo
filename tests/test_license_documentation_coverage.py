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


    def test_review_evidence_snapshot_metadata_is_consistent(self) -> None:
        expected = (
            "CI #1210",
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

        self.assertIn(
            "Historical SBOM unresolved-license triage — CI #1204 (superseded by CI #1210)",
            matrix,
        )
        self.assertIn(
            "Historical SBOM unresolved-license metadata — CI #1204 (superseded by CI #1210)",
            notices,
        )
        self.assertNotIn("The evidence snapshot selected for this review is CI #1208", matrix)
        self.assertNotIn("Reviewed matching CI image evidence snapshot — CI #1208", notices)
        self.assertNotIn("CI #1208 is current for the PR head", matrix)
        self.assertNotIn("Superseded by CI #1208.", notices)


if __name__ == "__main__":
    unittest.main()
