---
title: Integrating Gemini 4 Carbon (High) into pro-gate over direct CDP hits five silent integration traps
date: 2026-12-15
category: integration-issues
module: pro-gate
problem_type: integration_issue
component: development_workflow
symptoms:
  - "Fresh /u/N/app tabs keep Carbon selected but silently reset Thinking level to Low (mode picker aria-label reads 'currently Carbon' instead of 'currently Carbon High')"
  - "pro-gate --organize --finalize exits with reason=result-mismatch on live Gemini responses because <response-element class='no-md'> and <sources-carousel-inline> inject newlines and attachment chip names into innerText"
  - "DOM.setFileInputFiles fails on WSL-bridged Windows Chrome (:9223) when passed a Linux /tmp path instead of a Windows UNC path"
  - "Long Gemini chat histories push 'Usage limits' past fixed 4,000-char head slices of <main>.innerText, and repeated 'Current usage' text in footer copy misleads naive lastIndexOf slicing"
  - "The word 'Gemini' substring-matches ChatGPT's unbounded 'mini|nano|instant' weak-model denylist regex"
  - "Under PRO_GATE_MAX_CONCURRENCY > 1, a background Gemini tab whose Stop button disappears can remain unpainted (contentLen=0) until Page.bringToFront flushes Angular's rAF loop"
root_cause: wrong_api
resolution_type: code_fix
severity: medium
framework_version: "boq_gemini-web-uiserver_20261214.04_p0; Chrome 151/159; Node v24.22.3; pro-gate 0.67.0"
related_components: [pro-gate, deep-think, wsl-cdp-bridge]
tags: [cdp, gemini-4, pro-gate, wslpath, thinking-level, citation-chips, weak-model-regex, multi-account, hidden-tab-raf]
retire_when: "Gemini web retires its Angular mode-picker/citation-chip DOM or exposes a subscription-backed programmatic API for Gemini 4 Carbon High."
---

# Integrating Gemini 4 Carbon (High) into `pro-gate` over direct CDP hits five silent integration traps

## Problem

When OpenAI unified ChatGPT Pro and Codex usage pools on combined Chat+Work accounts, `pro-gate` added a direct Node 24 CDP provider (`plugins/pro-gate/bin/gemini-cdp.mjs`, PRs `#1420`, `#1434`, `#1455`) targeting Google AI Ultra's separate `gemini.google.com` web pool (`Gemini 4 Carbon` at `High` thinking).

Because Ultra accounts speak Google's WebChannel protobuf `processSession` backend (not legacy `StreamGenerate`), cookie-only HTTP clients do not work and CDP DOM automation is required. Beyond the four core Gemini 4 CDP DOM traps already documented in [`gemini-4-ultra-cdp-dom-traps-hidden-tab-raf-quill-selection-popover-and-multi-account-spa.md`](./gemini-4-ultra-cdp-dom-traps-hidden-tab-raf-quill-selection-popover-and-multi-account-spa.md), wiring `gemini.google.com` into `pro-gate`'s strict fail-closed provenance, upload, usage-preflight, and finalization pipeline exposed six additional production traps.

## Traps and Fixes

### 1. Model persists across tabs, but Thinking Level resets to `Low`
- **Symptom:** After selecting `4 Carbon` + `Thinking level → High` once, every fresh `/u/<N>/app` tab still shows `Carbon` checked, but silently resets Thinking Level to `Low`. The picker button's `aria-label` is `"Open mode picker, currently Carbon"` (Low) vs `"Open mode picker, currently Carbon High"` (High).
- **Fix:** `selectModelAndThinking()` in `plugins/pro-gate/bin/gemini-cdp.mjs` always opens `[data-test-id="gem-mode-menu"]`, explicitly re-selects the `Thinking level` submenu option, and **fails closed before clicking Send** (`promptSubmitted: false`) unless `expectedPickerAriaMatches()` confirms the exact requested `(model, thinking)` pair on the live picker button `aria-label`.

### 2. Citation chips and footnotes break `renderedReviewKey` finalizer parity
- **Symptom:** Live Gemini reviews passed capture and nonce verification, yet `cdp-salvage.mjs --organize --finalize` rejected them with `reason=result-mismatch` and left the tab open.
- **Cause:** Inside `<message-content .markdown-main-panel>`, Gemini injects `<response-element class="no-md"><source-footnote>` (whose layout forces a `\n` before punctuation in `.innerText`) and `<sources-carousel-inline><source-inline-chip><button>lib.diff</button>` (which injects the uploaded diff filename into `.innerText`). `EXTRACT_MARKDOWN_EXPR` skipped `<button>`, while `readReviewText()` read raw `.innerText`, causing the two sides of `renderedReviewKey` to diverge.
- **Fix:** Both `EXTRACT_MARKDOWN_EXPR` (`bin/gemini-cdp.mjs`) and the Gemini branch of `readReviewText()` (`bin/cdp-organizer-expressions.mjs`) walk DOM nodes skipping `SOURCES-CAROUSEL-INLINE`, `SOURCE-INLINE-CHIP`, `SOURCE-FOOTNOTE`, `RESPONSE-ELEMENT.no-md`, and `.hide-from-message-actions`. Live `--organize --finalize` now closes Gemini tabs with `close=closed reason=ok`.

