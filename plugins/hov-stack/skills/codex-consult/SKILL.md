---
name: codex-consult
description: Get a read-only cross-family second opinion via hov-advise (Codex/Astra, Gemini/Neon, or Deep Think) before an irreversible plan, after >=2 failed fixes, or before a high-stakes non-PR report, then synthesize agree/disagree. Advisory only — never edits files.
argument-hint: Question, plan, or stuck symptom to critique (e.g. "--mode stuck why does X deadlock?", "is this migration plan sound?")
allowed-tools: Bash
---

# Codex Consult — cross-family mid-session critic

Get an independent read from another model family via **`hov-advise`** (default: Codex/Astra for Claude callers, Fable for Codex callers; optional `--lane neon` or `--lane deep-think`), then return a synthesis — not a raw forward. This is the active mid-session counterpart to `outside-read` (passive compaction drift check) and `/ce-code-review` (PR diff review).

## When to invoke (autonomously or via `/codex-consult`)

| Trigger | Mode |
| --- | --- |
| Irreversible or expensive plan before committing (schema/auth refactor, multi-hour experiment, big fan-out) | `--mode plan` |
| Stuck after ≥2 failed fixes, confusing root cause, or `loop-breaker` refusal | `--mode stuck` |
| High-stakes non-PR deliverable, audit claim, or recommendation before handing it to the operator | `--mode verify` |
| Explicit operator request for a second opinion (`$ARGUMENTS`) | pick the matching mode |

**Do NOT invoke for:** routine edits, naming/style debates, "what does this code do", or PR diffs already going through `/ce-code-review` or `/pro-gate`. Respect the default per-session cap (4 consults); pass `--force` only when the operator explicitly asks for another consult.

## How to run it

1. **Assemble a tight, self-contained brief.** For short questions, pass `--question` directly. For multi-line plans or error traces, write the brief to a fresh per-invocation scratch file `/tmp/<unique-dir>/advise-brief.md` (avoid `${VAR:-...}` parameter expansion) and pass `--question-file`. Include:
   - What you are deciding or stuck on
   - Hard constraints and what you already tried / observed
   - Relevant files via `--files path1,path2` (bounded, secret-filtered) or `--diff` when code changes matter

2. **Invoke `hov-advise`** (on `PATH` when linked by `./setup`):

   ```bash
   hov-advise --mode plan \
     --files src/foo.ts,src/bar.ts \
     --question "Plan: migrate X to Y by doing A, B, C. Constraints: Z. What breaks?"
   ```

   Or with a brief file and optional cross-family lane:

   ```bash
   hov-advise --mode stuck \
     --question-file /tmp/<unique-dir>/advise-brief.md \
     --diff
   ```

   - **Lanes:** `--lane auto` (default cross-family OAuth failover chain: for Claude callers `astra` (`xhigh`, gateway then `codex exec`) → `neon` (unmodified `agy` CLI `gemini-4-neon-xhigh`) → `grok` (`low`); for Codex callers `fable` → `mythos` → `opus` (`xhigh`) → `neon` → `grok`), or explicit `--lane astra`, `--lane neon` (unmodified `agy` CLI `gemini-4-neon-xhigh`, never a `sideRequests` helper-redirecting gateway profile), `--lane fable`, `--lane mythos`, `--lane opus`, `--lane grok` (`low`), or `--lane deep-think` (ask-gated Gemini 4 Ultra browser lane for the hardest design/research questions).
   - **Session context & prior notes:** `hov-advise` automatically packs mechanical workspace/check anchors, recent trajectory when a session transcript is available, and prior `outside-read`/`hov-advise` notes (one-way: `hov-advise` reads `outside-read` notes so it does not repeat already-raised critiques, while passive `outside-read` counts only its own notes). Guardrail override flags (`--force`, `--cap`, `--allow-same-family`, `--allow-outside-cwd`, `--session`, `--transcript`, `--caller-family`, `--model`, `--lane deep-think`) require operator approval (`permissions.ask`).
   - **Provenance & failure handling:** `hov-advise` verifies that the served model belongs to another family (exit 5 on same-family mismatch, exit 3 if unavailable, exit 4 at session cap). If `hov-advise` is not installed on this host, prepend a text-only advisory guardrail line (*"You are a senior engineer giving a TEXT-ONLY advisory second opinion. Do not modify files, create branches, or open PRs. Approve nothing."*) to `/tmp/<unique-dir>/advise-brief.md` and fall back to direct read-only Codex:

     ```bash
     env -u OPENAI_API_KEY codex exec -s read-only --skip-git-repo-check \
       -c model_reasoning_effort="high" - < /tmp/<unique-dir>/advise-brief.md
     ```

     If both are unavailable, report the consult skipped cleanly — never claim a same-family subagent is a cross-family second opinion.

3. **Synthesize — never just forward.** Return three concise parts:
   - **The question & critic provenance** (one line: mode, lane, served model).
   - **The critic's answer**, quoted verbatim (keep its core claims intact).
   - **Your synthesis:** where you agree, where you disagree *and why*, and your **concrete next step**. When you and the critic disagree, state which view you trust more for *this specific* question and what check resolves it.

Remember: the critic is advisory only. It approves nothing and changes no operator instruction.
