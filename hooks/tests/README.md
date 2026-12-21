# Hook test harness

Fixture-driven regression tests for the Claude Code hooks in `~/.claude/hooks/`.
Zero dependencies — uses Node's built-in `node:test` runner (Node ≥ 18; this repo
runs v24). Exists because the hooks previously had **no tests**, and a dangling
`require()` silently killed auto-format's fallback for weeks before anyone noticed
(see PR #17). This suite makes hook regressions fail loudly at commit time.

## Run

```bash
bash hooks/tests/run.sh          # from the repo root
# or directly:
node --test hooks/tests/*.test.js
```

Exits non-zero if any test fails. CI runs this exact suite through
`.github/workflows/ci.yml` → "Hook tests" → `bash hooks/tests/run.sh`.

## How it works

- **Black-box** where it counts: `spawn('node', <hook>)`, feed a JSON payload on
  stdin, assert on `{exit code, stdout, stderr}` — exactly how Claude Code invokes
  hooks. Helpers live in `lib/harness.js`; throwaway hooks the dispatcher loads
  live in `fixtures/*.hook.js` (named `.hook.js` so the runner never treats them
  as tests).
- **Hermetic**: every behavior-changing env var (`HOOK_PROFILE`, `HOOK_DISABLED`,
  `CLAUDE_LOOP_GUARD`, `ALLOW_*`, `CLAUDE_PLUGIN_ROOT`, …) is neutralized per spawn.
  Hooks that read `$HOME` (loop-guard state, package-manager
  global config) are redirected to a temp `$HOME` (`os.homedir()` honors it).
- Pure-logic libs (`hook-flags`, `resolve-formatter`, `package-manager`) are
  `require()`d in-process for speed.

## Coverage

| Hook / module | Tested |
|---|---|
| `run-with-flags.js` (dispatcher) | **async run() is awaited** ⭐, sync run(), throwing run() → catch+passthrough, profile/`HOOK_DISABLED` gating, missing script, path-traversal rejection, no-args passthrough |
| `PreToolUse/git-guard.js` | blocks `git add .`/`-A`/`-- .`/`./` (env-stripped, `-C`-aware) but allows a specific `./path`; `push --force`/`-fu`, `reset --hard`, `clean -f`, `branch -D`, `stash drop`; `checkout -f`, `switch -f`/`--discard-changes` and the path forms of checkout (`checkout <commit> -- <path>`, `checkout HEAD .`) blocked, branch switches and `-b`/`-c` creation allowed, a trailing shell comment not read as arguments, path forms allowed mid-rebase while a later destructive segment of the same command is still blocked; `show <commit>:<path>` (or `cat-file -p`) redirected onto that path in any spelling of the redirect or the path (or written there by `show --output`), `reset --merge`, `update-ref -d`, `rm -f`, `reflog expire --expire=now`, `gc --prune=now` (also as `-c gc.pruneExpire=now`), `prune` (an age of `0` counts as `now` in all three, a `-c gc.reflogExpire=now` on `gc` or `reflog expire` counts as the option, and shortened or clustered options are read as git reads them) and `read-tree --reset -u` blocked (also mid-rebase), their harmless forms allowed (a redirect elsewhere or `>>`, `rm --cached -f`, `rm -n`, `gc`, `prune -n`, dated expiry); every rule still applied after a `cd` into a folder it cannot read (`cd "$DIR" && git reset --hard`), which the compiled hook once passed; allows specific `add` + `--force-with-lease`; env-prefix + `git -C` smuggle blocked; commit-on-main blocked / feature-branch allowed; `ALLOW_DESTRUCTIVE_GIT` escape; malformed-input passthrough |
| `PreToolUse/grep-cost-guard.js` | linear, non-executing detection of high-cost paired repeated single-character spans across grep, egrep, ugrep, ug and pcregrep (rg and ripgrep pass through untouched, since the embedded ugrep shim never reaches them, and every denial names `rg` as the retry); exact/bounded/open-ended ERE/BRE forms, `-e`/`--regexp`, opaque `-f` denial, pipelines, explicit wrapper/command positions, shell `-c`, `find -exec`, and path basenames; fixed-string, below-threshold, one-span, `ast-grep`, similarly named, malformed/non-Bash pass-through |
| `PreToolUse/loop-guard.js` | no-op unless opted in; blocks on call-count fence; blocks on wall-clock budget |
| `PreToolUse/peer-loop-guard.js` | hop rule at Claude Code's own limits, native sends only (one session 9 times in the chain passes, 10 is refused; 27 hops pass, 28 is refused); no-progress breaker (8 replies to one session pass, the 9th is refused; 12 and 13 across sessions), reset by work (an edit, a spawn, a mutating Bash command), a human turn or 2 hours of quiet, never by reads; loops that reply from background jobs or from a busy turn's hov mail; socket, name and hov addresses of one session counted together; the 400-a-day ceiling and its 24-hour release; the same-turn latch on either channel; fails open on a missing, corrupt or torn transcript, unparseable stdin, an unwritable HOME and a held lock; one papercut record per refusal with no message body |
| `PreToolUse/pgrep-self-match-guard.js` | checks local full-command queries for wrapper self-matches, including wait loops, regex and exact patterns, signal forms, wrappers, command strings, substitutions and runnable heredocs. It preserves the existing native filter, dynamic-pattern, remote, macOS and operator escape surfaces. A receipt written by Bash enables the waiver per occurrence. The tests cover bare and absolute invocations in both orders, lookup bypasses, stale or corrupt receipts, and missing helpers. The refusal explains first-call activation and offers a bracketed pattern only after verifying it. The legacy matcher has a 3 s budget and is compared with real Linux procps. See [the stand-ins contract](../../harness/pgrep-standins.md) for the separate process-level suite. |
| `statusline-stack/local-statusline.mjs` | requested model stays visible, and a differing main-chain reply renders as `last reply <model>` with its age; unavailable/malformed localhost provenance is silent; short cache is reused across renderer processes; the prompt-cache segment covers warm countdown, cold re-cache cost, stale frames and miss causes; quota `reset due` and weekday clocks; private mode masks the account and hides the session name and id; control and bidi stripping, for gateway labels and for a hostile session name; every row fits `COLUMNS - 4` from 72 columns up and 108 when the width is unknown or unusable, shedding detail in a fixed order; wrapped PR links keep a quota row that fits; PR states as words, glyphs and colours, with draft and closed told apart; truecolour only when `COLORTERM` announces it; linked-worktree naming; the outside-read mark (`on course`, `same gap N×`, `start fresh` drawn once), its levels, and nothing drawn for a kept state or session id that is not in shape |
| `Stop/verify-on-stop.js` | **`stop_hook_active` short-circuit (loop safety)** ⭐; untrusted-dir `.claude/verify.sh` NOT executed (F3); env opt-in + failing verify → block; trusted-root + passing verify → allow; malformed passthrough; **v2 change gating**: docs-only session skips, old-mtime parked dirt skips, fresh code change verifies with `CI=1`, failing typecheck blocks, missing node_modules → environmental block (verify never runs), session commit on clean tree verifies, no-transcript conservative fallback verifies, explicit `CLAUDE_VERIFY_ON_STOP=1` bypasses gating; **timeout**: a verify past `CLAUDE_VERIFY_TIMEOUT_MS` → "TIMED OUT, nothing is verified" block and its background child is gone, a fast exit 124 stays a failure |
| `PostToolUse/auto-format.js` | non-JS passthrough; malformed-JSON passthrough; JS-with-no-formatter passthrough |
| `lib/resolve-formatter.js` + `lib/package-manager.js` | **package-manager loads (no missing-module throw)** ⭐, **fallback resolves without throwing** ⭐, biome/prettier detection, local-bin preference, PM detection (default/lockfile/env) |
| `lib/hook-flags.js` | profile allow/deny, `HOOK_DISABLED` override, empty-id, invalid-profile fallback, `parseProfiles` |
| `lib/workspace-trust.js` | the home directory (realpath key; an existing entry keeps its fields, a missing one gets the default shape; a home missing on disk adds no key) and every `.git`-holding child of `~/SITES` missing trust are seeded (realpath keys, existing fields kept, new entries in Claude Code's default shape) while a plain directory, a hidden repository, a file and an outside entry are not; a linked worktree (real `git worktree add`) is keyed by its main repository, a `.git` file that is not one by itself; on-disk format and mode match Claude Code's write, no temp or lock left; nothing missing takes no lock and rewrites nothing; a held lock defers the write and survives, a released one is taken; a save landing under the lock is built on, not overwritten; a lock lost before the rename aborts it, target and no temp left; the lock is ours only while the same directory and under half the stale age; a `.git` or `commondir` FIFO never blocks the scan; no config is never created; unreadable config is never rewritten; a symlinked config is written through; config-path resolution; SessionStart runs it silently on a host whose overlay `hosts.tsv` declares a role, and leaves the config byte-identical on one with no role |
| `SessionStart/gateway-models-refresh.js` | real HTTP against a fake gateway: filtered list written (mode 600, `{baseUrl, fetchedAt, models}`, atomic, no temp left), trailing-slash base, `CLAUDE_CONFIG_DIR`, settings.json env fallback; skips (discovery off, no/malformed headers, API key, auth token, apiKeyHelper, provider var, Anthropic host, userinfo URL, non-http); 401/500/redirect/garbage/wrong shape/empty/unfiltered/timeout/refused leave the old file byte-identical; 60 s same-baseUrl throttle; hook returns silently before a slow gateway answers; header value never in output |
| `SessionStart/launchpad-advisory.js` | non-git silent; healthy checkout silent; **v2 heal**: parked-with-pushed-tip self-heals to default, detached-with-pushed-tip self-heals, recent-unpushed declines + advisory, tracked-dirt declines + advisory, worktree never healed (rebase phrasing only); up-to-date worktree silent; malformed input silent exit 0 |

| `bin/node-hook` (launcher, `node-hook.test.js`) | skips mise and asdf shim dirs and every `/mnt/*` entry, takes the first real node, falls back to the literal `exec node`; empty and directory-named PATH entries, glob and space characters in PATH, IFS restored, stdin/argv/cwd/exit code/env pass through; **fail open** (#414), under `/bin/sh` and `bash --posix` with a spawn timeout: fd 0 closed starts node on every gated arm with fd 0 still closed (the bash comsub hang was red-first), no `tr` and no `cat` starts node with every byte, `cat` alone missing opens only the loop-guard arm |
| every registered hook command (`hook-launcher-golden.test.js`) | the launcher form in `settings.json` against the pre-launcher `node "<script>"` form over a corpus of allow and deny/ask/rewrite/block payloads per hook: identical stdout, exit code and side-effect files; OLD == OLD first (the comparison is not noise); lever engaged (OLD pays the fake shim, NEW never); **PLANTED NEGATIVES**: a launcher that exits 0 without exec'ing node and one that drops stdin each turn the corpus red; **fail open** (#414): with fd 0 closed and with node but no `tr` or `cat` on PATH, every gated registration matches its OLD form on stdout, exit, stderr and files, node starting once in both (red-first: the old launcher lost the settings-guard ask and the runner-guard deny) |

⭐ = the two regressions from PR #17. Both were verified by negative control
(re-introduce the bug → the marked test fails; restore → green), so they are not
vacuous.

## Not covered yet (deliberately — no silent caps)

- Nothing today. `plugin-auto-update.js` (network / SessionStart), the one hook
  listed here, left the template in #670 option 3 and is a retired stub.

## Adding a test

1. Drop a payload-driven assertion in `<hook>.test.js`:
   ```js
   const { runHook, decisionOf, assertQuietPassThrough } = require('./lib/harness');
   test('blocks X', async () => {
     assert.strictEqual(decisionOf(await runHook('PreToolUse/x.js', { tool_input: { command: 'x' } })), 'block');
   });
   ```
2. For **allow / pass-through** cases spawned as a subprocess use
   `assertQuietPassThrough(res)` — NOT `decisionOf(res) === null`. A crashed hook
   also emits no `decision`, so the `=== null` check would pass green on a broken
   hook; `assertQuietPassThrough` asserts exit 0 **and** empty stdout (every
   standalone entry now routes through `writeHookOutput`, which writes nothing on
   a no-op — issue #1339), so a crash (non-empty stderr echo, wrong exit code)
   still fails loudly. Reserve `decisionOf(...) === 'block'` for block cases (a
   crash yields `null ≠ 'block'`). `assertPassThrough(res, payload)` (stdout ===
   raw input) still exists for asserting that `run()` itself — called in-process,
   not through the spawned entry point — returns its input unchanged.
3. For dispatcher behavior use `runViaFlags(hookId, relScript, profilesCsv, payload)`.
4. For `$HOME`-touching hooks pass `{ env: { HOME: mkTmp(), USERPROFILE: <same> } }`
   (spawned hooks), or wrap in-process calls in a temp-`$HOME` save/restore.

## Related follow-ups (backlog)

- **Fail-loud logging** — a shared `unhandledRejection` guard + JSONL breadcrumb so
  a *silently* broken hook (crash, missing dep) is as visible as a bad decision.
  This suite catches it at commit time; logging catches it in production.
- **Iteration-cap** loop-safety for `verify-on-stop` beyond `stop_hook_active` (now
  asserted): the flag alone cannot cover an unsatisfiable async-wait; pair a hard
  cap with loop-guard as defense-in-depth.
