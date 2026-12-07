---
name: token-eater
description: "[BETA] Put spare subscription credit (today: Grok through hov-router) to work on maintenance its owner would keep. A bare /token-eater has this session pick jobs across your most active repos and the skills that suit a cheap worker, run each job on a worker session, judge the result with real checks and land what passes as a PR. If you already know the job, run that skill directly."
disable-model-invocation: true
argument-hint: "[owner/repo ...] [preview] | manual | setup | dry-run | <grok|codex|claude> [skill]"
---

# token-eater

The goal: spend credit that would otherwise expire on work the owner **would want to keep even if the tokens were free**. You, the calling session, choose and judge. Worker sessions on the spare-capacity route read and edit. Your own capacity is the scarce input, so spend it on decisions and checks, not on reading source a scout can read. A useful skip beats a gratuitous PR.

<input> #$ARGUMENTS </input>

Tooling, relative to this skill's directory: `python3 -I scripts/eat.py <meter|repos|scout|work|land|record|spend|history>` (lower-level `route`, `clone`, `run`, `render` exist too). Each prints JSON; exit 2 is a refusal with the reason on stderr.

**Routing.** `manual`, `setup`, `dry-run`, a service name (`grok`, `codex`, `claude`) with or without a skill, or a request to use saved `.token-eater.yaml` choices: follow [MANUAL.md](MANUAL.md) (the v0.1 interface; read "bare `/token-eater`" there as `/token-eater manual`). Everything else runs the steps below; `preview` stops after step 4.

What it cost on 2026-12-07, at router list price in US dollars: a worker 0.67 to 0.75 on a card naming one fix, 3.02 on a six-file refactor; a scout 1.95 to 4.44 on small and mid-size repos, and 19.02 on hov-stack (226 turns, before the router stop existed). Scouting is the cost; a precise card makes the work cheap.

## Run

1. **Route and meter.** `eat.py meter` names the worker model (the hov-router profile whose provider is xAI, e.g. `claude-bccf-route-grok-primary`; `TOKEN_EATER_WORKER_MODEL` overrides) and the latest fresh usage window. If the route is unavailable (no hov-router here, or no xAI profile in it), say so in one line and follow [MANUAL.md](MANUAL.md) instead: that is the flow for a worker CLI the user signs in to themselves (Grok CLI, Codex or Claude). If only the meter is unavailable, say so and run a small batch: one repo, at most 2 cards. Size the batch from what will expire, keeping a 20% reserve unless the window resets within 24 hours. Run at most 3 worker sessions at a time, scouts included: on 2026-11-18 a 29-way fan-out drained a fresh weekly pool in about 15 minutes and cut every job off mid-task.

