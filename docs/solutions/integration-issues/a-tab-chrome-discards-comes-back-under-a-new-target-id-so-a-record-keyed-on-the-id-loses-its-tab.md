---
title: A tab Chrome discards comes back under a new DevTools target id, so a record keyed on the id loses its tab
date: 2026-12-06
category: integration-issues
module: wsl-cdp-tab-records
problem_type: integration_issue
component: development_workflow
symptoms:
  - "Tabs pile up in the agent browser with no wsl-cdp record, so no idle rule closes them (12 of 26 open tabs on 2026-12-05)"
  - "chrome://discards shows exactly those tabs as hidden and unloaded, discard count 1"
  - Each one shows the address and title of a tab a record named, under an id no record names
  - The record for the old id was dropped by the next sweep as a closed tab's
root_cause: wrong_api
resolution_type: code_fix
severity: high
related_components: [wsl-cdp-sweep, pro-gate-cdp-salvage]
tags: [wsl-cdp, cdp, chromium, tab-discard, target-id, devtools, tab-records, ownership, memory-pressure]
retire_when: "Chrome keeps a tab's DevTools target id across a discard. Check by discarding a background tab from chrome://discards and comparing its id in /json/list before and after."
---

# A tab Chrome discards comes back under a new DevTools target id, so a record keyed on the id loses its tab

## Problem

wsl-cdp records which agent session opened each tab, keyed on the tab's DevTools target id (the `id` in `/json/list`), and its idle sweep closes recorded tabs that are safe to close. It assumed a target id lasts as long as the tab. It does not. When Chrome discards a background tab to save memory, the tab stays in the tab strip but is listed under a new target id. The record lost its tab and the tab lost its owner, so no rule ever closed it. Under memory pressure this feeds itself: more pressure, more discards, more tabs nothing closes.

## Symptoms

- On 2026-12-05, 12 of the 26 tabs in the agent browser had no wsl-cdp record, during a pile-up that ended with the machine locking up.
- `chrome://discards`, opened in a tab of its own and read by an eval that walks its shadow roots, showed exactly those 12 as hidden and unloaded with a discard count of 1. No other tab had been discarded.
- Each showed the address and title of a tab that a record had named, under an id no record named.
- The sweep had dropped those records as closed tabs' records: in `sweepPlan` (`plugins/wsl-cdp/wsl-cdp-tabs.mjs`), a record whose id is missing from the page list goes to `drop`.
- A discarded tab does not answer. A DevTools connection to it does not open within a few seconds, or a `Runtime.evaluate` in it times out. `probePages` in `plugins/wsl-cdp/wsl-cdp-drive.mjs` calls that answer "silent". Measured on Chrome on Windows, 2026-12-05.

## What Didn't Work

The first version of the relink, in PR #1143 before its review, had two flaws. The PR's one review round, a ChatGPT Pro review through pro-gate, flagged both at P1, as the PR's fix commit records.

1. **It counted only the candidates the store owned.** It took a missing record's tab as found when exactly one *recorded* page at that address had gone. But a person's own tab on the same address, discarded at the same moment, has no record and comes back just as silent. It could have been taken for the record's tab, and then a sweep could close or save a page no agent opened. The fix counts every page from the last look that is gone at that address, recorded or not, and moves the record only when that count is 1 (`gone` in `relinkGroups`). For the same reason, the look is written after the sweep's own closes and leaves out the pages that sweep closed, so they are not counted as gone at their address next time.
2. **It trusted a permission earned in the past.** A relinked tab that does not answer is taken to be still discarded. The idle save then closes it with only a note of its address, since nothing of the page is in memory to read. The first version gave that permission to any tab that had *ever* been relinked. So a tab a person had brought back and used, which then went silent for another reason (a page blocked on a dialog does this), would have been closed with its content unsaved. The fix re-tests the condition at the close. `stillDiscarded(rec)` holds only while the record has not been used since its relink. The save (`saveTab` in `wsl-cdp-drive.mjs`) and tab reuse (`pickReuse` in `wsl-cdp-tabs.mjs`) both use it.

A full attach to a discarded tab was avoided as a check, on the untested assumption that it may load the page again, which would empty a ChatGPT temporary chat. So the probe only waits briefly for a connection and evaluates the constant `1`, nothing from the page.

## Solution

Each sweep follows discarded tabs before it plans anything (`relinkDiscarded` in `plugins/wsl-cdp/wsl-cdp-drive.mjs`):

1. Each sweep writes a *look*: the id and address of every page it saw (`STORE.writeLook`), which the next sweep reads back (`STORE.look()`).
2. At the next sweep, `relinkGroups` pairs each missing record with the new, unrecorded pages that were not in the last look and that show the address the record's tab showed in it. A group goes on only when that record is the only missing one there, exactly one page from the look is gone at that address, and there is at least one candidate:

   ```js
   .filter((g) => g.from.length === 1 && gone.get(g.url) === 1 && g.to.length > 0)
   ```

3. `relinkDiscarded` probes every candidate at once. It moves the record only when exactly one candidate is silent and none failed to answer.
   - No silent candidate means the recorded tab was closed, and the pages there are live ones someone opened.
   - Two silent candidates means nothing says which was the recorded one.
   - A group the probe could not settle keeps its record and its entry in the look, so the next sweep asks again.
4. The move carries the record's markers and last use (`STORE.relink`) and writes a `relinked` line to `tabs.log`.

Before closing a relinked tab, the sweep asks again whether the discard still holds:

```js
export function stillDiscarded(rec) {
  return Boolean(rec && rec.relinked) && rec.relinked.at >= rec.used;
}
```

## Why This Works

Chrome keeps a discarded tab's address and title. So the address, plus being new since the last look, narrows the candidates, and silence picks out the discarded one, because a live page answers. The relink needs exactly one gone page and exactly one silent candidate, so an ambiguous case leaves the record alone. That costs at worst one tab the sweep does not reach, never a wrong close. And because `stillDiscarded` is tested again at the close, the permission to close without saving lasts only as long as the fact it rests on.

## Prevention

- **Tests:** `plugins/wsl-cdp/tests/discard.test.mjs` holds the defect class:
  - "relink: a person's tab on the same address, gone at the same time, is never taken for the record's"
  - "relink: a tab the sweep closed itself is not counted as gone at its address"
  - "save: a tab followed from a discard and used since is kept when it goes silent, not closed with a note"
  - "relink: open does not reuse a tab the browser discarded since its last use"
- **Other code keyed on a target id has the same exposure.** pro-gate's `closeOwnedOrganizerTabs` (`plugins/pro-gate/bin/cdp-salvage.mjs`) finds the tab it may close by an authorized target id, and a discard in between leaves nothing at that id. Issue #319 tracks pro-gate's own tab leak.
- **Two rules from the review apply beyond tabs:**
  - A rule that hands something to a new owner must count every candidate, including ones the store does not own, and must decline unless the count is exactly one.
  - A permission for a destructive act that rests on something seen in the past must be tested again at the moment of the act.
- **Diagnosing a pile-up:** open `chrome://discards` in a tab of its own, and compare its hidden and unloaded rows with the tabs that have no record. Never judge a tab unsaved or unowned from its id alone.

Related: issue #1136 (the report), PR #1143 (wsl-cdp 0.7.0, the fix), [a dark Windows display hides every wsl-cdp tab](a-dark-windows-display-hides-every-wsl-cdp-tab-send-focus-emulation-on-each-cdp-session.md) (another case where Chrome's tab state is not what a CDP driver assumes).
