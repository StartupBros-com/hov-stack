---
title: Claude Code subagents carry their session's id and pid, so a command cannot tell them from the session
date: 2026-12-15
category: integration-issues
module: claude-session-identity
problem_type: integration_issue
component: development_workflow
symptoms:
  - "hov handed a session's mail to its subagents' tool calls: 12 of 75 tool-call hand-overs in three weeks landed inside a subagent, where the main thread never saw them (#1025)"
  - "An Agent-tool subagent and a Workflow agent printed the parent's CLAUDE_CODE_SESSION_ID, CLAUDE_PID, CLAUDE_CODE_AGENT and CLAUDE_CODE_CHILD_SESSION; the only CLAUDE_* value that differed was CLAUDE_EFFORT"
  - "wsl-cdp 0.9.0 picks a no-tab-id call's tab by the caller's session, so a session and all of its agents draw from one pool of tabs"
root_cause: wrong_api
resolution_type: workflow_improvement
severity: medium
framework_version: "claude-code 2.1.347"
related_components: [wsl-cdp-tab-records, hov-mailbox, merge-freeze, compute-pool]
tags: [claude-code, subagents, session-identity, claude-code-session-id, claude-pid, agent-id, wsl-cdp, hov]
retire_when: "Claude Code gives a subagent's shell its own session id or a variable naming the agent. Check by having an Agent-tool subagent and a Workflow agent run `env | grep '^CLAUDE'` and comparing their output with the parent session's."
---

# Claude Code subagents carry their session's id and pid, so a command cannot tell them from the session

## Problem

Several tools here key state on `CLAUDE_CODE_SESSION_ID` or `CLAUDE_PID` as if it named one agent:

- wsl-cdp's tab owner
- hov's mailbox hand-over
- merge-freeze's lock holder
- compute-pool's rental stamp

It names a session. A session's subagents, both Agent-tool subagents and Workflow agents, run with the same values, and nothing else in their environment sets them apart. So state keyed on those values is shared by the session and every agent it starts, whether or not the tool meant it to be. This has caused a fault twice: in hov, and in wsl-cdp's no-tab-id default.

## Symptoms

