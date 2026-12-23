---
title: "Headless fallback chains: sideRequests silent rewrites, stream-progress stall detection, and version-free pooled aliases"
date: 2026-12-22
category: integration-issues
module: outside-read-and-hov-advise
problem_type: integration_issue
component: development_workflow
symptoms:
  - "Tool-less headless calls (`claude -p --tools '' --model claude-bccf-route-gemini-neon`) silently execute on `claude-haiku-5-5` instead of Gemini because the adapter profile's `sideRequests.helperModel` rewrites tool-less requests"
  - "Short per-rung wall-clock timeouts (60–75 s) kill healthy `xhigh`/`high` runs mid-generation, double-spend tokens on fallback rungs, poison local cooldown files, and degrade note quality"
  - "Headless `claude -p --output-format json` without `--thinking-display summarized` buffers until EOF and triggers gateway `meaningful_progress_timeout` retries; setting `CLAUDE_CODE_MAX_RETRIES=20` in user settings amplifies hangs"
  - "Direct `Buffer` chunk decoding (`String(chunk)`) across `--output-format stream-json --include-partial-messages` corrupts multi-byte UTF-8 (`—`, `→`) into `\\uFFFD`, and flushing trailing `lineBuf` after `cleanup()` re-arms a leaked stall timer"
  - "Pinning Claude fallback rungs to single-account gateway profiles (`claude-bccf-route-cvp-opus`) or versioned slugs (`claude-fable-5-2`) bypasses pool failover and freezes models behind newer releases"
root_cause: logic_error
resolution_type: code_fix
severity: high
related_components:
  - hooks/lib/outside-read.js
  - bin/hov-advise
  - hooks/agy/agy-guard.js
  - hov-router
  - scriptc-native-hooks
tags:
  - outside-read
  - hov-advise
  - stream-json
  - stall-watchdog
  - side-requests
  - agy-isolation
  - pooled-aliases
  - scriptc
  - utf8-streaming
---

# Headless fallback chains: sideRequests silent rewrites, stream-progress stall detection, and version-free pooled aliases

## Problem

