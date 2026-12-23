---
title: "Merging a plugin change with a release note ships it: nothing after that merge waits for a person"
date: "2026-10-17"
last_updated: "2026-12-22"
category: best-practices
module: plugin-release-review-gate
problem_type: best_practice
component: development_workflow
severity: high
resolution_type: workflow_improvement
applies_when:
  - "A pull request that adds a plugin release note, or bumps a plugin VERSION by hand, is about to merge"
  - "A plugin change already merged without a review, and the review skill refuses its pull request"
  - "A review of a released build confirms a defect"
  - "A pull request adds a plugin's first marketplace entry, pinned to a release that is still a draft"
  - "Highlights bullets are being written; the first three become the members' Tool Drop card"
symptoms:
  - "Every automated signal is green while the released build carries a defect a user hits on a documented command"
  - "The review skill stops with `PR is closed/merged; not reviewing.` when handed the merged pull request"
  - "The go for a first listing was given before the card lines reached their final wording"
tags: [release-train, code-review, detached-worktree, repin-reconcile, tool-drop-card, release-notes, highlights, marketplace-listing, member-facing-copy]
related_components:
  - hov-marketplace-repin-reconcile
  - auto-release-draft-first
---

# Merging a plugin change with a release note ships it: nothing after that merge waits for a person

## Context

On 2026-09-20 two skill-tuner code PRs, 1,213 added lines between them, merged with no review because the session's brief was "knock out all PRs" and the merge was the finish line. CI was green, with 197 tests passing. A review run afterwards confirmed five defects. One was in the README's `claude plugin eval` comparison, which printed the literal words "candidate vs baseline" where the two file names belonged. The release was still a draft that a person had to publish, so the fix replaced it in time (skill-tuner#55, #56).

That window is gone. For a listed plugin, merging a PR that carries a release note is the last human step: a bot merges the version bump, which starts the tag, the draft, the card, the publish and the announcement. #1702 merged on 2026-12-22 at 11:34Z with a note, and hov-stack 0.13.0 was published at 12:17Z and announced, with nobody touching it. The same finding today would ship as a patch to people who already have the defect.

## Guidance

**Review and wording are finished before the merge.** Merged, tagged and released say nothing about review, because the train never runs one. The review rule itself is in `CLAUDE.md`, "How to work"; this doc adds no gate.

**The note is member-facing copy.** The first three Highlights bullets are what members read on the Tool Drop card. `release/scripts/check-release-notes.sh` fails a line the card would cut, strip characters from or skip. It can't tell whether the line is true or covers the whole diff, so read the note against the diff. A routine release needs no go for its card (operator ruling, 2026-11-13).

**A first listing does need a go, and the go covers the final wording.** Merging a PR that adds a plugin's first entry publishes the draft it pins and posts its card. For hov 0.1.7 (#563) the first go came before the operator had seen the final card lines, so the session turned auto-merge off, showed the final lines and waited for another. Do the same whenever the wording changes after a go.

**To hold a routine release back, act before its card lands.** The recipe's "Holding a release back" section has the steps, and their order matters: a queued auto-merge still merges a card whose draft has just been deleted. While a version is held, the bot releases nothing else for that plugin, because it waits for the held version's card. A fix that should replace the held version therefore needs an explicit bump (recipe, "Explicit versions and major releases"), and CI refuses that bump while the plugin has a note queued. With a note already queued, re-stage the held version and let the fix follow it.

**To review a range that is already merged:**

1. The review skill refuses a merged PR but still takes a base ref. Add a detached worktree at the release's tag, inside that repository's own worktrees directory, and run the skill there with `base:<previous release tag>`. Give every reviewer the absolute path of that worktree, because subagents start in the session's own directory. In this repository also tell it to review only `plugins/<name>/` and what those files call: tags cover the whole tree, and 603 of the 610 files that differ between papercut 0.1.25 and 0.1.26 are not papercut's.
2. A confirmed defect in a published version ships as the next patch: a fix PR with a note. A tag never moves.

**Confirm the announcement from the run's log, not its color.** A skipped announcement leaves the Release train run green. Look for `"status":"announced"` (recipe, "The chain", step 7).

## Why This Matters

Tag, draft, green workflow and published card each confirm the feeling of "done" without adding any evidence about the code. In September a person still had to publish, and that pause left time for a late review to find the placeholder text before members got it. Now the merge is the last pause there is.

## Related

- `docs/release/plugin-release-recipe.md` (the chain, the hold-back levers and the Highlights rules)
- `a-merged-plugin-fix-reaches-nobody-until-its-card-moves.md` (the other half: a merge with no note ships nothing)
- `automate-a-release-step-by-converging-on-observed-state-and-re-reading-before-publish.md` (how the card lands and the release publishes)
- `run-the-release-notes-checker-locally-and-verify-tagged-blobs-with-git-show.md` (check that a tag holds the fix)
- `CONCEPTS.md`: *Marketplace card*, *Tool Drop card*
- `docs/vets/2026-09-20-claude-plugin-eval-harness-vet.md` (the September incident)
