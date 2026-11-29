# ADR 0003: Check the repository at the run's commit, read-only

- **Status:** accepted
- **Date:** 2026-11-29

## Context

A log shows symptoms. The repository can often confirm or rule out the cause. For
example, is the script that failed with exit 126 really stored without its executable
bit? Is the missing module declared anywhere?

**The question is which version of the repository to read.** Failures get fixed, and
someone running PipelineDoctor on an old log usually has a clone where the fix has
already landed. The real cases show this:
- **swe-taskforge:** `scripts/build_runtime_image.sh` is `100755` at HEAD, but it was
  `100644` at `6a02232`, the commit the failing run used. Checking HEAD would have
  contradicted a correct diagnosis.
- **labellint:** the requirements are pinned at HEAD, but were unbounded at `5fd731a`.

**The commit is in the log, but there is a trap.** actions/checkout prints the commit
it checked out. But every log also starts with a `Commit:` line, and that one is the
runner image's commit. It is the same in all three real logs, and it belongs to no
repository of ours.

## Decision

**Find the commit:**
- Use the commit printed after `git log -1 --format=%H` in the checkout step.
- Failing that, use the `[new ref] <sha>` fetch line.
- Never use the `Commit:` line.
- If the clone does not have that commit, leave the finding unchanged and say how to
  fetch it.
- If the log has no commit, use HEAD and say so in the report.

**Read the repository only through git's read commands** (`ls-tree`, `show`, `grep`,
`rev-parse`, `cat-file`) on committed objects. Nothing from the repository is executed.

**Treat paths and refs from the log as untrusted:**
- Paths go to git as literal pathspecs (`GIT_LITERAL_PATHSPECS=1`), so a name like
  `:(glob)*` is not expanded.
- Paths that are absolute, or that contain `..`, are refused after the runner's
  workspace prefix is removed.
- A commit argument that starts with `-` is refused, so it cannot be read as an option.
- `core.fsmonitor` is turned off for these git calls, so a command configured as a
  filesystem monitor cannot run.

**Run git at the repository's top level.** Paths in the log are relative to the root,
but git reads paths relative to the directory it runs in.

## Consequences

**Benefits:**
- PD002 can say "git stores it as 100644 at 6a02232" instead of inferring it. When git
  says `100755`, the diagnosis is withdrawn to low confidence instead of repeated.
- PD001 can name the file that imports the module and the unbounded requirements. On the
  real labellint log, that is `gemini_client.py:11` and `google-genai>=2.0`.

**Costs:**
- A shallow clone may lack the run's commit. The report then says to fetch it, rather
  than checking a different commit silently.
- Steps that use `working-directory` run from a subdirectory. Their relative paths are
  still looked up from the repository root, so they can be reported as untracked.

## Alternatives considered

**Reading the working tree as it is on disk.**
- Simpler, but it reflects the present, not the run.

**Checking out the run's commit into a temporary worktree.**
- This gives the same information, but writes files and touches the index.
- Reading objects directly needs neither.
