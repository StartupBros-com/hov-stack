---
title: "Compiling PreToolUse hooks into a single ScriptC native binary without sacrificing Node parity or authority boundaries"
date: "2026-12-10"
category: integration-issues
module: native-hooks
problem_type: integration_issue
component: development_workflow
symptoms:
  - "Every Claude Code Bash call spawned 10 parallel hook processes (~34–36 ms wall, ~80–110 ms CPU, ~263–310 MiB sum RSS) and every Antigravity CLI (`agy`) command cold-started two sequential Node processes (~51 ms wall)"
  - "Compiling real-world JavaScript hooks with `scriptc v0.5.2 --node-islands=off` surfaced six compiler/runtime divergences (`#5199`–`#5202`, `#5233`, `#5234`) that compiled with zero errors yet silently downgraded or threw inside fail-open `catch` blocks"
  - "Char-by-char string concatenation (`current += ch`) in `shell-words.js` hit an `O(N^2)` flat-string cliff under ScriptC on 200+ KiB commands, tripping `permission-rule-overlap.js`'s 300 ms deadline whenever real `settings.json` / managed settings rules existed"
  - "Passing a symlinked `HOV_HOOKS_DIR` (`~/.claude/hooks`) instead of its canonical realpath diverged from Node's `__dirname` resolution inside `heavy-job-admission.js`"
root_cause: integration_mismatch
resolution_type: architecture_improvement
severity: medium
framework_version: "vercel-labs/scriptc 0.5.2; Node.js 24.x; hov-stack main 28bb518 (2026-12-10)"
related_components:
  - "hooks/bin/hov-hooks.js"
  - "hooks/bin/node-hook"
  - "hooks/agy/agy-guard.sh"
  - "hooks/agy/agy-guard.js"
  - "hooks/lib/native-hooks-manifest.js"
  - "hooks/lib/stdin-read.js"
  - "hooks/lib/shell-words.js"
  - "hooks/lib/permission-rule-overlap.js"
  - "scripts/build-native-hooks.mjs"
  - "scripts/run-native-hook-suites.mjs"
  - "hooks/tests/native-hooks-parity.test.js"
  - "hooks/tests/native-engine.test.js"
  - "lib/native/targets.json"
  - "lib/native/manifest.js"
  - "lib/native/lock.js"
  - "lib/native/store.js"
  - "lib/native/compilers/scriptc.js"
  - "lib/native/compilers/index.js"
  - "lib/native/builder.js"
  - "lib/native-targets.js"
  - "scripts/build-native.mjs"
  - "hooks/lib/native-dispatch.sh"
  - "settings.json"
  - "PR #1221 (#1218)"
  - "PR #1227 (#1225)"
  - "PR #1230 (#1228)"
  - "PR #1252 (#1251)"
  - "issue #1256"
tags:
  - scriptc
  - native-compilation
  - pretooluse-hooks
  - bash-all
  - agy-guard
  - differential-testing
  - atomic-generations
  - performance
---

# Compiling PreToolUse hooks into a single ScriptC native binary without sacrificing Node parity or authority boundaries

**Permanent principle:** preserve explicit behavior and authority boundaries; change execution technology only when measured benefits and dual-run parity justify it. Keep compiler choice replaceable behind `hooks/bin/hov-hooks.js` and `scripts/build-native-hooks.mjs`.

## Problem

On every Bash tool call, Claude Code spawned 10 parallel `PreToolUse` hook processes (five always-on Node.js guards, three stdin/env-gated Node.js guards, `dcg`, and `loop-guard`), paying ~34–36 ms wall latency, ~80–110 ms summed CPU, and ~263–310 MiB summed peak RSS per call. On Antigravity CLI (`agy`) runs, `hooks/agy/agy-guard.sh` cold-started Node twice per non-read tool call (parent supervisor + deadline-isolated `--worker`), costing ~39–51 ms per call.

Replacing Node with a compiled JavaScript binary (`vercel-labs/scriptc`) is dangerous if done naively:
- Every hook fails open (or closed on `agy`) via defensive `try { ... } catch` blocks, so a runtime `TypeError` introduced by a compiler miscompilation can silently turn a **DENY** into a pass-through or downgrade.
- Rewriting hooks to depend on compiler-only semantics or dropping the tested Node execution path creates lock-in to a pre-1.0 experimental compiler.
- Replacing a live executable in place causes cross-checkout mixups (worktree edits hitting a main binary) and torn reads during rebuilds.

