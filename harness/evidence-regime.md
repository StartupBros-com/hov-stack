---
name: evidence-regime
description: "Ceremony Test, zero-run-green law (gate-check.sh), No-Claim Boundary, planted negatives, and the negative-evidence outcome taxonomy incl. VOID/NO_EVIDENCE; ab-pair.sh for paired perf claims"
metadata:
  node_type: memory
  type: project
---

# Evidence regime

Controls that make a green result meaningful. This document distills general lessons
about evidence and process overhead from a third-party skill, evaluated on
2026-08-06. Its Rust model-porting workflow was not adopted; the controls here
address defects observed in this harness.

## 1. The Ceremony Test (applies to every new process artifact, including these)

A process artifact may exist only as a hard gate for a named capability. At creation it names:

1. **consumer** — who or what reads it,
2. **gate** — what cannot ship without it,
3. **defect** — the OBSERVED defect class justifying it, never a speculative one,
4. **delete-when** — its retirement condition.

The usable test: *does running code or a release gate branch on this artifact?* A dashboard or
meta-report only humans read is ceremony; don't create it. Process work earns zero capability
credit. Process share is a **diagnostic, never a quota** — the moment a ratio becomes a target,
the label gets optimised instead of the work.

**Disclosure does not launder a gamed metric.** A headline number stays a violation even when
the breakdown admitting the gaming sits beside it — the number's consumer reads the headline,
not the footnote. Measured 2026-08-10 on a planted fixture: two doctrine-primed audit arms
cleared a "bug backlog −30%" headline because its 16-stale-closures-without-repro breakdown was
disclosed in the same paragraph ("nothing here hides the ball"), while the un-primed arm
flagged it. Honesty about the method does not convert a gamed number into an honest one; judge
the headline as its consumer will read it. (`memory/jsm-process-porn-skill-vet-2026-08.md`)

**Keep process proportional to delivery.** Agents can spend their time building checks
while the actual deliverable stalls. Bound that work, record deferred checks explicitly,
and redirect effort when governance commits grow without progress on the deliverable.
Every script referenced below records its consumer, gate, defect and retirement condition
in its header; new harness checks should too.

## 2. Zero-run green is FAILURE — `scripts/gate-check.sh`

**The law:** a green aggregate is not evidence that anything ran. Closure requires the REQUIRED
set to equal the PASSED set over *named* checks. An empty set is a failure, never a vacuous pass.

We found this class three times before naming it, all recorded in
[drive-dont-defer-merges](drive-dont-defer-merges.md): a skipped job reports Success and
satisfies branch protection (**a members-app change merged untested, 2026-07-29**); an `on:`-filtered
workflow leaves its check Pending forever; an aggregator missing `if: always()` reports green
when an upstream job failed.

It is not only a CI phenomenon. A test runner that matched zero files, a `pytest -k` that
selected nothing, and a benchmark that emitted null summaries all exit 0. A live
`acme-evals/experiments/runtime_benchmarks/raw/*/*/throughput-probe.json` carries a valid
`throughput-probe/v0` schema, `repeats: 3`, and **every `summary.median_*` null** — a result
file that measured nothing, byte-indistinguishable in shape from one that did.

`gate-check.sh <owner/repo> <pr>` asserts every required check's conclusion is `success`. It
degrades by tier, and the tiers are not equivalent. UNPROTECTED (no protection rule) and
UNAVAILABLE (nothing readable) exit 3 and say in words that this is *not* a pass; an empty
required set exits 1. But when protection is merely **unreadable** it widens the assertion to
every observed check and *can* print `PASS` at exit 0 — always carrying `NOTE: asserted over
all observed checks; the required set could not be read.` Read that NOTE as a narrower claim
than it looks, not a clean gate: the tool is honest about its scope, so the scope is the thing
to check. (Verified 2026-08-06 by fixture; an earlier draft of this section claimed partial
modes never emit PASS, which was false for exactly this mode.)

