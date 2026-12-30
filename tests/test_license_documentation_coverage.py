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


    def test_latest_evidence_references_match_ci_1207(self) -> None:
        expected = (
            "CI #1207",
            "52822499786",
            "66f6ffaa7180f1a0d1626b01120f518d74e8964b",
            "18271087316",
            "18271305607",
            "sha256:df80f833f794cb47c47dc0236839b5cbfa4735f6a06554ba13e7b739b591e106",
            "6534c0405f780864af809e6b60acd4028f839e63df0e764d9421eddcfb433541",
            "10a380809ba3ec1912d6ee5b18680f2d7083a7c774f96259c5335f4476e41e1f",
        )
        for filename in ("LICENSE_REVIEW_MATRIX.md", "THIRD_PARTY_NOTICES.md"):
            content = (ROOT / filename).read_text(encoding="utf-8")
            for value in expected:
                with self.subTest(filename=filename, value=value):
                    self.assertIn(value, content)
        self.assertIn("Historical SBOM unresolved-license triage — CI #1204 (superseded by CI #1207)", (ROOT / "LICENSE_REVIEW_MATRIX.md").read_text(encoding="utf-8"))
        self.assertNotIn("The latest verified image evidence is CI #1204", (ROOT / "LICENSE_REVIEW_MATRIX.md").read_text(encoding="utf-8"))
        self.assertIn("Historical SBOM unresolved-license metadata — CI #1204 (superseded by CI #1207)", (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))
        self.assertNotIn("Latest matching CI image evidence — CI #1204", (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