## Architecture

Shipped across three incremental PRs — Phase 1 (`#1218` / PR `#1221`), native `agy-guard` + `runner-guard` (`#1225` / PR `#1227`), and Phase 2 7-in-1 `bash-all` + `pgrep-self-match-guard` (`#1228` / PR `#1230`):

1. **Single multi-call dispatcher (`hooks/bin/hov-hooks.js`)**
   - Runs identically under Node.js (the canonical behavioral oracle) and when compiled with pinned `scriptc v0.5.2` (`--node-islands=off`).
   - Exposes every individual guard subcommand (`grep-cost-guard`, `git-guard`, `git-guard-raw`, `heavy-job-admission`, `whatsapp-guard`, `discord-write-guard`, `resend-write-guard`, `shape-rewrite`, `runner-guard`, `pgrep-self-match-guard`, `agy-guard`, `agy-guard-worker`) plus `bash-all`.
   - `bash-all` consolidates all 7 `Bash`-only guards (`BASH_ALL_SCRIPTS`) into one process under deterministic precedence (`hardStop > deny > ask > rewrite > allow > pass`), clearing `pretooluse-decision`'s process-level `denyContext` between guards so denial attribution never leaks.
   - Lazy static `require()` getters for `agy-guard`, `discord-write-guard`, `resend-write-guard`, `runner-guard`, and `pgrep-self-match-guard` (with the same sound literal/unicode-escape pre-checks as `node-hook`) keep ScriptC's static module graph 100% intact while cutting Node fallback startup overhead.
2. **Atomic immutable generation publication (`scripts/build-native-hooks.mjs`)**
   - Pins `scriptc v0.5.2` archive SHA-256 digests for all 4 supported targets (`darwin-arm64`, `darwin-x64`, `linux-arm64-gnu`, `linux-x64-gnu`) in `hooks/lib/native-hooks-manifest.js`.
   - Snapshots the pre-compile `computeSourceHash(hooksDir)` and newest source mtime before compiling, aborts publication if any compiled source changed mid-build, stamps the linked executable with the pre-compile mtime, and writes an immutable generation directory (`root`, `files`, `sha256`, `meta.json`, `hov-hooks`) before atomically swapping `<bin>.current`.
   - On Linux without `clang`, compiles via `--emit=obj --print=native-link-info`, verifies every runtime-pack object/archive SHA-256, strips clang-only driver flags (`-target <triple>`, `-fuse-ld=lld`), and links with `gcc`/`cc`.
