---
title: Driving Gemini 4 Ultra over raw CDP hits four silent traps: background-tab rAF freeze, wiped Quill ranges, open gem-popover overlays, and cross-account SPA tabs
date: 2026-12-15
category: integration-issues
module: deep-think-cdp
problem_type: integration_issue
component: development_workflow
symptoms:
  - "Gemini finishes streaming on the server (Stop response button disappears) while message-content stays 0 chars and .response-footer stays animated until the tab becomes visible"
  - "Setting editor.textContent = '' before document.execCommand('insertText') leaves the Quill editor empty (0 chars) and never enables the Send message button"
  - "Clicking button[aria-label='Send message'] on a populated editor fails to create a user-query turn after verifying the mode picker or probing /app then /u/1/app on the same tab"
  - "Legacy Gemini 3 selectors (button[aria-label='Tools'] -> 'Deep Think') fail immediately on signed-in Gemini 4 Ultra accounts"
root_cause: wrong_api
resolution_type: code_fix
severity: medium
framework_version: "Chrome/159.0.8154.59; @steipete/oracle 0.23.1; Node v24.22.3"
related_components: [deep-think, wsl-cdp-bridge, pro-gate]
tags: [cdp, gemini-4, chromium, request-animation-frame, hidden-tab, quill, angular, gem-popover, multi-account, wsl-cdp]
retire_when: "Gemini web retires its Quill/Angular gem-popover composer or provides an official subscription-backed programmatic API for Gemini 4 Ultra reasoning."
---

# Driving Gemini 4 Ultra over raw CDP hits four silent traps: background-tab rAF freeze, wiped Quill ranges, open gem-popover overlays, and cross-account SPA tabs

## Problem

When automating the signed-in Gemini web app (`gemini.google.com`) over Chrome DevTools Protocol (CDP) on the agent browser (`127.0.0.1:9223`), upstream Gemini 3 wrappers (`@steipete/oracle 0.23.1`) fail immediately, and a naive raw CDP driver hits four silent failure modes where DOM checks look healthy yet prompts either never submit or responses appear hung until timeout.

Each failure mode was isolated live on 2026-12-15 against Chrome `159.0.8154.59` while building `bin/deep_think_cdp.mjs` (issue `#1431`, PR `#1435`). The same traps apply to any CDP driver targeting Gemini web (including `pro-gate` and `wsl-cdp` workflows).

## Symptoms

1. **Legacy Gemini 3 selectors gone and `/app` signed out while `/u/1/app` is Ultra.**
   - `@steipete/oracle 0.23.1` (`geminiDeepThinkDomProvider.js:90`) navigates only to `https://gemini.google.com/app` (`/u/0/`) and looks for `button[aria-label="Tools"]` → `[role="menuitemcheckbox"]` matching `"deep think"`.
   - On a multi-account browser where `/u/0/` is signed out and the Ultra subscription lives at `/u/1/app`, `/app` renders the prompt box beside a `Sign in` button. Even on `/u/1/app` (`Ultra`), Google replaced the `Tools → Deep Think` menu with `button[aria-label*="Open mode picker"]` exposing `Auto`, `4 Hydrogen`, `4 Neon`, `4 Carbon`, and a nested `Thinking level` submenu (`Low`, `Medium`, `High`).
2. **Background-tab `requestAnimationFrame()` freeze hides a finished response.**
   - Opening the dedicated tab with `Target.createTarget({ url: "about:blank", background: true })` allowed prompt submission and server-side reasoning, but `message-content` stayed at `0` chars for `300s+` even after the `Stop response` button disappeared (`stopBtns: []`, `footerClass: "response-footer animated gap has-thoughts"`, `visibility: "hidden"`).
   - Calling `Page.bringToFront` on that exact tab caused the full answer to paint and `.response-footer.complete` to appear within `2s`.
3. **Clearing Quill via `editor.textContent = ""` breaks `execCommand("insertText")`.**
   - Clearing `rich-textarea .ql-editor` with `editor.textContent = ""` before `document.execCommand("insertText", false, prompt)` resulted in `editorLenBefore: 0` and no `Send message` button.
