# Cross-session messaging

Claude Code ≥ 2.1.224 lets sessions on one machine message each other: Claude
discovers peers with `ListAgents` and sends with `SendMessage`; the operator
surface is `/list-agents` (alias `/peers`) and `/rename` / `--name` for
addressable names. A message is plain text only — never history or files. Each
session binds a per-session unix inbox socket (`/status` → "Peer address" row),
restricted to the OS user. Docs: https://code.claude.com/docs/en/cross-session-messaging

## Decision 2026-11-21: messages are for conversation, not news (hov-stack#840)

A peer message to an idle session starts a turn there. A 30-day study of this
host's transcripts (2,433 peer wakes, 199 labelled) found 16% of wakes needed
the receiver at once, 50% could have waited for the operator's next prompt
and 34% should not have been sent. Merge notices were 33% of wakes (6 of 59
labelled needed) and deploy or shared-unit holds 22% (4 of 37 needed).
Senders picked recipients by session name, since `ListAgents` shows no
directory, and 25 of 48 sampled fan-outs reached sessions working elsewhere.
Most fan-outs came from the CLAUDE.md rule "after landing a merge, message
any live session holding a worktree in that repo". Prior art points the same
way: Gas Town routes by the recipient's state, MCP Agent Mail has no
broadcast, and the worktree managers have no agent-to-agent messages at all.

So the rule now sends conversation only: a question, an answer or something
a peer is waiting on, a handoff, or a concrete collision with the peer's own
work or with a shared unit it is using. What git, PR state or a lock already
holds is not sent:

- A branch picks up main when it lands: `pr-land.sh` refuses a conflicting
  PR on every poll.
- A session that needs main to stand still runs `scripts/merge-freeze.sh
  hold --minutes N --reason TEXT` (`show`, `release`). `pr-land.sh` waits
  for the freeze to end, up
  to its check wait, and exits pending naming the holder. A direct
  `gh pr merge`, or an auto-merge armed before the freeze, is not held.
- A deploy lock refuses a second deploy.
- Recipients are chosen by repository and branch with
  `hov ls --repo <name> --json`, not guessed from session names. Claude
  Code's listing keeps a session's launch directory, so hov reads the newest
  directory from its transcript. The chosen row is then addressed by name:
  its `send_to` is what `SendMessage` takes (hov 0.1.12).
- A row with no `send_to` is a session with no running process, and
  `ListAgents` does not show it: `SendMessage` has no way to look it up. A
  session that has finished is listed only by `hov ls --all` (hov 0.1.13), as
  a `finished` row: when it last ran, its repository and branch, the pull
  requests linked from its output, its transcript and the files it wrote into
  a deliverables folder. Since hov 0.1.14 the row also carries `addr`, and a
  finished session can be reached (next section). When a task names a session
  to talk to and no row matches it, say so in the report.
- News that can wait goes on the PR or issue it concerns, and
  `notify_when_idle` answers "is that session done yet".