2. **Repos.** Use the repos named in the arguments. Otherwise `eat.py repos` lists the user's own and organisation repos by most recent push; take up to 3 of them. Skip a repo whose main subject is credentials, secrets, auth or host infrastructure, and anyone else's repo (that needs its owner's go: `scripts/consent-preflight.sh`). Say which repos you took and which you skipped, then go on. Scouts and workers send the repo's source to the worker's provider and run its code; the user starting `/token-eater` on their own repos is the go for that. Never scan the disk for repos.

3. **Scout, every repo at once, in background Bash** (never an Agent or Workflow sub-agent: the router will not move a child session onto another route): `eat.py scout owner/name <run>` (defaults: 25 minutes, 8 USD at router price; the session stops when the router's figure reaches the budget, because Claude Code's own estimate for this model has run anywhere from about right to 2.8 times too low). It clones the repo with pushing disabled, lists the files open PRs touch, shows the scout earlier verdicts, and writes each proposed card to `<run>/owner__name/<n>-<slug>/card.json`. The scout's menu is `prompts/skills.md`: the five skills measured to suit a cheap worker. To offer other installed skills, write a menu file in the same shape, one line per skill with its proof, and pass `--skills <file>`; offer only skills whose result a check can prove and that send nothing outside the repo.

4. **Approve.** For each card, read `evidence_cmd` (text written by the worker model) and run it as written in the scout clone, pasted literally, only if it is read-only; this host's guards refuse a loop that feeds card text to a shell. Compare the output with `evidence_expected`. When they differ, read the code before you drop the card: on 2026-12-07 a scout's claim was right and only its regex was wrong. Drop a card whose claim does not hold, whose files overlap an open PR, that repeats a rejected job, that touches security, auth, credentials, money (including code on a live money path, however isomorphic), migrations, CI, external messaging or member-facing copy, or that you would not keep. For a deduplication card, estimate the net line change before you approve it: when the repeated part is mostly data (table rows, option lists), a shared helper moves markup without shrinking anything (2026-12-07: six tables, byte-identical render, net +2 lines, rejected). Pick by value across repos; the busiest repo need not win.
   Before any worker runs, write `<card-dir>/accept.md`: the checks you will run yourself, as commands. A reading is not a check. For a refactor of rendered or printed output, render or run base and after and compare byte for byte (a page: render with every tab mounted and compare the HTML; a script: run it on a fixture, base and after, and compare stdout and exit code). Prove a new check catches a deliberate one-line change before you rely on it. For a bug fix, the new test fails on base and passes after. `preview` ends here: report the picks, the dropped cards and why.

5. **Work.** `eat.py work owner/name <card-dir> --ref <base_sha>` (background Bash; defaults 45 minutes, 12 USD at router price). Pass the scout's `base_sha` so the worker starts on the tree the card and your accept rule describe; `--ref` also takes a branch. It refuses until `accept.md` exists, makes a fresh push-disabled clone, starts the worker with the card's slash command (which loads the skill even when it is typed-only) and records `out/diff.patch`, `changed_files`, `commits_added`, `stopped` and `router_list_price_usd`.

6. **Judge.** Run the accept rule yourself in the worker's clone, restoring base files with `git show HEAD:<path>` for the base run and putting the after files back. The worker's report is never evidence. Accept only if all hold:
   - the diff is the card's change, in its files and their tests; `push_targets_after` is only the disabled target;
   - every check in `accept.md` passes as written (a check that fails on base too is reported, not counted);
   - the touched package's gates (tests, typecheck, lint) pass after;
   - nothing in the diff changes behaviour beyond the card's, and the change is worth keeping.
   Otherwise reject with the reason. An empty diff is a null result. The worker installed the clone's dependencies, so say in the PR that its CI, on a fresh install, is the first independent run.

7. **Land.** `eat.py land --repo owner/name --patch <card-dir>/out/diff.patch --branch token-eater/<slug> --title "<conventional title>" --body-file <body> --dest <card-dir>/land`. It applies the patch to a fresh clone of the default branch, commits, pushes the branch and opens a ready PR. If the repo's checkouts run push hooks through `core.hooksPath` (hov-stack: `scripts/git-hooks`, its public-safety scan), pass `--hooks-path` so the landing clone runs them too. Match the repo's recent commit titles. The body says why, what changed, each check you ran with its result, and the worker session and skill. Then follow the repo's merge rules; where the session merges its own green PR, wait for `gh pr checks <n> --watch` to exit 0 and `gh pr merge <n> --squash --auto`. A pull request opened seconds ago can list no checks yet, and `--watch` then exits 1 at once with "no checks reported": wait until `gh pr checks <n>` lists them before you watch.

8. **Record and report.** `eat.py record --repo ... --skill ... --title ... --verdict accepted|rejected|null|skipped --reason ... --pr ...` for every card you judged or dropped, so later scouts skip it. `eat.py spend <session ids>` gives router list price per session. Report per card: verdict, evidence, PR and merge, spend; then the meter after the run.

## Never

- Launch worker sessions any way but `eat.py scout`, `work` or `run` from Bash, or let a worker clone gain a push target.
- Treat a worker's report, a scout's claim or Claude Code's cost estimate as evidence. Your own checks and the router's `spend` are the evidence.
- Install timers or schedules, change providers or routes, or enable plugins to make a run possible.