4. **Open `gem-popover` overlays and cross-account same-tab navigation swallow `Send message`.**
   - After reopening the mode picker to inspect `[role="menuitemradio"][aria-checked="true"]`, dispatching synthetic `document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }))` did not close Angular's `gem-popover` overlay. `button[aria-label="Send message"]` reported `disabled: false` and `inBtn: true`, yet clicking it left the 11.8 KiB prompt in the editor with `userQueries: 0`.
   - Even with `modeExpanded: "false"`, probing signed-out `/app` and then calling `Page.navigate` to `/u/1/app` on the same tab left Gemini's SPA in a state where `Send message` clicks failed to register a `user-query` turn within 10s, whereas a fresh tab opened directly at `/u/1/app` submitted the exact same 11.8 KiB prompt immediately (`edLenAfter: 0`, `userQueries: 1`, `modelResponses: 1`).

## What Didn't Work

- **Relying on `@steipete/oracle 0.23.1` CLI or its `createGeminiWebExecutor` export.** Both hit the Gemini 3 `Tools` selector error on live Dec 2026 Gemini Ultra, and `oracle-cli.js` also ran `resolveApiModel` on `gemini-3-deep-think` even under `--engine browser`.
- **Synthetic JS `Escape` or clicking `.cdk-overlay-backdrop` to close Gemini menus.** Gemini's mode picker uses `gem-popover` without a `.cdk-overlay-backdrop` node, and synthetic JS `KeyboardEvent` does not trigger Angular's overlay dismissal.
- **CDP `Input.dispatchMouseEvent` on a `visibility: "hidden"` background tab.** Trusted mouse clicks at the exact center of `Send message` were ignored while the tab was hidden, whereas DOM `btn.click()` submitted cleanly once menus were closed and the tab started fresh on `/u/1/app`.
- **Waiting out the response timeout on an unsubmitted turn.** Without a short post-click gate on `user-query` / `model-response` count growth, a swallowed `Send` waited the full `480s` response timeout before failing.

## Solution

Implemented in `bin/deep_think_cdp.mjs` and `bin/deep_think.py` (PR `#1435`, merged `5cb1e5a`):

1. **Probe multi-account `/u/N/app`, then open a fresh visible tab on the winning index.**
   - Probe `/app`, `/u/1/app`, `/u/2/app`, `/u/3/app` until a signed-in `Ultra` session is found (checking `a[href*="SignOutOptions"]`, absence of a visible `Sign in` button, and `\bultra\b` in the sidebar account footer without logging email PII).
   - If auto-discovery visited more than one index (`probeCount > 1`), close the probe tab and open a brand-new tab (`Target.createTarget({ url: "about:blank" })`) directly on `https://gemini.google.com/u/${chosen.index}/app`.
   - Always close the dedicated tab in `finally` and on `SIGINT`/`SIGTERM`.
2. **Avoid reopening the mode picker when the closed button's `aria-label` already confirms both selections.**
   - Selecting `4 Carbon` (or `4 Neon` / `4 Hydrogen`) and then `Thinking level` → `High` (`Medium` / `Low`) auto-closes the menu and updates `button[aria-label*="mode picker"]` to `"Open mode picker, currently Carbon High"`.
   - Only reopen to verify `aria-checked="true"` when the closed label omits the level (e.g., default `Low`), then dismiss with real CDP `Input.dispatchKeyEvent` (`Escape`) and verify `aria-expanded !== "true"`.
3. **Select Quill contents with a `Range` instead of wiping `textContent`, then fail fast on submit.**
   ```js
   editor.focus();
   const sel = window.getSelection();
   if (sel) {
     const range = document.createRange();
     range.selectNodeContents(editor);
     sel.removeAllRanges();
     sel.addRange(range);
   }
   document.execCommand("insertText", false, promptText);
   ```
   - Click only the exact visible, enabled `button[aria-label="Send message"]`, then assert within 10s that `user-query` or `model-response` count increased; fail immediately with DOM diagnostics (`edLen`, `modeExpanded`, alerts) if not.