3. **Zero-subprocess POSIX sh dispatch & automatic fallback (`hooks/bin/node-hook`, `hooks/agy/agy-guard.sh`)**
   - Reads `<bin>.current` once, verifies `[ "$_hn_ndir" -ef "$_hn_nroot" ]` (exact checkout match via inode identity so worktrees never run a primary checkout's binary), and checks every listed file in `files` is present and `! -nt` the generation executable.
   - Passes canonical realpath `HOV_HOOKS_DIR=$_hn_nroot` (matching Node's `__dirname` through symlinked `~/.claude/hooks`) and resolves non-shim `HOV_NODE_BIN` for `heavy-job-admission` / `bash-all`.
   - Any mismatch, staleness, missing sidecar, closed `fd 0`, or kill switch (`HOV_NATIVE_HOOKS=0|false|off|no`) falls back transparently to Node.js.
   - Legacy individual routes and stdin skip-gates remain in `node-hook` so unmerged installs keep working untouched.
4. **Dual-run CI gate (`.github/workflows/ci.yml`, `scripts/run-native-hook-suites.mjs`, `hooks/tests/native-hooks-parity.test.js`)**
   - CI builds `hov-hooks` with pinned `scriptc` and `--node-islands=off`, runs the 16-test differential parity and fallback suite (Node vs native byte-for-byte stdout, stderr, exit code, seam beats, papercut records, >200 KiB piped rewrites, multibyte >1 MiB UTF-8 stdin, closed `fd 0`, deadline `SIGKILL`), and re-runs all **10 existing hook test suites (434/434 applicable tests)** against the compiled binary via `HOV_NATIVE_DISPATCH_MAP`.
   - Manifest require-graph closure test asserts `NATIVE_HOOK_SOURCES` equals the exact transitive local `require()` graph of `hov-hooks.js`.

## Verified ScriptC `v0.5.2` Gotchas & Workarounds

Every item below compiled cleanly with `--node-islands=off` and zero compile errors, and was caught only by differential testing against Node.js:

| # | Pattern that breaks under ScriptC `v0.5.2` | Failure mode (silent or runtime) | Workaround used in `hov-stack` | Upstream issue |
|---|---|---|---|---|
| 1 | `Object.assign([], { meta: [] })` | `dyn.assign(dynArrLit, dynObjLit)` silently drops `.meta`; caught by `try/catch`, downgrading a `grep-cost-guard` **DENY** to **REWRITE** | Assign expando properties directly after array creation (`const seg = []; seg.meta = [];`) | [scriptc#5199](https://github.com/vercel-labs/scriptc/issues/5199) |
| 2 | `process.stdin.setEncoding('utf8')` + `on('data', ...)` | Runtime crash: `TypeError: expected Uint8Array at $, got string` | Synchronous `fs.readSync(0, ...)` UTF-16 char-capped reader (`hooks/lib/stdin-read.js`), or raw `Buffer.concat` chunks in async `agy-guard.js` | [scriptc#5200](https://github.com/vercel-labs/scriptc/issues/5200) |
| 3 | `process.stdin.on('data', ...)` with closed `fd 0` (`<&-`) | 100% CPU `POLLNVAL` busy-spin until killed | `fs.readSync(0, ...)` catching `EBADF` as EOF (`stdin-read.js`), plus `fs.fstatSync(0)` pre-check in `agy-guard.js` and `{ true 3<&0; }` guard in launchers | [scriptc#5201](https://github.com/vercel-labs/scriptc/issues/5201) |
| 4 | `scriptc build ... -o exe` on Linux without `clang` | `SC3004: spawnSync clang ENOENT` even when `gcc`/`cc` is installed | `--emit=obj --print=native-link-info` + SHA-256 verified runtime-pack link with `gcc`/`cc` in `scripts/build-native-hooks.mjs` | [scriptc#5202](https://github.com/vercel-labs/scriptc/issues/5202) |
| 5 | `new Map([...Object.values(mixed).map(...), ...Object.entries(narrow)])` | `%collection.dynSeed.*` infers only the narrow value shape (`{ value: bool }`) and throws `TypeError: expected boolean at $.value, got undefined`; adding JSDoc `@type` hits `SC1090` | Construct `new Map()` with union/optional JSDoc `@type` and populate with `for ... of` `.set()` loops (`pgrep-self-match-guard.js`) | [scriptc#5233](https://github.com/vercel-labs/scriptc/issues/5233) |
| 6 | `arr.filter(...).map(({ tool, pattern }) => ...)` on `[]`-initialized object property | `.map` destructuring lowers every binding with `js.toF64` instead of `js.toDyn`, throwing `TypeError: expected number at $, got string` | Replace chained `.filter().map(({...}) => ...)` with an explicit `for (const hit of scan.hits)` loop (`pgrep-self-match-guard.js`) | [scriptc#5234](https://github.com/vercel-labs/scriptc/issues/5234) |
| 7 | `Set<string>.has(null)` / `Map.has(null)` / `Map.get(null)` / `Set.delete(null)` | Throws `TypeError` at runtime instead of returning `false`/`undefined` | Guard key with `typeof key === 'string'` before `Set`/`Map` lookups when values can be nullish | [scriptc#5316](https://github.com/vercel-labs/scriptc/issues/5316) |
| 8 | Char-by-char `str += ch` on large (>150 KiB) strings | ScriptC uses flat strings rather than V8 ConsString ropes, turning `shellTokens()` into `O(N^2)` (~44 GB copied on a 210 KiB word) and blowing `permission-rule-overlap.js`'s 300 ms deadline when real `settings.json` / managed rules exist | Linear slice + array-join accumulation in `hooks/lib/shell-words.js` and `hooks/lib/permission-rule-overlap.js` (also fixes `O(N^2)` `command.slice(wordStart)` assignment test) | N/A (algorithmic fix; benefits Node too) |

### Two Additional Non-Compiler Traps Caught During Review/Testing
- **Truncated >64 KiB stdout on `process.exit(0)`:** calling `process.exit(0)` immediately after `process.stdout.write(largePayload)` truncates piped output past the OS pipe buffer; `hov-hooks.js` lets the process exit naturally via `process.exitCode` so stdout drains completely.
- **Symlinked `HOV_HOOKS_DIR`:** `node-hook` originally passed `HOV_HOOKS_DIR=$_hn_ndir` (`~/.claude/hooks`), causing `heavy-job-admission.js` to resolve `../scripts/heavy-job-headroom.js` relative to `~/.claude` rather than the repo realpath. Passing `HOV_HOOKS_DIR=$_hn_nroot` matches Node's `__dirname` realpath.

## Measured Results (Linux x86_64 workstation, 25 runs each)

### Claude Code `PreToolUse/Bash` Full Phase (all hooks launched in parallel)
| Configuration | Hooks | `ls -la` (med / p95) | `pgrep -A` (med / p95) | `systemctl status` (med / p95) | Sum CPU | Sum Peak RSS |
|---|---:|---:|---:|---:|---:|---:|
| **Phase 0** (Node only) | 10 | 35.99 / 42.01 ms | 33.82 / 37.21 ms | 33.88 / 38.50 ms | 80–110 ms | 263–310 MiB |
| **Phase 1** (5 native + 5 shells/dcg) | 10 | 11.08 / 11.90 ms | 29.21 / 33.19 ms | 26.64 / 27.83 ms | 0–20 ms | 54–101 MiB |
| **Phase 2 Node fallback** (`HOV_NATIVE_HOOKS=0`) | **4** | 36.76 / 39.45 ms | 36.29 / 39.63 ms | 37.69 / 41.43 ms | **30 ms (-3.3x)** | **66 MiB (-4.7x)** |
| **Phase 2 Native 7-in-1** (`hov-hooks bash-all`) | **4** | **6.51 / 7.62 ms** (**5.5x**) | **6.42 / 6.81 ms** (**5.3x**) | **6.49 / 7.23 ms** (**5.2x**) | **~0 ms** | **23.8–24.5 MiB (-12.7x)** |

### Antigravity CLI (`agy`) `hooks/agy/agy-guard.sh`
| Path | Node baseline (med / p95) | Native `hov-hooks` (med / p95) | Speedup |
|---|---:|---:|---:|
| `read_file` (fast path) | 18.8 / 21.1 ms | **3.3 / 3.6 ms** | **5.7x** |
| `write_file` (in workspace, `--worker`) | 39.1 / 41.8 ms | **5.9 / 6.3 ms** | **6.7x** |
| `run_command` (`ls -la`, `--worker` + 3 guards) | 51.3 / 55.9 ms | **6.7 / 7.1 ms** | **7.7x** |
| `run_command` (`git push --force`, deny) | 44.2 / 47.5 ms | **6.7 / 7.3 ms** | **6.6x** |

### Out-of-Scope Decisions
- **`hov-router` stays on Bun:** a long-lived daemon does not benefit from cold-start elimination. Experimental Bun native AOT remains a separate conditional experiment only if steady-state CPU/memory profiling justifies it.
- **`loop-guard`, `peer-loop-guard`, `settings-guard`, `auto-format`:** already skipped in pure POSIX sh by `node-hook` on >90–99% of invocations; compiling them adds build surface without moving the needle.

## Operational Runbook

### Modular Architecture (`lib/native/`, #1251 / #1256)
- `lib/native/targets.json`: declarative `hov-native.manifest.v1` registry for all targets (`hov-hooks`, `hov-statusline`, `papercut-hooks`), pinned compiler archives, and multi-call routes (single source of truth consumed by `scripts/build-native.mjs`, `scripts/run-native-hook-suites.mjs`, and `hooks/tests/native-engine.test.js`).
- `lib/native/manifest.js`: manifest validation, plugin-cache root resolution, automatic static CJS/ESM/TS transitive dependency-graph tracing (`traceTargetSources`), and deterministic SHA-256 source hashing.
- `lib/native/lock.js`: atomic directory locking with stale-PID/TTL recovery and owner-token release safety.
- `lib/native/store.js`: compiler-agnostic immutable generation publication (`<bin>.current`, `.gen-*`, pre-publish TOCTOU revalidation, pruning) and freshness verification.
- `lib/native/compilers/`: `CompilerBackend` registry (`index.js`) and `scriptc` adapter (`scriptc.js`), decoupling the store and CLI from any one compiler version or backend.
- `lib/native/builder.js` + `scripts/build-native.mjs`: idempotent multi-target builder supporting `--manifest <path>` (cross-repo adoption) and `--eval <entry>` (repeatable coverage + dual-run parity + wall-time benchmark).
- `hooks/lib/native-dispatch.sh`: shared zero-fork POSIX sh primitives (`hov_native_resolve`, `hov_find_node`, `hov_native_exec`).

### Build, Rebuild, or Evaluate Locally
```sh
# First time on a host (downloads SHA-256-verified pinned scriptc into ~/.claude/.hov-stack/tools/):
node scripts/build-native.mjs --install-scriptc

# Idempotent refresh of all stale targets (also run automatically by wt-done.sh native_activation):
node scripts/build-native.mjs --if-stale --best-effort

# Verify freshness & integrity across all targets:
node scripts/build-native.mjs --check

# Evaluate any standalone JS/TS candidate (coverage + dual-run parity + latency benchmark):
node scripts/build-native.mjs --eval path/to/entry.js --runs 15

# Build/check an external repository's declarative hov-native.manifest.v1:
node scripts/build-native.mjs --manifest /path/to/repo/.hov-native.json --if-stale
```

### Switch-Back / Kill Switch
- **Instant per-process or session switch-back:** set `HOV_NATIVE_HOOKS=0` (also accepts `false`, `off`, `no`). `node-hook`, `agy-*.sh`, `local-statusline.sh`, and `plugins/papercut/hooks/run-hook.sh` immediately route to Node.js.
- **Automatic staleness fallback & refresh:** editing or pulling any transitively imported file automatically makes `-nt` fail in the launcher, safely falling back to Node.js until the target is rebuilt. `scripts/wt-done.sh` (`native_activation` in `deploy_activation`) automatically runs `node scripts/build-native.mjs --if-stale --best-effort` on the live checkout after merges, and `scripts/harness-doctor.sh` section 35 flags stale targets. Activation allows 600 seconds for the whole batch (`WT_DONE_NATIVE_TIMEOUT` overrides it). Two local hooks compiles took 185 and 218 seconds, exceeding the former 180-second limit. A contending build waits up to 300 seconds and checks freshness again; the two-minute stale-lock threshold alone cannot displace a live local builder. A skipped compiler, timeout or build failure warns without failing closeout. Check `node scripts/build-native.mjs --check` from the live checkout before assuming the fast path is active.

### Checklist When Adding or Editing a Compiled Target or Hook
1. Keep all explicit input validation and failure policies in JS source — never rely on compiler-injected type checks as validation.
2. Avoid the ScriptC `v0.5.2` gotchas above (especially `Object.assign([], {...})`, mixed `new Map([...a, ...b])`, destructuring `.map()` on `[]`-initialized arrays, `Set`/`Map` lookup on `null`/`undefined`, and char-by-char `+=` loops on large strings).
3. Declare new targets or subcommand routes in `lib/native/targets.json` — transitive source files are discovered automatically by `traceTargetSources`, and `hooks/tests/native-engine.test.js` enforces exact bijection against `--list`, `hooks/bin/node-hook`, and `plugins/papercut/hooks/run-hook.sh`.
4. If adding a guard to `bash-all`, update `BASH_ALL_SCRIPTS` in `hooks/bin/hov-hooks.js` (read by `scripts/check-readme-counts.py` and `tests/hook-registrations.test.py`).
5. Add differential cases to `hooks/tests/native-hooks-parity.test.js`.
6. Verify locally before pushing:
   ```sh
   node scripts/build-native.mjs --target hov-hooks --out /tmp/hov-hooks-test/hov-hooks
   HOV_NATIVE_TEST_BIN=/tmp/hov-hooks-test/hov-hooks node --test hooks/tests/native-hooks-parity.test.js
   node scripts/run-native-hook-suites.mjs /tmp/hov-hooks-test/hov-hooks
   node --test hooks/tests/native-engine.test.js
   ```
