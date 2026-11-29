"""Check findings against the repository, at the commit the failing run used.

A log says what happened; the repository says why. Checking the repository as it is now
would be wrong as often as right, because failures get fixed: the script that was not
executable gets chmod +x, the missing dependency gets declared. So every check reads git
objects at the run's commit, which actions/checkout prints in the log.

Only git's read commands are used, on committed objects; nothing from the repository is
run. Paths come from the log, so they are treated as untrusted: git gets them with
--literal-pathspecs (so ":(glob)*" is just a strange name), and paths that leave the
repository are not looked up at all.
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path, PurePosixPath

from pipelinedoctor.diagnosis import Finding, RepoEvidence, redact
from pipelinedoctor.log import LogLine, ParsedLog

GIT_TIMEOUT_SECONDS = 30
_SHA = re.compile(r"^[0-9a-f]{40}$")
_NEW_REF = re.compile(r"\* \[new ref\]\s+(?P<sha>[0-9a-f]{40}) ->")
_RUNNER_WORKSPACE = re.compile(r"^/home/runner/work/[^/]+/[^/]+/")
_REQUIREMENTS_FILE = re.compile(r"(^|/)requirements[^/]*\.txt$")
_REQUIREMENT = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(?P<spec>[^;#]*)"
)
_BOUNDED = re.compile(r"==|<|~=")  # an exact pin, an upper bound, or ~= (both)

# Import names that differ from the name pip installs. Deliberately short: a wrong guess
# here would hide a real "not declared" finding.
_DISTRIBUTION_FOR_MODULE = {
    "yaml": "pyyaml",
    "PIL": "pillow",
    "sklearn": "scikit-learn",
    "bs4": "beautifulsoup4",
    "dotenv": "python-dotenv",
    "cv2": "opencv-python",
    "jwt": "pyjwt",
    "dateutil": "python-dateutil",
}


class RepoError(Exception):
    """The repository cannot be read: not a git repository, or git failed."""


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class GitRepo:
    path: Path

    def _git(
        self, *args: str, ok_codes: tuple[int, ...] = (0,)
    ) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LITERAL_PATHSPECS": "1"}
        try:
            result = subprocess.run(  # noqa: S603 - fixed git argv, no shell
                ["git", "-c", "core.fsmonitor=false", "-C", str(self.path), *args],  # noqa: S607
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=GIT_TIMEOUT_SECONDS,
                env=env,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RepoError(f"could not run git: {exc}") from exc
        if result.returncode not in ok_codes:
            raise RepoError(f"git {args[0]} failed: {result.stderr.strip()}")
        return result

    @classmethod
    def open(cls, path: Path) -> GitRepo:
        """The repository containing ``path``, at its top level.

        Paths in the log are relative to the repository root, but git reads paths
        relative to the directory it runs in, so always run at the top level.
        """
        result = cls(path)._git("rev-parse", "--show-toplevel", ok_codes=(0, 128))
        if result.returncode != 0:
            raise RepoError(f"{path} is not in a git repository")
        return cls(Path(result.stdout.strip()))

    def has_commit(self, commit: str) -> bool:
        return (
            self._git("cat-file", "-e", f"{commit}^{{commit}}", ok_codes=(0, 1, 128)).returncode
            == 0
        )

    def resolve(self, ref: str) -> str:
        return self._git("rev-parse", "--verify", f"{ref}^{{commit}}").stdout.strip()

    def mode(self, commit: str, path: str) -> str | None:
        """Git's file mode (100644, 100755, 120000...) at the commit, or None if absent."""
        out = self._git("ls-tree", "-z", commit, "--", path).stdout
        for entry in filter(None, out.split("\0")):
            meta, _, name = entry.partition("\t")
            if name == path:
                return meta.split()[0]
        return None

    def files(self, commit: str) -> list[str]:
        return list(
            filter(None, self._git("ls-tree", "-r", "-z", "--name-only", commit).stdout.split("\0"))
        )

    def show(self, commit: str, path: str) -> str:
        return self._git("show", f"{commit}:{path}").stdout

    def grep(self, commit: str, pattern: str, pathspec: str) -> list[tuple[str, int, str]]:
        """(path, line, text) for each line matching a POSIX extended regex, at the commit."""
        out = self._git(
            "--no-literal-pathspecs",
            "grep",
            "-z",
            "-n",
            "-I",
            "-E",
            "-e",
            pattern,
            commit,
            "--",
            pathspec,
            ok_codes=(0, 1),
        ).stdout
        hits = []
        for row in out.splitlines():  # "<commit>:<path>\0<line>\0<text>"; paths may hold ":"
            head, number, text = row.split("\0", 2)
            hits.append((head.removeprefix(f"{commit}:"), int(number), text))
        return hits


