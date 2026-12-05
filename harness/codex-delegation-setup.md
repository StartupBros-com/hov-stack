---
name: codex-delegation-setup
description: "How Claude Code delegates to Codex through the HoV Router pool — channels, model provenance, and auth posture"
metadata: 
  node_type: memory
  type: project
  originSessionId: 5e170b32-0c5c-4d65-b16c-33d8888e5154
---

Codex CLI is optional. Use these channels when a task explicitly calls for Codex; ordinary implementation can stay in the current session or use a native writer. Installing the CLI does not change how agents delegate.

1. **Optional plan handoff** — when the chosen writer is Codex, its host can execute a `/ce-plan` plan with `ce-work` (`codex exec --profile auto`). The plan itself does not select a writer.
2. **`/ce-code-review` + `/ce-doc-review`** — native CE plugin skills; no shell-companion reviewer wiring and no `codex-reviewer` or `codex-doc-reviewer` agents.
3. **`/codex-consult`** (the `/`-only skill `plugins/hov-stack/skills/codex-consult/SKILL.md`) — Ad-hoc read-only second opinion mid-conversation; `env -u OPENAI_API_KEY codex exec -s read-only`; returns Codex's answer verbatim + Claude's agree/disagree synthesis.
4. **No `codex` MCP server.** `~/.claude/settings.json` has no `mcpServers` block; the old server entry survives only in `~/.claude/backups/setup-optimize-20260616/global.settings.json`. Every channel is one-shot `codex exec`; only `/codex-consult` remains as a standalone Claude-side channel. Adding the `codex mcp-server` (`codex` + `codex-reply` tools) is the cleanest path to stateful, multi-round Codex consultation.

**When Codex is selected:** `/codex:rescue` handles an ad-hoc task in the current directory. For a specific worktree, use `codex exec --cd <worktree>`: rescue uses its launch directory as the writable root, even if the prompt names another one. Scripts can use `codex exec --profile auto`. Give the writer an explicit testing directive; the coordinator verifies the diff. Selecting a CLI does not establish which model served the job or replace a required `/pro-gate` review.

