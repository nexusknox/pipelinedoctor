"""Turn a parsed log into findings: which step failed, why, and the lines that show it.

Rules are tried in a fixed priority order and the first one that matches explains the
step, so a root cause (a missing module) wins over its symptom (pytest's collection
error). A failing step no rule explains is reported as unexplained, never guessed at.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from pipelinedoctor.log import LogLine, ParsedLog, Step

Confidence = Literal["high", "medium", "low"]

# Evidence is quoted from logs, which can contain credentials GitHub did not know to mask.
# A named group "keep" marks a prefix to leave in place (e.g. "password=").
_SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)(?P<keep>bearer\s+)[A-Za-z0-9._~+/-]{16,}=*"),
    # The password in scheme://user:password@host, as in git+https:// requirements.
    re.compile(r"(?i)(?P<keep>\b[a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+(?=@)"),
    re.compile(
        r"(?i)(?P<keep>\b(?:password|passwd|secret|token|api[_-]?key)\s*[=:]\s*)[^\s'\"*]{6,}"
    ),
)


def redact(text: str) -> str:
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.groupdict().get("keep") or "") + "[REDACTED]", text)
    return text


class Evidence(BaseModel):
    line: int = Field(description="1-based line number in the log file")
    text: str

    @classmethod
    def of(cls, line: LogLine) -> Evidence:
        return cls(line=line.number, text=redact(line.text))


class RepoEvidence(BaseModel):
    path: str = Field(description="File in the repository, relative to its root")
    line: int | None = Field(description="1-based line, or None for facts about the whole file")
    text: str

    @field_validator("text")
    @classmethod
    def _redacted(cls, text: str) -> str:
        # Requirements files can hold credentials (git+https://user:token@...).
        return redact(text)


class Finding(BaseModel):
    rule: str = Field(description="Rule ID, e.g. PD001; PD000 means no rule explained the failure")
    title: str
    confidence: Confidence | None = Field(description="None for unexplained failures")
    job: str | None
    step: str
    exit_code: int | None
    cause: str
    fix: str
    evidence: list[Evidence]
    subject: str | None = Field(
        default=None, description="The file, module or command the finding is about"
    )
    repo_commit: str | None = Field(
        default=None, description="Commit the repository was checked at, if it was"
    )
    repo_evidence: list[RepoEvidence] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


Rule = Callable[[Step, Sequence[LogLine], ParsedLog], Finding | None]


def _finding(
    step: Step,
    *,
    rule: str,
    title: str,
    confidence: Confidence | None,
    cause: str,
    fix: str,
    evidence: Sequence[LogLine],
    subject: str | None = None,
) -> Finding:
    return Finding(
        rule=rule,
        title=title,
        confidence=confidence,
        job=step.job,
        step=step.title,
        exit_code=step.exit_code,
        cause=cause,
        fix=fix,
        evidence=[Evidence.of(line) for line in _unique(evidence)],
        subject=subject,
    )


def _unique(lines: Sequence[LogLine]) -> list[LogLine]:
    seen: dict[int, LogLine] = {}
    for line in lines:
        seen.setdefault(line.number, line)
    return sorted(seen.values(), key=lambda line: line.number)


def _first(
    window: Sequence[LogLine], pattern: re.Pattern[str]
) -> tuple[LogLine, re.Match[str]] | None:
    for line in window:
        match = pattern.search(line.text)
        if match:
            return line, match
    return None


def _exit_line(step: Step) -> list[LogLine]:
    return [e for e in step.errors if "exit code" in e.text][:1]


# ---------------------------------------------------------------------------- rules

_TIMEOUT = re.compile(r"has exceeded the maximum execution time of (\d+) minutes")
_CANCELLED = re.compile(r"The operation was canceled\.")


def timeout_or_cancelled(step: Step, window: Sequence[LogLine], log: ParsedLog) -> Finding | None:
    hit = _first(step.errors, _TIMEOUT)
    if hit:
        line, match = hit
        return _finding(
            step,
            rule="PD005",
            title="Job hit its time limit",
            confidence="high",
            cause=f"The job ran longer than its {match[1]}-minute limit and was stopped, "
            "so the step did not fail on its own.",
            fix="Find what was slow (a hung test, a network wait, a missing cache) before "
            "raising timeout-minutes.",
            evidence=[line],
        )
    hit = _first(step.errors, _CANCELLED)
    if hit:
        return _finding(
            step,
            rule="PD005",
            title="Run was cancelled",
            confidence="high",
            cause="The run was cancelled (by a person, a newer push with cancel-in-progress, "
            "or a failing job in the same matrix), not failed by this step.",
            fix="Re-run it; if it keeps being cancelled, check concurrency settings and "
            "fail-fast in the matrix.",
            evidence=[hit[0]],
        )
    return None


_NO_MODULE = re.compile(r"ModuleNotFoundError: No module named '(?P<module>[\w.]+)'")
_INSTALLED = re.compile(r"Successfully installed (?P<packages>.+)")


def _installed_packages(log: ParsedLog, job: str | None) -> dict[str, tuple[str, LogLine]]:
    """Packages pip reported installing in this job: normalised name -> (version, line)."""
    found: dict[str, tuple[str, LogLine]] = {}
    for line in log.lines:
        match = _INSTALLED.search(line.text) if line.job == job else None
        if not match:
            continue
        for item in match["packages"].split():
            # "httpx2-2.16.2": the version starts at the last hyphen followed by a digit.
            name, _, version = item.rpartition("-")
            if name and version[:1].isdigit():
                found[_normalise(name)] = (version, line)
    return found


def _normalise(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def missing_module(step: Step, window: Sequence[LogLine], log: ParsedLog) -> Finding | None:
    hit = _first(window, _NO_MODULE)
    if not hit:
        return None
    error_line, match = hit
    module = match["module"].split(".")[0]
    evidence = [error_line]
    importing = [
        line
        for line in window
        if re.search(rf"^\s*(import|from)\s+{re.escape(module)}\b", line.text)
    ]
    evidence += importing[:1]
    installed = _installed_packages(log, step.job)
    if _normalise(module) in installed:
        version, pip_line = installed[_normalise(module)]
        return _finding(
            step,
            rule="PD001",
            title=f"Module '{module}' installed but not importable",
            subject=module,
            confidence="medium",
            cause=f"pip installed {module} {version}, yet Python could not import it, so the "
            "tests probably ran under a different interpreter or environment.",
            fix="Install and run with the same interpreter (python -m pip ..., python -m "
            "pytest) and check which Python each step uses.",
            evidence=[*evidence, pip_line],
        )
    cause = (
        f"Python imports '{module}', but it was not installed in this run: it is not in "
        "pip's 'Successfully installed' list."
    )
    if installed:
        cause += (
            " If it is not in your requirements, it was most likely coming in as a dependency"
            " of another package, and a newer release of that package stopped depending on it."
        )
    similar = sorted(
        name
        for name in installed
        if name != _normalise(module) and name.startswith(_normalise(module))
    )
    if similar:
        cause += f" Note: {', '.join(similar)} was installed, which is a different package."
        evidence.append(installed[similar[0]][1])
    return _finding(
        step,
        rule="PD001",
        title=f"Missing Python module '{module}'",
        subject=module,
        confidence="high",
        cause=cause,
        fix=f"Declare {module} directly in your requirements, or pin the package that used "
        "to bring it in to the last version that worked.",
        evidence=evidence + _exit_line(step),
    )


_PERMISSION = re.compile(r"(?P<path>[^\s:]+): Permission denied")


def permission_denied(step: Step, window: Sequence[LogLine], log: ParsedLog) -> Finding | None:
    hit = _first(window, _PERMISSION)
    # "git@github.com: Permission denied (publickey)" is an SSH login failure, not a file.
    if hit and ("@" in hit[1]["path"] or "publickey" in hit[0].text):
        hit = None
    if step.exit_code != 126 and not hit:
        return None
    if hit:
        line, match = hit
        path = match["path"]
        confidence: Confidence = "high" if step.exit_code == 126 else "medium"
        return _finding(
            step,
            rule="PD002",
            title=f"'{path}' is not executable",
            subject=path,
            confidence=confidence,
            cause=f"The step ran {path} directly, but it is not executable, most likely because "
            "it has no executable bit in git. This usually happens to scripts committed from "
            "Windows, which has no executable bit to preserve.",
            fix=f"git update-index --chmod=+x {path}, then commit (or run it with bash).",
            evidence=[line, *_exit_line(step)],
        )
    return _finding(
        step,
        rule="PD002",
        title="Command could not be executed (exit 126)",
        confidence="medium",
        cause="Exit code 126 means a command was found but could not be run, usually "
        "because it is not executable.",
        fix="Check the file's executable bit (git ls-files -s shows mode 100755 when set).",
        evidence=_exit_line(step),
    )


_NOT_FOUND = re.compile(r"(?:line \d+: )?(?P<cmd>[\w./+-]+): (?:command )?not found")


def command_not_found(step: Step, window: Sequence[LogLine], log: ParsedLog) -> Finding | None:
    hit = _first(window, _NOT_FOUND)
    if step.exit_code != 127 and not hit:
        return None
    if hit:
        line, match = hit
        cmd = match["cmd"]
        return _finding(
            step,
            rule="PD003",
            title=f"Command '{cmd}' not found",
            subject=cmd,
            confidence="high" if step.exit_code == 127 else "medium",
            cause=f"The shell could not find '{cmd}' on the runner's PATH.",
            fix=f"Install {cmd} in an earlier step (or use an action that provides it), or "
            "fix the name if it is a typo.",
            evidence=[line, *_exit_line(step)],
        )
    return _finding(
        step,
        rule="PD003",
        title="Command not found (exit 127)",
        confidence="medium",
        cause="Exit code 127 means the shell could not find a command.",
        fix="Check the command name and that it is installed before this step.",
        evidence=_exit_line(step),
    )


_COLLECTING = re.compile(r"ERROR collecting (?P<path>\S+)")
_COLLECTION_SUMMARY = re.compile(r"Interrupted: (\d+) errors? during collection")


def pytest_collection_error(
    step: Step, window: Sequence[LogLine], log: ParsedLog
) -> Finding | None:
    summary = _first(window, _COLLECTION_SUMMARY)
    if not summary:
        return None
    files = [line for line in window if _COLLECTING.search(line.text)]
    cause_lines = [line for line in window if re.match(r"E\s{2,}\S", line.text)][:3]
    return _finding(
        step,
        rule="PD007",
        title="pytest could not import the tests",
        confidence="high",
        cause="pytest stopped before running any test because importing a test module "
        "raised an error; the lines starting with E show which.",
        fix="Fix the import error shown, then run python -m pytest --collect-only locally.",
        evidence=[*files[:3], *cause_lines, summary[0]],
    )


_FAILED_TEST = re.compile(r"^FAILED (?P<test>\S+)")
_RESULT = re.compile(r"=+ .*\b(\d+) failed\b.* =+")


def pytest_failures(step: Step, window: Sequence[LogLine], log: ParsedLog) -> Finding | None:
    failed = [line for line in window if _FAILED_TEST.match(line.text)]
    result = _first(window, _RESULT)
    if not failed and not result:
        return None
    count = result[1][1] if result else str(len(failed))
    names = [m["test"] for line in failed if (m := _FAILED_TEST.match(line.text))]
    shown = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    return _finding(
        step,
        rule="PD006",
        title=f"{count} test(s) failed",
        confidence="high",
        cause=f"The tests ran and {count} failed" + (f": {shown}." if shown else "."),
        fix="Run the named tests locally; PipelineDoctor cannot tell why an assertion "
        "failed, only which tests did.",
        evidence=[*failed[:5], *([result[0]] if result else [])],
    )


_KILLED = re.compile(r"\bKilled\b")


def probably_out_of_memory(step: Step, window: Sequence[LogLine], log: ParsedLog) -> Finding | None:
    if step.exit_code != 137:
        return None
    killed = [line for line in window if _KILLED.search(line.text)][:1]
    return _finding(
        step,
        rule="PD004",
        title="Process was killed (exit 137), probably out of memory",
        confidence="medium",
        cause="Exit code 137 means the process received SIGKILL. On hosted runners that is "
        "most often the kernel's out-of-memory killer, but a timeout or a manual kill "
        "gives the same code.",
        fix="Reduce memory use (fewer parallel workers, smaller batches) or use a larger runner.",
        evidence=[*killed, *_exit_line(step)],
    )


RULES: tuple[Rule, ...] = (
    timeout_or_cancelled,
    missing_module,
    permission_denied,
    command_not_found,
    pytest_collection_error,
    pytest_failures,
    probably_out_of_memory,
)

_ERRORISH = re.compile(r"(?i)\b(error|failed|failure|exception|fatal)\b")


def _unexplained(step: Step, window: Sequence[LogLine]) -> Finding:
    hints = [line for line in window if _ERRORISH.search(line.text) and line not in step.errors]
    return _finding(
        step,
        rule="PD000",
        title="No rule explains this failure",
        confidence=None,
        cause="The step failed, but none of PipelineDoctor's rules recognised why.",
        fix="Read the evidence lines below, which are the step's error messages.",
        evidence=[*hints[-4:], *step.errors[:2]],
    )


def diagnose(log: ParsedLog, rules: Sequence[Rule] = RULES) -> list[Finding]:
    """One finding per failing step: from the first rule that matches, or unexplained."""
    findings = []
    for step in log.failing_steps:
        window = log.window(step)
        finding = next((f for rule in rules if (f := rule(step, window, log)) is not None), None)
        findings.append(finding or _unexplained(step, window))
    return findings