- **hov, observed (#1025).** Over three weeks of one host's hov log, 75 mail hand-overs happened at a tool call. Twelve of them (16%) were at a subagent's tool call, carrying the session's id. The hook handed the mail to the subagent. The main thread never saw it, and the hand-over was not repeated.
- **The environment, observed on 2026-12-15 under Claude Code 2.1.347.** An Agent-tool subagent and a Workflow agent each printed their `CLAUDE_*` variables, compared with the parent session's.
  - Identical in all three: `CLAUDE_CODE_SESSION_ID`, `CLAUDE_PID`, `CLAUDE_CODE_AGENT` (`claude`), `CLAUDE_CODE_CHILD_SESSION` (`1`) and `CLAUDE_JOB_DIR`.
  - The only difference was `CLAUDE_EFFORT`, which follows the effort the agent was started at, not who it is.
  - The parent also has `CLAUDE_CODE_CHILD_SESSION=1`, so that variable does not mark a subagent.
- **wsl-cdp, derived and not observed live.** `identity()` in `plugins/wsl-cdp/wsl-cdp-tabs.mjs` takes the owner from `WSL_CDP_OWNER || CLAUDE_CODE_SESSION_ID`, and the pid from `WSL_CDP_OWNER_PID || CLAUDE_PID`. Since 0.9.0, `pickDefault` in the same file gives a no-tab-id `eval`, `text`, `screenshot` or `upload` the newest tab its owner opened. A subagent's call therefore goes to the newest tab opened by its session or by any of that session's other agents.

## What Didn't Work

- **Treating the session id as an agent id.** wsl-cdp 0.9.0 (PR #1409) fixed hov-stack#1387, in which one session's no-tab-id call ran in a tab another session had just opened. It did so by picking the caller's own newest tab. That separates sessions from each other, but not the agents inside one session. The release notes record this as a known limit (`plugins/wsl-cdp/docs/release-notes/v0.9.0.md`, Known limits).
- **Looking for a variable that marks a subagent.** The two comparisons above found none.
- **Reusing hov's fix in a command.** hov 0.1.18 (PR #1029) tells a subagent's tool call apart by the hook payload's `agent_id` field: the `sub = bool(payload.get("agent_id"))` check in the hook handler in `plugins/hov/scripts/hov`. Only hooks receive that payload. A command a subagent runs from its shell sees nothing but the environment.

## Solution

For each piece of session-keyed state, decide whether a session's agents should share it. Where they should not:

- **In a hook:** read `agent_id` from the payload, as hov does.
- **In a command:** have the caller name the thing, instead of inferring it from identity. For wsl-cdp, each agent opens its own tab and passes that tab's id to every call. Use `open --new` when several agents may want the same address: plain `open` can hand back the session's own tab on that address (the "Reuse" rule in `plugins/wsl-cdp/README.md`). `open` prints `<id>\t<url>`.

  ```bash
  TAB=$(wsl-cdp open --new https://example.com | cut -f1)
  wsl-cdp text "$TAB"
  wsl-cdp eval 'document.title' "$TAB"
  ```

  `click`, `type` and `key` already refuse to run without a tab id. The skill's instruction to always pass an id (`plugins/wsl-cdp/skills/wsl-cdp/SKILL.md`) notes that agents a session starts share its tabs.
- **An owner per agent:** give each agent its own `WSL_CDP_OWNER`. `identity()` reads it before `CLAUDE_CODE_SESSION_ID`, and the value must match `OWNER_RE` (`[A-Za-z0-9._-]{1,80}`). The tests stand in for separate sessions exactly this way: the `drive()` helper in `plugins/wsl-cdp/tests/tabs.test.mjs`, and "no tab id: a session's call stays in its own tab when another session opens a newer one" in `plugins/wsl-cdp/tests/input.e2e.test.mjs`. It has only been run from tests and the parent shell, never from live subagents, so prefer tab ids.

Where sharing is intended, say so where the key is read. Two more tools key on the session id, and nobody has examined whether sharing is wanted there:

- `scripts/merge-freeze.sh` sets `ME=${CLAUDE_CODE_SESSION_ID:-shell:...}`, so a subagent counts as the freeze's holder.
- `bin/compute_pool.py` stamps a rental with the session it reads from `SESSION_ENVS`, so a subagent's rental carries its session's stamp.

## Why This Works

Claude Code runs a subagent's tools under the session's CLI process, with the session's environment: the subagents' shells report the parent CLI's `CLAUDE_PID`. Any identity read from the environment is therefore the session's. A handle the caller passes explicitly, such as a tab id or a per-agent owner, cannot be shared by accident. A hook payload's `agent_id` comes from Claude Code itself, which knows which agent made the call.

The same caution applies to anything picked by position from a list others can reorder. Chrome's `/json/list` puts first the page that was last opened or brought to the front. Headless Google Chrome 151.0.7922.108 on 2026-12-15: opening A then B lists `B A`, activating A lists `A B`, and activating B lists `B A` again. Before 0.9.0, wsl-cdp's no-tab-id default was the first page in that list, which caused #1387. `pickDefault` now picks by each record's recorded open time. The test "no tab id with two tabs of its own" in `plugins/wsl-cdp/tests/tabs.test.mjs` holds that behaviour.

## Prevention

- When new state is keyed on `CLAUDE_CODE_SESSION_ID` or `CLAUDE_PID` (a lock, a record, a claim, a stamp), write down beside the key whether a session's agents should share it. If they should not, a hook checks `agent_id`, and a command requires an explicit per-agent handle.
- In a skill or brief that hands browser work to several agents, give each agent its own tab, opened with `open --new`, and pass the tab id on every call.
- Never pick "the caller's" item by its position in a list that someone else can reorder. Pick by a recorded owner and time.

## Related Issues

- hov-stack#1387 and PR #1409: wsl-cdp 0.9.0, where a call with no tab id stays in the caller's own tab.
- hov-stack#1025 and PR #1029: hov 0.1.18, where a session's mail is not handed to its subagents' tool calls.
- `docs/solutions/integration-issues/use-workflow-isolation-worktree-not-enterworktree-from-a-pinned-subagent.md`: the worktree-isolation pin also carries over from a session to its subagents.
- `docs/solutions/integration-issues/a-tab-chrome-discards-comes-back-under-a-new-target-id-so-a-record-keyed-on-the-id-loses-its-tab.md`: the other way a wsl-cdp record loses track of its tab.
