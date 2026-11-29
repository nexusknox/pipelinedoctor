# ADR 0001: Deterministic rules, not a language model

- **Status:** accepted
- **Date:** 2026-11-29

## Context

A failed CI run needs one answer: why did it fail? A language model can produce a
plausible explanation for almost any log, including logs it does not understand. That
is the problem. A confident wrong diagnosis sends someone in the wrong direction, and
nothing in the output tells them it is wrong.

The failures that cost the most time in this portfolio's own repositories are a small,
recurring set:
- a script committed from Windows without its executable bit (swe-taskforge, exit 126);
- an undeclared module that an unpinned dependency stopped installing (labellint and
  llm-response-evaluator, httpx).

These have exact signatures in the log.

## Decision

Diagnose with explicit rules. Each rule:
- matches specific text in the log;
- quotes the lines it matched, with line numbers, as evidence;
- states a confidence level that follows from how direct that evidence is.

When no rule matches, report the failure as unexplained (PD000) and show the step's
error lines, rather than guessing.

## Consequences

**Benefits:**
- Every finding can be checked by reading its evidence lines.
- The same log always gives the same report, so it can be tested exactly. The test suite
  runs real logs from this portfolio's failed runs.
- It runs offline, with no API key, cost or data leaving the machine. This matters for
  logs that may contain internal details.

**Costs:**
- Coverage is limited to what has rules. An unrecognised failure gets PD000. That is
  honest, but less helpful than a good guess would be.
- Each new kind of failure needs a rule and tests.

## Alternatives considered

**A language model to summarise the log.**
- Rejected as the source of diagnoses, for the reasons above.
- It could be added later for PD000 cases, if its output were clearly labelled as
  unverified.

**Matching on exit codes alone.**
- Too coarse. Exit code 1 means almost anything.
- Exit codes are used as supporting evidence, not as the diagnosis.