### 3. WSL-bridged Windows Chrome requires `wslpath -w` for `DOM.setFileInputFiles`
- **Symptom:** `DOM.setFileInputFiles({ files: ['/tmp/.../pr.diff'] })` succeeds on Linux Xvfb `oracle-chrome` (`:9222`), where `/json/version` reports POSIX paths, but fails against Windows Chrome/Brave over `wsl-cdp` (`:9223`), where `/json/version` reports `"File-Path-Style": "windows"`.
- **Fix:** `toBrowserFilePath()` in `bin/gemini-cdp.mjs` checks `ver.value['File-Path-Style'] === 'windows'` on Linux and translates each absolute path through `wslpath -w` before calling `DOM.setFileInputFiles` on the `.diff`/code `<input type="file" class="hidden-file-input">` (not the sibling `image/*,video/*` file input). Preview confirmation counts only visible, non-nested composer chips outside `user-query`/`model-response`/`message-content` and scans spinners across both composer area and chips.

### 4. Long sidebar history truncates `/u/<N>/usage` pre-flight counters
- **Symptom:** On `/u/1/usage`, Gemini renders the full chat-history sidebar inside `<main>` before `"Usage limits"`. On an active account, `"Usage limits"` started at offset `2914`, so a fixed `.slice(0, 4000)` silently loses `"Current usage"` and `"Weekly limit"` as history grows. Conversely, naive `Math.max(lastIndexOf('Usage limits'), lastIndexOf('Current usage'))` jumps past the meters when explanatory footer copy repeats `"Current usage"`.
- **Fix:** `extractUsageWindow()` (shared between unit tests and the browser `Runtime.evaluate`) slices the trailing `12,000` chars of `<main>`, anchors on the earliest `'Usage limits'` / `'Current usage'` inside that tail with a 500-char leading buffer, and keeps `signedOut` scanning full `document.body.innerText` so header `"Sign in"` buttons outside `<main>` are never missed.

### 5. `"Gemini"` trips ChatGPT's unbounded `mini` weak-model denylist
- **Symptom:** `pg_derive_model_warn 'Gemini 4 Carbon (High)' 'selected'` falsely emitted `"matches the weak-model denylist; not the top Pro tier"` because `Ge` + **`mini`** matched `mini|nano|instant`.
- **Fix:** Under `PRO_GATE_PROVIDER=gemini`, `lib/pro-gate-lib.sh` uses POSIX ERE non-alphanumeric boundaries (`(^|[^[:alnum:]])(mini|nano|instant|flash-lite|hydrogen|auto|low)([^[:alnum:]]|$)`) compatible with both GNU and BSD `grep -E`.

### 6. Concurrent hidden-tab `rAF` freeze under `PRO_GATE_MAX_CONCURRENCY > 1`
- **Symptom:** When a second concurrent review tab steals foreground focus, Angular throttles `requestAnimationFrame` in the hidden first tab so `Stop response` disappears while `message-content` remains empty (`0` chars) until foregrounded (see Trap #2 in the sibling `deep-think-cdp` note).
- **Fix:** `waitForCommitAndResponse()` in `bin/gemini-cdp.mjs` reads `document.visibilityState === 'hidden'` on each poll and calls a rate-limited (15s) `Page.bringToFront` once a committed tab is hidden, idle (`!pending && !stopBtn`), and still unpainted.

## Verification

- Live end-to-end `oracle-review.sh --diff` runs verified on both Windows `wsl-cdp` (`:9223`, `File-Path-Style: windows`) and production Linux Xvfb `oracle-chrome` (`:9222`, `authuser=1`), including fail-closed `Gemini 4 Carbon (High)` verification, direct diff upload, exact run-marker echo, and automatic `--organize --finalize` tab close (`close=closed reason=ok`).
- Regression coverage for every trap above lives in `plugins/pro-gate/tests/gemini-cdp.test.mjs` (`12/12` tests) alongside full `plugins/pro-gate/tests/ci.sh` and Docker `bash:3.2` validation.
