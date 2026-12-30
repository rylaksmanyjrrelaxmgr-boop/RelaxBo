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


    def test_latest_evidence_references_match_ci_1208(self) -> None:
        expected = (
            "CI #1208",
            "52823501260",
            "1018f4721dc823bcccf4c7cdbc649ec8e82b954b",
            "18270073187",
            "18271382389",
            "sha256:e73e932758b37d7a58b2ce7a7f9565bd62ced398fb7fff34faf0b0f2dfaecf05",
            "54985f4515cf58837cc85cd0fce5b0a8cb8469fdddf526eccceb87606a74ebeb",
            "7c94d7b393f2d6e517d4b7784a026fc7db813743ef030119ae91b44555e56e92",
        )
        for filename in ("LICENSE_REVIEW_MATRIX.md", "THIRD_PARTY_NOTICES.md"):
            content = (ROOT / filename).read_text(encoding="utf-8")
            for value in expected:
                with self.subTest(filename=filename, value=value):
                    self.assertIn(value, content)
        self.assertIn("Historical SBOM unresolved-license triage — CI #1204 (superseded by CI #1208)", (ROOT / "LICENSE_REVIEW_MATRIX.md").read_text(encoding="utf-8"))
        self.assertNotIn("The latest verified image evidence is CI #1207", (ROOT / "LICENSE_REVIEW_MATRIX.md").read_text(encoding="utf-8"))
        self.assertIn("Historical SBOM unresolved-license metadata — CI #1204 (superseded by CI #1208)", (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))
        self.assertNotIn("Latest matching CI image evidence — CI #1207", (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
