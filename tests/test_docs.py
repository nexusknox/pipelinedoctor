"""The documentation must describe the rules the code has, and its links must work."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
RULE_ID = re.compile(r'"((?:PD|WF)\d{3})"')


def rules_in_code() -> set[str]:
    return {
        rule
        for source in (ROOT / "src" / "pipelinedoctor").glob("*.py")
        for rule in RULE_ID.findall(source.read_text())
    }


def test_rule_ids_are_found_in_the_code() -> None:
    # Guards the test below against a regex that silently matches nothing.
    assert {"PD000", "PD001", "PD007", "WF000", "WF006"} <= rules_in_code()


def test_catalogue_has_a_section_for_every_rule_and_no_others() -> None:
    catalogue = (ROOT / "docs" / "rules.md").read_text()
    assert set(re.findall(r"^### ((?:PD|WF)\d{3}):", catalogue, re.M)) == rules_in_code()


def test_readme_tables_list_every_rule_and_no_others() -> None:
    readme = (ROOT / "README.md").read_text()
    assert set(re.findall(r"^\| ((?:PD|WF)\d{3}) \|", readme, re.M)) == rules_in_code()


@pytest.mark.parametrize(
    "document",
    sorted(p.relative_to(ROOT) for p in [ROOT / "README.md", *(ROOT / "docs").rglob("*.md")]),
    ids=str,
)
def test_relative_links_point_at_files_that_exist(document: Path) -> None:
    text = (ROOT / document).read_text()
    targets = re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text)
    missing = [
        target
        for target in targets
        if not target.startswith(("http://", "https://", "mailto:"))
        and not ((ROOT / document).parent / target).exists()
    ]
    assert missing == []
