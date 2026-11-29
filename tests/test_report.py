"""Report rendering: safe output for terminals and Markdown, and a stable JSON shape."""

import json
import re

from pipelinedoctor import __version__
from pipelinedoctor.diagnosis import Evidence, Finding, RepoEvidence
from pipelinedoctor.report import render_diagnosis, render_lint
from pipelinedoctor.workflow import LintFinding


def finding(**changes: object) -> Finding:
    base = {
        "rule": "PD002",
        "title": "'build.sh' is not executable",
        "confidence": "high",
        "job": "test",
        "step": "make build",
        "exit_code": 126,
        "cause": "The step ran build.sh directly.",
        "fix": "git update-index --chmod=+x build.sh",
        "evidence": [Evidence(line=7, text="build.sh: Permission denied")],
    }
    return Finding.model_validate({**base, **changes})


def outside_code_blocks(markdown: str) -> str:
    """The Markdown with fenced blocks and inline code spans removed."""
    without_blocks = re.sub(r"^(`{3,})text\n.*?^\1$", "", markdown, flags=re.S | re.M)
    return re.sub(r"(`+).*?\1", "", without_blocks)


def test_markdown_escapes_html_and_links_from_the_log() -> None:
    hostile = finding(
        title="'<img src=x onerror=alert(1)>' is not executable",
        cause="See [the docs](https://evil.example) for **details** | more",
        evidence=[Evidence(line=3, text="<script>alert(1)</script>")],
    )
    markdown = render_diagnosis([hostile], "run.log", "markdown")
    prose = outside_code_blocks(markdown)
    assert not re.search(r"(?<!\\)<", prose)  # no HTML tag can open
    assert "[the docs](" not in prose and "**details**" not in prose
    assert r"\<img src=x onerror=alert(1)\>" in prose
    assert "```text\n3: <script>alert(1)</script>\n```" in markdown  # inert inside a block


def test_markdown_fences_and_code_spans_survive_backticks() -> None:
    tricky = finding(
        job="a`b",
        evidence=[Evidence(line=1, text="```"), Evidence(line=2, text="echo ````done````")],
    )
    markdown = render_diagnosis([tricky], "run.log", "markdown")
    assert "`````text\n1: ```\n2: echo ````done````\n`````" in markdown
    assert "job ``a`b``" in markdown


def test_text_output_drops_terminal_control_characters() -> None:
    sneaky = finding(
        evidence=[Evidence(line=1, text="ok\x1b]0;owned\x07 \x1b[2Jcleared\rover")],
        notes=["multi\nline"],
    )
    text = render_diagnosis([sneaky], "run.log", "text")
    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", text)
    assert "ok]0;owned [2Jclearedover" in text
    assert "- multi line" in text


def test_text_report_layout() -> None:
    checked = finding(
        repo_commit="6a022323b02acd467abcb317873f238be00b0eed",
        repo_evidence=[RepoEvidence(path="build.sh", line=None, text="mode 100644 at 6a02232")],
    )
    assert render_diagnosis([checked], "run.log", "text") == (
        "1 failing step in run.log.\n"
        "\n"
        "PD002 [high] 'build.sh' is not executable\n"
        "  job test, step make build, exit code 126\n"
        "  checked against commit 6a02232\n"
        "\n"
        "  Cause: The step ran build.sh directly.\n"
        "  Fix:   git update-index --chmod=+x build.sh\n"
        "\n"
        "  Log evidence:\n"
        "        7 | build.sh: Permission denied\n"
        "  Repository evidence:\n"
        "    build.sh: mode 100644 at 6a02232\n"
    )


def test_no_failures() -> None:
    assert render_diagnosis([], "run.log", "text") == "No failing steps in run.log.\n"
    assert "No failing steps in `run.log`." in render_diagnosis([], "run.log", "markdown")


def test_json_is_versioned_and_complete() -> None:
    report = json.loads(render_diagnosis([finding()], "run.log", "json"))
    assert {k: report[k] for k in ("version", "tool", "tool_version", "kind", "log")} == {
        "version": 1,
        "tool": "pipelinedoctor",
        "tool_version": __version__,
        "kind": "diagnosis",
        "log": "run.log",
    }
    assert Finding.model_validate(report["findings"][0]) == finding()


def test_lint_reports() -> None:
    findings = [
        LintFinding(
            rule="WF002",
            severity="error",
            file="ci.yml",
            line=4,
            message="'actions/checkout@main' follows the main branch.",
            fix="Pin it.",
        ),
        LintFinding(
            rule="WF003",
            severity="warning",
            file="ci.yml",
            line=2,
            message="Job 'test' has no timeout-minutes.",
            fix="Add one.",
        ),
    ]
    text = render_lint(findings, ["ci.yml", "other.yml"], "text")
    assert text.splitlines()[0] == (
        "ci.yml:4: error WF002 'actions/checkout@main' follows the main branch."
    )
    assert text.endswith("1 error and 1 warning in 2 workflow files.\n")
    assert render_lint([], ["ci.yml"], "text") == "No problems in 1 workflow file.\n"
    markdown = render_lint(findings, ["ci.yml"], "markdown")
    assert "### `ci.yml`" in markdown and "- **error** WF002, line 4:" in markdown
    report = json.loads(render_lint(findings, ["ci.yml"], "json"))
    assert (report["kind"], report["files"], len(report["findings"])) == ("lint", ["ci.yml"], 2)
