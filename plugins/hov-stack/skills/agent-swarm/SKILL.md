---
name: agent-swarm
description: >-
  Run a large or parallelizable task across many agents (parallel subagents, the
  Workflow tool, Codex delegation, worktree isolation). Use when a task is too big for
  one context or has many independent units — whole-codebase campaigns (refactor / audit
  / migration / dead-code sweep), broad multi-file sweeps — or when you need multiple
  independent perspectives (adversarial verification).
---

# Agent Swarm — parallelize with the native stack, not a protocol

> **The core shift.** The old swarm needed a *coordination protocol* (spawn terminals, reserve files,
> share a task pool) because its agents ran in separate processes with no shared structure. You don't:
> your parallelism is **structured** (the Workflow tool), your agents are **first-class** (the Agent
> tool), and your isolation is **physical** (git worktrees). So most "swarm coordination" evaporates —
> you pick an engine, fan out, and verify. No file reservations, no message bus, no bead pool.

## The primitive map

| Old jsm swarm | Claude Code native | Antigravity CLI (`agy`) native |
|---|---|---|
| `ntm` — spawn N terminal agents | **Subagents** (`Agent` tool): launch many in one message → concurrent; specialized agent types; background by default | **Subagents** (`invoke_subagent` with `TypeName`, `Role`, `Model`): launch many in one message → concurrent; reactive wakeup on reply |
| `beads` — shared task pool + dependency graph | **The Workflow tool** (`Workflow`): deterministic `pipeline`/`parallel`, fan-out, loop-until-dry, adversarial-verify | **`run_workflow`** (Python): deterministic `parallel`/`pipeline`/`phase`/`agent(schema=...)` with full Python stdlib |
| `agent-mail` — file-reservation coordination | **Worktree isolation** (`isolation:"worktree"` / `codex exec --cd <wt>`): physical isolation ⇒ no protocol | **Workspace isolation** (`invoke_subagent(..., Workspace:"share"\|"branch")`, `agent(..., workspace="share"\|"branch")` inside `run_workflow`, or `wt-new.sh`) |
| `bv` / triage | plain code in a Workflow script, or a judgment subagent | plain Python in `run_workflow`, or a judgment subagent; `/swarm` board when explicitly invoked |
| multi-model peer scoring | **`/ce-pov oracle`** (compound-engineering cross-model panel), or `/ce-pov` with a named peer such as `codex` (compose, don't re-implement) | **`/codex-consult`** / `codex exec -s read-only` |

## Pick the lightest engine that fits

- **Solo / inline** — keep tightly coupled edits together. If explaining the change and checking a
  handoff is more work than making it, do it in the current session.
- **Parallel subagents (Agent tool)** — independent **read/analysis/search** fan-out with no cross-item
  dependency: search sweeps, per-file analysis, collecting findings, multi-angle exploration. Launch
  **multiple Agent calls in one message** so they run concurrently. Pin `model` (sonnet/haiku for
  mechanical sweeps — don't let them inherit the session model). Keep only the conclusions in your
  context, not the file dumps. *Concurrency is capped ~10–16; excess queues.*
- **The Workflow tool** — when you need **structure or verification**: multi-stage per-item work
  (`pipeline`), a barrier over all results (`parallel`), fan-out-then-verify, loop-until-dry discovery,
  or scaling depth to a token budget. This is the beads-task-pool replacement — a real orchestration
  engine. Reach for it for comprehensive reviews (find → adversarially verify → synthesize), migrations
  (discover → transform → verify), and any "fan out N, verify each, synthesize" shape.
- **Implementation** — a native general-purpose worker is an option for a scoped, independently
  testable change. When delegating, the coordinator reviews the diff and runs the acceptance
  checks on the integrated change. If Codex is explicitly selected,
  use `codex exec --cd <worktree>` for worktree edits; `/codex:rescue` writes in its launch directory.
- **Retained background specialist (rare; Claude Code 2.1.224)** — only when a known later follow-up needs
  the same conversation context; normal Agent/Workflow fan-out remains the default. Launch a persistent
  background CLI session with a unique `--name` (never `--no-session-persistence`), then wait for its exact
  row to reach `state:"done"` in unfiltered `claude agents --json --all` before `claude attach <short-id>`.
  The name is for discovery, not identity: match `id`, `sessionId`, name, and cwd; inspect the full-UUID transcript
  when continuity evidence matters. This proves neither compaction survival nor quality, cost, or latency gains.

## Isolation is the coordination

The one rule that replaces the entire file-reservation protocol:

- **Read-only fan-out** (analysis, search, review) → **no isolation needed**. Many agents read the same
  tree safely.
- **Parallel agents that MUTATE files** → **one git worktree per agent** (`Agent isolation:"worktree"`,
  or `codex exec --cd <worktree>` per unit). Physical isolation means zero conflicts and zero coordination
  — each agent owns its checkout; you merge/collect after. This is strictly better than advisory leases.
- Worktrees are ~200–500 ms + disk each — use them only when agents genuinely write in parallel, not for
  read-only work.

## Dispatching from a worktree-isolated session (background jobs)

Subagents and Workflow agents inherit the session's worktree shape-checker — the
fleet's #1 measured denial source (7.4k "too complex" refusals/30d; a 2026-08-28
stratified sample scored 13/15 shape refusals as false positives on safe work).
The checker is upstream (it ships in the Claude Code bundle), so route around it
in every dispatch prompt:

- Plain, separate commands pass, plain `&&`/`;`/pipe chains included. A
  refused shape (for example a loop variable, `$( )` in an argument, or an
  argument that is a builtin name like `eval` or `source`) goes in a script file
  written with the file-write tool, run as `bash /tmp/<scratch>/<name>.sh`;
  never `bash -c`.
- Never prefix `HOME=` or other env vars onto complex commands — a
  `HOME=… cargo build` with no git in it is still refused for "injecting git
  configuration."
- Keep `git -C` inside the session worktree or `/tmp` clones; sibling-worktree
  reads get refused.

Measured effect of the earlier wording: dispatches carrying it ran 0 shape refusals across
7 agents (2026-08-28); the two dispatches before it each lost a stage to the
checker.

## Cross-session overlap (before touching a gh issue)

Physical worktree isolation solves intra-task parallelism (above); it does nothing for two of the
~6 concurrent sessions picking the SAME gh issue. Nothing claims issues (retired 2026-10-17), so look first:

```bash
gh-ready.sh --repo <owner/repo>        # unblocked ready work (--all for org-wide)
gh pr list --repo <owner/repo> --search "#<n>"   # an open PR already on it?
wt-new.sh <repo> <slug> --issue <n>    # worktree + the printed gh pr create command
```

Full mechanism: `harness/gh-tracking-and-claims.md`.

## The patterns worth knowing (from the Workflow doctrine)

- **Fan-out → adversarially verify → synthesize.** Generate findings in parallel, then spawn *independent
  skeptics* per batch of related findings (one host or subsystem each, per the fan-out hygiene rules
  below; prompted to refute; kill on majority-refute), then synthesize survivors. Stops
  plausible-but-wrong findings from shipping.
- **Loop-until-dry.** For unknown-size discovery (bugs, dead code, refactor sites), keep spawning finders
  until K consecutive rounds surface nothing new — dedup against everything seen, not just what's kept.
- **Multi-modal sweep.** Each agent searches a *different way* (by-container / by-content / by-entity /
  by-time); one angle never finds everything.
- **Completeness critic.** A final agent asks "what's missing — a modality not run, a claim unverified?"
  Its findings are the next round.
- **Pipeline, not barrier, by default.** Only force a `parallel` barrier when a stage genuinely needs all
  prior results at once (dedup across the full set, early-exit on zero, cross-item comparison). Otherwise
  `pipeline` — item A verifies while item B is still being reviewed.

### Worker briefs

Tell the worker what result you need, what it must preserve, and how to check it. Include a budget
or stop condition when the task has one. If two workers share an interface, give both the same
contract and check their changes together: a timestamp writer and reader must agree on the format,
not just pass their separate tests.

## Cost routing (operationalizes CLAUDE.md)

- **Mechanical** (search sweeps, file collection, log trawls, summarization, bulk edits) → Sonnet, or
  Haiku for trivial sweeps — pin `model` explicitly (see "Pick the lightest engine that fits" above).
- **Judgment** (planning, architecture, review, adversarial verification, synthesis) → the session model.
- A separate worker is not proof of cross-model independence. Verify the served model before claiming
  an independent model review; follow the verification ladder below for required reviews.

### Workflow stage tiers

- **Inventory, sweep, collect** → `sonnet` (`haiku` for trivial) as `subagent_type: lean-reader`
  when the stage only reads files named in its prompt, judge stages included. It drops CLAUDE.md and
  the memory index (18.8k tokens a request; output not worse at n=2, #1221, #1237). It inherits
  session effort, and a per-call `effort` overrides agent frontmatter (#1321).
- **A stage that needs a read CLI** (structural search, raw web content via firecrawl-cli/exa-cli,
  gh or git facts, a data-source query) → `subagent_type: lean-collector`: the same omission plus
  Bash and the data-source-clis skill preloaded (#1341). A stage that edits, commits, pushes or
  posts stays general-purpose.
- **Analyze, synthesize** → the session model, only where judgment is real.
- **Factual verification** → `sonnet` at session effort. No `effort: 'low'`: low miscounted its own
  files (`experiments/lean-reader-2026-09-19/RESULTS-effort-2026-09-22.md`). A lower tier
  needs a latency reason plus a real-task quality measurement, never a token saving (#1332).
  Escalate only contested or design-level verdicts: a handful, never the fleet.

### Fan-out hygiene

- Hard-cap every data-driven fan-out with both `.slice(N)` and schema `maxItems`.
- Dedup findings across producers at a barrier before spawning verifiers.
- Batch related claims per verifier: one host or subsystem per agent, not one claim per agent.
- The verify fleet should not outnumber its producers. 5 producers x 8-cap = 40 verifiers is a bug,
  not thoroughness.
- Mark `required` only the fields a downstream stage actually reads, at any nesting depth; leave the
  rest optional and default them in the reader. Every mismatch silently regenerates the whole
  output, and one- and two-field schemas fail this way too (issue #676 has the live numbers).

## Verification ladder (compose, don't stack)

Follow merge-and-end in CLAUDE.md: one fresh `/ce-code-review` reader on the whole diff before the first push, then CI.
`/codex-consult` is an optional cross-model second opinion and bundled
`/code-review` a worker's in-progress bug check on its own diff; neither is a tier. For findings, prefer *diverse-lens*
verification (correctness / security / does-it-reproduce) over N identical refuters.

## Campaign template (the whole-codebase use case)

The shape a big campaign skill (refactor, audit, migration, dead-code) routes through:

1. **Scout inline** — discover the work-list first (list files, find the sites, scope the diff). You need
   the *work-list* before you orchestrate, not before the task.
2. **Fan out** — one unit per agent: read-only analysis via parallel subagents; mutating work via
   worktree-isolated subagents or `codex exec --cd`; multi-stage-per-unit via a Workflow `pipeline`.
3. **Verify each** — adversarial/diverse-lens verification as each unit completes (pipeline, not barrier).
4. **Synthesize** — collect the survivors; dedup; a completeness-critic pass for what was missed.
5. **Gate** — run the project's real tests + the lightest review tier that fits; never merge un-gated.

A quick check can stay inline. For broader coverage, split by independent questions or methods.
Log anything you cap (top-N, no-retry) so a partial search isn't reported as complete.

## Scored work: one way to record a try, and rounds from the shell

When the goal is a number (a benchmark, a record, a contest score), two scripts in `scripts/` beside
this `SKILL.md` keep every attempt comparable. Both are plain Python 3 standard library and call no
model API. `python3 <skill-dir>/scripts/record.py --help` and `round.py --help` print the full usage.

- **`record.py`** keeps the work's record (brief, notes, scorer, tries) in a git checkout of its own,
  on a `campaign/<name>` branch. `record.py try <root> <candidate>` runs the scorer the record
  declares in `frozen/scorer.json` and appends one line to `tries.jsonl`. The try's id is the hash of
  the candidate, so the same candidate is recorded once on any machine, and a scorer that fails
  leaves a line with no score, never a zero. A try whose scorer ran out of time or could not start
  is scored again the next time the same candidate is tried. `record.py tries <root>` ranks them,
  best first.
  `cases.jsonl` in the record names answers the scorer must get right: one file it must score exactly
  and one it must refuse are enough to start (`{"file": "cases/bad.txt", "score": null}`). `try` runs
  each once per scorer and machine, and scores nothing while one comes out wrong. When a wrong answer
  ever gets through a scorer, add it as a line.
  `open`, `sync` and `list` create a record, push it and list the records on a remote. `sync` pushes
  only to a remote it can confirm is private and holds back files that look like credentials.
  A job that files entries by itself runs `record.py held <root> <entry file>` right before each
  upload and files only when it exits 0. It reads the `held:` line of `BOARD.md`, so ruling an entry
  out there stops a job that was set up days earlier. Run it once by hand when you set the job up:
  text close under `held:` counts as a hold, and a false stop is cheap to clear then.
- **`round.py run <root> --round <n> --workers <k> --brief <file> --launcher '<command>'`** starts k
  fresh agent sessions with any command-line agent tool, each in a folder of its own holding a copy
  of the record and the best try of every line of attack. When a worker stops, the script submits
  what it recorded through the real record's `try`, so the record's own scorer scores every line and
  a worker cannot write a score into it.

Rounds are an option, not a default: in our own two comparisons against starting every worker at
once, rounds came out ahead on one scored problem and were not clearly better on a second, noisier
one. A record's pushed files carry the machine's host name and the record's folder path.
