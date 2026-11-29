"""Read and parse GitHub Actions job logs.

Two input shapes are accepted:

* ``gh run view <id> --log-failed`` exports: ``<job>\\t<step>\\t<timestamp> <text>``.
  ``gh`` often cannot name the step and writes ``UNKNOWN STEP``, so steps are rebuilt
  from the log's own ``##[group]Run ...`` headers rather than taken from that column.
* Raw logs downloaded from the web UI: ``<timestamp> <text>``.

Logs saved on Windows arrive damaged in predictable ways, and every one of these was
seen in real exports from Windows PowerShell:

* the file may be UTF-16 (Windows PowerShell 5.1 ``>``) or UTF-8 with a byte-order mark;
* PowerShell decodes ``gh``'s UTF-8 output with the console code page before saving it,
  so the log's own byte-order mark turns into three stray characters (U+00B4 U+2557
  U+2510) and other non-ASCII text into mojibake (pip's progress bars become runs of
  U+00D4 U+00F6 U+00FC). ASCII text, which is where errors live, survives intact;
* colour codes appear either as real escape sequences or as literal ``^[[36;1m``;
* lines end with CRLF.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MAX_BYTES = 50 * 1024 * 1024

# The log's leading byte-order mark, intact or as mojibake from common Windows code pages.
_BOM_FORMS = (
    "\ufeff",  # intact
    "\u00b4\u2557\u2510",  # UTF-8 BOM read as code page 437/850 (seen in real exports)
    "\u00ef\u00bb\u00bf",  # UTF-8 BOM read as Windows-1252
)
_TIMESTAMP = re.compile(r"(?P<ts>\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) ?")
# Real escape sequences and the caret notation some exports use instead.
_ANSI = re.compile(r"(?:\x1b|\^\[)\[[0-9;?]*[A-Za-z]")
_COMMAND = re.compile(r"##\[(?P<cmd>group|endgroup|error|warning|notice|debug)\](?P<rest>.*)")
_EXIT_CODE = re.compile(r"Process completed with exit code (?P<code>\d+)\.")


class LogTooLargeError(ValueError):
    """The log is bigger than the configured limit."""


@dataclass(frozen=True)
class LogLine:
    number: int  # 1-based line number in the original file
    job: str | None
    timestamp: str | None
    text: str  # without timestamp, colour codes or byte-order mark


@dataclass
class Step:
    job: str | None
    title: str  # "Set up job", "Post job cleanup" or the text after "##[group]Run "
    first_line: int
    last_line: int
    errors: list[LogLine] = field(default_factory=list)
    warnings: list[LogLine] = field(default_factory=list)
    exit_code: int | None = None
    after_failure: bool = False  # ran after an earlier step in the same job had failed

    @property
    def failed(self) -> bool:
        return self.exit_code not in (None, 0) or bool(self.errors)


@dataclass
class ParsedLog:
    lines: list[LogLine]
    steps: list[Step]

    @property
    def failing_steps(self) -> list[Step]:
        """Steps that failed on their own, excluding steps that ran after a failure."""
        return [s for s in self.steps if s.failed and not s.after_failure]

    def window(self, step: Step) -> list[LogLine]:
        """The lines that belong to a step."""
        return [line for line in self.lines if step.first_line <= line.number <= step.last_line]


def decode(raw: bytes) -> str:
    """Decode a log file, whichever encoding the platform that saved it chose."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", errors="replace")
    return raw.decode("utf-8", errors="replace")


def read_log(path: Path, max_bytes: int = DEFAULT_MAX_BYTES) -> ParsedLog:
    size = path.stat().st_size
    if size > max_bytes:
        raise LogTooLargeError(f"{path} is {size} bytes; the limit is {max_bytes}")
    return parse_log(decode(path.read_bytes()))


def _split_line(raw: str) -> tuple[str | None, str]:
    """Separate a gh export's job column from the log text; raw logs have no columns."""
    parts = raw.split("\t", 2)
    if len(parts) == 3 and _TIMESTAMP.match(_strip_bom(parts[2])):
        return parts[0], parts[2]
    return None, raw


def _strip_bom(text: str) -> str:
    for bom in _BOM_FORMS:
        if text.startswith(bom):
            return text[len(bom) :]
    return text


def _clean(raw: str, number: int) -> LogLine:
    job, rest = _split_line(raw)
    rest = _strip_bom(rest)
    timestamp = None
    match = _TIMESTAMP.match(rest)
    if match:
        timestamp = match["ts"]
        rest = rest[match.end() :]
    return LogLine(number=number, job=job, timestamp=timestamp, text=_ANSI.sub("", rest))


def parse_log(text: str) -> ParsedLog:
    lines = [_clean(raw, i) for i, raw in enumerate(text.splitlines(), start=1)]
    steps: list[Step] = []
    current: Step | None = None

    for line in lines:
        command = _COMMAND.match(line.text)
        starts_step = (
            command is not None and command["cmd"] == "group" and command["rest"].startswith("Run ")
        )
        job_changed = current is not None and line.job != current.job
        if current is None or starts_step or job_changed or line.text == "Post job cleanup.":
            if starts_step and command is not None:
                title = command["rest"][len("Run ") :].strip()
            elif line.text == "Post job cleanup.":
                title = "Post job cleanup"
            else:
                title = "Set up job"
            current = Step(job=line.job, title=title, first_line=line.number, last_line=line.number)
            steps.append(current)
        current.last_line = line.number

        if command is None:
            continue
        if command["cmd"] == "error":
            current.errors.append(line)
            code = _EXIT_CODE.search(command["rest"])
            if code:
                current.exit_code = int(code["code"])
        elif command["cmd"] == "warning":
            current.warnings.append(line)

    failed_jobs: set[str | None] = set()
    for step in steps:
        if step.job in failed_jobs:
            step.after_failure = True
        elif step.failed:
            failed_jobs.add(step.job)
    return ParsedLog(lines=lines, steps=steps)
