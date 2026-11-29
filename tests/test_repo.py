"""Repository correlation tests.

Repositories are built in a temporary directory with git. Where a test uses a real log,
the repository holds the files that mattered at that run's commit, copied from the real
repository (the commits are named in each test).
"""

import subprocess
from pathlib import Path

import pytest

from pipelinedoctor.diagnosis import Finding, diagnose
from pipelinedoctor.log import ParsedLog, decode, parse_log, read_log
from pipelinedoctor.repo import RepoError, commit_from_log, correlate, repo_path

FIXTURES = Path(__file__).parent / "fixtures" / "github"
SWE_TASKFORGE = read_log(FIXTURES / "swe-taskforge-exit126.log")
LABELLINT = read_log(FIXTURES / "labellint-httpx.log")
NO_LOG = parse_log("")

# labellint at 5fd731a, the commit its failing run checked out.
LABELLINT_REQUIREMENTS = "streamlit>=1.50\ngoogle-genai>=2.0\npython-dotenv>=1.0\npandas>=2.0\n"
LABELLINT_CLIENT = "\n" * 10 + "import httpx  # Installed with google-genai\n"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git argv, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_repo(tmp_path: Path, files: dict[str, str], executable: tuple[str, ...] = ()) -> str:
    """Commit the files to a new repository at tmp_path/repo; return the commit SHA."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    for name, content in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(content)
    git(repo, "add", "-A")
    for name in executable:
        git(repo, "update-index", "--chmod=+x", name)
    git(repo, "commit", "-q", "-m", "state at the failing commit")
    return git(repo, "rev-parse", "HEAD")


def finding(rule: str, subject: str, confidence: str = "high") -> Finding:
    return Finding.model_validate(
        {
            "rule": rule,
            "title": "t",
            "confidence": confidence,
            "job": "test",
            "step": "s",
            "exit_code": 1,
            "cause": "from the log",
            "fix": "f",
            "evidence": [],
            "subject": subject,
        }
    )


def check(tmp_path: Path, found: Finding, sha: str, log: ParsedLog = NO_LOG) -> Finding:
    [result] = correlate([found], log, tmp_path / "repo", commit=sha)
    return result


# ------------------------------------------------------------------ the run's commit


@pytest.mark.parametrize(
    ("name", "sha"),
    [
        ("labellint-httpx.log", "5fd731a893975c230cc15d90ba69e77ba2d9aa91"),
        ("llm-response-evaluator-httpx.log", "74dc8debb154181bcf52a2626e94fc68475fc96e"),
        ("swe-taskforge-exit126.log", "6a022323b02acd467abcb317873f238be00b0eed"),
    ],
)
def test_commit_is_the_one_checkout_printed_not_the_runner_images(name: str, sha: str) -> None:
    # Line 5 of every log is "Commit: b8a594ea...", the runner image's commit: a trap.
    commit, line = commit_from_log(read_log(FIXTURES / name)) or ("", None)
    assert commit == sha
    assert line is not None and line.number == 107


def test_commit_falls_back_to_the_fetched_ref() -> None:
    text = decode((FIXTURES / "labellint-httpx.log").read_bytes())
    without = "\n".join(t for t in text.splitlines() if not t.endswith("git log -1 --format=%H"))
    commit, line = commit_from_log(parse_log(without)) or ("", None)
    assert commit.startswith("5fd731a")
    assert line is not None and "[new ref]" in line.text


def test_no_commit_in_log() -> None:
    assert commit_from_log(parse_log("Commit: b8a594ea514ff44cadb5342986c68b1eac6e22ed\n")) is None


# ------------------------------------------------------------------ PD002 exit 126


def test_script_stored_without_executable_bit_is_confirmed(tmp_path: Path) -> None:
    # swe-taskforge at 6a02232 stored the script as 100644.
    sha = make_repo(tmp_path, {"scripts/build_runtime_image.sh": "#!/bin/sh\n"})
    [diagnosed] = diagnose(SWE_TASKFORGE)
    result = check(tmp_path, diagnosed, sha, SWE_TASKFORGE)
    assert (result.rule, result.confidence, result.repo_commit) == ("PD002", "high", sha)
    assert "git stores it as 100644" in result.cause
    assert [(e.path, e.text) for e in result.repo_evidence] == [
        ("scripts/build_runtime_image.sh", f"mode 100644 at {sha[:7]}")
    ]


def test_script_that_is_executable_in_git_contradicts_the_diagnosis(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"build.sh": "#!/bin/sh\n"}, executable=("build.sh",))
    result = check(tmp_path, finding("PD002", "build.sh"), sha)
    assert result.confidence == "low"
    assert "100755" in result.cause and "not the cause" in result.cause
    assert "bash build.sh" in result.fix


def test_script_created_during_the_run(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"README.md": "x\n"})
    result = check(tmp_path, finding("PD002", "dist/run.sh"), sha)
    assert result.confidence == "medium"
    assert "chmod +x dist/run.sh" in result.fix
    assert result.notes == [f"dist/run.sh is not tracked by git at {sha[:7]}."]


@pytest.mark.parametrize(
    ("logged", "expected"),
    [
        ("/home/runner/work/swe-taskforge/swe-taskforge/scripts/a.sh", "scripts/a.sh"),
        ("./scripts/a.sh", "scripts/a.sh"),
        ("scripts/a.sh", "scripts/a.sh"),
        ("/usr/local/bin/tool", None),
        ("../outside.sh", None),
        ("scripts/../../outside.sh", None),
    ],
)
def test_repo_path(logged: str, expected: str | None) -> None:
    assert repo_path(logged) == expected


def test_paths_outside_the_repository_are_not_looked_up(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"a.sh": "x\n"})
    result = check(tmp_path, finding("PD002", "../../etc/passwd"), sha)
    assert result.confidence == "high"  # unchanged
    assert result.notes == [
        "../../etc/passwd is outside the repository, so git cannot say anything about it."
    ]


def test_path_from_the_log_is_not_a_git_pattern(tmp_path: Path) -> None:
    # ":(glob)*.sh" would match a.sh if git read it as a pathspec.
    sha = make_repo(tmp_path, {"a.sh": "x\n"})
    result = check(tmp_path, finding("PD002", ":(glob)*.sh"), sha)
    assert result.repo_evidence == []
    assert result.notes == [f":(glob)*.sh is not tracked by git at {sha[:7]}."]


# ------------------------------------------------------------------ PD001 missing module


def test_undeclared_import_is_the_root_cause(tmp_path: Path) -> None:
    sha = make_repo(
        tmp_path,
        {"requirements.txt": LABELLINT_REQUIREMENTS, "gemini_client.py": LABELLINT_CLIENT},
    )
    [diagnosed] = diagnose(LABELLINT)
    result = check(tmp_path, diagnosed, sha, LABELLINT)
    assert (result.rule, result.confidence) == ("PD001", "high")
    assert result.cause.startswith("gemini_client.py:11 imports httpx, but no requirements file")
    assert "'google-genai>=2.0'" in result.cause
    assert result.fix.startswith("Declare httpx in requirements.txt.")
    assert [(e.path, e.line) for e in result.repo_evidence] == [
        ("gemini_client.py", 11),
        ("requirements.txt", 1),
        ("requirements.txt", 2),
        ("requirements.txt", 3),
        ("requirements.txt", 4),
    ]
    assert result.evidence == diagnosed.evidence  # the log evidence is kept


def test_bounded_requirements_are_not_suspects(tmp_path: Path) -> None:
    sha = make_repo(
        tmp_path,
        {
            "requirements.txt": "a==1.0\nb>=1,<2\nc~=1.4\nd>=2  # unbounded\n-r other.txt\n",
            "app.py": "import httpx\n",
        },
    )
    result = check(tmp_path, finding("PD001", "httpx"), sha)
    assert [e.text for e in result.repo_evidence] == ["import httpx", "d>=2"]


def test_credentials_in_requirements_are_not_reported(tmp_path: Path) -> None:
    private_dependency = "git+https://deploy:hunter2secret@git.example.com/org/sdk.git"
    sha = make_repo(
        tmp_path,
        {
            "requirements.txt": private_dependency + "\n",
            "app.py": "import httpx  # api_key=a1b2c3d4e5f6\n",
        },
    )
    result = check(tmp_path, finding("PD001", "httpx"), sha)
    report = result.model_dump_json()
    assert "hunter2secret" not in report
    assert "a1b2c3d4e5f6" not in report
    assert result.repo_evidence[-1].text == (
        "git+https://deploy:[REDACTED]@git.example.com/org/sdk.git"
    )


def test_declared_module_that_was_not_installed(tmp_path: Path) -> None:
    sha = make_repo(
        tmp_path,
        {
            "requirements-dev.txt": "httpx>=0.27\n",
            "requirements.txt": "flask\n",
            "app.py": "import httpx\n",
        },
    )
    result = check(tmp_path, finding("PD001", "httpx"), sha)
    assert result.confidence == "medium"
    assert result.cause.startswith("requirements-dev.txt declares 'httpx>=0.27'")


def test_import_name_that_differs_from_the_package_name(tmp_path: Path) -> None:
    pyproject = '[project]\nname = "x"\ndependencies = [\n  "PyYAML>=6",\n]\n'
    sha = make_repo(tmp_path, {"pyproject.toml": pyproject, "x.py": "import yaml\n"})
    result = check(tmp_path, finding("PD001", "yaml"), sha)
    assert result.confidence == "medium"
    assert result.repo_evidence[-1].model_dump() == {
        "path": "pyproject.toml",
        "line": 4,
        "text": "PyYAML>=6",
    }


def test_similar_module_names_are_not_imports(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"a.py": "import httpx2\nfrom httpx_ws import x\n"})
    result = check(tmp_path, finding("PD001", "httpx"), sha)
    assert result.repo_evidence == []
    assert "no .py file starts a line by importing httpx" in result.notes[0]


def test_installed_but_not_importable_is_left_alone(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"app.py": "import httpx\n"})
    original = finding("PD001", "httpx", confidence="medium")
    result = check(tmp_path, original, sha)
    assert result.model_copy(update={"repo_commit": None}) == original


# ------------------------------------------------------------------ which commit, which repo


def test_missing_commit_leaves_the_finding_and_says_how_to_fetch_it(tmp_path: Path) -> None:
    make_repo(tmp_path, {"a.sh": "x\n"})
    [diagnosed] = diagnose(SWE_TASKFORGE)
    [result] = correlate([diagnosed], SWE_TASKFORGE, tmp_path / "repo")
    assert result.model_copy(update={"notes": []}) == diagnosed
    assert result.notes == [
        f"Commit 6a02232 is not in {tmp_path / 'repo'}, so the repository was not checked. "
        "Run 'git fetch origin 6a022323b02acd467abcb317873f238be00b0eed' there and try again."
    ]


def test_without_a_commit_head_is_used_and_said(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"run.sh": "x\n"})
    [result] = correlate([finding("PD002", "run.sh")], NO_LOG, tmp_path / "repo")
    assert result.repo_commit == sha
    assert "checked at HEAD" in result.notes[0]


def test_a_subdirectory_of_the_repository_works(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"scripts/run.sh": "x\n", "docs/index.md": "x\n"})
    [result] = correlate(
        [finding("PD002", "scripts/run.sh")], NO_LOG, tmp_path / "repo" / "docs", commit=sha
    )
    assert result.repo_evidence[0].text == f"mode 100644 at {sha[:7]}"


def test_other_findings_are_returned_unchanged(tmp_path: Path) -> None:
    sha = make_repo(tmp_path, {"a": "x\n"})
    other = finding("PD003", "make")
    assert correlate([other], NO_LOG, tmp_path / "repo", commit=sha) == [other]


def test_not_a_repository(tmp_path: Path) -> None:
    with pytest.raises(RepoError, match="not in a git repository"):
        correlate([], NO_LOG, tmp_path)


def test_a_commit_that_looks_like_an_option_is_refused(tmp_path: Path) -> None:
    make_repo(tmp_path, {"a": "x\n"})
    with pytest.raises(ValueError, match="not a commit"):
        correlate([], NO_LOG, tmp_path / "repo", commit="--output=stolen.txt")