4. **Keep the dedicated tab drawing during streaming.**
   - Open the dedicated tab visible (not `background: true`), and if `document.hidden && !stopVisible && !footerComplete` is ever observed while polling, call `Page.bringToFront` to wake `requestAnimationFrame()`.
   - Wait for `.response-footer.complete && !stopVisible && text.length > 0` before converting `message-content` DOM nodes to Markdown (without touching the system clipboard).

Verified live on 2026-12-15 (`bin/deep-think run --model carbon --thinking high` with an 11,115-byte inlined ADR): auto-discovered `account_index=1` (`Ultra`), verified `Code & complex work 4 Carbon` + `High Extra thorough` in Temporary Chat, completed unattended in `143.13s`, extracted 1,713 chars of clean Markdown, and closed its tab (`tabs_before=5`, `tabs_after=5`).

## Why This Works

- **Chromium `requestAnimationFrame()` throttling:** Hidden tabs (`PageVisibilityState::kHidden`) pause `requestAnimationFrame()`. Gemini's Angular streaming renderer paints buffered response text and flips `.response-footer` to `.complete` on animation frames, so a hidden tab stalls after the network stream completes until frames resume. (On a host whose Windows display has turned off, even a fronted tab becomes occluded; see `a-dark-windows-display-hides-every-wsl-cdp-tab-send-focus-emulation-on-each-cdp-session.md` for pairing with `Emulation.setFocusEmulationEnabled({ enabled: true })`.)
- **Quill's internal DOM contract:** `.ql-editor` expects at least one block container (`<p><br></p>`) to anchor selection. Setting `editor.textContent = ""` strips that block node, leaving no valid caret for `document.execCommand("insertText")`. Selecting `range.selectNodeContents(editor)` preserves Quill's block lifecycle and fires the input events Angular's form control listens to.
- **Fresh tab per account index:** Navigating a single tab from signed-out `/app` to `/u/1/app` leaves stale Angular/Quill event state across the account switch; a fresh target starts a clean SPA instance.

## Prevention

- Never launch a streaming-UI CDP driver in a `background: true` tab without a frame-wake path (`Target.createTarget` visible + `Page.bringToFront`, and `Emulation.setFocusEmulationEnabled({ enabled: true })` if running unattended while the Windows display may be off).
- Always assert turn registration (`user-query` / `model-response` count increase within ~10s) right after clicking `Send`, rather than waiting out a 5–15 minute response timeout on a silent no-op click.
- Never wipe a `contenteditable` / Quill editor with `textContent = ""` before `execCommand("insertText")`; use `Range.selectNodeContents`.
- When probing Google multi-account `/u/N/` URLs, open a fresh tab on the winning index before interacting with the composer.
- Always pair UI mode selection with independent readback verification (`aria-label` + `aria-checked="true"`) and fail closed (exit `4` blocked / exit `6` failed) on mismatch rather than accepting a silently downgraded model or tier.

## Related Issues

- hov-stack#1431 and PR #1435: native Gemini 4 Ultra CDP driver (`bin/deep_think_cdp.mjs`) and fail-closed verifier (`bin/deep_think.py`).
- hov-stack#1402 and PR #1403: initial `bin/deep-think` CLI and Colab streaming compute-plane ADR.
- hov-stack#1439: follow-up surfaced by Gemini 4 Carbon's adversarial ADR review (`compute-pool sweep --apply` reconciling expired `pending` Colab leases by `notebook_hash`).
- `docs/solutions/integration-issues/a-dark-windows-display-hides-every-wsl-cdp-tab-send-focus-emulation-on-each-cdp-session.md`: the Windows display-off occlusion counterpart for `requestAnimationFrame()` stalls on the same `wsl-cdp` browser.
- `docs/decisions/2026-12-14-colab-streaming-compute-plane.md`: full architectural record and live benchmark measurements for the Google AI Ultra compute-plane workstream.
