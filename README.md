# PipelineDoctor

Explains why a GitHub Actions run failed. It reads the run's log and, optionally, the
repository at the commit the run used. For each failing step it reports:

- the likely root cause, with a fix and a confidence level;
- the log lines that show the cause, with their line numbers.

When no rule explains a failure, it says so instead of guessing. It also lints workflow
files for settings that cause failures or risk.

It uses deterministic rules, not a language model, so every finding can be checked
against its evidence ([why](docs/adr/0001-deterministic-rules-not-a-language-model.md)).

**Status:** 0.1.0, an initial release. It covers the failure types listed below. Install
it from GitHub; it is not on PyPI.

## Example

This is real output, from a failed run of this portfolio's
[swe-taskforge](https://github.com/nexusknox/swe-taskforge) (run 45906795513), checked
against a clone of that repository:

```text
$ pipelinedoctor diagnose run.log --repo ../swe-taskforge
1 failing step in run.log.

PD002 [high] 'scripts/build_runtime_image.sh' is not executable
  job docker, step scripts/build_runtime_image.sh, exit code 126
  checked against commit 6a02232

  Cause: The step ran scripts/build_runtime_image.sh directly, but git stores it as
         100644 (not executable) at 6a02232, so the runner checks it out without the
         executable bit. This usually happens to scripts committed from Windows, which
         has no executable bit to preserve.
  Fix:   git update-index --chmod=+x scripts/build_runtime_image.sh, then commit (or run
         it with bash).

  Log evidence:
      268 | /home/runner/work/_temp/e9dc40b2-cb21-471a-bb77-5bc94f6c6782.sh: line 1: scripts/build_runtime_image.sh: Permission denied
      269 | ##[error]Process completed with exit code 126.
  Repository evidence:
    scripts/build_runtime_image.sh: mode 100644 at 6a02232
```

That clone's current HEAD already has the fix: the script is `100755` there. The check
read the repository at `6a02232`, the commit in the log, so it confirmed the diagnosis
instead of contradicting it
([why](docs/adr/0003-check-the-repository-at-the-runs-commit.md)).

## What it recognises

Every rule is described in the [rule catalogue](docs/rules.md), including what it reads
and where it is known to be wrong.

**Failing steps** (`pipelinedoctor diagnose`):

| Rule | Recognises | Confidence |
|:--|:--|:--|
| PD001 | Missing Python module (and whether pip installed it) | high; medium if installed |
| PD002 | Script not executable (exit 126) | high |
| PD003 | Command not found (exit 127) | high |
| PD004 | Process killed (exit 137), probably out of memory | medium at most |
| PD005 | Job time limit reached, or run cancelled | high |
| PD006 | Failing tests, named from pytest's summary | high |
| PD007 | pytest could not import the tests | high |
| PD000 | No rule matched: the step's error lines are shown instead | none |

With `--repo`, PD001 and PD002 are checked against the repository at the run's commit.
- **PD002:** git's file mode for the script. `100755` contradicts the diagnosis, and its
  confidence drops to low.
- **PD001:** which files import the module, whether any requirements declare it, and
  which requirements have no upper bound.

**Workflow files** (`pipelinedoctor lint`):

| Rule | Finds | Severity |
|:--|:--|:--|
| WF001 | Unquoted `python-version` number; `3.10` is read as `3.1` | error for trailing zeros, else warning |
| WF002 | Action not pinned to a commit SHA (branch or no version: error; tag: warning) | error / warning |
| WF003 | Job without `timeout-minutes` (default is 6 hours) | warning |
| WF004 | No `permissions` at workflow or job level | warning |
| WF005 | `continue-on-error: true` on a test step (error) or a whole job (warning) | error / warning |
| WF006 | `pull_request_target` workflow that checks out the pull request's code | error |
| WF000 | File is not valid YAML, not UTF-8, or too large to be a workflow | error |

## Usage

Install from GitHub (Python 3.11 or newer):

```bash
pip install git+https://github.com/nexusknox/pipelinedoctor
```

If the `pipelinedoctor` command is not found afterwards (on Windows, Python's Scripts
folder is often not on PATH), use `python -m pipelinedoctor` instead.

**Diagnose a failed run.** Save the failing steps' log with the GitHub CLI, then:

```bash
gh run view <run-id> --log-failed > run.log
pipelinedoctor diagnose run.log
pipelinedoctor diagnose run.log --repo .   # also check against the repository
```

With `--repo`, the repository is checked at the commit the run used, which the log
shows. If the clone does not have that commit, the report says how to fetch it.
`--commit SHA` checks a different commit.

**Lint workflow files:**

```bash
pipelinedoctor lint .github/workflows
pipelinedoctor lint .github/workflows --fail-on warning
```

This repository's own CI runs the second command on its own workflows.

**Output formats:**
- `--format text` (the default) is for the terminal.
- `--format markdown` is for a pull request comment or a job summary
  (`>> "$GITHUB_STEP_SUMMARY"`).
- `--format json` is for other programs. It is an object with `version`, `kind` and
  `findings`.

**Exit codes:**

| Code | Meaning |
|:--|:--|
| 0 | Nothing wrong: no failing steps, or no lint findings at the `--fail-on` level (default `error`) |
| 1 | Failing steps were diagnosed, or lint findings at that level |
| 2 | The input could not be used: a missing file, a log over 50 MB, a path that is not a repository, or a folder with no workflow files |

## Safety

Reports quote text that PipelineDoctor did not write: logs from runs that may have built
anyone's pull request, and files from the repository.
([ADR 0004](docs/adr/0004-treat-log-content-as-untrusted.md))

- **Redaction.** Token-like strings and passwords in URLs (`https://user:password@host`)
  are redacted before anything is shown. This applies to log lines and to text read from
  the repository, such as `git+https://` requirements. Secrets with no recognisable shape
  are not caught.
- **Text output** drops terminal control characters.
- **Markdown output** escapes link, HTML and formatting characters, and puts evidence in
  code blocks.
- **The repository is only read.** PipelineDoctor uses git's read commands on committed
  objects and never runs anything from the repository. Paths from the log are passed to
  git literally, and paths that leave the repository are not looked up.

## How it is tested

- **Real logs.** The parser and rules are tested on three logs from failed runs of this
  portfolio's repositories, kept byte for byte as PowerShell saved them
  ([provenance](tests/fixtures/github/README.md)). PowerShell's saving garbles the
  file's first bytes and pip's progress bars, which is why real exports are used rather
  than hand-written ones.
- **Mutation checks.** During development, each safety or logic check was removed or
  altered on purpose, one at a time, to confirm that a test fails. Examples: reading the
  runner's commit instead of the repository's, matching `httpx2` as `httpx`, trusting a
  script stored as `100755`, and dropping Markdown escaping. A change that no test
  caught led to a new test, or to removing code that turned out to be redundant.
- **CI.** CI runs ruff, `mypy --strict` and pytest on Python 3.11, 3.12 and 3.13. It then
  runs the installed `pipelinedoctor` command on this repository's own workflows.

## Limitations

**Diagnosis:**
- Only the failure types in the table above are recognised. Anything else is reported
  as PD000, with its error lines.
- PD006 says which tests failed, never why.
- PD004 cannot confirm memory use, because the log does not show it.

**Repository check:**
- Imports inside functions, or in `import a, b` lists, are not found.
- Steps that use `working-directory` may be looked up from the wrong folder.
- It cannot say which upstream package stopped installing a module, only which
  requirements have no upper bound.
- Only `[project]` dependencies in `pyproject.toml` are read, not Poetry or uv groups.

**Linter:**
- Reusable workflows called at job level are not checked for pinning.
- WF005 recognises test steps by command name.
- WF006 only checks `actions/checkout`, not code fetched with `git` in a `run:` step.

**Input:**
- Logs must come from `gh run view --log-failed` or a downloaded run log.
- Other CI systems are not supported.

## Design decisions

- [ADR 0001: Deterministic rules, not a language model](docs/adr/0001-deterministic-rules-not-a-language-model.md)
- [ADR 0002: Read workflow YAML as a node tree](docs/adr/0002-read-workflow-yaml-as-a-node-tree.md)
- [ADR 0003: Check the repository at the run's commit, read-only](docs/adr/0003-check-the-repository-at-the-runs-commit.md)
- [ADR 0004: Treat log and repository content as untrusted output](docs/adr/0004-treat-log-content-as-untrusted.md)

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

## License

MIT
