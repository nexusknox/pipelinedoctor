# ADR 0002: Read workflow YAML as a node tree

- **Status:** accepted
- **Date:** 2026-11-29

## Context

GitHub Actions workflows are YAML. The usual way to read YAML in Python is
`yaml.safe_load`, which converts the document into Python values. PyYAML follows
YAML 1.1, so that conversion destroys exactly what two lint rules look for.

**The `on:` key becomes `True`.** In YAML 1.1, `on` is a boolean. Reading this
repository's own `ci.yml` with `safe_load` gives a dictionary whose trigger key is
`True`, not `"on"`. A rule looking for `pull_request_target` under `"on"` (WF006) would
never find it.

**`python-version: 3.10` becomes the float `3.1`.** After conversion, nothing shows that
the author wrote `3.10`. Python 3.1 is what gets requested, and that is the bug WF001
exists to catch.

Converted values also have no line numbers, and every finding needs one.

## Decision

Read workflows with `yaml.compose`, which returns the node tree without converting
values. A node keeps:
- **its original text**, so `on` stays `"on"` and `3.10` stays `"3.10"`;
- **its resolved tag**, which tells an unquoted float (`3.10`) apart from a quoted
  string (`"3.10"`);
- **its line number**, which goes into each finding.

## Consequences

**Benefits:**
- WF001 and WF006 work. Tests cover all three ways of writing `on:` (a string, a list
  and a mapping). A mutation test confirms that ignoring the key breaks them.

**Costs:**
- The linter walks nodes with small helpers (`_get`, `_items`, `_seq`, `_text`) instead
  of indexing dictionaries. This is more code than with plain values.
- YAML anchors and aliases resolve to the same node. A value defined once and used twice
  is reported twice, both times at the line where it is defined. This is tested, and it
  is acceptable: each use installs the wrong version.

## Alternatives considered

**A YAML 1.2 parser (ruamel.yaml).**
- YAML 1.2 does not turn `on` into a boolean.
- But YAML 1.2's core schema still resolves `3.10` as a float, so WF001 would still need
  the original text.
- It would also add a dependency for one of the two problems.

**Patching PyYAML's resolver to drop the boolean rule for `on`.**
- That fixes `on`, but not the versions or the line numbers.
- It also changes global loader behaviour.
