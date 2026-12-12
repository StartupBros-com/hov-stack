#!/usr/bin/env node
'use strict';
/**
 * PreCompact Hook: compaction preserve-list (summary steering)
 *
 * On exit 0, PreCompact stdout is appended to the compaction request as custom
 * compact instructions. That contract is NOT on the docs reference page (which
 * documents PreCompact as allow/block-only) — it comes from the 2.1.224
 * binary's own hook help text ("Exit code 0 - stdout appended as custom
 * compact instructions") and its aggregation path (hook stdout collects into
 * `newCustomInstructions`, consumed by the compactor). Behaviorally verified
 * 2026-08-11: a scratch-project PreCompact hook demanding a marker string put
 * XYZZY-MARKER-7734 into the compact summary verbatim, while a codename seeded
 * early in the same conversation (BLUE-GIRAFFE-17) was dropped by the default
 * summary — steering works, and unsteered compaction really does lose exactly
 * the kind of state this hook pins. If an upgrade breaks the contract, the
 * failure mode is a silently ignored instruction, not an error — re-run the
 * marker test after major CC bumps.
 *
 * consumer    — the compaction summarizer: hook stdout rides into the compact
 *               request; the summary is what the next window reads.
 * gate        — none by design (see NOT A GATE below); steering only.
 * defect      — OBSERVED 2026-08-11, the marker test above (a same-day
 *               constructed demo), then UPGRADED to production data the same
 *               day, which is what the compliance ledger existed to do.
 *               Method: score every compact summary in the SESSION transcripts
 *               (one glob level under projects/, i.e. the per-session .jsonl
 *               files themselves — NOT a recursive walk, which pulls in ~19k
 *               nested subagent/workflow transcripts and measures a different
 *               thing) and split at this hook's landing commit
 *               f268f93. Snapshot 2026-08-11T22:10Z: 726 UNSTEERED vs 183
 *               STEERED. State the glob and the snapshot time when requoting —
 *               the corpus grows while you measure, and an earlier n=159
 *               reading of this same split gave materially different numbers.
 *               The ledger cannot produce this itself: it only began logging
 *               after the hook shipped, so it has no unsteered baseline.
 *
 *               Wilson 95% CIs, two-proportion z, v1 regexes:
 *                 file_line       33.3% [30.0,36.8] -> 74.9% [68.1,80.6]
 *                                 +41.5pp  z=+10.18  SIGNIFICANT
 *                 verification_
 *                   ledger        86.9% [84.3,89.2] -> 87.4% [81.8,91.5]
 *                                  +0.5pp  z=+0.19   not significant
 *                 user_directive  42.1% [38.6,45.8] -> 38.8% [32.0,46.0]
 *                                  -3.4pp  z=-0.82   not significant
 *                 work_ref / branch_or_worktree / next_action: 94-99% BEFORE
 *                   any steering — saturated, cannot move.
 *
 *               ONE line is doing all the measurable work: item 4 (file paths
 *               and file:line refs). Nothing else clears noise.
 *
 *               Two earlier claims from this same investigation were WRONG and
 *               are recorded so they are not requoted: a +52.8pp file_line
 *               delta (small-n; it settled to +41.5pp) and a +12.5pp
 *               verification_ledger gain (it evaporated to +0.5pp, n.s., once
 *               more steered data landed). Small-n compaction readings drift
 *               hard — wait for n in the hundreds.
 *
 *               file_line survives every control available:
 *                 CC version constant (2.1.224 only)  41.1% -> 86.2%  +45.1pp
 *                 same projects only                  50.0% -> 86.2%  +36.2pp
 *                 (both at the n=159 snapshot; direction, not magnitude)
 *                 also significant in the subagent-inclusive population
 *                   (28.7% -> 61.9%, +33.2pp, z=+10.39)
 *               The length confound was tested and REFUTED in the OPPOSITE
 *               direction: among unsteered summaries the LONGER half scores
 *               LOWER (25.6% vs 41.0%), and unsteered summaries inside the
 *               steered length range still sit at 32.9%. Steered summaries are
 *               ~2x longer, so length works AGAINST this result.
 *               TWO remaining weaknesses, both found by the inward vet and both
 *               real. Neither kills the effect; both cap how hard to lean on it.
 *               (a) Same-week ramp. The 33.3% baseline is a 50-day average, but
 *                   the sessions that straddle the cutoff were ALREADY running
 *                   at 46.3% (n=136) in the hours before the hook landed, and
 *                   08-11 pre-cutoff at 58.0% (n=50) — this PR's own development
 *                   was an unusually file-line-dense stretch. Net of that, the
 *                   honest marginal lift is roughly +28 to +40pp, not +41.5pp.
 *                   Within-session evidence still favours the hook (5 of 6
 *                   short-gap straddling sessions jump across the cutoff, e.g.
 *                   14%->73%, 20%->100%).
 *               (b) Task mix dominates the pooled rate. file_line measures the
 *                   WORK as much as the hook: 59 non-repo batch sessions
 *                   compacting inside one hour on 2026-08-11 dropped it to 1.7%
 *                   with the deployed hook unchanged and parsing fine. Per
 *                   project WITHIN the fully-steered set it ranges 16.7%-100%.
 *                   Never read the pooled number without bucketing by project —
 *                   the v2 ledger now records cwd so that is possible.
 *               Day-to-day volatility is the smaller cousin of (b): two pre-hook
 *               days hit 75.0% (n=24) and 81.2% (n=16) unsteered, though all
 *               pre-hook days with n>=15 pool to 33.5%.
 *
 *               OPEN, for the operator, NOT actioned here: items 1, 3 and 5
 *               have no measurable effect (saturated or n.s.) while competing
 *               for the summarizer's attention — candidates for deletion under
 *               this hook's own add-only-on-evidence bar, read in reverse.
 *               Item 2 shows no gain in session transcripts. Left intact
 *               deliberately: deleting preserve lines is a behaviour change,
 *               and "no measured gain" is not "no value" for a category whose
 *               loss is rare but expensive.
 *
 *               FORECLOSED, so nobody re-proposes it: this hook cannot be made
 *               to write a memory note (or call any tool) at compaction time.
 *               The compaction request is built with an unconditional tool-use
 *               denial — the 2.1.224 bundle wires a canUseTool that
 *               returns {behavior:"deny", message:"Tool use is not allowed
 *               during compaction", reason:"compaction agent should only
 *               produce text summary"}, and the reactive path adds a "Do NOT
 *               call any tools" reminder. It is a maxTurns:1 single-shot text
 *               call. Scope that claim narrowly, though: it rules out a write
 *               INSIDE the compaction call only. It does NOT make compaction
 *               content harmless — a crafted summary read by the NEXT,
 *               fully-tooled turn is exactly the consent bug this seam's
 *               memory-dream fix patches.
 * delete-when — the contract dies in a CC upgrade (doctor check 24 WARNs) and
 *               the ledger shows no category losses without steering; or CC
 *               ships documented compaction-instruction config (upstream
 *               anthropics/claude-code#55905).
 * verified-at — 2.1.346 (re-run the marker test and bump this stamp when
 *               doctor check 24 flags a version change). 2.1.346 (2026-12-11):
 *               live in a scratch git repo with this hook + lib/compact-anchors.js
 *               registered through the launcher, a `claude -p` turn then `/compact`;
 *               the real compact-summary record carried forward all 7 checks
 *               (git branch anchor, dirty file, marker, user constraint, issue ref,
 *               transcript recovery pointer, and Item 6 heading). Both contract
 *               and deny strings remain in the binary. 2.1.332 (2026-11-30):
 *               live in a scratch project with this hook registered through
 *               the launcher, a `claude -p` turn then `/compact`; the last
 *               line this hook printed (the outside-read line as it stood
 *               that day, before its closing sentence was reworded) reached
 *               the compact-summary record word for word, and the next turn
 *               opened the file it names. The deny message is still in the
 *               binary. 2.1.328 (2026-11-19):
 *               marker test re-run live in a scratch project, `claude -p` turn
 *               then `/compact`; XYZZY-MARKER-7734 appeared twice in the
 *               compact-summary record, which itself carries version 2.1.328.
 *               The contract string and both deny strings are in the binary.
 *               2.1.322: marker test
 *               re-run live (XYZZY-MARKER-7734 reached the compact-summary record
 *               itself, not just the hook's echoed output); the hook-help string
 *               and the deny message/reason strings are still in the binary.
 *               2.1.321 passed the same test. The deny wiring itself is not
 *               re-derived from the bundle.
 *
 * WHY: compaction is the one place session state is rewritten by a model with
 * no standing guidance from this harness. The summarizer guesses what matters;
 * this hook replaces the guess with the harness's actual priorities — work
 * tracking (PR/issue/branch), in-force user instructions, and the
 * verified-vs-unverified ledger that CLAUDE.md's response-shape rules depend
 * on after the summary replaces the transcript.
 *
 * NOT A GATE. Never exits 2: blocking a reactive compaction (one triggered by
 * a context-limit error already returned by the API) makes the request fail
 * outright, so a broken preserve-list must never be able to block compaction.
 * Any internal error exits 0 with empty stdout — silence, not interference.
 *
 * MANUAL COMPACTS WITH USER FOCUS STAY USER-OWNED: when trigger is "manual"
 * and the user passed their own instructions to /compact, this hook emits
 * nothing — appending a standing list alongside an explicit focus would dilute
 * the instruction the user just gave. Auto compacts and bare `/compact` get
 * the preserve-list.
 *
 * ONE MANUAL COMPACT IS NOT THE USER'S: the idle-compact mod
 * (mods/idle-compact) compacts through $.session.compact with its own
 * instructions, which arrives here as trigger "manual" with custom text, the
 * same shape as `/compact <focus>` (seen in a throwaway session, 2026-11-14).
 * Nobody chose a focus for that one, so it gets the preserve-list like an
 * auto compact. It is told apart by the opening words of the mod's
 * instructions (IDLE_COMPACT_OPENING); the test reads those words out of the
 * vendored source, so a re-vendor that rewords them fails there instead of
 * silently dropping the list.
 *
 * The list is deliberately short: these instructions ride inside the
 * compaction prompt, so every line competes with conversation content for the
 * summarizer's attention. Add a line only when its loss has actually hurt a
 * session (same evidence bar as a CLAUDE.md rule).
 *
 * ITEM 6 (2026-12-01; one sentence added 2026-12-03 after the first field
 * reading, below). Defect: a summary files the
 * session's own earlier rulings in one list with the user's instructions, and
 * each later window obeys them as orders. Evidence the loss hurt: three long
 * sessions on one host, each chasing a public scoreboard, held finished work
 * behind rules they had written for themselves; asked to sort every rule by
 * who set it, one dropped three of its own within the hour and sent a report
 * it had held about eight hours. Those sessions were told by hand, so that is
 * the case for sorting, not a measurement of this line.
 *   A caution about a destructive, irreversible or outward-facing step, or
 * about a secret, keeps its force whoever wrote it: without that sentence the
 * line would loosen those cautions on every host.
 *   A plan or choice the user approved goes under item 2 next to the
 * approving words. Without that clause, 3 of 3 throwaway sessions filed a
 * plan the user had approved with "go" under the heading as open to change;
 * with it, 3 of 3 filed the plan under item 2.
 *   Measure, declared before any summary was read: of main-session
 * compactions on a host after the line went live there (the list is not in
 * transcripts, so attribute by time), how many summaries carry
 * OWN_DECISIONS_HEADING. Counter-numbers: a quoted user instruction, a plan
 * the user approved, or an in-force caution, filed under it as open; and
 * summary length. It can show that summaries carry the list, not that
 * sessions then act differently (item 2 moved nothing measurable, above).
 * Remove the line if, over the first 50 such summaries, fewer than half carry
 * the heading or any files a user instruction or an approved plan under it.
 *   First reading, 2026-12-03 (one host, the two days after the line went
 * live): 100 of 101 summaries from 23 sessions carry the heading, against 0
 * of 230 in the two days before. The second half of the removal condition
 * tripped: of 44 summaries read in full, 6 list up to 7 items under the
 * heading that the user had instructed or approved, 4 of them choices
 * approved with a blanket "proceed with your recommendations"; in each the
 * user's words also stay under item 2. The operator chose to reword rather
 * than remove, so the sentence "Nothing the user instructed or approved goes
 * under the heading..." was added in response. It is untested. The removal
 * condition stands as written and its count restarts with the first summary
 * written after that sentence went live. Not shown by the first reading:
 * that sessions act differently (0 of 1,377 later replies speak of an
 * earlier decision as the session's own), or the line's effect on summary
 * length (the list itself has a median of about 2,200 characters).
 *   Resource-limit sentence (2026-12-05, asked for by the operator). Defect:
 * a limit on memory, cores, disk or time that a session set for itself, with
 * no measurement of the job behind it, rode the summary into later windows
 * and held work there. On one host, of 23 holds that named the limit's figure,
 * 10 had it in the last summary before the hold, about five of them under
 * this heading (a sorting heuristic, not a full read). The harm, seen apart
 * from compaction: a memory gate of 9 to 14 GB, set without measuring the job,
 * held for hours a job that then ran in 28 seconds at 971 MB. A limit drawn
 * from the machine's free space at the time is no measurement of the job.
 *   Measure, declared before any summary was read: of summaries written after
 * this sentence goes live, how many list a resource limit under the heading
 * with no figure measured from the job beside it. Counter-numbers: a resource
 * cap the user set, a project rule or a caution that goes missing from the
 * summary, and a measured limit dropped. This count shares its window with the
 * reword above, whose restarted count has not been read.
 *
 * MECHANICAL ANCHORS & CONSTRAINT PINNING: whenever the list is emitted for
 * a main-session compaction (never subagents), lib/compact-anchors.js extracts
 * a bounded, secret-filtered block directly from the live git workspace and
 * ground-truth session JSONL (branch/HEAD/dirty files, transcript byte pointer,
 * PR/issue refs, active edited/read files, recent verification checks, and
 * verbatim human user directives) and inserts it after PRESERVE_LIST so literal
 * state and user constraints do not decay across repeated compactions.
 *
 * OUTSIDE READ, OFF UNLESS A HOST TURNS IT ON: whenever the list is emitted,
 * lib/outside-read.js may also start one detached reader and add one line
 * telling the summary to open with a pointer to that reader's note. It does
 * nothing without the host's `outside-read.json`, and a compaction that stays
 * user-owned (above) or arrives unparseable starts no reader. That module's
 * header carries its own consumer, defect and delete-when.
 */