Re-measured on 2026-11-24, 70 hours after the rule changed (numbers on
hov-stack#844; `harness/deferral-watchlist.tsv`, row `peer-wake-remeasure`).
The lines were set in advance: above 10% of wakes for merge and hold notices
meant proposing a no-broadcast refusal in `peer-loop-guard`, above 10% for
FYIs and acks meant proposing a sender-side refusal for those kinds, and
either hook change needs the operator's go.

- Peer wakes fell from 79.6 a day to 7.9.
- Merge and hold notices are 1 of 23 wakes, so no refusal is proposed.
- FYIs and acks are 8 of 23, about 2.7 a day against about 17.5 before. That
  is above the line, so the sender-side refusal was proposed. The operator
  ruled on 2026-11-25 to leave the rule and the hooks as they are (ruling 5
  on hov-stack#844), so it is not built: half of those messages changed the
  receiver's work, and a hook cannot tell them from the rest without a model
  call.
- PRs left conflicting or stuck did not rise: 1 and 0 in 204 merged.
- `merge-freeze.sh hold` had not been run once.

## Decision 2026-11-25: a finished session can be reached (hov-stack#902)

Claude Code's messaging stops at the process: a background session that
finished keeps an idle process for about an hour, and after that `SendMessage`
answers "No agent named ... is reachable". hov 0.1.14 covers the rest, and
says so where the gap is met.

| The session is | Reached by |
| --- | --- |
| running, mid-turn | `SendMessage` (read at its next tool round), or `hov send` (handed over by its hook at its main thread's next tool call) |
| running, idle | `SendMessage` (starts a turn), or `hov send` (the idle wake starts a turn) |
| finished, no process | `hov send --to <addr>`: hov restarts it with `claude --bg --resume` on a fixed sentence and it reads the mail. `hov ask <name-or-id> "question"`: a read-only copy answers, nothing is restarted |
| no process, not `done`, or its launch folder is gone | `hov ask` only; `hov send` leaves mail that waits, and says so |

- Cheapest first: read what the row points at, then `hov ask`, then
  `hov send`. An ask or a restart loads the whole conversation, which for a
  long session is minutes and hundreds of thousands of input tokens.
- A restarted session reads the mail as peer text. It carries out a request
  that fits its own task and declines one that does not, under its own
  permission mode; one that asks for permission waits at the prompt in the
  agents view.
- `hov send` typed as a command is what `peer-loop-guard` counts, so a
  restart is counted as a send. A `hov send` inside a script file is not
  seen by the guard; hov's own per-session limits (one wake or restart per
  30 s, 12 an hour, 48 a day) still hold there.
- hov's PostToolUse hook adds one line after `ListAgents` (finished sessions
  are not in that list) and after a `SendMessage` that reached nobody because
  the session it named has no process, each with the two commands above.
  Since hov 0.1.15 the line is written even when another session holds the
  mailbox database locked; the mail itself then waits for the next hook.
- This reverses decisions 3 and 4 of 2026-11-25 on hov-stack#844 ("no
  command to ask a finished session", "no resuming a finished session").
  `HOV_RESTART=0` in a sender's environment turns restarts off for that
  sender only.
- The rules sentence that said a session with no running process "cannot be
  messaged" lost that clause on 2026-11-26 (hov-stack#915). A fuller sentence
  naming the two commands was tested and not adopted: it would put the rules
  file over its size ceiling (`tests/test_claude_md_budget.py`), and the hook
  line already says it where a session meets the gap.

Not shown as of 2026-11-26: a use by a session other than the author's (none
had called `ListAgents`, had a send reach nobody, or run `hov ask` or a
restart in the first hours after the merge), the hook lines from a
marketplace-installed copy, and a restart on Claude Code older than 2.1.332.
Open: what holds the mailbox database locked past the hook's 2 s wait
(hov-stack#925).

Observed on throwaway sessions on 2026-11-25 (Claude Code 2.1.332): a
restart took under a second and a reply came back in 35 to 52 s; a request
inside the session's own task was carried out, one outside it was declined;
a session that asks for permission waited 57 s at its prompt until approved.

## Decision 2026-08-08: removed `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`

The flag sat in `settings.json` env with **zero recorded rationale** — it
predates this repo (already present in the first backup commit `4bf8058`,
2026-07-02) and was never mentioned in any doc or memory. It disables the
GrowthBook feature-flag fetch that cross-session messaging *and* Remote Control
require, and there is **no narrower switch**: `DISABLE_TELEMETRY`,
`DO_NOT_TRACK`, and `DISABLE_GROWTHBOOK` each also kill feature-flag fetching
(env-vars docs, verified 2026-08-08). Beware the trap on two of them: any
non-empty value counts, including `0`/`false` — only *unsetting* re-enables.
The docs read 2026-11-12 narrow this. Same-machine messaging works with
flag fetching off from 2.1.248, so the flag now costs Remote Control, and
with it cross-machine messaging, but not same-machine messaging. Setting
only `DISABLE_TELEMETRY` or `DO_NOT_TRACK` leaves Remote Control available
from 2.1.283, unless the organization requires Trusted Devices.
`CLAUDE_CODE_DISABLE_FEATURE_FLAGS` makes it unavailable too.

- **Cost accepted**: telemetry, auto-update checks, release notes, `/feedback`,
  and fast-mode availability checks come back. Telemetry excludes code, file
  paths, and bash commands per docs.
- **Kept the narrow slice**: `DISABLE_ERROR_REPORTING=1` (error reporting only;
  no feature-flag effect).
- **Contradiction removed**: the old flag also disabled gateway model discovery
  refreshes while `CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY=1` asked for them.

## Inbound posture

- `crossSessionInbound: accept`, user-wide, since 2026-09-28 (operator
  decision after the Ground Truth vet follow-up). Applied by hand to the
  live `~/.claude/settings.json` and mirrored in the tracked copy, because
  `settings.json` is volatile; `./setup` seeds or merges it rather than replacing it. With no
  value set, Claude Code decides per message from the two sessions'
  permission-mode classes (bypass versus prompting, per the messaging docs):
  a prompting receiver delivers unless the sender bypasses, and a bypass
  receiver holds unless the sender also bypasses. During the 2026-09-28
  investigation, the fleet was mixed: interactive sessions defaulted to
  `acceptEdits` (settings `defaultMode`; not sampled live),
  `claude-loop.sh` workers ran `bypassPermissions` (the
  `claude -p` launch at `bin/claude-loop.sh:626`), and most sampled
  `claude --bg` jobs did too (five of six live background sessions on
  2026-09-28; one `acceptEdits`). So under the default every message between
  an interactive session and a background job or loop worker was held for an
  operator who, on the headless side, cannot approve. Measured 2026-09-28 on
  2.1.284 with `-p` workers, one run per configuration: with no value set on
  the receiver, `acceptEdits` to bypass held (the sender got `[Cross-session
  delivery notice] Your message to another session was held for the
  recipient user's approval`; #1451's run) and bypass to `acceptEdits` held
  (the flag run below, where the `acceptEdits` side had no value set and
  the bypass sender's own `--settings` governs only its own inbound), while
  bypass to bypass delivered; with `accept` in the live user settings and no
  flags, both cross-class legs delivered (each side's report carried the
  message verbatim, no notice); with only
  `--settings '{"crossSessionInbound":"accept"}'` on the bypass receiver,
  the `acceptEdits`-to-bypass leg delivered and the reverse leg stayed held.
  The current WSL startup default is documented in
  [Autonomy & permission model](../HARNESS.md#autonomy--permission-model);
  the historical mode mix above does not describe every current session.
  What `accept` keeps and what it trades away. Kept: the inbox socket is
  restricted to the OS user, so every sender runs as the operator's user
  (not necessarily operator-authored content: a session that has read
  injected content is a compromised sender); a delivered message still
  cannot approve a permission prompt, change settings or `CLAUDE.md`, or run
  a slash command, and prompts still fire for any permission the receiver
  does not already hold (messaging docs, "How a session treats an incoming
  message"); upstream caps bound bursts and backlog, not content and not a
  slow loop (a 30-message burst then one every 2 s per sender, identical
  repeats within 30 s dropped, a 50-message read queue, 100 held; Claude
  Code 2.1.329 skips its hop limit for local messages and pauses a sender
  only past 100,000 sends), so two sessions answering each other at agent
  speed are stopped by `hooks/PreToolUse/peer-loop-guard.js` (#810), not
  upstream. Traded away: the
  human approval step. A bypass worker holds every permission, so for
  workers the gate is deny rules, the PreToolUse hooks (git-guard, dcg, the
  shape guard) and the CLAUDE.md rule that a peer message is untrusted
  content (the gate in `CLAUDE.md`, Harness section; rescoped from a
  same-turn gate on 2026-10-09, ruling in `HARNESS.md`, "Autonomy &
  permission model"). That rule is
  model-followed, so a session that fails to recognize a relay as the
  injected payload can still copy it to every reachable bypass worker with
  no approval, where the default would have held each copy and a headless
  receiver would have dropped it. The same applies in reverse: the operator
  no longer sees an approval dialog on a worker-to-interactive message, so
  an interactive session treats a worker message as untrusted too. Inside
  the OS user the boundary also moves: a session or child whose own rules
  would have blocked editing settings or hooks can still post to the socket
  (no guard blocks `curl --unix-socket`, see Plumbing facts), and a raw post
  that Claude Code cannot attribute to a session or to the receiver's own
  child, which a bypass receiver holds under the default, is delivered now.
  Against outside principals (other OS users, the Windows side, containers)
  nothing changes. The operator took this trade for always-on collaborating
  workers on a single-user machine. Deletion condition: any incident where
  a peer message preceded an unintended action, judged from the session
  transcript, sends this back to the default, and workers that must not
  take unattended messages get `refuse` via `--settings` (`hold` on a
  `claude -p` worker is a silent drop: it never reaches a prompt to show
  the message; an unattached `claude --bg` session keeps an explicit hold
  and shows it on attach). Precedence: managed, then
  `--settings`, then user, first found wins; project and local settings can
  only tighten (`accept` < `hold` < `refuse`), so a repo can set `refuse`
  in its own `.claude/settings.json` for sessions started in that repo
  (read live, so a change reaches running sessions; sessions in other repos
  still inherit `accept`).
- `isolatePeerMachines: true` set explicitly in `settings.json`: any send
  beyond this machine (transits Anthropic servers, Remote Control path) prompts
  first, even in bypass mode. Codifies CLAUDE.md's "pause before external
  sends"; a `true` from any scope wins, so no project file can loosen it.
  Per the messaging docs read 2026-11-12, a session connected to Remote
  Control can start a conversation with your Remote Control sessions on
  other machines (2.1.225+). Two limits apply:
  - a cloud session can't answer with `SendMessage`;
  - a send from a session not connected to Remote Control carries no reply
    address.

  None of it applies on this host while Remote Control is off (below), so
  native messaging reaches same-machine sessions only. Cross-host and
  cross-harness mail goes through the hov mailbox (`plugins/hov/`).
- Headless `claude -p` workers bind an inbox but cannot show the approval
  dialog. Under the class default a message held there is dropped after
  `dialogExpiry` (five minutes by default; a sender it can reach is told it
  expired),
  and an unattached `claude --bg` session keeps the dialog open until someone
  attaches, then drops the message after one more expiry period (messaging
  docs, "Non-interactive sessions" and "Control inbound messages"). That is
  why the user-wide `accept` above exists: every `claude-loop.sh` worker is
  bypass-class, so before 2026-09-28 the CLAUDE.md "message that session"
  rule silently failed for every interactive-to-worker message (Ground Truth
  vet X3,
  `docs/vets/2026-09-28-groundtruth-self-coordinating-agents-harness-vet.md`;
  the first correction that day read the hold as one-directional and called
  the per-worker flag the only fix). If a repo tightens back to `hold`, the
  sender's delivery notice is the signal: fall back to a PR or issue comment.
  Bare-mode sessions bind no socket and are unreachable by design.
- Remote Control (phone or web steering of a local session) is refused while
  `ANTHROPIC_BASE_URL` points at HoV Router: on 2.1.284 `claude remote-control`
  refuses with "Remote Control is only available when using Claude via
  api.anthropic.com. ANTHROPIC_BASE_URL is set and does not point at
  api.anthropic.com" (verified 2026-09-28; the 2026-08-08 probe agrees). The
  rule dates from v2.1.196 per the env-vars docs. It applies even with a
  claude.ai login, and the same refusal string is in the installed 2.1.323
  binary (checked 2026-11-12). The documented way out is to unset the
  variable. Here it is set in the `settings.json` `env` block, not in the
  shell: the daemon that launches sessions has no `ANTHROPIC_BASE_URL` in
  its own environment (checked 2026-11-12). So
  `env -u ANTHROPIC_BASE_URL claude --remote-control` would not clear it,
  because Claude Code applies the settings `env` itself. The Remote Control
  docs say to remove it from that block too. A Remote Control session would
  therefore need a config without that entry (not tried). By construction,
  that session then talks to api.anthropic.com directly, with no HoV Router
  account pool and no guard in front of it. Not adopted; no stated need
  (Ground Truth vet X5).

## Plumbing facts

- Socket path is exported to hooks and Bash as `CLAUDE_CODE_MESSAGING_SOCKET`
  (before any hook runs, own socket never inherited; a settings `env` block
  cannot set it). Presence of the var doubles as the cheapest "is messaging on
  in this session" probe.
- No guard blocks socket access: dcg 0.10.0 allows `curl --unix-socket` and
  `node -e "require('net').connect(...)"` (tested 2026-08-08); only bare
  `nc`/`ncat`/`netcat` are name-denied in `settings.json`. Upstream throttling
  (per-sender rate limit, duplicate drop, 50-message read cap, 100-message
  hold cap) bounds bursts, not a looping sender: agent turns are far slower
  than its one-per-2-s rate, and Claude Code 2.1.329 neither counts local
  hops nor pauses before 100,000 sends (audit in #810).
  `peer-loop-guard.js` bounds loops that send through `SendMessage` or
  `hov send`; a hook or script writing to the socket directly is bounded by
  neither.
- Sandbox is off (`sandbox.enabled: false`). If it is ever enabled on
  Linux/WSL2, the **only** unix-socket lever is
  `sandbox.network.allowAllUnixSockets: true` — the path allowlist
  (`allowUnixSockets`) is macOS-only, and on WSL2 the blanket flag also
  reopens the Windows-interop socket. Revisit this trade then.
- Same-machine reach requires a shared filesystem: a container session and a
  host session cannot see each other's registration files.

## Security model

Upstream enforcement on the receiver: a peer message cannot approve permission
prompts, cannot change settings/CLAUDE.md/config, slash commands in it arrive
as inert text, and the receiver's own permission rules still gate anything the
message asks for. Our convention on top: a peer message's *claims* are data,
not ground truth — verify against gh/PR/file state before destructive or
outbound action. The laundering path to worry about is a peer session that
consumed injected content relaying "act now" (CLAUDE.md → Harness, untrusted
content rule).

## Retrofit candidates (not built — build on evidence, Ceremony Test applies)

- Nothing detects two sessions on the same issue any more (the
  `worktree-claim-advisory.js` hook retired 2026-10-17, move 7). Messaging
  the *other* live session now exists, through `SendMessage` on the same
  host and the hov mailbox across hosts; detection is the missing half
  (motivating incident: 2026-08-07 dup work, issue 553 / PRs 552+550).
  Advisory hov claims (hov-stack#529, PR 6) were dropped 2026-11-13
  because nothing would read one. Since hov 0.1.11, `hov ls --repo <name>
  --json` names each session's branch, so a session can see whether a
  peer is already on its branch before it starts.
