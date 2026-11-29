# ADR 0004: Treat log and repository content as untrusted output

- **Status:** accepted
- **Date:** 2026-11-29

## Context

Reports quote text that PipelineDoctor did not write:
- log lines from a run, which may have built a pull request from anyone;
- file names and requirement lines from the repository.

That text ends up in three places, and each has its own risk.

**A terminal.** Escape sequences in a log line can rewrite the screen or set the window
title. The parser removes colour codes, but not every control sequence.

**A pull request comment or job summary,** via `--format markdown`. Text such as
`<img src=x onerror=...>` or `[click here](https://...)` would render as HTML or as a
link, under PipelineDoctor's name.

**Anywhere the report is shared.** Credentials can appear in both logs and repositories:
- GitHub masks its own secrets in logs, but not every secret is registered with it.
- A `git+https://user:password@host` requirement carries its password in plain text.

A regression test found that the first version of the repository check printed such a
requirement in full. It appeared twice: once in the evidence, and again in the cause
sentence built from it.

## Decision

**Redact before anything is shown:**
- Covered: token shapes (GitHub, OpenAI, AWS), bearer tokens, `password=`-style values,
  and the password in `scheme://user:password@host`.
- Requirement text is redacted when it is read, so every message built from it is safe.
- Repository evidence also redacts its text when it is created.

**Make output safe for where it is going:**
- **Text:** control characters are dropped.
- **Markdown:**
  - Characters that make links, HTML or formatting are backslash-escaped in prose.
  - Evidence goes in fenced code blocks, whose fences are longer than any run of
    backticks inside them.
  - Code spans are padded the same way.
- **JSON:** the values are left as they are, because JSON readers do not render them.
  Redaction still applies.

## Consequences

**Benefits:**
- Tests feed hostile text (HTML, links, nested backticks, escape sequences, fake
  credentials) through each format.
- Mutation tests confirm that removing any of these makes a test fail: the Markdown
  escaping, the fence sizing, the control-character filter, or any of the three
  redaction layers. Code-span padding is tested but was not mutation-tested.

**Costs:**
- Markdown prose carries backslashes (`build\_runtime\_image.sh`), which look odd when
  read as plain text. This is why text, not Markdown, is the default format.
- Redaction can only catch what it recognises. A secret with no recognisable shape in a
  custom format will be shown. The documentation says so rather than promising otherwise.

## Alternatives considered

**HTML-encoding instead of Markdown escaping.**
- `&lt;` is safe, but it does not stop Markdown links or emphasis.

**Leaving safety to whoever posts the report.**
- That pushes a subtle problem onto every user, in a tool whose output is meant to be
  posted.
