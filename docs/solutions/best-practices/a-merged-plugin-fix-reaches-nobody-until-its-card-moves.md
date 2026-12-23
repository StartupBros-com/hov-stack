---
title: "A merged plugin fix reaches nobody until its marketplace card moves"
date: "2026-11-15"
last_updated: "2026-12-22"
category: best-practices
module: plugin-release-delivery
problem_type: best_practice
component: development_workflow
severity: high
resolution_type: workflow_improvement
applies_when:
  - "Reporting a plugin fix as done or live, or closing the issue it fixes"
  - "Choosing the title of a pull request that changes files a plugin ships"
  - "A plugin's queued release does not appear, or the versions job of Repin reconcile fails"
  - "Someone asks whether a plugin fix has reached them"
symptoms:
  - "CI and the checkout activation receipt are green while a marketplace install of the plugin still has the old files"
  - "The versions job prints `cannot allocate release: backfill missing notes`"
  - "The delivery report lists shipped files `outside a bump`"
tags: [plugin-release, marketplace-pin, release-notes, delivery-verification, merged-not-released]
related_components:
  - hov-marketplace-repin-reconcile
  - plugin-delivery-report
---

# A merged plugin fix reaches nobody until its marketplace card moves

## Context

#612 fixed unchecked `mktemp` lines, including in files that four plugins ship. CI passed, the new guard passed, the closeout printed `activation: checkout current`, and #443 was closed. Nobody who installs those plugins had the fix: each marketplace card still pinned a commit from before #612, and nothing had asked for a release.

One PR had two delivery routes. Repo scripts and hooks go live on a host when its checkout updates. Plugin files reach an install only when the card moves to a release that holds them. The receipt was true and covered half the diff.

It was a pattern, not a slip. From 2026-11-17 to 2026-12-18, 39 of the 115 `feat`, `fix` and `perf` changes to shipped plugin files merged without a version bump, counting a commit once for each plugin it touches. Those 39 took a median of 26 hours to reach a card, and the longest took almost nine days. (Measured from each change's commit on main to the first commit on main whose card pinned a commit containing it.)

Two changes closed most of the gap. Since #1586 a bot picks the version after the merge, from a note in the feature PR. Since #1629 plugin CI fails a PR that changes shipped files and adds no note. The 17 such changes from #1586 to 2026-12-22 all carried a note and reached a card in a median of 48 minutes, 2.7 hours at the longest.

## Guidance

**For a routine release, add a note, not a version.** `docs/release/plugin-release-recipe.md`, "Prepare a routine bump", has the format. The bot opens and lands the version PR and the card PR. A major release and a new plugin's first release still take a version by hand, as the recipe describes.

**The title decides whether CI asks.** The check skips PRs titled `chore`, `refactor`, `test`, `ci`, `build` or `style` (`SILENT` in `tools/hov-guard/allocate_release.py`). Under one of those titles a shipped file can still change with no release coming, and it waits for the plugin's next one. That is right for a licence file or a lockfile. When whoever uses the plugin would notice the change, title it `fix` or `feat` and write the note.

**Say "merged, not released" until the card moves.** The closeout (`scripts/wt-done.sh`) prints the delivery report for the merge it closes. To ask later:

```bash
git fetch origin main
python3 -IB scripts/plugin-delivery-report.py --change MERGE_SHA
```

- `pin includes <sha>`: released.
- `pin excludes <sha>` with `VERSION bump <sha> pending pin`: a release is under way. It carries your change only if `git merge-base --is-ancestor MERGE_SHA BUMP_SHA` exits 0.
- `pin excludes <sha>` with `file(s) outside a bump`: no release has picked the change up yet. Run the report with `--plugin NAME` instead of `--change` to list the commits and any `Missing release note:` line. With a note queued and none missing, the bot releases it once the plugin's previous version is pinned and published. With no note queued, nothing is coming until someone adds one.

A moved card is still not an install. A marketplace install gets the files when that machine updates its plugins, which happens by itself only where auto-update is on for this marketplace (`README.md` says how). A host that runs a plugin from a checkout gets them when the checkout updates.

**One change without a note blocks every later release of that plugin.** The bot refuses to fold the queue while an earlier `feat`, `fix` or `perf` on shipped files has no note. On the night #1586 went live its first runs failed this way over changes merged before the check existed, #1564 among them. The `versions` job of Repin reconcile names each file to add:

```text
hov-stack: cannot allocate release: backfill missing notes: plugins/hov-stack/docs/release-notes/pending/3a10e7c4fa02ae022cb3df5205a9346ad5ecad34.patch.md, ...
```

Add those notes in one PR, as #1600 did.

## Why This Matters

- It is silent. CI, the guards and the checkout receipt are each right about what they check, and none of the three says whether the card has moved.
- Closing the issue removes the prompt. Once #443 was closed, nothing was left to ask for a release.
- The author's machine hides it, because tests run against the checkout, where the fix is.

## Related

- `docs/release/plugin-release-recipe.md` (the note format, the chain and the delivery report)
- `merging-a-plugin-version-bump-is-the-ship-moment.md` (the other half: what a merge with a note sets off)
- `CONCEPTS.md`: *Marketplace card*, *Activation receipt*
- `diagnose-against-installed-versions-not-plugin-caches.md` (judge a plugin by what is installed)
- #443, #612 (the instance); #1586, #1629 (the fix)
