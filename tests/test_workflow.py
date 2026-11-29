"""Workflow linter tests."""

from pathlib import Path
from textwrap import dedent

import pytest

from pipelinedoctor.workflow import LintFinding, lint_paths, lint_text

REPO = Path(__file__).parent.parent
SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def lint(yaml_text: str) -> list[LintFinding]:
    return lint_text(dedent(yaml_text).lstrip(), "ci.yml")


def rules(yaml_text: str) -> list[tuple[str, str, int]]:
    return [(f.rule, f.severity, f.line) for f in lint(yaml_text)]


CLEAN_JOB = f"""
    permissions:
      contents: read
    jobs:
      test:
        runs-on: ubuntu-latest
        timeout-minutes: 10
        steps:
          - uses: actions/checkout@{SHA} # v7.0.1
"""


def test_our_own_ci_workflow_is_clean() -> None:
    assert lint_paths([REPO / ".github" / "workflows"]) == []


def test_clean_workflow_has_no_findings() -> None:
    assert lint("on: push\n" + dedent(CLEAN_JOB)) == []


# ------------------------------------------------------------------ WF001 python-version


def test_unquoted_310_is_an_error_because_yaml_reads_it_as_31() -> None:
    findings = lint(f"""
        on: push
        permissions: {{contents: read}}
        jobs:
          test:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            steps:
              - uses: actions/setup-python@{SHA}
                with:
                  python-version: 3.10
    """)
    [finding] = findings
    assert (finding.rule, finding.severity, finding.line) == ("WF001", "error", 10)
    assert "reads as 3.1" in finding.message
    assert finding.fix == 'Quote it: "3.10".'


def test_matrix_versions_and_include_entries_are_checked() -> None:
    found = rules("""
        on: push
        permissions: {contents: read}
        jobs:
          test:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            strategy:
              matrix:
                python-version: [3.12, "3.11", 3.10]
                include:
                  - python-version: 3.9
    """)
    assert found == [("WF001", "warning", 9), ("WF001", "error", 9), ("WF001", "warning", 11)]


def test_quoted_versions_are_fine() -> None:
    assert (
        rules("""
        on: push
        permissions: {contents: read}
        jobs:
          test:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            strategy:
              matrix:
                python-version: ["3.10", '3.13']
    """)
        == []
    )


# ------------------------------------------------------------------ WF002 pinning


@pytest.mark.parametrize(
    ("uses", "expected"),
    [
        ("actions/checkout@main", [("WF002", "error")]),
        ("actions/checkout@v4", [("WF002", "warning")]),
        ("actions/checkout", [("WF002", "error")]),
        (f"actions/checkout@{SHA}", []),
        ("./.github/actions/setup", []),
        ("docker://alpine:3.20", []),
    ],
)
def test_action_pinning(uses: str, expected: list[tuple[str, str]]) -> None:
    findings = lint(
        "on: push\n" + dedent(CLEAN_JOB.replace(f"actions/checkout@{SHA} # v7.0.1", uses))
    )
    assert [(f.rule, f.severity) for f in findings] == expected


# ------------------------------------------------------------------ WF003 / WF004 job settings


def test_missing_timeout_and_permissions_point_at_the_job_name() -> None:
    assert rules("""
        on: push
        jobs:
          build:
            runs-on: ubuntu-latest
            steps:
              - run: make
    """) == [("WF003", "warning", 3), ("WF004", "warning", 3)]


def test_job_level_permissions_are_enough_and_reusable_jobs_have_no_timeout() -> None:
    assert (
        rules(f"""
        on: push
        jobs:
          build:
            permissions: {{contents: read}}
            runs-on: ubuntu-latest
            timeout-minutes: 5
            steps:
              - run: make
          release:
            permissions: {{contents: write}}
            uses: org/workflows/.github/workflows/release.yml@{SHA}
    """)
        == []
    )


# ------------------------------------------------------------------ WF005 continue-on-error


def test_continue_on_error_on_tests_is_an_error_elsewhere_fine() -> None:
    assert rules("""
        on: push
        permissions: {contents: read}
        jobs:
          test:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            steps:
              - run: python -m pytest -q
                continue-on-error: true
              - run: ./upload-coverage.sh
                continue-on-error: true
    """) == [("WF005", "error", 9)]


def test_job_level_continue_on_error_is_a_warning() -> None:
    assert rules("""
        on: push
        permissions: {contents: read}
        jobs:
          test:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            continue-on-error: true
            steps:
              - run: make
    """) == [("WF005", "warning", 7)]


# ------------------------------------------------------------------ WF006 pull_request_target

PR_TARGET = f"""
    permissions: {{contents: read}}
    jobs:
      test:
        runs-on: ubuntu-latest
        timeout-minutes: 5
        steps:
          - uses: actions/checkout@{SHA}
            with:
              ref: ${{{{ github.event.pull_request.head.sha }}}}
"""


@pytest.mark.parametrize(
    "trigger",
    ["on: pull_request_target", "on: [push, pull_request_target]", "on:\n  pull_request_target:"],
)
def test_pull_request_target_checking_out_pr_code(trigger: str) -> None:
    # The "on" key must be read as text: plain YAML loading turns it into True.
    findings = lint(trigger + "\n" + dedent(PR_TARGET))
    assert [(f.rule, f.severity) for f in findings] == [("WF006", "error")]


def test_pull_request_trigger_checking_out_pr_code_is_fine() -> None:
    assert lint("on: pull_request\n" + dedent(PR_TARGET)) == []


# ------------------------------------------------------------------ files and bad input


def test_invalid_yaml_is_reported_with_its_line() -> None:
    [finding] = lint("on: push\njobs:\n  test: [unclosed\n")
    assert (finding.rule, finding.severity) == ("WF000", "error")
    assert finding.line >= 3


def test_lint_paths_reads_yml_and_yaml_and_refuses_huge_files(tmp_path: Path) -> None:
    (tmp_path / "a.yml").write_text("on: push\njobs:\n  x:\n    runs-on: ubuntu-latest\n")
    (tmp_path / "b.yaml").write_text("on: push\n" + dedent(CLEAN_JOB))
    (tmp_path / "notes.txt").write_text("not a workflow")
    findings = lint_paths([tmp_path])
    assert {Path(f.file).name for f in findings} == {"a.yml"}
    assert lint_paths([tmp_path / "b.yaml"], max_bytes=10)[0].rule == "WF000"


def test_aliases_do_not_break_the_linter() -> None:
    assert rules("""
        on: push
        permissions: {contents: read}
        jobs:
          test:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            strategy:
              matrix:
                python-version: &versions ["3.11", 3.10]
          again:
            runs-on: ubuntu-latest
            timeout-minutes: 5
            strategy:
              matrix:
                python-version: *versions
    """) == [("WF001", "error", 9), ("WF001", "error", 9)]
