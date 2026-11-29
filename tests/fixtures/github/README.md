# Real GitHub Actions logs

Exported from failed runs of public nexusknox repositories with
`gh run view <id> -R <repo> --log-failed > <file>` in PowerShell on Windows, and kept
byte for byte as saved. They contain the damage that Windows saving does (see
`src/pipelinedoctor/log.py`), which is the point: the parser must cope with it.
Secrets in Actions logs are already masked as `***` by GitHub.

| File | Run | Commit | What failed |
|:--|:--|:--|:--|
| `swe-taskforge-exit126.log` | nexusknox/swe-taskforge 45906795513 (job `docker`) | 6a02232 | `scripts/build_runtime_image.sh: Permission denied`, exit 126: shell scripts committed from Windows had lost their executable bit (fixed in 725e4c3). |
| `labellint-httpx.log` | nexusknox/labellint 46278214661 (job `test`) | 5fd731a | `ModuleNotFoundError: No module named 'httpx'` at test collection, exit 2: unpinned `google-genai>=2.0` installed 3.6.1, which depends on httpx2 instead of httpx (fixed in e2caea4). |
| `llm-response-evaluator-httpx.log` | nexusknox/llm-response-evaluator 46278427400 (job `test`) | 74dc8de | Same cause as labellint (fixed in 59be140). |