// Item 6's heading. The hook's words reach the summarizer only, so what the
// next window must be told rides in the heading the summary is asked to write.
const OWN_DECISIONS_HEADING =
  "Set by this session, not by the user. Open to change: re-check each against the user's goal before relying on it.";

const PRESERVE_LIST = `Preserve these in the summary, verbatim where present in the conversation:
1. Work tracking: repo, branch, worktree path, PR/issue numbers with their current review/CI state, and any uncommitted or unpushed work.
2. The user's explicit instructions, approvals, and constraints still in force — quoted, not paraphrased.
3. The verification ledger: claims verified (command run + observed outcome) vs claims still unverified. Never restate an unverified claim as fact.
4. Exact file paths and file:line references central to the task, and resolved locations (credentials, configs, endpoints) that were looked up.
5. The immediate next action that was planned or in progress when compaction hit.
6. Your own earlier decisions, limits and rulings, listed apart under the heading "${OWN_DECISIONS_HEADING}" Only two things go under item 2: the user's own words, and a plan or choice of yours the user approved, next to the words that approved it. Nothing the user instructed or approved goes under the heading, even when the approval was a blanket "proceed". A project rule or a tool's refusal is named as that; any other limit on the work (yours, a helper's, a reviewer's, an outside note's) goes here. A limit on resources (memory, cores, disk, time, money) goes here only beside the figure measured from the job itself that set it (its peak memory, its run time), never the machine's free space at the time; a limit with no such figure is dropped. A caution about a destructive, irreversible or outward-facing step, or about a secret, keeps its force whoever wrote it: mark it "caution, in force".`;

