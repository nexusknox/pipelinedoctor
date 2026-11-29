# PipelineDoctor

Diagnoses why a CI run failed. It reads the run's log and the repository's workflow
files and reports the failing step, the evidence lines, the likely root cause and a fix,
with a confidence level. When no rule matches, it says it cannot tell.

**Status: under construction.** Implemented so far:

- **Log parser**: reads `gh run view <id> --log-failed` exports (including ones saved by
  Windows PowerShell) and raw downloaded logs, splits them into steps and finds the
  failing step and its exit code.
- **Diagnosis rules**: explain each failing step with the log lines that show why, or
  report it as unexplained.

| Rule | Recognises | Confidence |
|:--|:--|:--|
| PD001 | Missing Python module (and whether pip installed it) | high; medium if installed |
| PD002 | Script not executable (exit 126), with the `git update-index --chmod=+x` fix | high |
| PD003 | Command not found (exit 127) | high |
| PD004 | Process killed (exit 137), probably out of memory | medium at most |
| PD005 | Job time limit reached, or run cancelled | high |
| PD006 | Failing tests, named from pytest's summary | high |
| PD007 | pytest could not import the tests | high |
| PD000 | No rule matched: the step's error lines are shown instead | none |

Evidence lines are quoted with their line numbers. Token-like strings and passwords in
URLs (`https://user:password@host`) are redacted before anything is shown, in log lines
and in text read from the repository, such as `git+https://` requirements.

- **Workflow linter**: checks `.github/workflows/*.yml` for settings that cause
  failures or risk, and reports each one with its line number and a fix.

| Rule | Finds | Severity |
|:--|:--|:--|
| WF001 | Unquoted `python-version` number; `3.10` is read as `3.1` | error for trailing zeros, else warning |
| WF002 | Action not pinned to a commit SHA (branch or no version: error; tag: warning) | error / warning |
| WF003 | Job without `timeout-minutes` (default is 6 hours) | warning |
| WF004 | No `permissions` at workflow or job level | warning |
| WF005 | `continue-on-error: true` on a test step (error) or a whole job (warning) | error / warning |
| WF006 | `pull_request_target` workflow that checks out the pull request's code | error |
| WF000 | File is not valid YAML, or too large to be a workflow | error |

The linter reads the YAML node tree, not converted values. Plain YAML loading turns
the `on:` key into `True` and `3.10` into `3.1`, which would hide WF001 and WF006.

- **Repository check**: confirms or contradicts a diagnosis using the repository at
  the commit the failing run checked out (read from the log), not as it is today, since
  the failure may have been fixed since.
  - Exit 126: git's file mode for the script. `100644` confirms it; `100755` means the
    cause is elsewhere, and confidence drops to low.
  - Missing module: which `.py` files import it, whether any requirements file or
    `pyproject.toml` declares it, and which requirements have no upper bound.

  It only reads committed git objects and never runs code from the repository. Paths
  from the log are passed to git literally, and paths that leave the repository are not
  looked up.

The command-line interface is next.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

## License

MIT
