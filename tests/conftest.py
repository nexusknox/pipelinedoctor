"""Shared test helpers."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

MakeRepo = Callable[..., str]


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed git argv, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _make_repo(tmp_path: Path, files: dict[str, str], executable: tuple[str, ...] = ()) -> str:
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


@pytest.fixture
def make_repo() -> MakeRepo:
    """Build a one-commit repository at tmp_path/repo: make_repo(tmp_path, files, executable)."""
    return _make_repo
