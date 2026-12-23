# hov-stack on omp (Oh My Pi)

[omp](https://github.com/can1357/oh-my-pi) is an open-source coding agent (MIT). hov-stack runs on
it beside Claude Code: the same rules, skills, plugins, guards and hov mail, read in place from
this checkout. Nothing is copied into `~/.omp`. The plan behind it is
[`docs/plans/2026-12-10-2356-feat-hov-stack-on-omp-plan.md`](../docs/plans/2026-12-10-2356-feat-hov-stack-on-omp-plan.md).

## Install

1. Get omp. **Where the OS keeps agent CLIs current, let it.** On Omarchy, omp is an Omarchy
   package or a mise tool that `omarchy update` updates; hov-stack uses that omp and does not
   pin it. `omp/OMP_VERSION` names the release hov-stack was tested on (`pin`) and the oldest it
   wires into (`min`). If omp breaks under a new release, it breaks closed: the guard refuses a
   tool it has no decision for, an extension that fails to load stops `hov-omp`, and the doctor
   reports both. hov-stack then moves the pin.

   **Optional, for a machine with no such updater:** `bash scripts/omp-update.sh` installs the
   pinned release itself. It downloads the maker's binary for this platform, checks it against
   the sha256 pinned in `omp/OMP_VERSION` (no match, no install), and puts it at
   `~/.local/share/hov-stack/omp/<version>/omp` (`$XDG_DATA_HOME` moves it). It needs curl, not
   pnpm or bun. `--check` exits 0 when that binary is there and intact.
2. Run `./setup`. With an omp installed it links:
   - `~/.omp/agent/AGENTS.md` to `omp/AGENTS.md`, which imports the rules Claude Code loads;
   - `~/.omp/agent/RULES.md` to `omp/RULES.md`, the short floor omp sends to subagents too;
   - `~/.omp/agent/WATCHDOG.md` to `omp/WATCHDOG.md`, the reviewer-only rubric for omp's live advisor;
   - `~/.omp/agent/agents/` to the read-only `hov-reader` and `hov-collector` agents;
   - `~/.omp/agent/models.yml` to the private overlay's `omp/models.yml`, when that file exists;
   - `~/.local/bin/hov-omp` to `bin/hov-omp`;
   - `~/.local/bin/omp` to `omp/bin/omp`, only where step 1's optional install ran. The wrapper
     runs `hov-omp` on that binary, so omp started by name gets hov-stack's layer.

   A file of your own at one of those paths is left alone, and setup says what to add to it. An
   omp older than the minimum in `omp/OMP_VERSION` is skipped with the update command. An omp that
   will not start is skipped with omp's own reason; for a bun too old, it names the newest bun
   found. Without omp, setup says nothing about it.

   **Omp started by name skips hov-stack's layer** unless the wrapper is first on PATH. On
   Omarchy it is not, by design: the session puts its agent dispatchers and mise shims ahead of
   everything (`default/uwsm/env.d/10-omarchy`), so Omarchy's agents panel, which runs
   `omp --auto-approve`, starts bare omp. There, start omp with `hov-omp`.
3. `scripts/harness-doctor.sh` checks the result (check 10e3): the omp release and where it comes
   from; with the optional install, whether that binary is intact and whether `omp` on this
   shell's PATH and on the desktop session's PATH (`systemctl --user show-environment`) is the
   wrapper; the links; that omp can read its settings; that the extension imports under bun; and
   that every Claude Code deny rule in effect is in a form the omp guard checks.

hov-stack runs omp's tools on the newest bun the host has (the first on PATH, mise's, or
`$BUN_INSTALL/bin`, else `~/.bun/bin`). A pnpm install of omp runs on that bun too (19.5.1 needs
1.4.4, as 19.4.11 did); the release binary carries its own runtime.

## Starting it

Start omp with `hov-omp`. Plain `omp` does the same only where the optional install put the
wrapper first on PATH; elsewhere never run bare `omp`. The launcher adds hov-stack's layer, and every
argument after its own goes to omp:

- `hov-omp`: an interactive session. `hov-omp -p "..."` prints one answer and exits.
- `hov-omp --as NAME`: the session's hov mail name (default `omp-` and the first 8 characters of
  the session id).
- `hov-omp models`, `hov-omp skill list`, `hov-omp config get <key>`: omp subcommands, with the
  same settings and no session flags.

What the launcher adds:

- `omp/hov-omp.yml`, then the private overlay's `omp/overlay.yml`, as omp config overlays
  (`PI_CONFIG_FILES`).
