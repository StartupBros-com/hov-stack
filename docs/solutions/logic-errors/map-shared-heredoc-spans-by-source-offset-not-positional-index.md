---
title: "Map shared heredoc spans by source offset, not positional index, across re-tokenized shell guards"
date: "2026-12-15"
category: logic-errors
module: hooks/PreToolUse/shape-rewrite
problem_type: logic_error
component: security_hooks
severity: high
applies_when:
  - "A PreToolUse Bash hook shares hooks/lib/heredoc-scan.js instead of maintaining a parallel shell heredoc parser"
  - "The hook excises heredoc bodies from raw command text and re-tokenizes the remaining command while needing per-operator metadata (such as quoted vs unquoted delimiter)"
  - "The command can contain non-heredoc `<<` operators (arithmetic shifts like `$((1<<2))` or `(( 1 << 2 ))`), nested `$(...)` heredocs, top-level `#` comments, or single-line heredocs with no trailing newline"
symptoms:
  - "Maintaining a separate regex/maskQuotes heredoc scanner in shape-rewrite.js diverged from bash whenever a heredoc body held an odd quote or literal `<<EOF`, hiding subsequent commands from reach analysis"
  - "Mapping tokenized `<<`/`<<-` ops to heredoc records by a sequential counter (`heredocs[hIdx++]`) desynchronized when `(( 1 << 2 ))` or a nested `$(cat <<'A' ...)` appeared before a top-level heredoc (`ssh host <<'X'`)"
  - "Excising a single-line heredoc without a trailing newline (`sameLineEnd === undefined`) dropped trailing same-line tokens like `| bash` when slicing to `skipTo`"
root_cause: logic_error
resolution_type: code_fix
related_components: [hooks/lib/heredoc-scan.js, hooks/PreToolUse/shape-rewrite.js, hooks/tests/heredoc-scan.test.js, hooks/tests/shape-rewrite.test.js]
tags: [hooks, heredoc-scan, shape-rewrite, security, parser-differential, deadline-budget, scriptc]
---

# Map shared heredoc spans by source offset, not positional index, across re-tokenized shell guards

## Context

`hooks/PreToolUse/shape-rewrite.js` originally carried its own `findHeredocs` implementation (`maskQuotes` + `/<<-?/g`) alongside the bash-5.2-fuzzed scanner in `hooks/lib/heredoc-scan.js` (already bundled into `hooks/bin/hov-hooks.js`). Because `findHeredocs` masked quotes across heredoc bodies and rescanned bodies for `<<`, an odd quote or literal `<<EOF` inside a heredoc body could corrupt quote state and hide commands that followed.

PR #1363 unified `shape-rewrite.js` onto `heredoc-scan.js` via a lightweight `scanHeredocSpans(command, { deadline })` export backed by `scanCore`. Unifying the two revealed three non-obvious coupling invariants between span extraction, body excision, and downstream reach tokenization:

1. **Positional index desync (`heredocs[hIdx++]`).** `shape-rewrite.js` previously matched each `<<`/`<<-` op token emitted by `reachWords(withoutHeredocBodies)` to `findHeredocs()` by sequential position. Once `scanHeredocSpans` properly ignored arithmetic shifts (`(( 1 << 2 ))`) and understood nested `$(...)` heredocs, a non-heredoc `<<` token or a nested heredoc before a top-level `ssh host <<'X'` shifted every subsequent positional lookup.
2. **Preserving top-level `#` comments vs stripping them.** `heredoc-scan.js:scanHeredocs` strips `#` comments from its returned `text`, whereas `shape-rewrite.js` intentionally fails closed whenever top-level text contains a word-start `#` (`entries.hashWord`). Slicing raw `command` via `excludeHeredocBodies(command, heredocs)` preserves `#` comments in top-level text while excising only the heredoc body byte spans.
3. **Single-line heredocs without a trailing newline.** When a command has a `<<'EOF'` operator with no `\n` after it (`cat <<'EOF' | bash`), `sameLineEnd` is `undefined`. Cutting from `delimEnd` to `skipTo = command.length` silently erased `| bash` on the same line; leaving the opening line intact when `sameLineEnd === undefined` keeps `| bash` visible to reach analysis.

## Guidance

1. **One heredoc scanner per hook binary.** Route any Bash hook that needs heredoc spans through `heredoc-scan.js:scanHeredocSpans(command, { deadline })` rather than introducing a second quote/heredoc lexer. Thread the hook's shared `deadline` into `scanCore` and map both `ScanBudgetExceeded` and `NestingTooDeep` to fail-closed ("no rewrite" / deny), never to a raw fallback.
2. **Associate re-tokenized operators with spans by source offset, fail-closed on mismatch.** Record each operator's exact offset in the excised string (mapped back to `command` coordinates via `excludeHeredocBodies`), look up `heredocs` by `opStart`, and fail closed if any top-level `<<`/`<<-` operator cannot be matched cleanly. Never rely on a sequential `hIdx++` counter across two different tokenizers.
3. **Verify both Node and compiled `scriptc` native parity.** After touching shared hook libraries under `hooks/lib/`, rebuild the `hov-hooks` native binary and run `native-engine.test.js`, `native-hooks-parity.test.js`, and `scripts/run-native-hook-suites.mjs` alongside `hooks/tests/run.sh` (with `TMPDIR=/tmp` so path-prefix tests match CI).

## Applicability

Applies to every PreToolUse guard in `hooks/PreToolUse/` that parses Bash commands or consumes `hooks/lib/heredoc-scan.js`.