def commit_from_log(log: ParsedLog, job: str | None = None) -> tuple[str, LogLine] | None:
    """The commit actions/checkout checked out, with the log line that shows it.

    Not the "Commit:" line at the top of every log: that is the runner image's commit.
    """
    lines = [line for line in log.lines if job is None or line.job == job]
    for previous, line in pairwise(lines):
        if previous.text.endswith("git log -1 --format=%H") and _SHA.match(line.text.strip()):
            return line.text.strip(), line
    for line in lines:
        if match := _NEW_REF.search(line.text):
            return match["sha"], line
    return None


def repo_path(path: str) -> str | None:
    """A path from the log as a path inside the repository, or None if it is not one."""
    path = _RUNNER_WORKSPACE.sub("", path).removeprefix("./")
    pure = PurePosixPath(path)
    if not path or pure.is_absolute() or ".." in pure.parts:
        return None
    return str(pure)


@dataclass(frozen=True)
class Requirement:
    file: str
    line: int | None
    text: str  # redacted: requirements can hold credentials (git+https://user:token@...)
    name: str  # normalised
    bounded: bool  # exact pin or an upper bound


def requirements(repo: GitRepo, commit: str) -> list[Requirement]:
    """Dependencies declared in requirements*.txt files and pyproject.toml."""
    found: list[Requirement] = []
    files = repo.files(commit)
    for file in (f for f in files if _REQUIREMENTS_FILE.search(f)):
        for row_number, raw in enumerate(repo.show(commit, file).splitlines(), start=1):
            text = raw.split(" #")[0].strip()
            if text and not text.startswith(("#", "-")) and (match := _REQUIREMENT.match(text)):
                found.append(
                    Requirement(
                        file,
                        row_number,
                        redact(text),
                        _normalise(match["name"]),
                        bool(_BOUNDED.search(match["spec"])),
                    )
                )
    if "pyproject.toml" in files:
        content = repo.show(commit, "pyproject.toml")
        try:
            project = tomllib.loads(content).get("project", {})
        except tomllib.TOMLDecodeError:
            project = {}
        declared = list(project.get("dependencies", []))
        for extra in project.get("optional-dependencies", {}).values():
            declared += extra
        lines = content.splitlines()
        for spec in declared:
            if isinstance(spec, str) and (match := _REQUIREMENT.match(spec)):
                number = next((i for i, row in enumerate(lines, 1) if spec in row), None)
                found.append(
                    Requirement(
                        "pyproject.toml",
                        number,
                        redact(spec),
                        _normalise(match["name"]),
                        bool(_BOUNDED.search(match["spec"])),
                    )
                )
    return found


def correlate(
    findings: list[Finding], log: ParsedLog, repo: Path, commit: str | None = None
) -> list[Finding]:
    """Return the findings with what the repository says about them added.

    ``commit`` overrides the commit read from the log. Findings that no repository fact
    bears on are returned unchanged.
    """
    if commit is not None and (not commit or commit.startswith("-")):
        raise ValueError(f"not a commit: {commit!r}")  # "-..." would be read as a git option
    git = GitRepo.open(repo)
    checked = []
    for finding in findings:
        if not finding.subject or finding.rule not in ("PD001", "PD002"):
            checked.append(finding)
            continue
        notes: list[str] = []
        sha = commit
        if sha is None and (found := commit_from_log(log, finding.job)):
            sha = found[0]
        if sha is None:
            sha = "HEAD"
            notes.append(
                "The log does not show which commit was checked out, so the repository "
                "was checked at HEAD, which may differ from what the run used."
            )
        if not git.has_commit(sha):
            missing = (
                f"Commit {sha[:7]} is not in {repo}, so the repository was not checked. "
                f"Run 'git fetch origin {sha}' there and try again."
            )
            checked.append(finding.model_copy(update={"notes": [*finding.notes, missing]}))
            continue
        sha = git.resolve(sha)
        base = finding.model_copy(update={"repo_commit": sha, "notes": [*finding.notes, *notes]})
        check = _check_script if finding.rule == "PD002" else _check_module
        checked.append(check(base, git, sha))
    return checked


