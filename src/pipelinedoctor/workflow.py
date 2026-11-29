"""Lint GitHub Actions workflow files for mistakes that cause failures or risk.

Workflows are read as a YAML node tree (``yaml.compose``) instead of being converted to
Python values. Converting loses exactly what matters here:

* YAML 1.1 reads the ``on:`` key as the boolean ``True``; a node keeps its text, "on";
* ``python-version: 3.10`` becomes the float ``3.1``; a node shows it was an unquoted
  number with the text "3.10";
* nodes carry line numbers, so every finding points at its line.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Literal, Protocol

import yaml
from pydantic import BaseModel
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

Severity = Literal["error", "warning"]
MAX_WORKFLOW_BYTES = 1024 * 1024

_FLOAT = "tag:yaml.org,2002:float"
_INT = "tag:yaml.org,2002:int"
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_BRANCH_REFS = {"main", "master", "develop", "dev", "trunk", "latest", "HEAD"}
_TEST_COMMAND = re.compile(
    r"\b(pytest|tox|nox|unittest|npm (run )?test|yarn test|pnpm test|go test|cargo test|"
    r"mvn (-\S+ )*test|gradle(w)? test|make test|jest|vitest)\b"
)
_PR_HEAD = re.compile(r"github\.event\.pull_request\.head\.(sha|ref)|github\.head_ref")


class _Add(Protocol):
    def __call__(
        self, rule: str, severity: Severity, node_or_line: Node | int, message: str, fix: str
    ) -> None: ...


class LintFinding(BaseModel):
    rule: str
    severity: Severity
    file: str
    line: int  # 1-based
    message: str
    fix: str


def _get(node: Node | None, key: str) -> Node | None:
    if isinstance(node, MappingNode):
        for k, v in node.value:
            if isinstance(k, ScalarNode) and k.value == key:
                return v if isinstance(v, Node) else None
    return None


def _items(node: Node | None) -> Iterator[tuple[str, Node]]:
    if isinstance(node, MappingNode):
        for k, v in node.value:
            if isinstance(k, ScalarNode):
                yield k.value, v


def _seq(node: Node | None) -> list[Node]:
    return list(node.value) if isinstance(node, SequenceNode) else []


def _text(node: Node | None) -> str | None:
    return node.value if isinstance(node, ScalarNode) else None


def _line(node: Node) -> int:
    return node.start_mark.line + 1


def _triggers(root: Node) -> set[str]:
    on = _get(root, "on")
    if isinstance(on, ScalarNode):
        return {on.value}
    if isinstance(on, SequenceNode):
        return {t for n in on.value if (t := _text(n))}
    return {name for name, _ in _items(on)}


def _numeric_versions(node: Node | None) -> Iterator[ScalarNode]:
    """Unquoted numeric scalars under a python-version value (scalar or list)."""
    for candidate in [node, *_seq(node)]:
        if isinstance(candidate, ScalarNode) and candidate.tag in (_FLOAT, _INT):
            yield candidate


def lint_text(text: str, file: str) -> list[LintFinding]:
    findings: list[LintFinding] = []

    def add(
        rule: str, severity: Severity, node_or_line: Node | int, message: str, fix: str
    ) -> None:
        line = node_or_line if isinstance(node_or_line, int) else _line(node_or_line)
        findings.append(
            LintFinding(
                rule=rule, severity=severity, file=file, line=line, message=message, fix=fix
            )
        )

    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        add(
            "WF000",
            "error",
            (mark.line + 1) if mark else 1,
            f"Not valid YAML: {exc}",
            "Fix the YAML syntax; GitHub will not run this workflow at all.",
        )
        return findings
    if not isinstance(root, MappingNode):
        return findings

    triggers = _triggers(root)
    has_workflow_permissions = _get(root, "permissions") is not None
    jobs = _get(root, "jobs")
    for key, job in jobs.value if isinstance(jobs, MappingNode) else []:
        _check_job(
            _text(key) or "?",
            key,
            job,
            triggers=triggers,
            has_workflow_permissions=has_workflow_permissions,
            add=add,
        )
    return sorted(findings, key=lambda f: (f.file, f.line, f.rule))


def _check_job(
    job_id: str,
    key: Node,
    job: Node,
    *,
    triggers: set[str],
    has_workflow_permissions: bool,
    add: _Add,
) -> None:
    if _get(job, "uses") is None and _get(job, "timeout-minutes") is None:
        add(
            "WF003",
            "warning",
            key,
            f"Job '{job_id}' has no timeout-minutes, so a hung step "
            "can run for the 6-hour default.",
            f"Add timeout-minutes to job '{job_id}' (a few times its normal duration).",
        )
    if not has_workflow_permissions and _get(job, "permissions") is None:
        add(
            "WF004",
            "warning",
            key,
            f"Job '{job_id}' does not set permissions, so its token "
            "gets the repository's default, which may be read-write.",
            "Add 'permissions: contents: read' at the top of the workflow and grant more "
            "only to jobs that need it.",
        )
    job_continue = _get(job, "continue-on-error")
    if job_continue is not None and _text(job_continue) == "true":
        add(
            "WF005",
            "warning",
            job_continue,
            f"Job '{job_id}' has continue-on-error: true, so its failures do not fail the run.",
            "Remove it, or limit it to a matrix entry that is allowed to fail.",
        )

    python_versions: list[Node | None] = []
    for name, value in _items(_get(_get(job, "strategy"), "matrix")):
        if name in ("python-version", "python"):
            python_versions.append(value)
        elif name in ("include", "exclude"):
            for entry in _seq(value):
                python_versions += [
                    v for k, v in _items(entry) if k in ("python-version", "python")
                ]
    for step in _seq(_get(job, "steps")):
        python_versions += _check_step(step, triggers, add)

    for scalar in (s for v in python_versions for s in _numeric_versions(v)):
        trailing_zero = scalar.tag == _FLOAT and scalar.value.rstrip("0") != scalar.value
        add(
            "WF001",
            "error" if trailing_zero else "warning",
            scalar,
            f"python-version {scalar.value} is an unquoted number"
            + (
                f", which YAML reads as {float(scalar.value)}."
                if trailing_zero
                else "; it works now, but 3.10-style versions will be misread."
            ),
            f'Quote it: "{scalar.value}".',
        )


def _check_step(step: Node, triggers: set[str], add: _Add) -> list[Node | None]:
    """Check one step; return its setup-python version node, if any, for WF001."""
    versions: list[Node | None] = []
    uses = _text(_get(step, "uses"))
    if uses:
        _check_uses(uses, step, add)
        action = uses.split("@")[0]
        if action == "actions/setup-python":
            versions.append(_get(_get(step, "with"), "python-version"))
        ref = _text(_get(_get(step, "with"), "ref")) or ""
        if (
            action == "actions/checkout"
            and "pull_request_target" in triggers
            and _PR_HEAD.search(ref)
        ):
            add(
                "WF006",
                "error",
                step,
                "pull_request_target runs with write access and secrets, "
                "and this step checks out the pull request's own code, which an outside "
                "contributor controls.",
                "Use the pull_request trigger to build or test PR code; keep "
                "pull_request_target for steps that never run PR code.",
            )
    step_continue = _get(step, "continue-on-error")
    run = _text(_get(step, "run")) or ""
    if step_continue is not None and _text(step_continue) == "true" and _TEST_COMMAND.search(run):
        add(
            "WF005",
            "error",
            step_continue,
            "A test step has continue-on-error: true, so failing tests still pass the run.",
            "Remove continue-on-error from the test step.",
        )
    return versions


def _check_uses(uses: str, step: Node, add: _Add) -> None:
    if uses.startswith(("./", "docker://")):
        return  # local actions are versioned with the repo; docker images are a separate check
    action, _, ref = uses.partition("@")
    if not ref:
        add(
            "WF002",
            "error",
            step,
            f"'{uses}' has no version at all.",
            f"Pin {action} to a full commit SHA, with the version in a comment.",
        )
    elif _FULL_SHA.match(ref):
        return
    elif ref in _BRANCH_REFS:
        add(
            "WF002",
            "error",
            step,
            f"'{uses}' follows the {ref} branch, so it changes whenever the action's authors push.",
            f"Pin {action} to a full commit SHA, with the version in a comment.",
        )
    else:
        add(
            "WF002",
            "warning",
            step,
            f"'{uses}' is pinned to a tag, which its owner can move to different code.",
            f"Pin {action} to the full commit SHA of {ref}, with '# {ref}' after it.",
        )


def workflow_files(paths: list[Path]) -> list[Path]:
    """The given files, plus every .yml/.yaml file directly inside the given directories."""
    files: list[Path] = []
    for path in paths:
        files += sorted([*path.glob("*.yml"), *path.glob("*.yaml")]) if path.is_dir() else [path]
    return files


def _unreadable(file: Path, message: str, fix: str) -> LintFinding:
    return LintFinding(
        rule="WF000", severity="error", file=str(file), line=1, message=message, fix=fix
    )


def lint_paths(paths: list[Path], max_bytes: int = MAX_WORKFLOW_BYTES) -> list[LintFinding]:
    """Lint workflow files, or every .yml/.yaml file in the given directories."""
    findings: list[LintFinding] = []
    for file in workflow_files(paths):
        if file.stat().st_size > max_bytes:
            findings.append(
                _unreadable(
                    file,
                    "File is too large to be a workflow.",
                    "Check that this is the right file.",
                )
            )
            continue
        try:
            text = file.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            findings.append(
                _unreadable(
                    file,
                    "File is not UTF-8 text, so GitHub cannot read it.",
                    "Save the file as UTF-8.",
                )
            )
            continue
        findings += lint_text(text, str(file))
    return findings