- `omp/extension/index.ts` as the one trusted extension. It delivers hov mail (`05-hov-mail`),
  enforces Claude Code's PreToolUse hooks and deny list on every omp tool call (`10-guards`,
  including `eval`, bash-mounted MCP commands and subagents), runs Claude Code's non-blocking
  lifecycle hooks (`20-hooks`: PostToolUse, PostToolUseFailure, UserPromptSubmit, SessionStart,
  PreCompact, and inline/detached Stop), runs the `loop-breaker` (`30-mods-loop-breaker`)
  and `x-mcp-budget` (`31-mods-x-mcp-budget`, sharing Claude Code's UTC-day ledger) mods, and loads
  Claude Code's shared per-project `MEMORY.md` index (`40-memory`).
- Each Claude Code plugin folder (`omp/lib/plugin-dirs.py`) and `omp/plugin` (the hov MCP
  server plus `/hov-omp:sitrep`, a `side: true` `/btw` status command), so omp loads their skills,
  commands, rules, agents and MCP servers. omp skips their `hooks/hooks.json`; the extension runs
  those hooks instead.
- The HoV Router key, read from Claude Code's `settings.json` into `HOV_ROUTER_KEY`. It is never
  printed.
- The newest bun the host has, first on PATH (`omp/lib/bun.sh`), for omp and every tool it runs.

## Claude Code mods under omp

- `loop-breaker`: `30-mods-loop-breaker.ts` wires omp's events to the mod's own `mods/loop-breaker/hooks/core.ts` (call keys, option parsing, wording), which `register.tsx` imports too, and reads `pluginConfigs["loop-breaker"].options`.
- `x-mcp-budget`: `31-mods-x-mcp-budget.ts` imports prices, the paged-tool list, option parsing and the refusal from the mod's own `register.ts`, caps `max_results`, and shares `$XDG_STATE_HOME/x-mcp-budget/<YYYY-MM-DD>/` with Claude Code.
- `idle-compact`: native omp overlay settings (`compaction.idleEnabled: true`, `compaction.idleThresholdTokens: 100000` in `omp/hov-omp.yml`).
- `read-ceiling-pager`: dropped — omp's `read` tool caps output natively; revisit if sessions flood.
- `agent-radar`: dropped — its band and pane are Claude Code UI; U9/U10's hov roster and U15's statusline cover the need.

## The two model lanes

omp runs on exactly two lanes.

1. **The Google AI Ultra pool** (`google-ai-ultra`), the default model. Sign in once inside omp:
   run `/login`, then choose Google AI Ultra. The sign-in lasts 7 days, after which omp asks you to
   sign in again. This lane talks to Google directly, never through HoV Router or any other proxy,
   and Antigravity CLI's provider stays off (`omp/hov-omp.yml`).
2. **HoV Router** (`hov-router`), on its non-Claude lanes: Codex and Grok. Claude accounts on the
   router serve Claude Code only, so omp never gets Claude models. The lane lives in two private
   files in the overlay (`~/.config/hov-stack/omp/`):
   - `models.yml`: the router's address and one entry per lane. Start from
     [`models.example.yml`](models.example.yml). Lane ids come from the router's route profiles
     (its dashboard's Route lanes page). Each entry needs `thinking.mode: anthropic-adaptive`, or
     every omp thinking level runs at the router's default effort.
   - `overlay.yml`: `enabledModels: [google-ai-ultra/*, hov-router/*]`; `disabledProviders`
     listing `antigravity-cli`, `agents`, `anthropic` and every other provider your shell exports
     a key for (see below); `models.noJudge` and
     `models.noSpotlight`; and `retry.fallbackChains`, keyed `google-ai-ultra/*`, from the pool to
     the router lanes, plus a `smol` chain to a router lane for omp's side requests. A session
     that starts with the pool signed out, or whose pool turn fails, then runs on the router, and
     with both lanes dry omp refuses to start rather than pick another provider.

   Two omp rules shape that file. A list in it replaces `hov-omp.yml`'s list instead of adding to
   it, so `disabledProviders` repeats `antigravity-cli` and `agents`; harness-doctor warns when the
   merged list drops either. And `models.offline` is left off: besides keeping side requests on
   the session's provider, it stops the fallback chain from leaving the pool.

   `enabledModels` limits only the session's model and its fallbacks. omp offers every provider
   it finds a key for to `omp models` and to its side requests, including keys your shell exports
   for other tools (on wm: OpenAI, OpenRouter, Hugging Face). omp has no provider allowlist, so
   list those providers in `disabledProviders` too. `hov-omp models` then shows only
   `google-ai-ultra` (once signed in) and `hov-router`.

## Which repos use the pool

Google's pilot treats pool traffic under its terms for unpaid services. Which repos run on the
pool is a habit, not a setting: public repos, and anything you would publish anyway, use the pool.
Private business and client repos stay on Claude Code, Codex or a router lane
(`hov-omp --model hov-router/<lane id>`).


## Terminal, statusline, and default-harness switch

- **Statusline:** `omp/hov-omp.yml` configures `statusLine` to display the active model lane on the left and the session's hov mail name (`session_name`, set via `pi.setSessionName`) plus tokens/cost/context on the right.
- **WezTerm (`windows/wezterm.lua`):** includes `Default Agent (HOV_DEFAULT_HARNESS)`, `Oh My Pi (omp)`, and `Oh My Pi (continue last)` in both the launch menu and the agent picker (`<leader>a` / `<leader>p` / `Ctrl+Shift+A` / `Ctrl+Alt+A`), and recognizes omp tabs (`π ` titles and `omp`/`hov-omp` processes).
- **Default-harness switch (`HOV_DEFAULT_HARNESS`):** unset (or `claude`), `hov launch`, WezTerm's default agent entry, and `scripts/session-handoff.py pack` target Claude Code. Set `HOV_DEFAULT_HARNESS=omp` in `~/.config/hov-stack/env` to default all three to omp; any other value exits `2` naming the valid values (`claude`, `omp`).

## Tests

- `bash tests/omp-extension.test.sh`: the guard shim against the real hooks and dcg, the tool map
  against omp's tool list, and the eval extractor.
- `bash tests/omp-setup.test.sh`, `bash tests/omp-launcher.test.sh`,
  `bash tests/harness-doctor-omp.test.sh`: setup's omp links, the launcher, and the doctor rows.