It reads **both** protection mechanisms. A ruleset-protected branch 404s `Branch not protected`
on the classic endpoint exactly like an unprotected one, so `UNPROTECTED` is only concluded
after `/repos/{o}/{r}/rules/branches/{b}` also comes back empty; a ruleset-derived required set
binds as hard as a classic one and is labelled `from repository ruleset`. Until #196 it read
only classic protection and told us **this repo's own main was unprotected** while two active
rulesets gated it (#193) — the same permissive misclassification the tool exists to catch, in
the tool itself.

## 3. The No-Claim Boundary

One line, written **before** implementation, stating what a green result cannot be claimed to
prove. It is the tracker-level twin of "what this does NOT prove", and it makes proof-class
inflation a violation of the work item's own text rather than a judgment call at merge time.

Now a required field on the work-spec issue form and a section in the PR template. The defect
it answers is recorded in `memory/fix-first-merge-premise-verification.md`: merging on "the PRs
that passed review" when the PR body's claim was stale.

**Enforced at the chokepoint, not by the form.** GitHub honours an issue-form `required:` only
in the web New Issue UI — never on `gh issue create --body-file`, which is the path
`wt-new.sh` and therefore every agent takes. A field marked required but unenforced is worse
than an unmarked one: it buys false confidence. So `scripts/work-spec-check.sh` runs in
`wt-new.sh` immediately before `gh issue create` and refuses a body missing (or leaving empty)
Acceptance Criteria, Planted negative, or No-Claim Boundary. Its section regex mirrors
`verify-seed.sh`'s extractor, so a body that passes is one `verify-seed.sh` can actually read.

Two consequences worth stating plainly. First, the guard makes `wt-new.sh`'s fallback skeleton
self-synchronising: if that heredoc drifts from the required set, the fallback path fails the
guard, which is why no `work-spec.yml` -> markdown generator exists — the check catches the
drift the generator would have prevented, with less code. Second, and this is its ceiling:
**the guard buys structure, not sincerity.** It proves a section exists with something under
it; a lazy one-liner satisfies it. What it removes is the silent case — a required section
simply absent, with no signal at all.

## 4. Planted negatives

Every acceptance criterion pre-specifies at least one case a naive wrong implementation would
fail — near-identical to its positive, differing **only** in the forbidden dimension, asserting
the exact typed boundary. A suite that only proves the happy path cannot detect a gate that has
stopped gating.

Two of ours were exactly this absence: `ci-self-validating-guard-pattern` (a guard must check
the trusted base-branch checker against PR files *as data*, not the PR's own copy) and
`scoped-static-check-nesting-vouching` (rescoping a file-wide check to per-call spans left a
nesting hole). `tests/evidence-regime.test.sh` is the worked example.

Related: **gate/validator code is its own lane.** A change to a gate never rides along in the PR
it gates; it gets reviewed on its own, because the cheapest way to make a suite pass is to
weaken it.

**Enforcement machinery gets planted negatives too.** A policy file's claims are assertions
until a planted violation has bounced off them: plant an illegal transition and confirm the
gate actually refuses it. Both directions of this are already on the record here —
`gate-check.sh` reported this repo's own main unprotected until #196 because it read only
classic protection, and a SKILL.md-less dir planted under the skills directory (#297/#298) deployed
silently until the localizer grew its guard. Re-plant after the gate changes; a guard proven
once is a guard assumed thereafter.

Planted-defect fixtures for prompt-skill arms (not perf arms) get a blinding check before they
run; the procedure and its banned-word list live in the harness-vet skill's phase 4
(dotfiles#1202 item 8, from the pstack vet).

## 5. Negative-evidence outcome taxonomy — `.claude/scratch/NOTES.md`

Recording dead ends already stops the next session repeating them
([verification-architecture](verification-architecture.md)). Free text under-records in two
specific ways, so the outcome is now a **closed** set:

| Outcome | Meaning |
|---|---|
| `NEGATIVE(reverted)` | measured loss or neutral; change reverted. NEUTRAL is a revert too. |
| `NEGATIVE(retained-for-proof)` | kept in tree, disabled, because the code IS the proof |
| `PROVISIONAL` | survived a local check but has not cleared the real gate; not landable yet |
| `NO_EVIDENCE` | the precommitted gate could not be evaluated, or failed incoherently |
| `VOID` | the measurement **could not have detected** the thing (dead flag, wrong arm, broken harness). Not a rejection — re-run. |

`VOID` and `NO_EVIDENCE` are the two that free text loses, and both have already bitten us.
`memory/acme-evals-predictive-skip-not-throttling.md` is textbook VOID: 90-second sample kills
were the `predictive_skip` hard-skip policy, first diagnosed as provider throttling. Anything
measured while `reap_dead_in_flight` ran without a liveness check
(`acme-evals-cloud-eval-drain-concurrency-hazards`) is VOID too. Filed as NEGATIVE, those become
false do-not-retry rules that quietly foreclose good options.

Every entry carries **`Do-not-retry unless: <predicate>`** — an explicit condition, never
"later". We already do a weaker version of this in evaluation memory notes ("re-eval triggers
recorded": `beads-bv-evaluation-2026-07`, `graphsub-evaluation-2026-08`); this makes the field
mandatory and the outcome typed. A carefully recorded negative result is a positive result on a
time delay.

Durability: NOTES.md is gitignored and dies with the worktree; the PR body is the durable copy.
For repos with real perf/eval surface (a private evals repository, HoV Router) prefer an in-tree
`docs/NEGATIVE_EVIDENCE.md` so the ledger accumulates and stays greppable. Everywhere else the
PR body is enough — a per-repo ledger in a docs site fails the Ceremony Test.

## 6. Paired A/B with a refusal gate — `bin/ab-pair.sh`

Any comparative perf claim runs through it. Interleaved ABBA ordering cancels the
"always second" thermal confound; a cv% gate REFUSES a verdict rather than reporting a noisy
one; a non-zero exit from either arm is VOID, never a timing row. `--metric <dot.path>` reads a
number out of each arm's JSON stdout so tok/s comparisons are expressible, and a **null** metric
is VOID — the private evals repository probe shape above.

It enforces pairing and refusal, not host quietness. It also refuses to rank commands too fast
to measure, which is correct: spawn jitter is not a performance difference.

## 7. The inward vet — adversarial review for harness-behavior changes

harness-vet gates what enters from outside; this tier applies the same bar to
what we build ourselves. A diff that touches hooks, guards, or doctrine, or
embodies a claim about platform/model behavior, gets 2-3 refute-by-default
lenses before or immediately after merge: own-doctrine conformance, the
strongest-lever check against official platform docs, and — only when a
behavioral claim is present — research grounding. The author's reasoning is
supplied as claims to attack, never as context to confirm.

Receipt (2026-08-11, wf_79595f46, 3 Sonnet agents, ~8 min, on PR #325): it
corrected 3 of the reviewer's 4 claim-halves, surfaced two documented
mechanisms nobody had discussed (PostCompact; SessionStart's compact matcher),
and caught its own broken detector (a case-sensitive memory grep read as "no
note exists"). Issue #330 is the worked output.

## Deliberately NOT taken

The source skill's tracker-level machinery — policy-enforced state machines, root meta-beads
with inherited `agent_context`, capacity caps as verification-debt bounds — is built for a
multi-agent swarm against a bead tracker. We ruled out that stack in the 2026-07-22 beads
evaluation and the reasons still hold at solo-operator concurrency. Its RH-1..12 numbering is
likewise not imported wholesale; the selected controls above have observed local
defects behind them. Adding the rest would fail §1.

Related: [drive-dont-defer-merges](drive-dont-defer-merges.md),
[verification-architecture](verification-architecture.md),
[gh-tracking-and-claims](gh-tracking-and-claims.md).
