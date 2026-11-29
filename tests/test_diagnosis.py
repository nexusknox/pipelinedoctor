"""Diagnosis tests: the three real logs first, then one synthetic log per rule and edge case."""

from pathlib import Path

import pytest

from pipelinedoctor.diagnosis import Finding, diagnose, redact
from pipelinedoctor.log import parse_log, read_log

FIXTURES = Path(__file__).parent / "fixtures" / "github"


def only(findings: list[Finding]) -> Finding:
    assert len(findings) == 1, findings
    return findings[0]


# ------------------------------------------------------------------ real logs


def test_real_exit_126_names_the_script_and_the_fix() -> None:
    finding = only(diagnose(read_log(FIXTURES / "swe-taskforge-exit126.log")))
    assert (finding.rule, finding.confidence, finding.exit_code) == ("PD002", "high", 126)
    assert finding.step == "scripts/build_runtime_image.sh"
    assert "git update-index --chmod=+x scripts/build_runtime_image.sh" in finding.fix
    assert [e.line for e in finding.evidence] == [268, 269]  # the error and the exit code


@pytest.mark.parametrize(
    ("name", "error_line", "import_line"),
    [("labellint-httpx.log", 352, 350), ("llm-response-evaluator-httpx.log", 350, 348)],
)
def test_real_missing_httpx_is_the_cause_not_the_collection_error(
    name: str, error_line: int, import_line: int
) -> None:
    finding = only(diagnose(read_log(FIXTURES / name)))
    # PD001 (the cause) must win over PD007 (pytest's collection error, the symptom).
    assert (finding.rule, finding.confidence) == ("PD001", "high")
    assert finding.title == "Missing Python module 'httpx'"
    evidence = {e.line: e.text for e in finding.evidence}
    assert "No module named 'httpx'" in evidence[error_line]
    assert evidence[import_line].strip().startswith("import httpx")
    # httpx2 was installed in this run; a substring match would wrongly call httpx installed.
    assert "httpx2 was installed, which is a different package" in finding.cause
    assert any("httpx2-2.16.2" in text for text in evidence.values())


# ------------------------------------------------------------------ synthetic logs


def gh_log(*steps: tuple[str, list[str], int | None]) -> str:
    """Build a gh-style log: each step is (title, output lines, exit code or None)."""
    out = []
    for title, lines, code in steps:
        out.append(f"##[group]Run {title}")
        out.append("##[endgroup]")
        out.extend(lines)
        if code is not None:
            out.append(f"##[error]Process completed with exit code {code}.")
    stamp = "2026-01-01T00:00:00.0000000Z"
    return "".join(f"job\tUNKNOWN STEP\t{stamp} {line}\n" for line in out)


def diagnose_text(*steps: tuple[str, list[str], int | None]) -> Finding:
    return only(diagnose(parse_log(gh_log(*steps))))


def test_timeout() -> None:
    log = gh_log(("pytest", ["running..."], None)).replace(
        "running...",
        "running...\n" + "job\tX\t2026-01-01T00:00:00Z ##[error]The job running on runner "
        "GitHub Actions 3 has exceeded the maximum execution time of 10 minutes.",
    )
    finding = only(diagnose(parse_log(log)))
    assert (finding.rule, finding.title) == ("PD005", "Job hit its time limit")
    assert "10-minute limit" in finding.cause


def test_cancelled() -> None:
    finding = diagnose_text(("make", ["##[error]The operation was canceled."], None))
    assert (finding.rule, finding.title) == ("PD005", "Run was cancelled")


def test_command_not_found() -> None:
    finding = diagnose_text(
        ("tox", ["/home/runner/work/_temp/step.sh: line 1: tox: command not found"], 127)
    )
    assert (finding.rule, finding.confidence, finding.title) == (
        "PD003",
        "high",
        "Command 'tox' not found",
    )


