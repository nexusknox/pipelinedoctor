# PipelineDoctor

Diagnoses why a CI run failed. It reads the run's log and the repository's workflow
files and reports the failing step, the evidence lines, the likely root cause and a fix,
with a confidence level. When no rule matches, it says it cannot tell.

**Status: under construction.** Implemented so far: the log parser, which reads
`gh run view <id> --log-failed` exports (including ones saved by Windows PowerShell)
and raw downloaded logs, splits them into steps and finds the failing step and its
exit code. Diagnosis rules, the workflow linter and the CLI are next.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

## License

MIT
