# Rule catalogue

PipelineDoctor has two sets of rules:
- **PD rules** explain failing steps in a run's log (`pipelinedoctor diagnose`).
- **WF rules** check workflow files (`pipelinedoctor lint`).

Each entry below says what the rule reads, how it decides, and where it is known to be wrong.

## How diagnosis works

The log is split into steps. A step fails when it reports a non-zero exit code (`Process completed with exit code N`) or
has an `##[error]` line.

Steps that run after a failure in the same job are marked as clean-up. An upload-artifact
step complaining that there are no files is an example. These steps are not diagnosed,
because they are consequences, not causes.

For each failing step, the rules are tried in this order, and the first match wins:

> PD005, PD001, PD002, PD003, PD007, PD006, PD004

**Why this order:**
- **PD005 (timeout or cancelled) goes first.** A cancelled or timed-out step can show
  any other symptom on its way down.
- **PD007 (collection error) goes before PD006 (failing tests).** A collection error
  also prints a "failed" summary.

**When nothing matches:**
- **PD000.** The step's error lines are shown, rather than a guess.

**Confidence levels:**

| Level | Meaning |
|:--|:--|
| high | The log states the cause directly. |
| medium | The log points to a usual cause, but other causes give the same signs. |
| low | The repository contradicts what the log suggests. |

Evidence lines are redacted before they are shown. Redaction covers GitHub, OpenAI and
AWS key shapes, bearer tokens, `password=`-style values, and passwords in URLs.

## PD rules (logs)

### PD001: Missing Python module

**Reads:**
- `ModuleNotFoundError: No module named 'x'` in the failing step.
- pip's `Successfully installed ...` lines anywhere in the same job.

**Decides:**
- **Not in pip's list:** high confidence.
  - The cause says the module was probably arriving as a dependency of another package
    that stopped depending on it.
  - Installed packages whose names start with the module's name are pointed out, such as
    `httpx2` for `httpx`.
  - Package names are compared exactly, after pip's normalisation (`-`, `_` and `.` are
    equal, and case is ignored). This matters: `httpx2` must not count as `httpx`.
- **In pip's list:** medium confidence. The title becomes "installed but not
  importable", because the tests probably ran under a different interpreter than the
  one pip installed into.

