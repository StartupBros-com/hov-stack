---
title: "Compiling PreToolUse hooks into a single ScriptC native binary without sacrificing Node parity or authority boundaries"
date: "2026-12-10"
last_updated: "2026-12-31"
category: integration-issues
module: native-hooks
problem_type: integration_issue
component: development_workflow
symptoms:
  - "Every Claude Code Bash call spawned 10 parallel hook processes (~34–36 ms wall, ~80–110 ms CPU, ~263–310 MiB sum RSS) and Antigravity CLI (`agy`) commands requiring a worker cold-started two sequential Node processes (~51 ms wall)"
  - "ScriptC 0.5.2 exposed a Linux link failure and runtime differences that could silently change guard decisions even with Node islands disabled"
  - "A fully static CLI returned exit 0 without entering main: process.argv[1] named the binary, import.meta.url the source"
  - "Char-by-char string concatenation (`current += ch`) in `shell-words.js` hit an `O(N^2)` flat-string cliff under ScriptC on 200+ KiB commands, tripping `permission-rule-overlap.js`'s 300 ms deadline whenever real `settings.json` / managed settings rules existed"
  - "Passing a symlinked `HOV_HOOKS_DIR` (`~/.claude/hooks`) instead of its canonical realpath diverged from Node's `__dirname` resolution inside `heavy-job-admission.js`"
root_cause: integration_mismatch
resolution_type: code_fix
severity: medium
framework_version: "vercel-labs/scriptc 0.5.2; Node.js 24.x"
related_components:
  - "hooks/bin/hov-hooks.js"
  - "hooks/bin/node-hook"
  - "hooks/agy/agy-guard.sh"
  - "hooks/agy/agy-guard.js"
  - "hooks/lib/native-hooks-manifest.js"
  - "hooks/lib/compact-anchors.js"
  - "hooks/tests/compact-anchors.test.js"
  - "hooks/lib/stdin-read.js"
  - "hooks/lib/shell-words.js"
  - "hooks/lib/permission-rule-overlap.js"
  - "hooks/lib/heavy-job-headroom.js"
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
  - "plugins/wsl-cdp/wsl-cdp"
  - "plugins/wsl-cdp/wsl-cdp-drive.mjs"
  - "settings.json"
  - "PR #1221 (#1218)"
  - "PR #1227 (#1225)"
  - "PR #1230 (#1228)"
  - "PR #1252 (#1251)"
  - "PR #1258 (#1256)"
  - "PR #1266 (#1264)"
  - "PR #1275"
  - "PR #1293"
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