def test_exit_127_without_message_is_medium_confidence() -> None:
    finding = diagnose_text(("tox", [], 127))
    assert (finding.rule, finding.confidence) == ("PD003", "medium")


def test_exit_137_is_probably_out_of_memory_never_high_confidence() -> None:
    finding = diagnose_text(
        ("train", ["/home/runner/work/_temp/step.sh: line 1:  2213 Killed  python train.py"], 137)
    )
    assert (finding.rule, finding.confidence) == ("PD004", "medium")
    assert any("Killed" in e.text for e in finding.evidence)


def test_failing_tests_are_named() -> None:
    finding = diagnose_text(
        (
            "pytest",
            [
                "FAILED tests/test_a.py::test_one - AssertionError: 1 != 2",
                "FAILED tests/test_b.py::test_two - KeyError: 'x'",
                "========================= 2 failed, 40 passed in 1.20s =========================",
            ],
            1,
        )
    )
    assert (finding.rule, finding.title) == ("PD006", "2 test(s) failed")
    assert "tests/test_a.py::test_one, tests/test_b.py::test_two" in finding.cause


def test_collection_error_without_a_missing_module() -> None:
    finding = diagnose_text(
        (
            "pytest",
            [
                "_____ ERROR collecting tests/test_a.py _____",
                "E     SyntaxError: invalid syntax",
                "!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!",
            ],
            2,
        )
    )
    assert finding.rule == "PD007"
    assert any("SyntaxError" in e.text for e in finding.evidence)


def test_module_installed_but_not_importable_points_at_the_interpreter() -> None:
    finding = diagnose_text(
        ("pip install -r requirements.txt", ["Successfully installed httpx-0.28.1"], None),
        ("pytest", ["E   ModuleNotFoundError: No module named 'httpx'"], 2),
    )
    assert (finding.rule, finding.confidence) == ("PD001", "medium")
    assert "installed but not importable" in finding.title


def test_ssh_permission_denied_is_not_called_a_non_executable_file() -> None:
    finding = diagnose_text(("git push", ["git@github.com: Permission denied (publickey)."], 128))
    assert finding.rule == "PD000"


def test_unknown_failure_is_unexplained_with_its_error_lines() -> None:
    finding = diagnose_text(("deploy", ["Error: target cluster is unreachable"], 1))
    assert (finding.rule, finding.confidence) == ("PD000", None)
    assert any("cluster is unreachable" in e.text for e in finding.evidence)


def test_secrets_in_evidence_are_redacted() -> None:
    token = "ghp_" + "a1B2" * 9
    finding = diagnose_text(("deploy", [f"Error: push with {token} failed password=hunter2xyz"], 1))
    text = " ".join(e.text for e in finding.evidence)
    assert token not in text and "hunter2xyz" not in text
    assert "password=[REDACTED]" in text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Authorization: Bearer abcdefghijklmnop1234", "Authorization: Bearer [REDACTED]"),
        ("key AKIAABCDEFGHIJKLMNOP used", "key [REDACTED] used"),
        ("api_key: sk-proj-abcdefghijklmnopqrstu", "api_key: [REDACTED]"),
        ("token: ***", "token: ***"),  # already masked by GitHub: left alone
        (
            "git+https://deploy:hunter2secret@gitlab.example.com/org/pkg.git",
            "git+https://deploy:[REDACTED]@gitlab.example.com/org/pkg.git",
        ),
        ("https://user:p4ss@pypi.internal/simple", "https://user:[REDACTED]@pypi.internal/simple"),
        (
            "see https://docs.python.org:443/3/ and user@host:path",
            "see https://docs.python.org:443/3/ and user@host:path",
        ),
        ("No module named 'httpx'", "No module named 'httpx'"),
    ],
)
def test_redact(raw: str, expected: str) -> None:
    assert redact(raw) == expected


def test_passing_log_has_no_findings() -> None:
    assert diagnose(parse_log(gh_log(("pytest", ["5 passed"], None)))) == []