def _with(finding: Finding, **update: object) -> Finding:
    return finding.model_copy(update=update)


def _check_script(finding: Finding, git: GitRepo, sha: str) -> Finding:
    subject = finding.subject or ""
    path = repo_path(subject)
    if path is None:
        note = f"{subject} is outside the repository, so git cannot say anything about it."
        return _with(finding, notes=[*finding.notes, note])
    mode = git.mode(sha, path)
    short = sha[:7]
    mode_evidence = [RepoEvidence(path=path, line=None, text=f"mode {mode} at {short}")]
    if mode == "100644":
        return _with(
            finding,
            confidence="high",
            cause=(
                f"The step ran {path} directly, but git stores it as 100644 (not executable) "
                f"at {short}, so the runner checks it out without the executable bit. This "
                "usually happens to scripts committed from Windows, which has no executable "
                "bit to preserve."
            ),
            repo_evidence=mode_evidence,
        )
    if mode == "100755":
        return _with(
            finding,
            confidence="low",
            cause=(
                f"git stores {path} as executable (100755) at {short}, so a missing "
                "executable bit in git is not the cause. Something during the run changed "
                "the file or how it is run: an earlier step may rewrite it, or it may be on "
                "a filesystem mounted noexec."
            ),
            fix=(
                f"Look for earlier steps that create, copy or modify {path}, and check its "
                f"shebang line. Running it as 'bash {path}' avoids the executable bit."
            ),
            repo_evidence=mode_evidence,
        )
    if mode is None:
        return _with(
            finding,
            confidence="medium",
            cause=(
                f"{path} is not in the repository at {short}, so it was created during the "
                "run, and the step that creates it does not make it executable."
            ),
            fix=f"Make the step that creates {path} run 'chmod +x {path}', or run it with bash.",
            notes=[*finding.notes, f"{path} is not tracked by git at {short}."],
        )
    return _with(finding, notes=[*finding.notes, f"git stores {path} with mode {mode}."])


def _check_module(finding: Finding, git: GitRepo, sha: str) -> Finding:
    module = finding.subject or ""
    if finding.confidence != "high":
        return finding  # "installed but not importable": the requirements are not the problem
    short = sha[:7]
    # POSIX classes, not \s or \b: git grep -E uses the platform's regex library.
    pattern = rf"^[[:space:]]*(import|from)[[:space:]]+{re.escape(module)}([^A-Za-z0-9_]|$)"
    importers = git.grep(sha, pattern, "*.py")
    declared = requirements(git, sha)
    distribution = _DISTRIBUTION_FOR_MODULE.get(module, module)
    direct = [req for req in declared if req.name == _normalise(distribution)]
    import_evidence = [RepoEvidence(path=p, line=n, text=t.strip()) for p, n, t in importers[:3]]

    if direct:
        req = direct[0]
        return _with(
            finding,
            confidence="medium",
            cause=(
                f"{req.file} declares '{req.text}' at {short}, yet it was not installed, so "
                "this step most likely installed a different requirements file, or none."
            ),
            fix=f"Make the install step use {req.file}, and run it before the code.",
            repo_evidence=[
                *import_evidence,
                RepoEvidence(path=req.file, line=req.line, text=req.text),
            ],
        )
    if not importers:
        note = (
            f"At {short}, no .py file starts a line by importing {module}, and no "
            "requirements file declares it; a dependency may import it, or the import may "
            "be inside a function or a list of imports."
        )
        return _with(finding, notes=[*finding.notes, note])

    first_path, first_line, _ = importers[0]
    unbounded = [req for req in declared if not req.bounded]
    cause = (
        f"{first_path}:{first_line} imports {module}, but no requirements file declares it "
        f"at {short}. It was only installed as a dependency of another package, so most "
        "likely a new release of that package stopped installing it."
    )
    if unbounded:
        listed = ", ".join(f"'{req.text}'" for req in unbounded)
        cause += f" Requirements with no upper bound, any of which may have changed: {listed}."
    target = next((req.file for req in declared if req.file != "pyproject.toml"), None)
    target = target or ("pyproject.toml" if declared else "requirements.txt")
    return _with(
        finding,
        confidence="high",
        cause=cause,
        fix=(
            f"Declare {distribution} in {target}. Upper bounds on the requirements above "
            "stop a new major release from changing your dependencies without warning."
        ),
        repo_evidence=[
            *import_evidence,
            *(RepoEvidence(path=req.file, line=req.line, text=req.text) for req in unbounded),
        ],
    )