While replacing deprecated Claude Code `/advisor` (#1588–#1590) and building 100% OAuth cross-family fallback chains for passive compaction reads (`hooks/lib/outside-read.js`) and active mid-session consults (`bin/hov-advise`) (#1636, #1648), five interlocking traps surfaced across `hov-stack`, `hov-router`, `agy`, and ScriptC `v0.5.2`:

1. **Silent helper-model rewrite on adapter routes (`sideRequests`):** Gateway profiles backed by the Antigravity adapter (`claude-bccf-route-gemini-neon`) configure `sideRequests: { helperModel: "claude-haiku-5-5", agentModel: "claude-sonnet-5-6" }` (visible in `gateway-models.json` descriptions such as `helpers use claude-haiku-5-5`). Every tool-less `claude -p --tools ''` call sent to that route was silently served by `claude-haiku-5-5`, violating cross-family provenance without raising an error.
2. **Headless `agy` isolation gap:** Routing `hov-advise --lane neon` to the unmodified `agy` CLI with only `HOV_AGY_ADAPTER=1` and `--sandbox --mode plan` still left read-only tools (`read_file`, `grep_search`, `search_web`), `run_command`, and non-`hov` MCP servers allowed by `agy-guard.js` (including its `runParent` read-only fast path) and allowed attaching to a shared `agy server` outside the child environment and process group.
3. **Short per-rung wall-clock caps + local `cooldown.json` bloat:** Slicing a 300 s total budget into per-rung caps (`75 s / 75 s / 60 s / 90 s`) killed healthy slow runs mid-thinking — in 3,765 historical `outside-read` runs, 2.7% of healthy Astra runs exceeded 75 s and 5.7% of healthy Opus runs exceeded 75 s (15%+ exceeded 60 s) — wasting tokens on two providers, triggering 10-minute global blackouts in a duplicate `cooldown.json` cache (when `hov-router` already tracks pool/account health in memory and returns 503/429 in <200 ms), and degrading outputs to weaker rungs.
4. **Streaming pitfalls (`stream-json`, UTF-8 chunking, post-close timer leaks, and ScriptC):** Switching `claude -p` to `--output-format stream-json --verbose --include-partial-messages --thinking-display summarized` exposed three subtle implementation traps:
   - Decoding raw `Buffer` `'data'` chunks via `String(chunk)` corrupts multi-byte UTF-8 characters (`—`, `→`) split across pipe read boundaries.
   - Calling `processLine(lineBuf)` in `child.on('close')` *after* `cleanup()` re-arms `stallTimer` when a single-line output has no trailing newline, hanging the Node event loop until the stall timer expires.
   - Pushing objects with mixed `string | null` or `number | null` fields into arrays inside `outside-read.js` compiles cleanly in ScriptC `v0.5.2` and throws `TypeError` at runtime inside `PreCompact/compact-preserve.js` (where an outer `try/catch` silently disables outside reads).
5. **Single-account pins & hardcoded model versions:** Configuring `claude-bccf-route-cvp-opus` (`<account> only · no fallback`) pinned Opus to one account instead of the full Claude Max pool, and hardcoding `claude-fable-5-2` froze the Fable lane on one point release.

## Solution

Landed in `hov-stack` PRs #1641 (`#1636`) and #1651 (`#1648`) and companion `dotfiles` PRs #2734 (`#2732`) and #2740 (`#2739`):

1. **Refuse helper-redirecting/unverified Gemini gateway profiles; isolate headless `agy` with defense in depth:**
   - `bin/hov-advise` rejects `claude-bccf-route-gemini-*` over tool-less `claude` transport whenever `gateway-models.json` describes helper/adapter redirects (`helpers use ...`, `inference on agy-...`, `sideRequests`) **or** has no fresh catalog entry proving direct inference (fail closed, exit 5/3).
   - `--lane neon` invokes the unmodified `agy` CLI (`--model gemini-4-neon-xhigh --input-format stream-json --output-format stream-json --no-server --disable-slash-commands --sandbox --mode plan --effort xhigh --settings <lockdown>`), where `<lockdown>` enforces `toolPermission: "strict"`, `allowNonWorkspaceAccess: false`, `enableTerminalSandbox: true`, and `permissions.deny` across all seven CLI actions (`read_file(*)`, `write_file(*)`, `command(*)`, `mcp(*)`, `read_url(*)`, `execute_url(*)`, `unsandboxed(*)`).
   - `hooks/agy/agy-guard.js` and `hooks/agy/agy-guard.sh` deny **every** tool call unconditionally when `HOV_ADVISE_CHILD=1` (evaluated in `runParent` *before* the `isReadOnlyName` fast path and at the top of `evaluate()`). `bin/hov-advise` also rejects recursive `HOV_ADVISE_CHILD=1` (exit 2), infers `callerFamily: 'gemini'` + session ID from `ANTIGRAVITY_AGENT` / `ANTIGRAVITY_CONVERSATION_ID`, forbids nested headless `agy` inside an active `agy` session, fails closed on any tool-call stream event (`code 5` executed, `code 6` attempted/denied), and fails closed if `init.model` and `result.model` map to different families.
2. **Replace per-rung wall-clock cutoffs and `cooldown.json` with stream-progress stall detection:**
   - Both `hooks/lib/outside-read.js` (`callReader`) and `bin/hov-advise` (`callClaude`) pass `--output-format stream-json --verbose --include-partial-messages --thinking-display summarized` and force `CLAUDE_CODE_MAX_RETRIES=1` (preventing ambient `CLAUDE_CODE_MAX_RETRIES=20` retry storms while `hov-router` handles pool retries internally).
   - Deleted `cooldown.json`, `shouldCooldownFailure`, `rung_timeout_ms`, and per-rung `timeout_ms`. Each rung runs under a generous aggregate ceiling (`420 s` default) with a `180 s` stream-inactivity watchdog (`stall_timeout_ms`) that resets on meaningful progress (`non-empty thinking_delta`/`text_delta`, `content_block_start`, `message_delta`, `assistant`, `result` for Claude; `text_delta`/`thinking_delta`/`thought_delta`/`DONE` for `agy`) while explicitly ignoring keepalive `ping` frames, empty `thinking_delta`, startup `init`, and empty `RUNNING` heartbeats.
   - `parseClaudeOutput` extracts the final `type: "result"` envelope (staying backward-compatible with single-JSON test stubs while ignoring streaming-only `system`/`stream_event`/`assistant` frames) and reads `envelope.errors[]` when `is_error: true` omits `result`.
3. **UTF-8 chunk-safe decoding, leak-free timer lifecycle, and ScriptC safety:**
   - `bin/hov-advise` uses `node:string_decoder` (`StringDecoder('utf8')`) in `callClaude`, `callCodex`, and `callAgy`, flushing `.end()` on `'close'`.
   - `hooks/lib/outside-read.js` (compiled by ScriptC `v0.5.2`) never uses `setEncoding('utf8')` (`scriptc#5200`); it splits raw `Buffer` chunks on byte `0x0a` (which cannot occur inside a multi-byte UTF-8 sequence) using an O(N) cursor and decodes each complete line as UTF-8.
   - Both set `closed = true` inside `cleanup()`/`clearTimers()` and check `if (timedOut || closed) return;` inside `armStallTimer()` and both timer callbacks, clearing the sibling timer immediately when either fires.
   - `outside-read.js` keeps `PreCompact` `plan()` on a minimal `loadPlanConfig()` (`enabled` + `skip_path_contains`) and keeps every pushed rung strictly monomorphic (`{ model: string, effort: string }`).
4. **Use version-free pooled aliases (`opus`, `fable`) everywhere:**
   - `bin/hov-advise` (`buildOpusCandidate`, `buildFableCandidate`) and `outside-read.json` use bare `opus` and `fable` instead of single-account `claude-bccf-route-cvp-opus` or hardcoded `claude-fable-5-2`. Verified live on `hov-router`: `opus` resolves to `claude-opus-5-6` and `fable` resolves to `claude-fable-5-2`, automatically tracking future releases across the full Claude Max pool.

## Known Limitation

`hov-router`'s Codex provider (`packages/providers/src/providers/codex/provider.ts`) counts `response.reasoning_summary_text.delta` in telemetry but does not yet emit Anthropic `thinking_delta` SSE events during Codex reasoning (only `event: ping` until output starts). On Codex/Astra routes, the `180 s` stall watchdog therefore acts as a generous TTFT ceiling (covering >99.6% of historical Astra `outside-read` runs). Tracked for true mid-thinking Astra liveness in `StartupBros-com/hov-router#1354`.

## Prevention

- **Never point tool-less `claude -p --tools ''` at a gateway profile whose description names `helpers use` / `sideRequests` or lacks a fresh catalog entry.** Check `modelUsage` provenance against both caller family and expected candidate family even on `--lane auto`.
- **Never slice a total timeout budget into tight per-rung wall-clock cutoffs or add a client-side `cooldown.json` in front of `hov-router`.** Always launch headless `claude -p` with `--thinking-display summarized`, `--output-format stream-json --verbose --include-partial-messages`, and `CLAUDE_CODE_MAX_RETRIES=1`, and detect real stalls on meaningful deltas while ignoring `ping`.
- **Always decode streaming child pipes with `StringDecoder` (Node) or raw `0x0a` `Buffer` line splitting (ScriptC), and guard watchdog re-arming with `closed` before flushing trailing line buffers on `'close'`.**
- **Prefer bare pooled family aliases (`opus`, `fable`) and dynamic pool routes over versioned IDs or single-account `no fallback` profiles.**
- **Do not add a `plugins/hov-stack/docs/release-notes/pending/*.md` note when a PR only changes root-harness files outside `plugins/hov-stack/`** — doing so triggers an empty skill-pack version bump and announcement.

## Related

- `docs/solutions/integration-issues/thinking-only-streams-score-zero-progress-at-the-gateway-and-look-hung.md`
- `docs/solutions/integration-issues/compiling-pretooluse-hooks-with-scriptc-native-binary.md`
- `harness/outside-read.md`
- `hov-stack` issues `#1588`, `#1589`, `#1590`, `#1636` (PR `#1641`), `#1648` (PR `#1651`), `#1683`; `hov-router#1354`.