**Retired quota preflight (hov-stack#882).** `codex-quota-guard` rewrote or denied a Bash Codex call when the direct ChatGPT account was explicitly exhausted. `codex-pick` gave scripts the same fallback. The top-level provider pin (dotfiles#1002) sends requests through the local pool, which rotates across every ChatGPT account per request.

**Pool traps.** Plain model ids such as `gpt-6.2-sol` route through the pool since hov-router#324. After every router restart the pool's capability profiles fail closed until ordinary traffic primes the Codex catalog (hov-router#325, open; plain-id routing right after a restart is untested). A profile `defaultEffort` overrides the CLI's own `reasoning.effort` and is then rejected as a conflict, so Codex at max or ultra fails through a profile that sets one (hov-router#326, open; the pool profiles set none). Codex cannot decode the pool's `/v1/models` list and falls back to `~/.codex/models_cache.json` (hov-router#1028).

**Provenance boundary.** Claude Code traffic through HoV Router can be served by Anthropic or Codex accounts regardless of the requested Claude label. The statusline's `via <upstream-model>` badge names what served it. Verify the served model family before claiming an independent adversarial pass. `/pro-gate` is the browser-Pro terminal lane and uses a separate pool.

**Auth posture:** The HoV Router Codex pool uses ChatGPT subscriptions. An ambient `OPENAI_API_KEY` (injected by the shell that launches `claude`, not in any static config) only feeds a reachability probe — benign — but is stripped from the codex paths above. To fully silence the `codex doctor` mixed-auth warning, `unset OPENAI_API_KEY` in the claude launcher.

**Historical routing audit (bg job 7be38e52, validated 2026-07-03):**
- **Transport was direct during this audit.** ccflare could not refresh its stored OAuth for `acct-a` after a Codex re-auth rotated the refresh token. The top-level ccflare provider pin described above supersedes that direct setup.
- **Binary was ALSO broken:** bare `codex` resolved to a stale pnpm shim pointing at pruned 0.77.0 (a second stale copy sat in `~/.local/bin`). pnpm's global-bin-dir is `~/.local/bin` (the shims under `~/.local/share/pnpm/` are relics). Fix: `pnpm rm -g @openai/codex && pnpm add -g @openai/codex` (→0.142.5). Note: `pnpm add -g` alone does NOT regenerate an existing stale shim — full remove/add cycle required.
- **Profiles migrated (codex ≥0.142):** `[profiles.*]` tables in config.toml are now a hard error with `--profile`; per-profile FILES instead: `~/.codex/auto.config.toml` (never-ask + workspace-write — the delegation posture) and `~/.codex/yolo.config.toml`.
- **Effort default is `xhigh`** (delegated implementation is the main workload); light passes downshift with `-c model_reasoning_effort="high"` (codex-consult does). `preferred_auth_method = "chatgpt"` pins Pro-plan billing against the ambient `OPENAI_API_KEY`.
- **Execution delegation = plan-artifact handoff now.** ce-work-beta is gone upstream (PR #1013): shell-out orchestration "cost more than the experiment returned" after silent-failure bugs (#949 path-resolution no-op, #950 harness permission block). Sanctioned replacement (upstream PRs #972/#1026): CE 3.17.1 is installed NATIVELY on the codex host (`codex plugin add compound-engineering@compound-engineering-plugin`); flow = `/ce-plan` on Fable → goal-ready plan file → codex host executes `ce-work`/goal-mode at gpt-5.5 xhigh → `/ce-code-review` (native cross-model pass) + `/pro-gate` back on Claude Code. **Validated end-to-end 2026-07-03**: `codex exec --profile auto` + "use the ce-work skill on <plan>" → implementation + tests + ruff + proof-first evidence, exit 0, no commit.
- **Review channel retired too (2026-07-01):** the CE reviewer wiring in channel #2 above is gone — `codex-reviewer-ce-integration.sh` was moved to `~/.claude/git-archive/retired-ce-patches-20260701/` and the `codex-reviewer`/`codex-doc-reviewer` agents were deleted. `/ce-code-review` + `/ce-doc-review` now run as the **native CE 3.17.1 plugin skills** (cross-model pass on the codex host), not the shell-companion integration. On the Claude side only `/codex-consult` (channel #3) remains a standalone `codex exec` path.
- **Economics (upstream retrospective `codex-delegation-best-practices.md`, kept post-removal):** ~4-5k tokens orchestration overhead per batch, ~3-5k saved per unit → the former rule of thumb was **5-7 implementation units**. This was not a comparison of the current fleet's writers. Codex under-tests by 15-43% unless the brief has an explicit testing directive. Delegation is 1.7-2.2× slower wall-clock.
- **Gotcha:** `codex exec "prompt"` can hang forever awaiting stdin EOF in non-TTY shells — always pipe the brief (`- < brief.md`) or `</dev/null`.

**2026-08-17 — LOGIN ON WSL IS BROKEN BY DEFAULT, and the large context window is auth-gated:**
- **`codex login` (browser flow) cannot complete on this box.** Windows→WSL port forwarding is
  dead — a listener on any WSL port answers `HTTP 200` from inside WSL but Windows returns
  `WSL ERROR: UtilAcceptVsock:273: accept4 failed 110` (ETIMEDOUT). So the OAuth redirect to
  `http://localhost:1455/auth/callback?code=…` never reaches the login server, codex waits
  forever, and the session looks like it was cancelled. `codex-login.log` is the tell: it records
  "oauth token exchange succeeded" for every *successful* login, so an attempt with **no new log
  line** never received a callback at all. `--device-auth` does NOT fix this (it survives fine,
  including with stdin at /dev/null — verified; it is not an EOF problem).
- **Workaround (verified end-to-end):** leave `codex login` running, open its auth URL in the
  Windows browser, let the redirect fail, copy the whole `localhost:1455/auth/callback?...` URL
  out of the address bar, and `curl "<that URL>"` **from inside WSL**. Returns `HTTP 302`, writes
  `auth.json`, and `codex login status` flips to "Logged in using ChatGPT". The `state` is bound
  to the running login process, so the URL is single-use and dies with that process.
  Permanent fix is `wsl --shutdown` from Windows.
- **The GPT-5.6 large window is only visible to an AUTHENTICATED catalog fetch.** Logged out, both
  bundled and cached catalogs report `272000/272000` for `gpt-5.6-*`, and since
  `with_config_overrides()` computes `context_window.min(max_context_window)`, *any*
  `model_context_window` override silently collapses back to 272000 and looks inert — this is why
  the widely-circulated `model_context_window = 1000000` advice appears to do nothing. Logged in,
  the server advertises `max_context_window = 872000` and a plain override works natively.
  (1000000 is above the real cap regardless: measured 799,652 accepted / ~999,544 rejected.)
- **`codex debug models` renders the RAW catalog, not the effective window** — it does not reflect
  `model_context_window` at all. Ground truth is
  `grep -ao '"model_context_window":[0-9]*'` on the newest `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`.
  Live values: `828400` effective (95% of 872000), auto-compact at 500000.
- **`~/.codex/config.toml` remains OUT of dotfiles by design** (`$DOTFILES_REPO/codex/README.md`, `$DOTFILES_REPO/codex/sync.sh`);
  dotfiles owns only `hooks.json`. Config changes survive only as local `config.toml.bak.*`.

**Historical account audit (2026-08-26).** The then-direct Codex login still worked, while caam’s only saved Codex profile had an expired or invalid token. The current ccflare pool described above supersedes the direct-account setup.

**Historical account load-balancing note (superseded; retained for incident chronology):** better-ccflare was described as Claude/Anthropic-side only (`ANTHROPIC_BASE_URL=http://localhost:8788` in settings.json env). **Codex-side caam rotation is set up but moot with one account** (2026-06-21): the single Codex Pro account (`personal@example.com`, chatgpt_account_id `<redacted>`) is now backed up as caam profile **`personal`** (`caam backup codex personal`); `caam list codex` shows it as Pro. caam shows a cosmetic 🟡 warning because it reads the 1-hour `id_token` expiry, not the access token (which auto-refreshes on use) — the account is healthy. With only ONE account there is nothing to rotate *to*: when the weekly cap actually hits, the only levers are wait-for-reset, the 2 rate-limit reset credits, or fall back to Claude. Real failover needs a **2nd** GPT-Pro account (`caam backup codex <name2>`). **caam state finalized 2026-06-21:** the stale/expired `claude` caam profile was DELETED (better-ccflare owns Claude, not caam); `gemini` and `opencode` live logins were vaulted as profile `main` each; the `codex` Pro account stays vaulted as `personal`. **caam token-refresh daemon is now durable** via a SYSTEM systemd unit `/etc/systemd/system/caam-daemon.service` (enabled, `active`, mirrors `ccflare-stack.service`: `User=<user>`, `ExecStart=/home/user/.local/bin/caam daemon start --fg`, `Restart=always`, `WantedBy=multi-user.target`) — auto-starts at WSL boot, 5m check / 30m refresh threshold. NOTE on persistence (UPDATED 2026-07-21): the **system** systemd manager (PID 1) runs system units (ccflare-stack, caam-daemon, onwatch). The **user** manager ALSO runs now (`loginctl` Linger=yes for the user), so `~/.config/systemd/user/*` units DO run: `harness-weekly.timer` and `backup-harness.timer` are enabled+active user units. Earlier notes that the user manager was dead (`systemctl --user` "Connection refused") are stale; prefer system units only for boot-critical always-on daemons, but user timers are fine for periodic jobs. (The manager currently shows `degraded` because `pi-auto-update.service` is in a failed state, unrelated to these timers.) The 🟡 warnings in `caam list` are cosmetic (caam reads the short-lived id_token / unknown plan metadata; doctor validates all as logged-in). **onwatch (localhost:9211) is now boot-durable too** (2026-06-21): the old `/init.scope` `while true` bash supervisor was retired and replaced by SYSTEM unit `/etc/systemd/system/onwatch.service` (enabled, active, `/system.slice`) → `ExecStart=/home/user/.onwatch/run-onwatch.sh`, a wrapper that does `set -a; source ~/.onwatch/.env; set +a; exec onwatch --debug` (uses a wrapper, NOT systemd `EnvironmentFile=`, because the .env relies on bash sourcing semantics). Verified: fresh Codex+Anthropic polls land under systemd. So all three services are now durable system units: **ccflare-stack, caam-daemon, onwatch**. **Usage source of truth:** onwatch (`localhost:9211`) live-polls the real account and is accurate (e.g. 5h/7d %); the Windows Codex app can disagree because its token is stale (claims `plus` pre-upgrade) and it shows usage cached from its last request — fix with `codex logout && codex login` on Windows. See [[ce-work-beta-model-invocation]] and [[claude-code-opus48-overload]].

**Served-model catalog snapshot (2026-09-23, dotfiles#1345):** this ChatGPT-login Codex (`preferred_auth_method = "chatgpt"`, no `[profiles.*]`) serves exactly 8 `~/.codex/models_cache.json` slugs: `gpt-6-astra`, `gpt-reserve`, `gpt-5.6-sol`, `gpt-5.6-terra`, `gpt-5.6-luna`, `gpt-daybreak-blue-latest`, `gpt-5.5`, `codex-auto-review`. `ce-code-review`/`ce-doc-review` hardcode `gpt-6-luna`, absent here, and 400/fall back in-process unless a repo sets `cross_model_model: gpt-5.6-luna` in `.compound-engineering/config.yaml` — both skills read that key (`skills/ce-code-review/references/cross-model-review.md:65`). `ce-pov` hardcodes a separate unlisted model, `gpt-6-sol` (`skills/ce-pov/scripts/cross-model-pov.sh:85`); its `SKILL.md` never reads `cross_model_model`, so it stays unfixed and still falls back in-process.
