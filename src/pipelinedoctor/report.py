"""Render findings as plain text, Markdown or JSON.

Much of what a report contains comes from outside: log lines from a run that may have
built a stranger's pull request, file names and requirements from the repository. So:

* text output drops control characters, so a log line cannot send escape codes to the
  terminal that shows the report;
* Markdown output, meant for job summaries and pull request comments, escapes the
  characters that make links, HTML and formatting, and puts evidence in code blocks
  whose fences are longer than any run of backticks inside them;
* JSON output is wrapped in an object with a version, so its shape can change later
  without breaking whoever reads it.
"""

from __future__ import annotations

import json
import re
import textwrap
from collections import Counter
from collections.abc import Sequence
from typing import Literal

from pipelinedoctor import __version__
from pipelinedoctor.diagnosis import Finding
from pipelinedoctor.workflow import LintFinding

Format = Literal["text", "markdown", "json"]
REPORT_VERSION = 1
WIDTH = 88

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>|~])")
_BACKTICKS = re.compile(r"`+")


def _plain(text: str) -> str:
    return _CONTROL.sub("", text.replace("\n", " "))


def _md(text: str) -> str:
    """Untrusted text as Markdown that renders as the same plain text."""
    return _MARKDOWN_SPECIAL.sub(r"\\\1", _plain(text))


def _md_code(text: str) -> str:
    """Untrusted text as an inline code span, whatever backticks it contains."""
    text = _plain(text)
    ticks = "`" * (max((len(run) for run in _BACKTICKS.findall(text)), default=0) + 1)
    return (
        f"{ticks} {text} {ticks}"
        if text.startswith("`") or text.endswith("`")
        else (f"{ticks}{text}{ticks}")
    )


def _md_block(rows: Sequence[str]) -> list[str]:
    rows = [_plain(row) for row in rows]
    longest = max((len(run) for row in rows for run in _BACKTICKS.findall(row)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}text", *rows, fence]


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _wrap(label: str, text: str, indent: str) -> list[str]:
    return textwrap.wrap(
        f"{label}{_plain(text)}",
        width=WIDTH,
        initial_indent=indent,
        subsequent_indent=indent + " " * len(label),
        break_on_hyphens=False,
    )


def _envelope(kind: str, **content: object) -> str:
    report = {"version": REPORT_VERSION, "tool": "pipelinedoctor", "tool_version": __version__}
    return json.dumps({**report, "kind": kind, **content}, indent=2) + "\n"


# ---------------------------------------------------------------------------- diagnosis


def _repo_rows(finding: Finding) -> list[str]:
    return [
        f"{e.path}:{e.line}: {e.text}" if e.line else f"{e.path}: {e.text}"
        for e in finding.repo_evidence
    ]


def _where(finding: Finding) -> str:
    parts = [f"job {finding.job}" if finding.job else None, f"step {finding.step}"]
    if finding.exit_code is not None:
        parts.append(f"exit code {finding.exit_code}")
    return ", ".join(p for p in parts if p)


def _diagnosis_text(findings: Sequence[Finding], log_name: str) -> str:
    if not findings:
        return f"No failing steps in {_plain(log_name)}.\n"
    out = [f"{_plural(len(findings), 'failing step')} in {_plain(log_name)}."]
    for f in findings:
        confidence = f.confidence or "unexplained"
        out += ["", f"{f.rule} [{confidence}] {_plain(f.title)}", f"  {_plain(_where(f))}"]
        if f.repo_commit:
            out.append(f"  checked against commit {f.repo_commit[:7]}")
        out += ["", *_wrap("Cause: ", f.cause, "  "), *_wrap("Fix:   ", f.fix, "  ")]
        if f.evidence:
            out += ["", "  Log evidence:"]
            out += [f"    {e.line:>5} | {_plain(e.text)}" for e in f.evidence]
        if f.repo_evidence:
            out += ["  Repository evidence:", *(f"    {_plain(r)}" for r in _repo_rows(f))]
        if f.notes:
            out += ["  Notes:", *(line for n in f.notes for line in _wrap("- ", n, "    "))]
    return "\n".join(out) + "\n"


def _diagnosis_markdown(findings: Sequence[Finding], log_name: str) -> str:
    if not findings:
        return f"## PipelineDoctor\n\nNo failing steps in {_md_code(log_name)}.\n"
    out = [
        "## PipelineDoctor",
        "",
        f"{_plural(len(findings), 'failing step')} in {_md_code(log_name)}.",
    ]
    for f in findings:
        out += ["", f"### {f.rule}: {_md(f.title)}", ""]
        out.append(f"- **Confidence:** {f.confidence or 'none (no rule explained this step)'}")
        where = [f"job {_md_code(f.job)}" if f.job else None, f"step {_md_code(f.step)}"]
        if f.exit_code is not None:
            where.append(f"exit code {f.exit_code}")
        out.append(f"- **Where:** {', '.join(w for w in where if w)}")
        if f.repo_commit:
            out.append(f"- **Checked against:** commit {_md_code(f.repo_commit[:7])}")
        out += ["", f"**Cause:** {_md(f.cause)}", "", f"**Fix:** {_md(f.fix)}"]
        if f.evidence:
            out += ["", "**Log evidence**", ""]
            out += _md_block([f"{e.line}: {e.text}" for e in f.evidence])
        if f.repo_evidence:
            out += ["", "**Repository evidence**", "", *_md_block(_repo_rows(f))]
        if f.notes:
            out += ["", "**Notes**", "", *(f"- {_md(n)}" for n in f.notes)]
    return "\n".join(out) + "\n"


def render_diagnosis(findings: Sequence[Finding], log_name: str, fmt: Format) -> str:
    if fmt == "json":
        return _envelope(
            "diagnosis", log=log_name, findings=[f.model_dump(mode="json") for f in findings]
        )
    if fmt == "markdown":
        return _diagnosis_markdown(findings, log_name)
    return _diagnosis_text(findings, log_name)


# ---------------------------------------------------------------------------- lint


def _lint_summary(findings: Sequence[LintFinding], files: Sequence[str]) -> str:
    counts = Counter(f.severity for f in findings)
    if not findings:
        return f"No problems in {_plural(len(files), 'workflow file')}."
    return (
        f"{_plural(counts['error'], 'error')} and {_plural(counts['warning'], 'warning')} "
        f"in {_plural(len(files), 'workflow file')}."
    )


def render_lint(findings: Sequence[LintFinding], files: Sequence[str], fmt: Format) -> str:
    if fmt == "json":
        return _envelope(
            "lint", files=list(files), findings=[f.model_dump(mode="json") for f in findings]
        )
    if fmt == "markdown":
        out = ["## PipelineDoctor: workflow lint", "", _lint_summary(findings, files)]
        for file in dict.fromkeys(f.file for f in findings):
            out += ["", f"### {_md_code(file)}", ""]
            for f in (f for f in findings if f.file == file):
                out.append(f"- **{f.severity}** {f.rule}, line {f.line}: {_md(f.message)}")
                out.append(f"  Fix: {_md(f.fix)}")
        return "\n".join(out) + "\n"
    out = []
    for f in findings:
        out.append(f"{_plain(f.file)}:{f.line}: {f.severity} {f.rule} {_plain(f.message)}")
        out += _wrap("fix: ", f.fix, "    ")
    return "\n".join([*out, _lint_summary(findings, files)]) + "\n"
