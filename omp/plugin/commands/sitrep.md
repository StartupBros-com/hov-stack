---
description: Read-only situation report for this session (runs over /btw without interrupting active work)
argument-hint: "[focus]"
side: true
---

Give a tight, evidence-only situation report for this session. Focus on `$ARGUMENTS` if given, otherwise cover the whole session:
1. **Repo / branch / worktree & PR state** (only what was observed in the transcript).
2. **Completed & verified** (exact commands/checks and observed outcomes).
3. **In flight or remaining** (open todos, running jobs, unverified edits).
4. **Risks or blockers** (anything unresolved or waiting on human input).
Keep it under 15 lines; omit sections with nothing to report.