// How mods/idle-compact/hooks/register.ts opens the instructions it compacts
// with. A user who types this as a /compact focus gets the list too.
const IDLE_COMPACT_OPENING = 'This compaction ran automatically at ';

function main(raw) {
  let input = {};
  try {
    input = JSON.parse(raw);
  } catch {
    // Unparseable stdin: emit the list anyway — worst case it steers a
    // compaction we couldn't classify, which is strictly better than silence.
    process.stdout.write(PRESERVE_LIST + '\n');
    return;
  }
  const custom = typeof input.custom_instructions === 'string' ? input.custom_instructions.trim() : '';
  const usersFocus = custom !== '' && !custom.startsWith(IDLE_COMPACT_OPENING);
  if (input.trigger === 'manual' && usersFocus) return; // user's focus wins
  process.stdout.write(PRESERVE_LIST + '\n');
  const anchorsBlock = compactAnchorsBlock(input);
  if (anchorsBlock) process.stdout.write(anchorsBlock + '\n');
  const readLine = outsideReadLine(input);
  if (readLine) process.stdout.write(readLine + '\n');
}

// Mechanical anchors + verbatim user directives (lib/compact-anchors.js).
// Read-only, bounded, secret-filtered; skipped on subagent compactions. Any
// failure is silence, like every other failure in this hook.
function compactAnchorsBlock(input) {
  try {
    return require('../lib/compact-anchors').buildAnchorBlock(input, process.env);
  } catch {
    return '';
  }
}

// Empty unless the host turned outside reads on (lib/outside-read.js). Any
// failure there is silence, like every other failure in this hook.
function outsideReadLine(input) {
  try {
    return require('../lib/outside-read').begin(input, process.env);
  } catch {
    return '';
  }
}

if (require.main === module) {
  let buf = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (d) => (buf += d));
  process.stdin.on('end', () => {
    try {
      main(buf);
    } catch {
      // Never let this hook surface an error into a compaction.
    }
    process.exit(0);
  });
}

module.exports = { main, PRESERVE_LIST, OWN_DECISIONS_HEADING, IDLE_COMPACT_OPENING };
