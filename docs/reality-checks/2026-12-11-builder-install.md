# What a new hov-stack user actually gets

**11 December 2026 · [audited revision `fe9377f`](https://github.com/StartupBros-com/hov-stack/tree/fe9377ff941836b7234a631656525714050c362f) · [follow-ups and acceptance checks](https://github.com/StartupBros-com/hov-stack/issues/1274)**

**A fresh install worked in 31 seconds. The same success message on an existing setup did not mean the same thing.** The user kept their settings, as promised, but the stack’s Git guard and permission lists were only in a separate example file. That matters most for the [primary audience](../../STRATEGY.md): people replacing a setup they already use.

Fix what the installer tells those users first. In parallel, correct the broken Pro Gate installer link and the misleading description of what Token Eater can do. Neither requires finishing the optional agent integrations. None of the three is fixed by publishing the current checkout unchanged.

## Three ways to get the same all-clear

The [quick start](../../README.md#quick-start) asks users to try a guard and a default plugin. The useful test is whether they can do those things after `./setup --check` says “every step is in place.”

| Profile | Check | What the installed files and client actually showed |
| --- | --- | --- |
| Empty home, prerequisites already available | Exit 0 | The active seed had 282 allow, 72 ask and 70 deny entries. All four defaults were enabled. The installed hook accepted a status query and denied a simulated direct push to main. |
| Existing user settings with a dcg registration | Exit 0 | Setup preserved the user marker. Only `settings.hov-stack.json` carried the additional stack configuration. The adoption preview correctly refused a file that resembled no historical seed. |
| Fresh install, then one default deliberately disabled | Exit 0 | Claude Code and the guided detector both reported Memory Dream disabled. The installer still listed it as OK. |

The distinction is **linked, configured, enabled, then exercised**. `setup:2142–2218` can accept existing settings without checking the other advertised registrations. The closing tour at `setup:2545–2569` relies on the links. The plugin inventory at `setup:650–672` keeps versions but drops enablement. Respecting user choices is correct. Reporting choices as if they enabled the entire stack is not.

This was a public shallow clone in an isolated Linux/WSL home with Claude Code 2.1.346, Node 24.19.0, Git, jq and minisign already available. Setup took 27 of the 31 seconds, verified dcg 0.15.3, and linked 62 entries, 14 data commands and two helpers. Rerunning took four seconds; `--sync --no-pull` had nothing to merge. These are single observations, not a timing distribution. The guard received test inputs; no push or signed-in model turn was attempted. A fresh home is not a new computer. The [earlier Mac rehearsal](../plans/2026-10-20-feat-hovstack-restructure-plan.md) used a different revision.

## Vision checklist

The [strategy](../../STRATEGY.md), [README](../../README.md), [architecture decision](../decisions/2026-10-20-hovstack-architecture.md) and current plans define the promises. **WORKING** means the named operation ran, not that every surrounding feature works. **PARTIAL** identifies a specific missing step or counterexample. **UNPROVEN** means the evidence stops short of the outcome. The rows have different scopes and are not a percentage-complete score.

| # | Promise and source | Status | Evidence and coverage |
| --- | --- | --- | --- |
| 1 | Clone and install in about a minute (README 26–42) | WORKING | Real download, verification, four enabled defaults and repeat setup on the tested platform. Intel Mac support is separate (#407). |
| 2 | Refuse a direct main push in the seeded installation (README 62–75) | WORKING | Installed `hooks/bin/hov-hooks.js` dispatch returned a denial and the branch/PR alternative. The 11 pre-tool checks are not 11 separate command registrations. |
| 3 | Explain what is active without taking over existing settings (README 38–42) | PARTIAL | Two false all-clears above. New #1278; #1248 addresses a different ownership race during sync. |
| 4 | Keep tools current without disturbing unrelated choices (README 44–60) | PARTIAL | No-op sync worked. `setup:816–859` upgrades offered uv names before checking the source for a separate tag reinstall. Scope needs clarification, not an assumption of data loss. New #1287; #1248, #753. |
| 5 | Resolve versioned marketplace releases (strategy, plugin train) | WORKING | All 14 pins validated against release sources. Four actually installed. A Papercut release log confirmed an announcement, not receipt by a client. |
| 6 | Offer skills without requiring the checkout (restructure R21) | PARTIAL | The pack exists, but the README does not name the standalone install choice. Some skills expect external tools; three checkout-only skills assume the default config directory. #570 and new #1285. |
| 7 | Let builders choose and resume every applicable offer (README 40, 116) | PARTIAL | The detector returned nine absent code tools. Two questions of four cannot hold them. This is a contradiction in the instructions, not a measured omission by a model. New #1281. |
| 8 | Set up a matching Pro Gate runtime (README 100) | PARTIAL | The guide’s 0.66.1 installer returned HTTP 404. The monorepo release returned 200. The guide also checks less than the plugin does. New #1279. |
| 9 | Explain costs and repository effects before starting Token Eater (README 99) | PARTIAL | The guide describes only the manual draft path. The routed path can scout several repos, send source to xAI and open ready PRs. New #1280, distinct from #1175. |
| 10 | Capture failures and rank recurrence (README 89) | PARTIAL | Papercut wrote and read back a real failure payload. Storage caps and unattributed records limit “every” and “distinct sessions.” New #1286. |
| 11 | Improve memory with per-change approval (README 91) | UNPROVEN | 48 apply tests passed. No live consolidation or before/after recall measurement here. Keep the consent, concurrency and drafting work in #287, #288 and #289. |
| 12 | Check whether a UI has usable design rules (Design Rails plan) | PARTIAL | Released 0.14.2 returned success for zero apps in a Vue workspace. An unrelated `CLAUDE.md` plus a mention in `AGENTS.md` passed the TSX wiring row, not the whole TSX run. New #1282; #685 and #602 cover different defects. |
| 13 | Reproduce evaluation results (Skill Tuner README 132–165) | PARTIAL | The example invokes a different probe from the two displayed results. The installed config resolved 0 of 15 target paths and no doctrine file. Historical reports exist. New #1283. |
| 14 | Get optional tools working in the same session (README 94–116) | PARTIAL | Bridge health is not screenshot readiness; a sample render is not live capture. Product Video may need dependencies again after an update. #958, #1120 and new #1281, #1286, #1287. |
| 15 | Exchange mailbox data between local processes (December mailbox decision) | WORKING | 61 relay tests passed using local pipes and isolated databases, with synthetic failure peers. Real SSH and idle-client wakeup were not verified here. |
| 16 | Run the stack on both omp lanes (README 133–135, December plan) | PARTIAL | Launcher, hooks and memory exist. #1243 reports a guarded Google turn; the second lane and the full session lifecycle are not established by that result. #1240 and #1243 through #1247. |
| 17 | Carry the relevant configuration into other clients (README 3, 79) | UNPROVEN | agy sync and Codex localization tests passed. They do not prove a complete live session in each client. Full parity is not the promise. |
| 18 | Count successful user installs and upgrades (strategy 29–35) | NOT_STARTED | No member-install counter found. The strategy explicitly acknowledges this. New #1284. |
| 19 | Show that the setup benefits other builders (strategy 57–61) | UNPROVEN | Maintainer output documents use. It cannot establish adoption, time saved or outcomes for others. New #1284 tests a narrower first question: did an installation or upgrade actually work? |

## What shipped, versus what is in the checkout

`bash release/scripts/validate-marketplace.sh full` passed. `python3 scripts/plugin-delivery-report.py --ref fe9377f` flagged ten differences. Both results are correct: one checks the published references, the other compares files. Inspection of the changes against [.claude-plugin/marketplace.json](../../.claude-plugin/marketplace.json) gives this breakdown:

| Difference from the pin | Plugins at the audited revision |
| --- | --- |
| No difference reported | Papercut 0.1.24, Pro Gate 0.66.1, Product Video 0.4.0, hov 0.1.29 |
| License only | Skill Tuner 0.10.1, Design Rails 0.14.2, Harness Vet 0.3.4, Rent Check 0.3.2, Harness Optimizer 0.2.1 |
| Other changes | Sign It 0.6.3: license and comments. Token Eater 0.4.2: historical notes. Memory Dream 0.4.4: license and packaging dependency. |
| User-facing changes not at the pin | wsl-cdp 0.7.0 lacks the newer native path; the fallback remains. The hov-stack pack 0.3.12 lacks newer skill and data-command instructions. |

The [guided setup](../../plugins/hov-stack/skills/hov-setup/SKILL.md) and its offer list were identical at the pack pin and the audited revision. Fix the instructions **before** republishing. The [Pro Gate skill](../../plugins/pro-gate/skills/pro-gate/SKILL.md) already resolves the plugin version, contract ID, version and digest, and corpus digest. The [Token Eater skill](../../plugins/token-eater/skills/token-eater/SKILL.md) already distinguishes manual from routed work. Preview reaches scouting; merging depends on repository policy. No helper installer, paid review or worker was run to establish those differences.

## Would completing the old backlog deliver the promise?

**No.** Before this check there were 83 open issues and 222 closed. The tracker covered substantial implementation work, including update races, plugin defects, session search and omp. It did not require the checks below. For example, resolving the settings race would not change the result for a user who never adopted the seed. Fixing the review engine would not repair the URL that a new user visits before the engine starts.

The ten newly tracked gaps below had **no matching open acceptance criterion** (`NO_ISSUE`) at the start. Related work is noted in the checklist. The sizes describe the scope of the change, not elapsed time. Each linked issue includes its own tests, negative cases and limits.

| Priority | Gap and scope | What should change and how to tell |
| --- | --- | --- |
| P1 | [#1278 · installer status](https://github.com/StartupBros-com/hov-stack/issues/1278) · M | Share status facts between install, check and summary. Repeat all three profiles; identify missing capabilities without changing the user’s choices. |
| P1 | [#1279 · Pro Gate](https://github.com/StartupBros-com/hov-stack/issues/1279) · S | Use the exact released helper and the plugin’s own compatibility check. Reject a failed download and a same-version identity mismatch. |
| P1 | [#1280 · Token Eater](https://github.com/StartupBros-com/hov-stack/issues/1280) · S | Explain both routes before use. Distinguish a missing meter from a missing route without triggering spend or a PR. |
| P2 | [#1281 · guided choices](https://github.com/StartupBros-com/hov-stack/issues/1281) · M | Page through the actual 7/10/5 catalog by capacity. Resume an interrupted selection and check the promised action, not mere presence. |
| P2 | [#1282 · Design Rails](https://github.com/StartupBros-com/hov-stack/issues/1282) · M | Distinguish no coverage from success and check the instructions actually loaded. Repeat Vue, TSX and service-only controls at the new pin. |
| P2 | [#1283 · Skill Tuner](https://github.com/StartupBros-com/hov-stack/issues/1283) · M | Replay the named observations offline from an unrelated home. Label unavailable historical inputs; keep a fresh paid run separate. |
| P2 | [#1285 · skill pack](https://github.com/StartupBros-com/hov-stack/issues/1285) · M | Document the independent install and verify with no linked checkout. Exercise checkout helpers under a different config root. |
| P2 | [#1287 · upgrades](https://github.com/StartupBros-com/hov-stack/issues/1287) · M | Show which offered tools may move and which runtimes need another step. Check a manual uv install, preserved pins and a moved plugin cache. |
| P2 | [#1284 · adoption evidence](https://github.com/StartupBros-com/hov-stack/issues/1284) · M | Evaluate permitted aggregates first. If unavailable, distinguish a consenting user’s verified upgrade from a population estimate. No new telemetry by default. |
| P3 | [#1286 · claim accuracy](https://github.com/StartupBros-com/hov-stack/issues/1286) · S | Qualify Papercut counts, informational design checks, optional signing dates and measured versus judgment-only Rent Check findings. |

## What would change this verdict?

1. **Prove the first session.** Start the P1 items independently. Keep the existing safety and ownership rules. In the prepared and customized homes, compare the client inventory and installed behavior with each status row. Preserve the known-good setup as a positive control.
2. **Prove delivery.** Coordinate overlapping guide edits, release the changed pack, and test the installed version without a development override. Repeat after an upgrade. A new pin alone is insufficient. Record any account or platform step that was not exercised.
3. **Prove use separately.** Start the evidence investigation now. Repository traffic has no matched viewer-to-install denominator. Exclude automation, repeat fetches and maintainer tests. A verified non-maintainer first use and upgrade would be useful evidence, not an install-base estimate or proof of a productivity gain.
4. **Keep optional parity separate.** For [omp](../plans/2026-12-10-2356-feat-hov-stack-on-omp-plan.md), verify both providers, actual session plugin loading and Stop completion before relying on bounded jobs. Test roster visibility, a stable address across resume, restart, archive/search and handoff before workflow translation and a reversible default switch. Do not reopen the superseded bridge design.

The maintainer can retire #1274 once those ten outcomes have been verified or explicitly declined with reasons. Keep this dated baseline for comparison; use the issues, not this snapshot, for current status.

### Verification limits

Local checks included setup (127), layout (16), sync (22), upgrade (24), settings application (27), dcg installation (18), and hooks (1,808 passed, 9 skipped, 0 failed). README (35), skill pack (18), delivery report (23), guided detection (59), Design Rails posture (10), Skill Tuner (281), Memory Dream apply (48), Papercut installation smoke and the relay suite passed. The omp launcher/setup/extension suites passed (9/11/56), as did agy sync (63) and Codex localization (9). These are separate suites, not independent user trials. The installation runs above used the actual CLI; the repository setup tests use stand-ins.

This was not an exhaustive execution of every plugin or host. No live signing, browser capture, external account provisioning, full multi-client session, automatic upgrade on a member machine or measured improvement in a builder’s work was independently verified.
