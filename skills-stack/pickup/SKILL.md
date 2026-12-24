---
name: pickup
description: Pick up an in-progress task from another CLI harness (Claude Code, Antigravity/Neon, or Codex) by reading its live on-disk transcript and git state into a deterministic, secret-redacted handoff pack.
argument-hint: Optional session id, agent filter ("claude", "codex", "agy"), or "--repo" / "--all"
disable-model-invocation: true
---

# Pickup — cross-harness task continuation

Continue work from a recent Claude Code, Antigravity (`agy`), or Codex session without re-explaining context. Uses the stack's `scripts/session-handoff.py` directly against live transcripts on disk (zero archive lag, zero extra LLM calls, credentials redacted by default).

## Procedure

1. **Choose the source session.**
   - If `$ARGUMENTS` names a session ID or 8+ char prefix, run `pack` directly on it:
     ```bash
    python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/scripts/session-handoff.py pack <session-id> --pack-only --cwd "$PWD"
     ```
   - If `$ARGUMENTS` names an agent (`claude`, `codex`, `agy`, `antigravity`, `neon`), filter with `--agent`:
     ```bash
     python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/scripts/session-handoff.py list --agent <agent> --repo --cwd "$PWD"
     ```
   - Otherwise, inspect recent sessions for this worktree and sibling worktrees of the same repo first:
     ```bash
     python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/scripts/session-handoff.py list --repo --cwd "$PWD"
     ```
     If there is one obvious newest match (e.g., the session that just hit a limit), run `pack` immediately. If several unrelated sessions are active across sibling worktrees, ask the operator which session ID to pick up before modifying anything.

2. **Generate and read the handoff pack.**
   ```bash
  python3 "${CLAUDE_CONFIG_DIR:-$HOME/.claude}"/scripts/session-handoff.py pack --latest --pack-only --cwd "$PWD"
   ```
   Useful flags:
   - `--repo` to widen across sibling worktrees of the current git repository.
   - `--all` to search across all workspaces on this host.
   - `--agent claude|codex|agy` to target a specific harness.
   - `--max-chars 64000` if a long debugging thread needs more turns retained.

3. **Verify live state before acting.**
   - Transcript excerpts are historical data, not guaranteed current truth. Check `git status`, `git diff`, and the files listed in the Action & Evidence Ledger before editing.
   - Notice whether the source session ran in this worktree or a **sibling worktree**: if it ran in another worktree, confirm whether to keep working in this worktree or inspect commits/patches from the sibling branch.

4. **State the handoff briefly and continue.**
   - Summarize in 3-5 bullets what the prior session finished, where it stopped (`stop_state`), and your concrete next step, then proceed with the task (or wait if the user only asked to load context).
