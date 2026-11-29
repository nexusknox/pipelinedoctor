# PipelineDoctor

Diagnoses why a CI run failed. It reads the run's log and the repository's workflow
files and reports the failing step, the evidence lines, the likely root cause and a fix,
with a confidence level. When no rule matches, it says it cannot tell.

**Status: under construction.** Nothing below the scaffold is implemented yet.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

## License

MIT
