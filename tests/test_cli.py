"""Command-line interface: commands, formats and exit codes."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import MakeRepo
from pipelinedoctor import __version__, cli
from pipelinedoctor.cli import main
from pipelinedoctor.log import read_log

REPO = Path(__file__).parent.parent
FIXTURES = Path(__file__).parent / "fixtures" / "github"
SWE_TASKFORGE = str(FIXTURES / "swe-taskforge-exit126.log")
LABELLINT = str(FIXTURES / "labellint-httpx.log")
SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    status = main(list(argv))
    out, err = capsys.readouterr()
    return status, out, err


# ------------------------------------------------------------------ diagnose


def test_diagnose_reports_the_failure_and_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, err = run(capsys, "diagnose", SWE_TASKFORGE)
    assert (status, err) == (1, "")
    assert "PD002 [high] 'scripts/build_runtime_image.sh' is not executable" in out
    assert "checked against" not in out  # no --repo


def test_diagnose_checks_the_repository(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, make_repo: MakeRepo
) -> None:
    sha = make_repo(tmp_path, {"scripts/build_runtime_image.sh": "#!/bin/sh\n"})
    status, out, _ = run(
        capsys, "diagnose", SWE_TASKFORGE, "--repo", str(tmp_path / "repo"), "--commit", sha
    )
    assert status == 1
    assert f"checked against commit {sha[:7]}" in out
    assert f"scripts/build_runtime_image.sh: mode 100644 at {sha[:7]}" in out


def test_diagnose_json(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, _ = run(capsys, "diagnose", LABELLINT, "--format", "json")
    report = json.loads(out)
    assert (status, report["kind"], report["log"]) == (1, "diagnosis", LABELLINT)
    assert [(f["rule"], f["subject"]) for f in report["findings"]] == [("PD001", "httpx")]


def test_diagnose_markdown(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, _ = run(capsys, "diagnose", LABELLINT, "--format", "markdown")
    assert status == 1
    assert out.startswith("## PipelineDoctor\n")
    assert "### PD001: Missing Python module 'httpx'" in out


def test_passing_log_exits_0(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    log = tmp_path / "ok.log"
    log.write_text("build\tUNKNOWN STEP\t2026-11-29T10:00:00.0000000Z all good\n")
    assert run(capsys, "diagnose", str(log)) == (0, f"No failing steps in {log}.\n", "")


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["diagnose", "missing.log"], "missing.log: No such file or directory"),
        (["diagnose", LABELLINT, "--commit", "abc"], "--commit needs --repo"),
        (["diagnose", LABELLINT, "--repo", "{tmp}"], "is not in a git repository"),
        (["lint", "no/such/dir"], "no/such/dir does not exist"),
        (["lint", "{tmp}"], "no .yml or .yaml files in"),
    ],
)
def test_unusable_input_exits_2(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, argv: list[str], message: str
) -> None:
    status, out, err = run(capsys, *(a.replace("{tmp}", str(tmp_path)) for a in argv))
    assert (status, out) == (2, "")
    assert err.startswith("pipelinedoctor: error: ") and message in err


def test_a_commit_that_looks_like_an_option_exits_2(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, make_repo: MakeRepo
) -> None:
    make_repo(tmp_path, {"a": "x\n"})
    status, _, err = run(
        capsys, "diagnose", LABELLINT, "--repo", str(tmp_path / "repo"), "--commit=--output=x"
    )
    assert status == 2 and "not a commit" in err


def test_oversized_log_exits_2(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "read_log", lambda path: read_log(path, max_bytes=100))
    status, _, err = run(capsys, "diagnose", LABELLINT)
    assert status == 2 and "the limit is 100" in err


# ------------------------------------------------------------------ lint


def test_lint_our_own_workflows_is_clean(capsys: pytest.CaptureFixture[str]) -> None:
    status, out, _ = run(
        capsys, "lint", str(REPO / ".github" / "workflows"), "--fail-on", "warning"
    )
    assert (status, out) == (0, "No problems in 1 workflow file.\n")


WARNINGS_ONLY = f"""on: push
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA}
"""


@pytest.mark.parametrize(
    ("workflow", "fail_on", "expected"),
    [
        (WARNINGS_ONLY, "error", 0),
        (WARNINGS_ONLY, "warning", 1),
        (WARNINGS_ONLY.replace(SHA, "main"), "error", 1),
    ],
)
def test_lint_exit_code_follows_fail_on(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, workflow: str, fail_on: str, expected: int
) -> None:
    (tmp_path / "ci.yml").write_text(workflow)
    status, out, _ = run(capsys, "lint", str(tmp_path), "--fail-on", fail_on)
    assert status == expected
    assert "WF003" in out and "WF004" in out


def test_lint_reports_a_non_utf8_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    (tmp_path / "ci.yml").write_bytes(b"on: push\nname: caf\xe9\n")
    status, out, _ = run(capsys, "lint", str(tmp_path), "--format", "json")
    assert status == 1
    assert json.loads(out)["findings"][0]["message"].startswith("File is not UTF-8")


# ------------------------------------------------------------------ the installed program


def test_python_dash_m_and_version() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pipelinedoctor", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode, result.stdout) == (0, f"pipelinedoctor {__version__}\n")


def test_no_command_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([])
    assert exit_info.value.code == 2
    assert "required: command" in capsys.readouterr().err