**With `--repo`** (see [Repository check](#repository-check)):
- Shows which files import the module.
- Shows whether any requirements file declares it.
- Lists requirements with no upper bound.

**Known gaps:**
- Only `ModuleNotFoundError` is recognised. `ImportError: cannot import name ...` (a
  module that exists but changed) is not.
- Namespace packages (`google.genai`) are reduced to their first part (`google`).

### PD002: Script not executable

**Reads:**
- `<path>: Permission denied` in the failing step.
- The step's exit code.

**Decides:**
- **The path, with exit code 126:** high confidence.
- **The path, with any other exit code:** medium confidence.
- **Exit code 126 alone:** medium confidence, with a generic finding.
- **Ignored:** `git@github.com: Permission denied (publickey)` is an SSH login failure,
  not a file, so it is skipped.

**With `--repo`:** git's file mode for the path, at the run's commit.

| Mode | Result |
|:--|:--|
| `100644` | Confirms the diagnosis (high) |
| `100755` | Contradicts it (low), and the cause is rewritten |
| Not tracked | The file was created during the run (medium) |

**Known gaps:**
- Paths are read up to the first space or colon, so a path containing either is cut short.

### PD003: Command not found

**Reads:**
- `<cmd>: command not found` or `<cmd>: not found` in the failing step.
- The step's exit code.

**Decides:**
- **The message, with exit code 127:** high confidence.
- **The message, with any other exit code:** medium confidence.
- **Exit code 127 alone:** medium confidence.

**Known gaps:**
- It cannot tell a typo from a tool that was never installed. The fix covers both.

### PD004: Process killed, probably out of memory

**Reads:**
- Exit code 137.
- A `Killed` line, if there is one, which is used as evidence.

**Decides:**
- Always **medium** confidence at most. Exit code 137 only means SIGKILL. The
  out-of-memory killer is the usual sender on hosted runners, but a timeout or a manual
  kill gives the same code.

**Known gaps:**
- It never confirms memory use. The log does not show it.

### PD005: Time limit reached, or run cancelled

**Reads:**
- `has exceeded the maximum execution time of N minutes` in the step's errors.
- `The operation was canceled.` in the step's errors.

**Decides:**
- High confidence. These messages come from GitHub itself.
- The cause says the step did not fail on its own.

**Known gaps:**
- It cannot say who or what cancelled a run: a person, a newer push, or matrix fail-fast.

### PD006: Failing tests

**Reads:**
- pytest's `FAILED <test>` lines.
- The `N failed` summary line.

**Decides:**
- High confidence that tests failed.
- Up to three tests are named in the cause.

**Known gaps:**
- It says which tests failed, never why.
- Only pytest's output format is recognised.

### PD007: pytest could not import the tests

**Reads:**
- `Interrupted: N errors during collection`.
- The `ERROR collecting <file>` lines.
- The `E ...` lines that show the import error.

**Decides:**
- High confidence.
- PD001 is tried first. So a collection error caused by a missing module is reported as
  PD001, which has the more specific fix.

### PD000: Unexplained

**Used when:** no rule matched a failing step.

**Shows:**
- The step's error lines.
- Up to four lines mentioning error, failed, exception or fatal.

Confidence is none, which means PipelineDoctor is saying it cannot tell.

## Repository check

`diagnose --repo DIR` reads the repository at the commit the run checked out. This is
the line after `git log -1 --format=%H` in the checkout step, or failing that the
`[new ref] <sha>` line.

The `Commit:` line at the top of every log is not used: it is the commit of the runner
image.

Only PD001 and PD002 use the repository. See
[ADR 0003](adr/0003-check-the-repository-at-the-runs-commit.md) for why the run's commit
is used, and what is done to make reading the repository safe.

## WF rules (workflow files)

The linter reads YAML's node tree instead of converted values; see
[ADR 0002](adr/0002-read-workflow-yaml-as-a-node-tree.md).

**Exit codes:**
- Errors make `pipelinedoctor lint` exit 1.
- Warnings do so only with `--fail-on warning`.

### WF001: python-version written as a number

**Finds:** an unquoted number as a `python-version`. This covers `actions/setup-python`
inputs, matrix values, and matrix `include` and `exclude` entries.

**Severity:**
- **Error** when the number ends in zero. YAML reads `3.10` as `3.1`, so the wrong
  Python is installed.
- **Warning** otherwise. `3.12` works, but only by luck.

### WF002: Action not pinned to a commit

**Finds:** `uses:` in steps that does not point at a full 40-character commit SHA.

**Severity:**

| Reference | Severity | Why |
|:--|:--|:--|
| None, or a branch (`main`, `master` and similar) | Error | It changes whenever the action's authors push. |
| A tag (`v4`) | Warning | Its owner can move it to different code. |

**Skipped:** local actions (`./...`) and `docker://` images.

**Known gaps:**
- Job-level `uses:` (reusable workflows) is not checked.
- Branch names outside a small list are treated as tags.

### WF003: No timeout-minutes

**Finds:** a job without `timeout-minutes`. Without it, a hung step runs for the 6-hour
default.

**Severity:** warning.

**Skipped:** jobs that call a reusable workflow. They cannot set it.

### WF004: No permissions

**Finds:** a job with no `permissions` key, when the workflow has none either. The job's
token then gets the repository's default, which may allow writing.

**Severity:** warning.

### WF005: continue-on-error

**Finds:** `continue-on-error: true`.

**Severity:**
- **Error** on a step whose command looks like a test run (pytest, tox, nox, npm test,
  go test, cargo test and others). Failing tests would still pass the run.
- **Warning** on a whole job.

**Known gaps:**
- Test steps are recognised by command name. A test script with an unusual name is missed.

### WF006: pull_request_target running pull request code

**Finds:** a workflow triggered by `pull_request_target` that checks out the pull
request's own code (`github.event.pull_request.head.sha`, `.head.ref` or
`github.head_ref`).

**Why it matters:** that trigger runs with write access and secrets, and the pull
request's code is controlled by whoever opened it.

**Severity:** error.

**Known gaps:**
- Only `actions/checkout` with a `ref:` input is checked. Fetching the code with `git`
  in a `run:` step is not.

### WF000: Unreadable workflow

**Finds:** a file that is not valid YAML, is not UTF-8, or is over 1 MB.

**Severity:** error. GitHub cannot run it either.
