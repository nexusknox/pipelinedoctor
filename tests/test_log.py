"""Parser tests. The real fixtures are logs exported from failed runs; see fixtures/github."""

from pathlib import Path

import pytest

from pipelinedoctor.log import LogTooLargeError, decode, parse_log, read_log

FIXTURES = Path(__file__).parent / "fixtures" / "github"


def test_permission_denied_run_fails_in_the_script_step() -> None:
    log = read_log(FIXTURES / "swe-taskforge-exit126.log")
    [failed] = log.failing_steps
    assert failed.job == "docker"
    assert failed.title == "scripts/build_runtime_image.sh"
    assert failed.exit_code == 126
    assert any("Permission denied" in line.text for line in log.window(failed))


def test_steps_after_the_failure_are_not_mistaken_for_it() -> None:
    log = read_log(FIXTURES / "swe-taskforge-exit126.log")
    upload = next(s for s in log.steps if s.title.startswith("actions/upload-artifact"))
    assert upload.after_failure
    assert any("No files were found" in w.text for w in upload.warnings)
    assert upload not in log.failing_steps


@pytest.mark.parametrize("name", ["labellint-httpx.log", "llm-response-evaluator-httpx.log"])
def test_import_error_run_fails_in_pytest_step(name: str) -> None:
    log = read_log(FIXTURES / name)
    [failed] = log.failing_steps
    assert failed.title == "python -m pytest"
    assert failed.exit_code == 2
    assert any("No module named 'httpx'" in line.text for line in log.window(failed))


def test_steps_are_rebuilt_from_run_headers_not_the_unknown_step_column() -> None:
    log = read_log(FIXTURES / "labellint-httpx.log")
    assert [s.title for s in log.steps] == [
        "Set up job",
        "actions/checkout@v4",
        "actions/setup-python@v5",
        "pip install -r requirements.txt",
        "python -m pytest",
        "Post job cleanup",
    ]


def test_windows_damage_is_cleaned() -> None:
    log = read_log(FIXTURES / "labellint-httpx.log")
    first = log.lines[0]
    assert first.job == "test"
    assert first.timestamp == "2026-11-29T15:24:13.4889833Z"
    assert first.text == "Current runner version: '2.338.2'"  # mojibake byte-order mark gone
    # Colour codes written as literal "^[[36;1m" are removed.
    assert any(line.text == "pip install -r requirements.txt" for line in log.lines)
    assert not any("^[[" in line.text for line in log.lines)


def test_line_numbers_match_the_file() -> None:
    path = FIXTURES / "swe-taskforge-exit126.log"
    log = read_log(path)
    raw_lines = path.read_bytes().decode("utf-8").splitlines()
    [failed] = log.failing_steps
    error = failed.errors[0]
    assert "exit code 126" in raw_lines[error.number - 1]


def test_tabs_inside_log_text_are_kept() -> None:
    log = read_log(FIXTURES / "labellint-httpx.log")
    expected = "hint: \tgit config --global init.defaultBranch <name>"
    assert any(line.text == expected for line in log.lines)


SAMPLE = (
    "build\tUNKNOWN STEP\t2026-01-01T00:00:00.0000000Z ##[group]Run make\n"
    "build\tUNKNOWN STEP\t2026-01-01T00:00:01.0000000Z \x1b[31mboom\x1b[0m\n"
    "build\tUNKNOWN STEP\t2026-01-01T00:00:02.0000000Z "
    "##[error]Process completed with exit code 1.\n"
)


@pytest.mark.parametrize(
    "encoded",
    [
        SAMPLE.encode("utf-8"),
        b"\xef\xbb\xbf" + SAMPLE.encode("utf-8"),
        SAMPLE.encode("utf-16"),  # what Windows PowerShell 5.1 '>' writes
        SAMPLE.replace("\n", "\r\n").encode("utf-8"),
    ],
    ids=["utf-8", "utf-8-bom", "utf-16", "crlf"],
)
def test_encodings_and_line_endings_parse_the_same(encoded: bytes) -> None:
    log = parse_log(decode(encoded))
    [failed] = log.failing_steps
    assert (failed.job, failed.title, failed.exit_code) == ("build", "make", 1)
    assert log.lines[1].text == "boom"  # real escape sequences removed too


def test_raw_web_log_without_job_columns() -> None:
    raw = (
        "2026-01-01T00:00:00.0000000Z ##[group]Run npm test\n"
        "2026-01-01T00:00:01.0000000Z ##[error]Process completed with exit code 1.\n"
    )
    [failed] = parse_log(raw).failing_steps
    assert (failed.job, failed.title, failed.exit_code) == (None, "npm test", 1)


def test_each_job_gets_its_own_steps() -> None:
    two_jobs = (
        "a\tX\t2026-01-01T00:00:00Z ##[group]Run one\n"
        "a\tX\t2026-01-01T00:00:01Z ##[error]Process completed with exit code 1.\n"
        "b\tX\t2026-01-01T00:00:02Z ##[group]Run two\n"
        "b\tX\t2026-01-01T00:00:03Z ##[error]Process completed with exit code 2.\n"
    )
    failures = parse_log(two_jobs).failing_steps
    assert [(s.job, s.title, s.exit_code) for s in failures] == [("a", "one", 1), ("b", "two", 2)]


def test_empty_log_has_no_failure() -> None:
    log = parse_log("")
    assert log.steps == [] and log.failing_steps == []


def test_oversized_log_is_refused(tmp_path: Path) -> None:
    big = tmp_path / "big.log"
    big.write_bytes(b"x" * 101)
    with pytest.raises(LogTooLargeError):
        read_log(big, max_bytes=100)