**Measure the registered command, including its launcher.** First count how often it runs and try removing the startup cost entirely. For example, `hooks/agy/agy-verify-on-stop.sh` drains stdin and replies without starting Node when the adapter already owns verification (PRs #1276 and #1290). Batch repeated lookups or poll in one bounded process before compiling a loop. For a long-running daemon or network-bound job, profile steady-state work first.

If startup still matters, compare the installed fast path with forced Node on both common inputs and inputs that must produce a decision. Keep validation and authority in the JavaScript source. Reject any behavioral mismatch, regardless of speedup.

## Problem

On every Bash tool call, Claude Code spawned 10 parallel `PreToolUse` hook processes (five always-on Node.js guards, three stdin/env-gated Node.js guards, `dcg`, and `loop-guard`), paying ~34–36 ms wall latency, ~80–110 ms summed CPU, and ~263–310 MiB summed peak RSS per call. On Antigravity CLI (`agy`) runs, `hooks/agy/agy-guard.sh` cold-started Node twice per non-read tool call (parent supervisor + deadline-isolated `--worker`), costing ~39–51 ms per call.

Replacing Node with a compiled JavaScript binary (`vercel-labs/scriptc`) is dangerous if done naively:
- In `runBashAll`, a guard that throws contributes the original input instead of a verdict. A new runtime exception can silently drop a **DENY**.
- Rewriting hooks to depend on compiler-only semantics or dropping the tested Node execution path creates lock-in to a pre-1.0 experimental compiler.
- Replacing a live executable in place causes cross-checkout mixups (worktree edits hitting a main binary) and torn reads during rebuilds.

## Architecture

The original Phase 1 and 2 rollout (PRs #1221, #1227 and #1230) established the following design. The phase benchmarks below describe that rollout. For current targets and routes use `lib/native/targets.json`.

1. **Single multi-call dispatcher (`hooks/bin/hov-hooks.js`)**
   - The differential suite checks the compiled dispatcher against Node on the covered inputs. Test the registered route: a direct call to `git-guard-raw` does not exercise the combined Bash policy.
   - `runBashAll` combines the guards in `BASH_ALL_SCRIPTS` in one process. It clears `denyContext` between guards and returns on the first deny or hard stop. Otherwise it keeps the highest-ranked result (`ask > rewrite > allow > pass`).
   - Lazy getters keep `require()` paths literal for tracing. Within `bash-all`, `RUNNER_RAW_HINT` screens inputs before calling the runner guard.
2. **Atomic immutable generation publication (`scripts/build-native.mjs`)**
   - `lib/native/targets.json` pins the compiler archive digests. `scripts/build-native-hooks.mjs` is the compatibility entry for `--target hov-hooks`.
   - `lib/native/store.js` snapshots the source hash and freshness timestamp before compilation. `publishGeneration` rechecks the hash before switching `<bin>.current`. Each generation carries the executable and its own `root`, `files`, `routes`, `sha256` and `meta.json`.
   - `lib/native/compilers/scriptc.js` requests `--print=native-link-info` with an object output path and verifies runtime-pack objects and archives by size and SHA-256. Without `clang` it removes `-target <triple>` from the driver flags and uses `gcc` or `cc`.
3. **POSIX sh selection and fallback (`hooks/bin/node-hook`, `hooks/agy/agy-guard.sh`)**
   - `hov_native_resolve` reads `<bin>.current` and checks the recorded root with `-ef` (same directory, even through a symlink). A different worktree, missing source or source newer than the executable selects Node.
   - `node-hook` looks up the subcommand in the generation's `routes`, passes the canonical root as `HOV_HOOKS_DIR` and resolves `HOV_NODE_BIN` for routes that need Node.
   - `node-hook` uses `exec` or pipes buffered input to the native route. It cannot retry a silent success. `agy-guard.sh` also checks the result: on native failure or output missing the expected decision shape it emits `deny` for adapter runs or `force_ask` for direct sessions, without retrying Node.
   - Legacy individual routes and stdin skip-gates remain in `node-hook` so unmerged installs keep working untouched.
4. **Dual-run CI gate (`.github/workflows/ci.yml`, `scripts/run-native-hook-suites.mjs`, `hooks/tests/native-hooks-parity.test.js`)**
   - CI builds `hov-hooks` with pinned `scriptc` and `--node-islands=off`, sets `HOV_NATIVE_TEST_BIN` for the differential suite, then re-runs the suites selected by manifest routes via `HOV_NATIVE_DISPATCH_MAP`. Check the actual cases run: tests for other targets need their own binaries.
   - The guard matrix compares status, normalized output streams and side effects. The rewrite cases give Node and native separate `CLAUDE_JOB_DIR` directories and assert both the returned command and the generated script contents. Two empty results are not proof that a rewrite works.
   - Manifest require-graph closure test asserts `NATIVE_HOOK_SOURCES` equals the exact transitive local `require()` graph of `hov-hooks.js`.

## Verified ScriptC `v0.5.2` Gotchas & Workarounds

### A CLI can exit 0 without ever calling `main()`

A test wrapper compiled 49/49 statements statically but matched Node on **0/4** initial probes. A failed child, a missing executable and invalid arguments should have produced exits 1, 127 and 2 respectively. The binary returned 0 with empty streams. This reduction reproduced it **without a child process**:

```js
import path from 'node:path';
import { pathToFileURL } from 'node:url';
if (process.argv[1] && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url) {
  process.stderr.write('entered main\n');
  process.exit(23);
}
```

Run as an `.mjs` entry with Node 24.22.3: marker and exit 23. Built with ScriptC 0.5.2 (`--node-islands=off`): no marker, exit 0. The [native argument contract](https://github.com/vercel-labs/scriptc/blob/v0.5.2/docs/content/limitations/process-arguments-and-errors.mdx) puts the **binary** path in `process.argv[1]`, while [the compiler](https://github.com/vercel-labs/scriptc/blob/v0.5.2/packages/compiler/src/frontend/lowering/import-meta.ts#L42-L64) derives `import.meta.url` from the **source** file. The comparison skipped the entire body. This was not lost child status.

Changing only that condition to `if (import.meta.main)` in a disposable copy matched Node on **5/5** follow-up cases: a child that printed a marker, a failing child, a missing command, no arguments and a missing required flag. The original binary matched **0/5**, even though the successful case had the right exit code. The wrapper stayed on Node. Before adopting that guard, verify [runtime support](https://nodejs.org/docs/latest-v24.x/api/esm.html#importmetamain) and test imports as well as direct execution. A dedicated entry module that calls `main()` explicitly avoids the path comparison entirely.

### Build and runtime differences

The linker failure in row 4 occurs at build time. A clean build does not rule out the other failure modes.

**What ScriptC 0.6.1 fixes (tested 2026-12-31).** `lib/native/targets.json` still pins 0.5.2, so every workaround below stays until the pin moves. The filed reproductions for rows 1, 2, 3, 5, 6 and 7 were built with 0.5.2 and 0.6.1 on Ubuntu 24.04 with gcc 13.3.0: each fails on 0.5.2 and matches Node 24 on 0.6.1. **Row 4 still fails on 0.6.1**, although its issue is closed: both the release archive and the npm package stop with `SC3004: spawnSync clang ENOENT`, `CC=gcc` changes nothing, and `SCRIPTC_LINKER=gcc` fails because gcc rejects `-target`. The standalone build takes its driver from `packages/compiler/src/native/toolchain.ts` and never reaches the gcc fallback in `backend/linker.ts`. Our own object-plus-gcc link works on both versions, so keep it when upgrading. Rows 9 to 13 and the `main()` case above were not retested.

| # | Pattern that breaks under ScriptC `v0.5.2` | Failure mode (silent or runtime) | Workaround used in `hov-stack` | Upstream issue |
|---|---|---|---|---|
| 1 | `Object.assign([], { meta: [] })` | `dyn.assign(dynArrLit, dynObjLit)` silently drops `.meta`; caught by `try/catch`, downgrading a `grep-cost-guard` **DENY** to **REWRITE** | Assign expando properties directly after array creation (`const seg = []; seg.meta = [];`) | [scriptc#5199](https://github.com/vercel-labs/scriptc/issues/5199) |
| 2 | `process.stdin.setEncoding('utf8')` + `on('data', ...)` | Runtime crash: `TypeError: expected Uint8Array at $, got string` | Synchronous `fs.readSync(0, ...)` UTF-16 char-capped reader (`hooks/lib/stdin-read.js`), or raw `Buffer.concat` chunks in async `agy-guard.js` | [scriptc#5200](https://github.com/vercel-labs/scriptc/issues/5200) |
| 3 | `process.stdin.on('data', ...)` with closed `fd 0` (`<&-`) | 100% CPU `POLLNVAL` busy-spin until killed | `fs.readSync(0, ...)` catching `EBADF` as EOF (`stdin-read.js`), plus `fs.fstatSync(0)` pre-check in `agy-guard.js` and `{ true 3<&0; }` guard in launchers | [scriptc#5201](https://github.com/vercel-labs/scriptc/issues/5201) |
| 4 | `scriptc build ... -o exe` on Linux without `clang` | `SC3004: spawnSync clang ENOENT` even when `gcc`/`cc` is installed | Object output with `--print=native-link-info` + SHA-256 verified runtime-pack link with `gcc`/`cc` in `lib/native/compilers/scriptc.js` | [scriptc#5202](https://github.com/vercel-labs/scriptc/issues/5202) |
| 5 | `new Map([...Object.values(mixed).map(...), ...Object.entries(narrow)])` | `%collection.dynSeed.*` infers only the narrow value shape (`{ value: bool }`) and throws `TypeError: expected boolean at $.value, got undefined`; adding JSDoc `@type` hits `SC1090` | Construct `new Map()` with union/optional JSDoc `@type` and populate with `for ... of` `.set()` loops (`pgrep-self-match-guard.js`) | [scriptc#5233](https://github.com/vercel-labs/scriptc/issues/5233) |
| 6 | `arr.filter(...).map(({ tool, pattern }) => ...)` on `[]`-initialized object property | `.map` destructuring lowers every binding with `js.toF64` instead of `js.toDyn`, throwing `TypeError: expected number at $, got string` | Replace chained `.filter().map(({...}) => ...)` with an explicit `for (const hit of scan.hits)` loop (`pgrep-self-match-guard.js`) | [scriptc#5234](https://github.com/vercel-labs/scriptc/issues/5234) |
| 7 | `Set<string>.has(null)` / `Map.has(null)` / `Map.get(null)` / `Set.delete(null)` | Throws `TypeError` at runtime instead of returning `false`/`undefined` | Guard key with `typeof key === 'string'` before `Set`/`Map` lookups when values can be nullish | [scriptc#5316](https://github.com/vercel-labs/scriptc/issues/5316) |
| 8 | Char-by-char `str += ch` on large (>150 KiB) strings | The original pilot saw quadratic growth in `shellTokens()` and missed the 300 ms `permission-rule-overlap.js` deadline on a 210 KiB word with real rules loaded. The input size is an observation, not a fixed cutoff. | Linear slice + array-join accumulation in `hooks/lib/shell-words.js` and `hooks/lib/permission-rule-overlap.js` (also fixes `O(N^2)` `command.slice(wordStart)` assignment test) | N/A (algorithmic fix; benefits Node too) |
| 9 | A value that is an array on one branch and a `Set` on the other, then iterated (`for (const n of cond ? [...a, ...b] : aSet)`) | Builds clean with a deferred site, then throws at runtime: `values of type 'string[] \| Set<string>' cannot be compiled yet [SC2001]`. In `agy-guard.js` the catch-all turned the throw into the fallback answer on every write call while Node's suite stayed green | Build both branches as arrays up front (`SETTINGS_NAMES`, `AGENTS_FOLDER_NAMES` in `hooks/agy/agy-guard.js`) | Not filed |
| 10 | A ternary between a filled and an empty `Map` (`cond ? new Map([['a', 'b']]) : new Map()`) | Throws at runtime: `'Map<string, string>' values where 'Map<unknown, unknown>' is expected is not supported yet [SC1090]` | Create the `Map` in one place and return it empty on the early path (`namedPlaces()` in `hooks/agy/agy-guard.js`) | Not filed |
| 11 | An object pushed into an array when one of its properties is a string on one path and `null` on another (`hits.push({ command, cwd })` after `cwd = null`) | A minimal case builds clean (100% static, no deferred site), then throws at runtime: `expected string at $, got null`. Assigning `null` to the variable and reading it back is fine; the push throws. In `git-guard.js` the outer `catch` turned the throw into a pass-through, so the compiled guard passed `cd "$DIR" && git reset --hard` while Node refused it | Keep the property a string: `''` stands for the unknown folder (`gitCommands()` in `hooks/PreToolUse/git-guard.js`). A test with a `cd` into a variable runs against the compiled binary (`hooks/tests/git-guard.test.js`) | Not filed |
| 12 | A table whose element is a regular expression or `null`, then `.test` on it (`const [a, b] = pair; a.test(s) && (!b \|\| b.test(s))` over `[[/x/, /y/], [/z/, null]]`) | Builds clean, then throws at runtime: `'RegExp \| null.test' is part of the standard library types but has no scriptc lowering yet [SC2020]`. In `hov-guard.js` the guard's own catch let every Bash command through with a note on stderr while Node's suite stayed green; the parity matrix caught it as a stderr mismatch | Write the conditions out as one boolean expression of literal `/x/.test(s)` calls (`shapes()` in `hooks/PreToolUse/hov-guard.js`) | Not filed |
| 13 | `text.matchAll(re)` where `re` is a parameter of the function (a pattern named at the call works) | Builds clean and counts as static, then throws at runtime: `method calls like 'text.matchAll' on a string are not supported yet [SC1090]`. git-guard's `run()` turns the throw into a pass, so a destructive git command in a `case` arm or a function body passed the compiled hook (found before release, #405) | Loop with `re.exec(text)` and `lastIndex` |

### A hook can exit 0 and print only part of its answer

`hooks/PreCompact/compact-preserve.js` prints the preserve list **before** it calls `compactAnchorsBlock`. An extraction failure intentionally leaves the session usable. That made both exit status and nonempty stdout pass while the compiled hook lost the transcript evidence. A fixture without tied scores would miss the second failure ([#1291](https://github.com/StartupBros-com/hov-stack/pull/1291)):

- In `hooks/lib/compact-anchors.js`, `extractTranscriptAnchors` hit `SC1101` when the result of `fs.statSync` escaped into an untyped outer variable. Keep `const stat` inside the `try`, check `stat.isFile()` there and carry out only the numeric `fileSize`.
- Distinct scores never reached the tie-breaker. Equal scores triggered a call to `String.localeCompare`, missing in this runtime. `compareScores` now compares the strings directly for both files and references. The catch in `buildAnchorBlock` would otherwise drop even the unrelated user quote.

Run `node scripts/run-native-hook-suites.mjs <compiled-binary>` against the binary, not a launcher that may fall back to Node. The [equal-score regression](../../../hooks/tests/compact-anchors.test.js) gives two references and two files equal scores in reverse order. Check all three outputs: `#1111, #2222`, `src/a.js, src/z.js`, and the original typed quote. Use synthetic input; don't print a real transcript to diagnose a missing block.

### Three Additional Non-Compiler Traps Caught During Review/Testing
- **Truncated piped output:** calling `process.exit(0)` immediately after `process.stdout.write(largePayload)` can discard buffered output. `hov-hooks.js` uses `process.exitCode` so stdout can drain.
- **Symlinked `HOV_HOOKS_DIR`:** passing the symlink path made `heavy-job-admission.js` look for `scripts/heavy-job-headroom.js` under the config directory instead of the repo. Passing the canonical hooks root matches Node's `__dirname` realpath.
- **Fast-exit `EPIPE` in test harnesses:** a compiled CLI that exits in ~1–2 ms without reading stdin (for example `hov-hooks gateway-models-refresh --fetch`) can close its read end before Node's `child.stdin.end(stdin)` finishes writing, raising an unhandled `write EPIPE` on the test process. Attach `child.stdin.on('error', () => {})` before writing (`hooks/tests/lib/harness.js`).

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

### Scope after Phase 2
- **Daemon decision:** the external `hov-router` evaluation kept Bun. A startup benchmark alone does not justify a migration. Consider AOT separately only if steady-state CPU or memory profiles justify it.
- **Shell skips and native routes coexist.** Phase 2 deferred `loop-guard`, `peer-loop-guard`, `settings-guard` and `auto-format`. All four now have routes under `hov-hooks` in `lib/native/targets.json`. Measure calls that reach the program separately from those the shell skips.
- **Additional folded routes and fourth target (PR #1266):** `heavy-job-headroom`, `gateway-models-refresh`, and `compact-preserve` moved into `hov-hooks`, and `wsl-cdp-drive` joined `lib/native/targets.json` as the fourth managed target. Live deployed measurements on Linux x86_64 (15–20 runs each vs. forced Node, verified via `strace` for 0 Node starts): `heavy-job-admission-run.sh` 82.0 → 39.2 ms (2.1×, 3 → 0 Node starts), `gateway-models-refresh` 19.5 → 2.8 ms (6.9×), `compact-preserve` 20.6 → 2.8 ms (7.3×), and `wsl-cdp text` against `fake-browser.mjs` 75.2 → 14.9 ms (5.1×, 2 → 0 Node starts).

## Operational Runbook

### Modular Architecture (`lib/native/`, #1251 / #1256 / #1264)
- `lib/native/targets.json`: `hov-native.manifest.v1` registry of built-in targets (`hov-hooks`, `hov-statusline`, `papercut-hooks`, `wsl-cdp-drive`), compiler archives and multi-call routes. Run `node scripts/build-native.mjs --list` for the current inventory. External manifests are separate.
- `lib/native/manifest.js`: manifest validation, ordered pluggable `rootStrategies` (`dir:`, `plugin-cache:`, `repo`, extensible via `registerRootStrategy`), deterministic 4-column TSV route serialization (`serializeTargetRoutes`), automatic static CJS/ESM/TS transitive dependency-graph tracing (`traceTargetSources`), and deterministic SHA-256 source hashing.
- `lib/native/lock.js`: atomic directory locking with stale-PID/TTL recovery and owner-token release safety.
- `lib/native/store.js`: compiler-agnostic immutable generation publication (`<bin>.current`, `.gen-*`, `<genDir>/routes`, atomic `<binDir>/native-dispatch.sh` sync, pre-publish TOCTOU revalidation, pruning) and freshness verification.
- `lib/native/compilers/`: `CompilerBackend` registry (`index.js`) and `scriptc` adapter (`scriptc.js`), decoupling the store and CLI from any one compiler version or backend.
- `lib/native/builder.js` + `scripts/build-native.mjs`: idempotent multi-target builder supporting `--manifest <path>` (cross-repo adoption) and `--eval <entry>` (repeatable coverage + dual-run parity + wall-time benchmark).
- `hooks/lib/native-dispatch.sh`: shared zero-fork POSIX sh primitives (`hov_native_resolve`, `hov_native_route_lookup`, `hov_find_node`, `hov_native_exec`).

### Build, Rebuild, or Evaluate Locally
```sh
# First time on a host (downloads SHA-256-verified pinned scriptc into ~/.claude/.hov-stack/tools/):
node scripts/build-native.mjs --install-scriptc

# Idempotent refresh of all stale targets (also run automatically by wt-done.sh native_activation):
node scripts/build-native.mjs --if-stale --best-effort

# Verify freshness & integrity across all targets:
node scripts/build-native.mjs --check

# Evaluate one safe, repeatable input. Both programs actually run.
node scripts/build-native.mjs --eval path/to/entry.js --runs 15
```

`evalCandidate` in `lib/native/builder.js` compares status, signal and byte-for-byte stdout/stderr on the **first pair**. More `--runs` time the same input. Use separate invocations with repeated `--arg` flags or `--stdin-file` for distinct cases. A wrapper needs a visible success, a failing child, a missing command and invalid arguments. Assert expected effects independently in disposable fixtures. See [Verify parity by exercising both sides](../best-practices/verify-parity-claims-by-exercising-both-sides.md).

### External project: optional file-size advisory

Use a project-local manifest and a separate binary directory. For a manifest next to the entry file, set `rootRel` to `.` and `entryRel` to the filename (`loadManifest` in `lib/native/manifest.js`). By default the entry's `--version` must exit 0 and print the target ID on stdout. From the consuming project, with `manifest` set to its manifest path and `bin` to the directory its launcher uses:

```sh
cfg=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
node "$cfg/scripts/build-native.mjs" --manifest "$manifest" --bin-dir "$bin" --if-stale
node "$cfg/scripts/build-native.mjs" --manifest "$manifest" --bin-dir "$bin" --check
```

Build outside the edit path. In the external pilot, the launcher sourced the published `native-dispatch.sh` when present and called `hov_native_resolve` with the project target, source root and binary path. If the helper was absent or resolution failed, it ran the same entry under Node. Compare the **binary directly** first, then prove the installed launcher selects it. Check forced Node, missing and stale binaries, and a different worktree. A launcher-only comparison can accidentally test Node twice.

In the file-size pilot, 30 alternating pairs per input matched on status, signal and both streams. Installed launcher medians fell from 49.51 to 5.39 ms on a short edit (9.2×) and 77.74 to 27.80 ms on a 3,363-line file that emitted a real warning (2.8×). These are per-invocation measurements, not editor latency or aggregate savings.

### Switch-Back / Kill Switch
- **Disable native selection:** set `HOV_NATIVE_HOOKS=0` (also accepts `false`, `off`, `no`). This selects the Node path for eligible routes, not for calls that the shell skips or an adapter handles itself.
- **Freshness:** in `hooks/lib/native-dispatch.sh`, `source -nt executable` is **true** when the source is newer, so the launcher rejects the generation. This timestamp check cannot detect changed bytes with preserved timestamps. Use `--check` with the same manifest and binary directory to compare source hashes and routes.
- **Managed refresh:** `scripts/wt-done.sh` (`native_activation`) runs `node scripts/build-native.mjs --if-stale --best-effort` on qualifying live checkouts after merges. It does not rebuild separate external manifests. `scripts/harness-doctor.sh` section 35 flags stale managed targets. Activation allows 600 seconds for the whole batch (`WT_DONE_NATIVE_TIMEOUT` overrides it). Two local hooks compiles took 185 and 218 seconds, exceeding the former 180-second limit. A contending build waits up to 300 seconds and checks freshness again; the two-minute stale-lock threshold alone cannot displace a live local builder. A skipped compiler, timeout or build failure warns without failing closeout. Check `node scripts/build-native.mjs --check` from the live checkout before assuming the fast path is active.

### Checklist When Adding or Editing a Compiled Target or Hook
1. Keep all explicit input validation and failure policies in JS source — never rely on compiler-injected type checks as validation.
2. Avoid the ScriptC `v0.5.2` gotchas above (especially `Object.assign([], {...})`, mixed `new Map([...a, ...b])`, destructuring `.map()` on `[]`-initialized arrays, `Set`/`Map` lookup on `null`/`undefined`, and char-by-char `+=` loops on large strings).
3. Declare built-in targets and routes in `lib/native/targets.json`. Implement the subcommand in the dispatcher. `node-hook` reads the generated route table, so don't maintain a second list there. `hooks/tests/native-engine.test.js` checks the inventory, shell lookup and standalone plugin routes.
4. If adding a guard to `bash-all`, update `BASH_ALL_SCRIPTS` in `hooks/bin/hov-hooks.js` (read by `scripts/check-readme-counts.py` and `tests/hook-registrations.test.py`).
5. Add differential cases to `hooks/tests/native-hooks-parity.test.js`.
6. Verify locally before pushing:
   ```sh
   node scripts/build-native.mjs --target hov-hooks --out /tmp/hov-hooks-test/hov-hooks
   HOV_NATIVE_TEST_BIN=/tmp/hov-hooks-test/hov-hooks node --test hooks/tests/native-hooks-parity.test.js
   node scripts/run-native-hook-suites.mjs /tmp/hov-hooks-test/hov-hooks
   node --test hooks/tests/native-engine.test.js
   ```
