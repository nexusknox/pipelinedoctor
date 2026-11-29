"""Command-line interface.

    pipelinedoctor diagnose run.log [--repo DIR] [--commit SHA] [--format FORMAT]
    pipelinedoctor lint .github/workflows [--fail-on error|warning] [--format FORMAT]

Exit codes:
    0  nothing wrong: no failing steps, or no lint findings at the --fail-on level
    1  problems found: failing steps were diagnosed, or lint findings at that level
    2  the input could not be used: a missing file, a log too large, not a repository
"""

from __future__ import annotations

import argparse
import io
import sys
from collections.abc import Sequence
from pathlib import Path

from pipelinedoctor import __version__
from pipelinedoctor.diagnosis import diagnose
from pipelinedoctor.log import LogTooLargeError, read_log
from pipelinedoctor.repo import RepoError, correlate
from pipelinedoctor.report import Format, render_diagnosis, render_lint
from pipelinedoctor.workflow import lint_paths, workflow_files

OK, PROBLEMS, BAD_INPUT = 0, 1, 2


class InputError(Exception):
    """Input that cannot be used; reported on stderr with exit code 2."""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pipelinedoctor",
        description="Explain why a GitHub Actions run failed, and lint workflow files.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    formats = ["text", "markdown", "json"]

    diag = commands.add_parser(
        "diagnose",
        help="explain the failing steps in a run's log",
        description="Explain the failing steps in a log saved with "
        "'gh run view <run-id> --log-failed > run.log'.",
    )
    diag.add_argument("log", type=Path, help="the saved log file")
    diag.add_argument(
        "--repo", type=Path, help="a clone of the repository, to check the diagnosis against"
    )
    diag.add_argument(
        "--commit", help="check the repository at this commit instead of the one in the log"
    )
    diag.add_argument("--format", choices=formats, default="text")

    lint = commands.add_parser(
        "lint",
        help="check workflow files for risky settings",
        description="Check workflow files, or the .yml/.yaml files in directories.",
    )
    lint.add_argument("paths", type=Path, nargs="+", help="workflow files or directories")
    lint.add_argument(
        "--fail-on",
        choices=["error", "warning"],
        default="error",
        help="lowest severity that makes the exit code 1 (default: error)",
    )
    lint.add_argument("--format", choices=formats, default="text")
    return parser


def _diagnose(args: argparse.Namespace) -> tuple[str, int]:
    if args.commit and not args.repo:
        raise InputError("--commit needs --repo")
    try:
        log = read_log(args.log)
    except LogTooLargeError as exc:
        raise InputError(str(exc)) from exc
    findings = diagnose(log)
    if args.repo:
        try:
            findings = correlate(findings, log, args.repo, commit=args.commit)
        except (RepoError, ValueError) as exc:
            raise InputError(str(exc)) from exc
    fmt: Format = args.format
    return render_diagnosis(findings, str(args.log), fmt), PROBLEMS if findings else OK


def _lint(args: argparse.Namespace) -> tuple[str, int]:
    for path in args.paths:
        if not path.exists():
            raise InputError(f"{path} does not exist")
    files = workflow_files(args.paths)
    if not files:
        # Usually a mistyped path; passing silently would hide it in CI.
        raise InputError(f"no .yml or .yaml files in {', '.join(map(str, args.paths))}")
    findings = lint_paths(args.paths)
    failing = {"error"} if args.fail_on == "error" else {"error", "warning"}
    status = PROBLEMS if any(f.severity in failing for f in findings) else OK
    fmt: Format = args.format
    return render_lint(findings, [str(f) for f in files], fmt), status


def main(argv: Sequence[str] | None = None) -> int:
    # Reports quote log text in any script; never fail to print it (Windows consoles and
    # redirected output may not be UTF-8).
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    args = _parser().parse_args(argv)
    try:
        report, status = _diagnose(args) if args.command == "diagnose" else _lint(args)
    except (InputError, OSError) as exc:
        message = f"{exc.filename}: {exc.strerror}" if isinstance(exc, OSError) else str(exc)
        print(f"pipelinedoctor: error: {message}", file=sys.stderr)
        return BAD_INPUT
    sys.stdout.write(report)
    return status


if __name__ == "__main__":
    sys.exit(main())
