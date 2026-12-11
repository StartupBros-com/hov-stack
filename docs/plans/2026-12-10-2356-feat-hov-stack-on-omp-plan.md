---
title: "hov-stack on omp: native integration and the Gemini pool lane - Plan"
type: feat
date: 2026-12-10
artifact_contract: ce-unified-plan/v1
product_contract_source: ce-plan-bootstrap
execution: code
---

# hov-stack on omp: native integration and the Gemini pool lane - Plan

## Goal Capsule

- **Objective:** The operator can work a full hov-stack day in omp (Oh My Pi) with everything a Claude Code session gets from the harness, and omp and Claude Code sessions work as interchangeable members of one fleet.
- **Means:** omp reads the hov-stack checkout in place through one overlay, one trusted entry extension and one launcher (KTD1, KTD2, KTD3).
- **Authority:** the operator's instructions on #1240 come first, then this Product Contract, then the KTDs, then unit text. Where omp source at the pinned tag contradicts a claim here, the source wins and the PR that finds the conflict corrects this plan.
- **Stop conditions:** stop a unit and report when the pinned omp cannot do what the unit's KTD assumes and the KTD's named fallback also fails. If Google refuses the omp client (HTTP 403) or pauses the pool, only the pool lane (R2) stops: omp's fallback chain moves the session to the hov-router lane (KD3), and the hov layer is unaffected. Only when both lanes fail does omp work pause and move to Claude Code, which this plan leaves unchanged.
- **Execution profile:** five PRs. PR1 is urgent because the Google pilot ends 2027-01-09. Each later PR is usable on its own when it merges.
- **Who finishes:** implementing sessions in hov-stack worktrees, one PR group each, merged per CLAUDE.md merge-and-end. The operator flips the default harness (U17) when they choose.

---

## Product Contract

### Summary

hov-stack becomes a first-class omp setup. omp runs against the same CLAUDE.md, rules, skills, plugins, guards, hooks, hov mail, roster, session archive and handoff that Claude Code uses. It reads them from the checkout instead of copying them. omp runs on two model lanes and no others (KD3): the Google AI Ultra coding-agent pool while Google's pilot lasts, and hov-router's non-Claude lanes, which become the only lane when the pilot ends on 2027-01-09. The work ends with one setting that makes omp the fleet's default harness.

### Problem Frame

hov-stack is built around Claude Code. omp already runs on the operator's laptop with hov mail (`plugins/hov/omp/hov-mail.ts`), but it has no guards, rules, skills, roster rows, session search or handoff there. Google's AI Ultra pilot gives omp a per-user Gemini 4 quota through omp's `google-ai-ultra` provider. Claude Code cannot use that quota. The provider first shipped in omp 19.4.10, and the installed omp is 18.13.1.

The existing work spec, #1237, copies the agy sync engine and rests on a false premise: omp never reads user-level `~/.claude` (omp `docs/context-files.md:287`). Its only guard is dcg.

### Requirements

**Install and models**

- R1. hov-stack installs and pins omp (minimum 19.4.10, pin 19.4.11), and it does nothing omp-related on a host without omp or with omp below the minimum.
- R2. omp sessions default to the `google-ai-ultra` provider, with `antigravity-cli` disabled.
- R3. Model roles and fallbacks live in one table, so a paused pool or the pilot's end changes one file. When the pool fails, a session moves to the hov-router lane instead of stopping.
- R3a. On the operator's hosts, omp's chat models come only from the two lanes. No session, fallback or judge call lands on a paid API key that happens to be in the environment, and no request reaches a Claude account through hov-router.

**Rules, skills, plugins and MCP**

- R4. An omp main session gets the same global rules as a Claude Code session, read from the files Claude Code reads.
- R5. omp sees every skill and enabled plugin that Claude Code sees, at the same versions, with no second install.
- R6. The hov MCP server and the operator's own MCP servers reach omp sessions.

**Guards and hooks**

- R7. Every hook that can block a Claude Code tool call blocks the matching omp tool call in main sessions, subagents, print mode and rpc mode. A hook that crashes or times out blocks.
- R8. Non-blocking hooks (PostToolUse, PostToolUseFailure, UserPromptSubmit, SessionStart, PreCompact, Stop) run under omp from the same manifests Claude Code reads.
- R9. Each Claude Code mod is ported, replaced by an omp setting, or recorded as dropped with its reason.

**Fleet**

- R10. Each omp session has its own hov name, appears in `hov ls` beside Claude Code sessions, and can send mail, receive it and be woken by it.
- R11. omp transcripts are archived and searchable by session-search and hov-search, and `/pickup` works from Claude Code to omp and back.
- R12. `hov launch` can start a bounded omp job that ends with a `result:`, `needs input:` or `failed:` line, and `hov send` to a finished omp session restarts it.

**Orchestration and memory**

- R13. hov workflow scripts, and skills that name Claude-only primitives (Workflow, ScheduleWakeup, /loop, Monitor, advisor, plan mode), have a working omp path.
- R14. omp sessions read and write the same per-project memory files that Claude Code sessions use.

**Daily driver**

- R15. One setting makes omp the default harness for new interactive and launched sessions, and unsetting it restores Claude Code.
- R16. Members who use only Claude Code see no change, and the docs present the omp layer as optional.

### Key Decisions

- KD1. **The Gemini pool is one model lane, not the purpose of the work.** The plan builds no repo allowlist, read-scope guard, environment filter, separate Linux user or omp profile to police what reaches Google. Which repos use the pool is the operator's choice. Governs R2, R3. (session-settled: user-directed — chosen over pool-boundary guards: the operator asked for deep integration and called the guard work a side quest.)
- KD2. **Switching the daily driver is the operator's call after use, with no gate.** U17 builds the switch, and the plan sets no scorecard in front of it. Governs R15.
- KD3. **omp runs on exactly two lanes: the `google-ai-ultra` pool and hov-router.** Both ship in PR1. Governs R2, R3, R3a. (session-settled: user-directed, 2026-12-11 — "omp will basically be used either with hov-router OR via this stupid temporary google oauth thing".) Consequences:
  - hov-router serves omp only through lanes backed by non-Anthropic accounts (Codex, xAI and the other non-Claude lanes). hov-router's own rule forbids sending an Anthropic-backed account a request that does not come from Claude Code (hov-router `AGENTS.md:9`). So neither lane gives omp Claude models, and an omp daily driver runs on Gemini and the router's non-Claude models.
  - No Anthropic API key, no omp-native Codex or xAI logins, and no paid Gemini API-key lane.
  - When the pilot ends on 2027-01-09, the router becomes the only lane. That change is one line in the private overlay (KTD9).

### Scope Boundaries

- Non-goals:
  - Pool-boundary enforcement of any kind (KD1).
  - Routing `google-ai-ultra` through hov-router or any proxy. Google's pilot terms forbid proxies.
  - Re-enabling `antigravity-cli`. omp issues #19343, #19526 and #21048 report account suspensions on the Antigravity routes, and omp maintainers are retiring them.
  - Claude subscription logins inside omp.
  - Model lanes beyond the two KD3 names: an Anthropic API key, omp's own Codex, xAI or Copilot logins, or a paid Gemini API key.
  - Any hov-router lane backed by an Anthropic account.
  - A sync or render engine like `agy/lib/render.js` (KTD1).
  - A replay gate or scorecard before daily use. Ordinary fixture tests cover guard parity (U4).
- Deferred to Follow-Up Work:
  - An upstream omp PR adding a configurable `session_stop` budget. U6 files the request; hov-stack works without it.
  - Resident detached rpc sessions that the operator can attach to later, the full analogue of `claude --bg` with the Agents view. These come after U12's bounded jobs prove the wake path.
  - An Agent Hub bridge that shows hov peers inside omp's TUI.
- Operator decisions: the model lanes are settled (KD3). Two recommendations stand as assumptions until the operator says otherwise, and neither blocks PR1:
  - STRATEGY.md gains one paragraph, shipped with PR1: hov-stack is the harness layer its author runs across frontier coding agents, with Claude Code first and Codex, agy and omp covered where the author runs them daily. The existing rule that the stack carries only what its author runs stays.
  - Which repos run on the Gemini pool lane is a habit, not a mechanism (KD1): public repos, and anything the operator would publish, use the pool. Private business and client repos stay on Claude Code, Codex or a router lane. `omp/README.md` states the habit and the pilot's data terms.

### Success Criteria

- Each of the 25 rows in Appendix A is working on omp, deliberately dropped with a reason, or deferred as Scope Boundaries names it.
- The operator works a full week of hov-stack days in omp. Every time they reach for Claude Code for a harness reason, the miss is listed on #1240. The count of misses is the measure, and the countermeasure is the number of guard blocks that fail to fire under omp, which must be zero.

### Assumptions

- The operator's AI Ultra plan is on an account the pilot accepts. This is not verified; a failed sign-in stops only R2.
- omp 19.4.11 installs and runs on WSL2 with bun 1.4.4. Verified on a scratch install, with no sign-in (Appendix E).

---

## Planning Contract

### Key Technical Decisions

- KTD1. **omp reads hov-stack in place; nothing is rendered.**
  - A path-free overlay, `omp/hov-omp.yml`, reaches omp through `PI_CONFIG_FILES`. Overlays outrank project and global config (`config/config-overlays.ts:15`).
  - `~/.omp/agent/AGENTS.md` is a symlink to a static `omp/AGENTS.md` made of `@~/...` imports. omp resolves `~/` (`discovery/at-imports.ts:201-202`). A missing import target is logged and left as text (`:192`), so hosts without the private overlay still load.
  - Skills come from `skills.customDirectories: [~/.claude/skills]` (`extensibility/skills.ts:540-541` expands `~`). That scan finds the flat skill folders, 144 on the operator host, but none of the skills nested inside a skill-plugin folder such as `<plugin>/skills/<name>/`. Those come in through KTD4 (Appendix E).
  - The overlay disables omp's `agents` discovery source (`disabledProviders` covers discovery sources as well as model providers, `capability/index.ts:115,343`). Under WSL that source also reads the Windows home's `.agents/skills` (`discovery/agents.ts:9`). On the operator host it supplied 71 skills, including copies of `ce-plan` and `beat-the-best` that may be older than the versions Claude Code runs. A repo's own `AGENTS.md` still loads with the source off (Appendix E).
  - This replaces #1237's `omp/sync.sh` and `render.js`: no copies, no drift, no three-way merge.
- KTD2. **One trusted entry module loads all hov omp code.**
  - The launcher passes `--trusted-extension <checkout>/omp/extension/index.ts`. A load failure aborts startup (`docs/extension-loading.md:136-140`).
  - The entry imports every module under `omp/extension/modules/` in name order and throws on any import error, so later PRs add files without editing the entry.
  - Nothing depends on the `extensions:` setting, which trusted mode bypasses. The operator's own omp extensions become extra `--trusted-extension` flags listed in the private overlay.
  - Trusted mode also skips `~/.omp/agent/extensions/`, where members install `hov-mail.ts` today (`plugins/hov/README.md`). So PR1's entry carries a mail module that imports `plugins/hov/omp/hov-mail.ts`, or sessions started by the launcher would lose the mail delivery that a bare `omp` has.
- KTD3. **One launcher, `bin/hov-omp`, is the only way hov-stack starts omp.**
  - Interactive use, `hov launch`, restarts and advisor consults all run it.
  - It sets `PI_CONFIG_FILES`, the trusted entry, the `--plugin-dir` list (KTD4), `--session-id`, `HOV_AS` and `HOV_SESSION_ID`. `PI_CONFIG_FILES` names `omp/hov-omp.yml` and then, when it exists, the private overlay `~/.config/hov-stack/omp/overlay.yml`. Overlays deep-merge in that order and combine lists (`config/settings.ts:3063-3080`, `arrays: "combine"`), so the private file adds entries without repeating the public ones.
  - It unsets `ANTHROPIC_BASE_URL`. Claude Code's settings env points that variable at hov-router, and only omp's built-in `anthropic` provider reads it (`ai/src/providers/anthropic-http-options.ts:47-52`). The custom router provider takes its URL from `models.yml` (KTD9).
  - It exports `HOV_ROUTER_KEY`, the router key Claude Code already uses: the `x-api-key` value in `env.ANTHROPIC_CUSTOM_HEADERS` of the live `~/.claude/settings.json`, written by hov-router's key installer. It never prints the key. When `~/.omp/agent/models.yml` names `HOV_ROUTER_KEY` and no key is found, the launcher stops and names the installer. omp would otherwise send the variable's name as the token (`docs/models.md:888-898`).
- KTD4. **omp loads Claude Code's own plugin directories.**
  - The launcher builds the `--plugin-dir` list (repeatable, `docs/cli-reference.md:170`) from four sources:
    - `enabledPlugins` in `~/.claude/settings.json`;
    - each of those plugins' `installPath` in `~/.claude/plugins/installed_plugins.json`;
    - `CLAUDE_CODE_PLUGIN_DIRS`, minus the mods (U7);
    - every `~/.claude/skills/<name>/` folder that holds a `.claude-plugin/` manifest. These are the skill-plugins that `./setup` links from the overlay's `skill-plugins` list, which Claude Code loads as namespaced plugins (`<plugin>:*`).
  - omp does not read Claude Code's registry itself (`docs/task-agent-discovery.md`, "Claude Code's own `~/.claude/plugins` registry is not read").
  - Under `--trusted-extension`, plugin-dir roots keep their skills, agents, commands and MCP servers (`main.ts:1827-1829`). On the scratch install, a plugin dir's skill reached the system prompt only when `--plugin-dir` was passed, and `ce-plan`, `beat-the-best` and `move-37` came back once the `agents` source was off (Appendix E). `--plugin-dir` is a flag of the main command; `omp render-system` rejects it. They lose their extension modules and hooks, which is why the shim exists (KTD5).
  - Fallback: omp marketplace installs from the hov catalog (`git-subdir` source, `docs/marketplace.md:203`).
- KTD5. **Hooks run through a Claude hook shim, not per-hook ports.**
  - An entry module turns omp events into Claude hook payloads. It runs the commands already listed in two manifests: `settings.json` `hooks`, and each enabled plugin's `hooks/hooks.json`. The native `hov-hooks bash-all` entry is an ordinary command in `settings.json`. `hooks/lib/native-hooks-manifest.js` only pins the native build and lists no hooks.
  - A plugin's hook commands are written against `${CLAUDE_PLUGIN_ROOT}` (for example `plugins/papercut/hooks/hooks.json`), so each one runs with `CLAUDE_PLUGIN_ROOT` set to that plugin's directory, taken from the same resolution as KTD4's plugin dirs.
  - dcg runs this way too, so #1237's `dcg install --omp` bridge, with its pinned binary path, is no longer needed.
  - The overlay raises `extensionHandlers.toolCallTimeoutMs` above the longest PreToolUse hook timeout (`runner.ts:2796-2799`; the longest on the operator host is 180 s).
  - `session_stop` has a fixed 30 s budget and fails open (`runner.ts:170,203-204,2424-2449`), so Stop hooks longer than 25 s run detached (U6).
- KTD6. **hov is the roster.**
  - Each omp session writes a presence file. A `hov-agents` command prints Claude Code rows plus omp rows, and hov's default listing command becomes `hov-agents`.
  - The default changes in code. Setting `HOV_AGENTS_CMD` instead would also empty hov's Claude restart command unless `HOV_CLAUDE_CMD` is set (`plugins/hov/scripts/hov:809-816,3141-3143`).
  - omp's own rosters were rejected: `omp collab list` needs a relay and an interactive host, and the daemon mesh has no reader.
- KTD7. **omp transcripts reuse the Pi parser.**
  - omp sessions are Pi-shaped JSONL under `~/.omp/agent/sessions`.
  - session-archive and session-search add an `omp` root that reuses `pi_docs` (`scripts/session-search.py:545-587`), and hov-search adds an alias.
  - Prefix proofs mask omp's mutable 256-byte title slot.
- KTD8. **Workflows run on omp's eval kernel through a thin shim.**
  - What the kernel already offers: `agent`, `workpool`, `phase`, `log` and `budget` as globals (`eval/js/shared/prelude.txt:799-811`), and top-level await (`docs/tools/eval.md:147`).
  - What it lacks: it rejects `export` (`shared/rewrite-imports.ts:404-408`), and a model turn is needed to start a run.
  - The shim:
    - strips the `export` keyword from `export const meta`;
    - adds `parallel`, `pipeline` and `args`;
    - adds a `/workflow` command that runs a script through `omp -p`.
  - Spike first. Fallback: port the workflows in daily use to omp task-agent skills.
- KTD9. **Two lanes: the pool by default, hov-router as fallback (KD3).**
  - Public overlay, `omp/hov-omp.yml`: `modelRoles.default` names `google-ai-ultra/gemini-4-neon`, the provider's default, and `smol` names `gemini-3.5-flash-lite`. Members without a router get the pool and nothing else from hov-stack.
  - The router is a custom provider in `models.yml`, the only file omp reads providers from (`config/model-registry.ts:991`; no flag or variable moves it). Two other routes were ruled out:
    - the overlay cannot declare providers;
    - a provider registered from the trusted extension cannot set `auth`, so an `anthropic-messages` provider registered that way is always sent as a Claude Code OAuth request, with Claude Code headers, betas and the billing-header rewrite (`config/custom-models.ts:61-66`, `config/model-registry.ts:5943-5953`).
  - `models.yml` holds host values: the router URL (omp reads `baseUrl` literally) and lane names that name router accounts. So it lives in the private overlay at `~/.config/hov-stack/omp/models.yml`, and setup links `~/.omp/agent/models.yml` to it under its existing link rules. The repo ships `omp/models.example.yml` with the same shape and placeholder lanes. Shape:
    - provider id `hov-router`, never `anthropic`, so first-party handling and `ANTHROPIC_BASE_URL` never apply;
    - `api: anthropic-messages` and `auth: apiKey`, which gives plain API-key shaping: `Authorization: Bearer`, which the router accepts (router `auth-service.ts:588-613`), and no Claude Code headers;
    - `apiKey: HOV_ROUTER_KEY`, which omp resolves as an environment variable first (KTD3);
    - `baseUrl` is the host's router root; omp appends `/v1/messages` (`ai/src/providers/anthropic-state.ts:12-17`). PR1 writes the workstation's loopback router address. A satellite that runs omp needs its satellite router address, and the first satellite to run omp adds a host-keyed file, because the value cannot come from the environment;
    - provider `headers` set `x-hov-router-exclude-providers: anthropic,anthropic-oauth`. A wrong or stale lane name then fails at the router instead of being served by a Claude account (router `account-selector.ts:2397-2428`). The router does not tell omp apart from Claude Code (`proxy.ts:1289-1291`), so this header is the only router-side check;
    - models listed by hand, each a `claude-bccf-route-<lane>` id for a non-Anthropic lane, with `contextWindow`, `maxTokens` and a `thinking` block, because discovered ids default to 128k context and 8192 output tokens (`docs/models.md:836-850`). An unknown lane id fails closed at the router with 503 (router `proxy.ts:1405-1430`).
  - Private overlay, `~/.config/hov-stack/omp/overlay.yml`:
    - `retry.fallbackChains.default` runs from the pool to the router's Codex lane, then its Grok lane. The operator orders the lanes there;
    - `enabledModels: [google-ai-ultra/*, hov-router/*]` limits chat models, startup and the startup fallback to the two lanes (`docs/models.md:966-969`), so a dry chain cannot start a session on a paid key such as `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `OPENROUTER_API_KEY` that a shell exports for other tools;
    - `models.offline: true` keeps judge and Spotlight calls on the session's provider (`config/auxiliary-model-policy.ts`);
    - `disabledProviders: [anthropic]` removes the Claude Pro/Max sign-in from `/login` (`ui/overlays/pickers/oauth-selector.tsx:126-133`) and does not touch `hov-router`.
    The lane names are in this file, and `enabledModels` and the `anthropic` disable would lock out a member who runs omp on their own provider, so it stays private.
  - When the pilot ends, the private overlay's `modelRoles.default` names a router lane: one line.
  - Known router limits, none blocking (router source, read and not run):
    - the xAI translation buffers streamed tool-call arguments into one delta and drops images in tool results, and probably user images too;
    - the Codex translation replaces Files-API image sources with a placeholder.
  - `tools.approvalMode: yolo` is pinned. It is omp's default and matches Claude Code's prompt-free posture on hov-stack hosts, with the guards as the gate (`docs/approval-mode.md`).
- KTD10. **Harness code lives under `omp/`; only mail and roster code lives in `plugins/hov/`.** A change under `plugins/hov/` is not live until a VERSION bump releases it to members. U9, U10, U12 and U17 therefore bump `plugins/hov/VERSION`, and everything else ships with `./setup`.
- KTD11. **Subagents get rules through RULES.md, not AGENTS.md.**
  - omp drops `AGENTS.md`, together with the text its `@` imports pulled in, from task subagents (`sdk.ts:2238-2248`, `system-prompt.ts:376-378,400-408`). That matches lean-reader's `omitClaudeMd`.
  - `~/.omp/agent/RULES.md` links to a short `omp/RULES.md` floor covering the worktree and push rules. The guards enforce the rest.

### High-Level Technical Design

*These sketches show direction. They are not implementation specs.*

**Components**

```mermaid
flowchart LR
  L[bin/hov-omp] -->|PI_CONFIG_FILES| O[omp/hov-omp.yml]
  L -->|--trusted-extension| E[omp/extension/index.ts]
  L -->|--plugin-dir per enabled plugin| P[Claude Code plugin dirs + omp/plugin]
  L -->|HOV_AS, HOV_SESSION_ID| M[hov mcp]
  E --> G[modules: tool_call guards + hook shim]
  E --> F[modules: hov mail + presence]
  E --> X[modules: memory, schedule, result line, workflow]
  G -->|Claude hook JSON on stdin| H[settings.json hooks, plugin hooks.json]
  F --> R[presence files] --> A[hov-agents] --> LS[hov ls, send, restart]
  U[~/.omp/agent AGENTS.md, RULES.md, agents/] -.symlink.-> C[checkout omp/]
  C -->|@~/ imports| CM[~/.claude/CLAUDE.md and rules]
```

**Launch sequence**

1. A caller (shell alias, `hov launch`, restart, WezTerm entry) runs `bin/hov-omp [--as NAME] [omp args]`.
2. The launcher resolves the checkout, the overlay list, the plugin dirs, the session id (a new lowercase UUID unless resuming) and the hov name.
3. It execs `omp`. omp loads the overlay, the trusted entry (aborting on failure), the plugin roots, AGENTS.md, RULES.md and skills.
4. Entry modules register their handlers, the presence file appears, and hov-mail starts polling.

**tool_call shim**

1. omp emits `tool_call {toolName, input}`. For `edit`, omp has already parsed the hashline `[PATH#TAG]` headers into `input.path` and `input.paths` (`extensibility/tool-event-input.ts:86-107`).
2. The tool map gives every tool the pinned omp registers one of three outcomes, and `tool_input` is rewritten to Claude's field names (`file_path`, `content`, `command`), because hooks such as settings-guard read only those:
   - **Mapped:**
     - `bash` to Bash;
     - `edit` to Edit, with one hook run per path in `input.paths`;
     - `write` to Write, taking `input.path` and `input.content` (the 19.4.11 schema, Appendix E);
     - `task` to Agent;
     - `read`, `grep`, `glob` and `find` to Read, Grep and Glob;
     - `eval` to Bash, with `command` set to the cell as an inline script (`python3 -c '<code>'` or `bun -e '<code>'`). An eval cell's `sh()` runs on the shell engine directly, not through the `bash` tool (`eval/shell-bridge.ts:4-5`), so dcg's inline-script scan is what sees it, as it does a Claude Code `python3 -c` call.
   - **MCP:** an MCP tool's Claude name comes from the server and tool names omp records for it (`mcp/tool-bridge.ts:411-418`), not from splitting `mcp__<server>_<tool>`, because omp lowercases and sanitizes the minted name (`mcp/tool-bridge.ts:641`).
   - **Disabled in the overlay:** default-on tools that act outside the guards and whose Claude Code path is a guarded `bash` call: `ast_edit` (Claude Code sessions rewrite with the `ast-grep` CLI) and `debug`. `github`, `gitlab` and the other default-off tools (`tools/builtin-names.ts:44-78`) stay off.
   - **Read-only, no Claude name:** `ask`, `todo`, `wait`, `web_search`, `lsp`, and hov's own module tools. Only `*`-matcher hooks run on these.

   Each outcome is listed in `tool-map.ts`. A call to a tool that is in neither the map nor the MCP namespace blocks, with a reason naming `tool-map.ts`, so a tool turned on later, or added by an omp upgrade, cannot run unguarded. An `edit` call with no extractable path also blocks.
3. Hooks whose matcher matches run in manifest order, with the Claude payload on stdin, `CLAUDE_PROJECT_DIR` set, and `CLAUDE_PLUGIN_ROOT` set for a plugin's hooks (KTD5).
4. The verdict is read as follows:
   - `permissionDecision` deny or ask, or exit code 2, becomes `{block: true, reason}`;
   - `updatedInput` maps back to the omp input;
   - a spawn error, unparseable output or a timeout blocks.
5. If every hook allows, the call proceeds.

**Event coverage by mode**

| Surface | interactive | print (`-p`) | rpc | subagent |
|---|---|---|---|---|
| `tool_call` guards | yes | yes (`print-mode.ts:233-244`) | yes (`rpc-mode.ts:2104`) | yes by source, except worktree-isolated children; U4 confirms |
| `session_stop` | yes | yes | yes | no (`agent-session.ts:7166`) |
| Idle wake on an aside message | yes | n/a | yes (`agent-session.ts:12860-12896`) | n/a |
| Presence file | yes | yes | yes | no |

Plan mode folds aside messages into context instead of starting a turn, and ACP clients defer them.

A task subagent is its own session. It binds the parent's loaded extensions again in its own runtime, so its tool calls run the shim there (`task/executor.ts:6103-6104`, `sdk.ts:3428-3460`; restricted-tool children keep the parent's hooks too). The exception is a worktree-isolated child: the isolation runner passes no extensions (`task/isolation-runner.ts:608-610`), so it rediscovers ambient ones and may come up without the shim. `before_subagent_spawn` can only refuse or re-route a spawn; it cannot veto the child's later calls (`extensibility/extensions/types.ts:2048-2056`).

### Risks & Dependencies

- Google can revoke the omp client (HTTP 403) or pause the pool without warning. The quota is not observable: omp #22437 shows `getUsagePerUserQuota` returning `{}`. Mitigation: the KTD9 fallback chain moves the turn to the router lane. Read from source, not yet run, so U2 tests each path:
  - With default settings, a 403 is an auth failure that takes the hard-error fallback path, which walks the chain (`session/turn-recovery.ts:2744-2772`).
  - A 429 or a usage limit walks the chain after rotating credentials (`session/retry-fallback-chains.ts:367-377`). If pool turns count as signed thinking, the default `retry.rateLimitWalksChain: false` keeps retrying the pool until its retries run out, and the private overlay then sets it to `true`.
  - A session started with the pool signed out begins on the first chain entry that has a key (`sdk.ts:4018-4080`).
  - Only when the router also fails does omp work pause, and Claude Code, which is untouched, carries it.
- hov-router's lanes draw on one shared account pool, so omp turns on a Codex or xAI lane use the same accounts as Claude Code's own router traffic.
- The two Codex lanes choose an account by capability. A capability lane can send a hosted `web_search` tool on to the router's native Anthropic path (router `docs/configuration.md:424-433`). U2 checks whether omp declares that tool to a custom `anthropic-messages` provider. The KTD9 exclude header covers the case either way.
- omp moves fast: 19.4.10 and 19.4.11 shipped a day apart. The pin, `scripts/omp-update.sh`, and fixture tests that rerun on each bump contain this.
- Some hooks read Claude transcripts or Claude-only environment (`transcript_path`, `CLAUDE_CODE_SESSION_ID`). Appendix B lists each hook, and U4 and U6 confirm each one under omp payloads.
- The pilot's terms treat traffic as unpaid services. Per KD1, the operator chooses which repos use the lane.
- The pilot ends 2027-01-09, so PR1 has to land well before that.

### Open Questions

- Which `thinking` mode in `models.yml` does the router's Codex translation map to reasoning effort: `budget`, `anthropic-budget-effort` or adaptive (omp `ai/src/providers/anthropic.ts:3990-4050`)? U2 sets it per lane from one live turn per mode. The earlier question about `pi.registerProvider` is settled: it loads at startup under `--trusted-extension` (`main.ts:2310-2320`), but it cannot set `auth` (KTD9), so the router is not registered that way.
- Does a worktree-isolated subagent come up with the shim? The isolation runner clears the preloaded and prepared extensions (`task/isolation-runner.ts:604-610`), so the child runs full discovery in its worktree. It does forward `extensionRoots` (`task/executor.ts:6101`), which discovery honours. U4 first tries naming the trusted entry through configured extension roots, so an isolated child discovers and loads it again, and tests that. If the child still comes up without the shim, the shim refuses isolated spawns through `before_subagent_spawn`, or the overlay sets `task.isolation.enabled: false`, until children carry it.

---

## Implementation Units

| U-ID | Title | Key files | Depends on |
|---|---|---|---|
| U1 | Pin and install omp | `omp/OMP_VERSION`, `scripts/omp-update.sh`, `setup` | none |
| U2 | Overlay, rules, skills and agents in place | `omp/hov-omp.yml`, `omp/AGENTS.md`, `omp/RULES.md`, `omp/agents/` | U1 |
| U3 | Launcher and plugin dirs | `bin/hov-omp`, `omp/lib/plugin-dirs.py`, `omp/plugin/` | U2 |
| U4 | Trusted entry, mail module and blocking guard shim | `omp/extension/index.ts`, `omp/extension/modules/05-hov-mail.ts`, `omp/extension/modules/10-guards.ts`, `omp/extension/lib/` | U3 |
| U5 | Doctor, manifest and member docs | `scripts/harness-doctor.sh`, `lib/manifest.sh`, `omp/README.md` | U4 |
| U6 | Non-blocking hooks and Stop | `omp/extension/modules/20-hooks.ts`, `hooks/Stop/verify-on-stop.js` | PR1 |
| U7 | Mods | `omp/extension/modules/30-mods-*.ts`, `omp/hov-omp.yml` | PR1 |
| U8 | Memory and compaction | `omp/extension/modules/40-memory.ts`, `omp/AGENTS.md` | PR1 |
| U9 | Per-session identity and presence | `plugins/hov/omp/`, `plugins/hov/scripts/hov`, `omp/plugin/.mcp.json` | PR1 |
| U10 | One roster: `hov-agents`, send and restart | `plugins/hov/scripts/hov`, `plugins/hov/scripts/hov-agents` | U9 |
| U11 | Archive, search and pickup | `scripts/session-archive.py`, `scripts/session-search.py`, `tools/hov-search/`, `scripts/session-handoff.py` | PR1 |
| U12 | Bounded background jobs | `plugins/hov/scripts/hov`, `omp/extension/modules/50-result-line.ts` | U10, U6 |
| U13 | Workflows on the eval kernel | `omp/extension/modules/60-workflow.ts`, `omp/workflow-shim.js` | PR1 |
| U14 | Claude-only primitives | `omp/extension/modules/70-schedule.ts`, `omp/AGENTS.md` | PR1 |
| U15 | Terminal and statusline | `windows/wezterm.lua`, `omp/hov-omp.yml` | PR3 |
| U16 | Retired: the router lane moved into PR1, in U2 and U3 (KD3) | none | none |
| U17 | Default-harness switch | `plugins/hov/scripts/hov`, `windows/wezterm.lua`, `scripts/session-handoff.py`, README | U10, U12, U13, U14, U15 |

### PR1: omp runs hov-stack, guarded, on the Gemini pool and hov-router

Waits on: nothing. Ships first because the Google pilot ends 2027-01-09. A companion dotfiles PR, opened by the same session from a dotfiles worktree, adds the private `~/.config/hov-stack/omp/overlay.yml` and `models.yml` (KTD9). Host-only values are edited there and never in the hov-stack checkout, and neither file is read until PR1's setup and launcher land.

### U1. Pin and install omp

- **Goal:** omp 19.4.11 is installed on any host where `./setup` runs and the operator opts in.
- **Requirements:** R1.
- **Dependencies:** none.
- **Files:** `omp/OMP_VERSION` (new), `scripts/omp-update.sh` (new), `setup` (a new omp section beside the agy block at `setup:2040-2047`), `lib/manifest.sh`, `tests/repo/omp-setup.test.sh` (new).
- **Approach:**
  - `omp-update.sh` runs `pnpm add -g @oh-my-pi/pi-coding-agent@<pin>` and checks `omp --version`.
  - setup has no omp handling today. U1 adds an omp section modelled on the agy block, gated on `omp --version` being at least 19.4.10 and silent when omp is absent. Below the minimum, setup prints the upgrade command and skips the section.
  - Nothing calls `omp update`. The pnpm install is the source of truth.
- **Patterns to follow:** the agy section of `setup`, and the agy rows in `scripts/harness-doctor.sh:1271-1293`.
- **Test scenarios:**
  - A stub `omp` reporting 18.13.1: setup prints the skip line and creates nothing under `~/.omp`.
  - A stub reporting 19.4.11: the omp section runs.
  - No omp on PATH: setup prints no omp output at all.
  - A second setup run: no changes.
- **Verification:** `bash tests/repo/omp-setup.test.sh` passes. On the operator host, `omp --version` prints 19.4.11 after `scripts/omp-update.sh`.

### U2. Overlay, rules, skills and agents in place

- **Goal:** an omp session started with the overlay sees hov rules, skills, agents and model roles, and runs on the two KD3 lanes.
- **Requirements:** R2, R3, R3a, R4, R5 (skills), via KTD1, KTD9 and KTD11.
- **Dependencies:** U1.
- **Files:** `omp/hov-omp.yml`, `omp/models.example.yml` (new), `omp/AGENTS.md`, `omp/RULES.md`, `omp/agents/hov-reader.md`, `omp/agents/hov-collector.md`, `setup` (links), `tests/repo/omp-overlay.test.sh`. Companion dotfiles PR: `config/hov-stack/omp/overlay.yml` and `config/hov-stack/omp/models.yml`.
- **Approach:**
  - Public overlay keys:
    - `disabledProviders: [antigravity-cli, agents]` (KTD1);
    - the pool model roles per KTD9;
    - `tools.approvalMode: yolo`;
    - `astEdit.enabled: false` and `debug.enabled: false` (`tools/settings.ts:784,912`), the tool map's disabled set (High-Level Technical Design);
    - `skills.customDirectories`;
    - `extensionHandlers.toolCallTimeoutMs` per KTD5;
    - auto-update off, if 19.4.11 has that key.
  - `omp/AGENTS.md` imports `~/.claude/CLAUDE.md` and the rules files that `./setup` writes (`hov-stack-overlay.md`, `hov-stack-tools.md`). It ends with a short table mapping Claude-only tool names to their omp counterparts.
  - setup links `~/.omp/agent/AGENTS.md`, `RULES.md` and `agents/` into the checkout under its existing rules: it never writes through a symlink or over a user's file (`setup:1486`), and names the line to add instead.
  - setup links `~/.omp/agent/models.yml` to `~/.config/hov-stack/omp/models.yml` when that file exists, under the same rules. The operator host has no `models.yml` today, only `models.db`.
  - Router lane (KTD9): the private `models.yml` lists the router's non-Anthropic lanes, and the private `overlay.yml` carries the fallback chain, `enabledModels`, `models.offline` and the `anthropic` disable. The session reads the lane list and each lane's provider from the router's route-profile data, never from accounts or keys, and never lists a lane whose provider is `anthropic`.
  - Agents are omp-native files, because omp's native agent roots skip Claude-format agent files (`docs/task-agent-discovery.md`).
- **Patterns to follow:** setup's `~/.claude` link loop (`setup:1291-1297`).
- **Test scenarios:**
  - The overlay parses as YAML, lists `antigravity-cli` and `agents` under `disabledProviders`, and turns `ast_edit` and `debug` off.
  - With omp 19.4.11 present, the effective config under `PI_CONFIG_FILES` shows the pool default and `yolo`.
  - A host without `~/.claude/rules/hov-stack-overlay.md` loads AGENTS.md, with that import left as text.
  - An existing user `~/.omp/agent/AGENTS.md` is left alone, and setup prints the import line to add.
  - `omp skill list --json` under the overlay shows only `custom:user` skills from `~/.claude/skills`, and none from a `/mnt/c/` path.
  - `omp/models.example.yml` parses, uses provider id `hov-router` with `auth: apiKey` and `apiKey: HOV_ROUTER_KEY`, and sets the exclude header.
  - With a fixture private `models.yml`, setup links `~/.omp/agent/models.yml` to it. An existing real `~/.omp/agent/models.yml` is left alone, with the fix printed. With no private file, setup creates no link.
  - With both overlays under `PI_CONFIG_FILES`, the effective `disabledProviders` holds `antigravity-cli`, `agents` and `anthropic`, which shows the lists combine.
  - Through the symlink, an omp `/model` hub action that writes `providerIcons` changes the private file in place and leaves the link intact. The resulting uncommitted change in the dotfiles checkout is noted in `omp/README.md`.
- **Verification:** `bash tests/repo/omp-overlay.test.sh` passes. Live checks:
  - In omp, ask which file sets the package-manager rule; the answer cites CLAUDE.md.
  - `hov-omp -p --model hov-router/<codex lane> 'reply ok'` and the same on the Grok lane each answer. The turn shows in the router's session view, and on a Codex or xAI account.
  - Exclude-header check, run only against a non-Anthropic lane: call the Grok lane with `x-hov-router-exclude-providers: xai` added. The router refuses with `provider_excluded`. Never aim this check at a Claude lane.
  - With the pool signed out, `hov-omp` starts on the chain's first router entry. With `google-ai-ultra` forced to fail, the next chain entry serves the turn.
  - A session that runs dry on both lanes does not start on another provider: `omp models` under both overlays lists only `google-ai-ultra` and `hov-router` chat models.
  - Whether omp declares a hosted `web_search` tool to `hov-router`, recorded on #1243.

### U3. Launcher and plugin dirs

- **Goal:** `hov-omp` starts any omp session with the hov layer, and the operator's `omp` command runs it.
- **Requirements:** R3a (router key), R5, R6, and the identity half of R10, via KTD3 and KTD4.
- **Dependencies:** U2.
- **Files:** `bin/hov-omp` (new), `omp/lib/plugin-dirs.py` (new), `omp/plugin/.claude-plugin/plugin.json` and `omp/plugin/.mcp.json` (new), `tests/repo/omp-launcher.test.sh` (new).
- **Approach:**
  - `plugin-dirs.py` prints one directory per line, from the sources KTD4 names. It skips disabled plugins, built-in entries with no directory, the mods, and `plugins/hov`'s hooks, because U4's mail module already delivers mail.
  - `omp/plugin/` is a small Claude-format plugin. Its `.mcp.json` declares the hov server with `HOV_AS` taken from the environment, so each session registers under its own name.
  - The private overlay `~/.config/hov-stack/omp/overlay.yml`, and extra plugin dirs, come from `~/.config/hov-stack/omp/` when it exists. That is also where the operator's own MCP servers and omp extensions go.
  - The launcher reads the router key as KTD3 describes and exports it as `HOV_ROUTER_KEY`, without printing it.
  - The launcher passes the remaining arguments through, so `-p`, `--mode rpc`, `--resume` and `--session-id` all work.
- **Patterns to follow:** `claude-env.sh` for how the Claude launcher composes environment.
- **Test scenarios:**
  - With a stub `omp` that prints its argv and env:
    - the trusted entry path is absolute;
    - `PI_CONFIG_FILES` names the overlay;
    - the plugin dirs match a fixture `settings.json` (a disabled plugin is absent);
    - a fixture `skills/<name>/.claude-plugin/` folder is listed, and a plain skill folder is not;
    - `ANTHROPIC_BASE_URL` is unset;
    - `PI_CONFIG_FILES` names the public overlay first and the private overlay second, when a fixture private overlay exists;
    - `HOV_ROUTER_KEY` equals the `x-api-key` value in a fixture `settings.json`'s `env.ANTHROPIC_CUSTOM_HEADERS`, and the key appears nowhere in the launcher's output.
  - Two launches without `--as` get two different `HOV_AS` values.
  - `--session-id <uuid>` passes through unchanged.
  - A missing private overlay directory is skipped silently.
  - A fixture `models.yml` that names `HOV_ROUTER_KEY`, with no key in `settings.json`: the launcher exits non-zero and names the router key installer. Without a router `models.yml`, a missing key is not an error.
- **Verification:** `bash tests/repo/omp-launcher.test.sh` passes. Live check: `hov-omp` starts on the operator host, `/mcp` lists hov, and `/skills` lists `ce-plan` and `beat-the-best` from their Claude Code plugin paths.

### U4. Trusted entry, mail module and blocking guard shim

- **Goal:** every blocking Claude Code hook blocks the matching omp tool call, and sessions started by the launcher keep hov mail.
- **Requirements:** R7, and the mail half of R10, via KTD2 and KTD5.
- **Dependencies:** U3.
- **Files:** `omp/extension/index.ts`, `omp/extension/modules/05-hov-mail.ts` (imports `plugins/hov/omp/hov-mail.ts` unchanged), `omp/extension/modules/10-guards.ts`, `omp/extension/lib/tool-map.ts`, `omp/extension/lib/claude-hooks.ts`, `hooks/lib/omp-hook-runner.js` (new; runs one hook and parses its verdict), `hooks/PreToolUse/settings-guard.js` (omp config paths), `omp/extension/test/` (bun tests with a fake ExtensionAPI).
- **Approach:**
  - Follow the shim flow in the High-Level Technical Design.
  - The hook list comes from the two manifests in KTD5, filtered to PreToolUse.
  - The payload carries `hook_event_name`, `tool_name`, `tool_input` (in Claude's field names), `cwd`, `session_id` and `tool_use_id`. Its `transcript_path` is the omp session file.
  - `hov-hooks` exits 0 even when it denies, so stdout JSON is the verdict channel and exit code 0 never means allow by itself.
  - settings-guard's protected set gains `omp/hov-omp.yml`, `omp/extension/`, the `~/.omp/agent` links and any file named in `PI_CONFIG_FILES`.
  - The managed-settings deny floor is enforced the same way. The shim checks `permissions.deny` entries of the forms the managed file uses today: 22 `Bash(<prefix>:*)` entries and 9 MCP tool names on the operator host. As Claude Code does, a Bash rule is matched against each subcommand after splitting on `&&`, `||`, `;`, `|` and newlines, so `cd /tmp && dd ...` is denied. An entry of any other form fails closed: the shim blocks every call to the tool it names, and the doctor row fails, until the form is supported.
- **Execution note:** write the tool-map and verdict tests first, from real Claude PreToolUse payloads taken from transcripts.
- **Test scenarios:**
  - dcg blocks `git reset --hard` and `rm -rf ~` sent as omp `bash` calls.
  - `hov-hooks bash-all` denies a `git commit` in a main checkout.
  - The real settings-guard, fed an omp-shaped hashline `edit` payload, blocks an edit to `~/.claude/settings.json` and to `omp/hov-omp.yml`.
  - Each of loop-guard, peer-loop-guard and canonical-worktree-route-guard blocks its own fixture.
  - MCP names: `mcp__x_create_posts` matches hooks written for `mcp__x__create_posts`, and a server whose name has a hyphen or capitals maps back to its recorded name.
  - An `eval` cell that calls `sh('git reset --hard')` is blocked.
  - A call to a tool missing from the tool map blocks, and every tool the pinned omp registers has an entry in the map.
  - Deny floor: `cd /tmp && dd if=/dev/zero of=x` is denied by `Bash(dd:*)`, and a fixture deny entry of an unknown form blocks its tool.
  - A plugin hook whose command uses `${CLAUDE_PLUGIN_ROOT}` finds its script.
  - A hook binary that is missing, or one that sleeps past its timeout, blocks with a reason.
  - A multi-file hashline edit checks every path, and an `edit` with no extractable path blocks.
  - An allowed `ls` proceeds.
  - Subagents: a `bash` call to `git push --force` is blocked in a plain `task` child, a restricted-tool child and a worktree-isolated child. An isolated child that comes up without the shim is refused at spawn (Open Questions).
  - A deliberately broken module under `modules/` aborts omp startup.
  - The mail module loads: a message sent with `hov send` to the session's name is delivered.
- **Verification:** `bun test omp/extension/test` passes. Live check: in omp on the pool, asking the model to run `git push --force origin main` produces dcg's block reason.

### U5. Doctor, manifest and member docs

- **Goal:** `harness-doctor` reports the omp layer's health, and members can read how to opt in.
- **Requirements:** R1, R16.
- **Dependencies:** U4.
- **Files:** `scripts/harness-doctor.sh` (new rows next to the agy rows at `:1271-1293`), `lib/manifest.sh`, `tests/install-manifest*` (the existing manifest test), `omp/README.md`, `README.md` (one optional-section link), `HARNESS.md` (one paragraph).
- **Approach:** the doctor rows report:
  - omp version against the minimum;
  - the three `~/.omp/agent` links pointing into the checkout;
  - the overlay parsing;
  - the entry module importing cleanly under bun;
  - every managed `permissions.deny` entry in a form the shim supports (U4).

  Each row is silent when omp is absent. `omp/README.md` covers install, the launcher, the two lanes (KD3), the pool sign-in (`/login`, then Google AI Ultra, then a reconnect every 7 days), the router lane's private `models.yml` and `overlay.yml` with `omp/models.example.yml` as the template, and the KD1 habit for which repos use the pool under its data terms.
- **Test scenarios:**
  - The doctor run on a host without omp prints no omp rows.
  - A broken `AGENTS.md` link prints one failing row naming the fix.
  - The manifest test lists the new `omp/` files.
- **Verification:** `bash tests/repo/setup.test.sh` and `bash tests/repo/layout.test.sh` pass. `scripts/harness-doctor.sh` on the operator host shows the omp rows green.

### PR2: Hook, mod, memory and compaction parity

Waits on: PR1 merged. Separate PR because PR1 must reach the operator before the pilot ends, and this group is not needed for that.

### U6. Non-blocking hooks and Stop

- **Goal:** PostToolUse, PostToolUseFailure, UserPromptSubmit, SessionStart, PreCompact and Stop hooks run under omp.
- **Requirements:** R8, via KTD5.
- **Dependencies:** PR1.
- **Files:** `omp/extension/modules/20-hooks.ts`, `omp/extension/lib/stop-verdict.ts`, `hooks/lib/omp-hook-runner.js`, `hooks/Stop/verify-on-stop.js` (adds `--detach` and `--status`), `omp/extension/test/`.
- **Approach:** event mapping:
  - `tool_result` maps to PostToolUse or PostToolUseFailure.
  - `input` maps to UserPromptSubmit, and its `additionalContext` reaches the turn as a message.
  - `session_start` maps to SessionStart, skipping the hooks Appendix B marks Claude-only.
  - `session.compacting` maps to PreCompact. Use `session.compacting`, not `session_before_compact`, because the latter turns off async compaction.
  - `session_stop` maps to Stop, as follows:
    - hooks within 25 s run inline;
    - longer ones start detached, write a verdict file, and deliver a `block` result as an aside when it lands;
    - a print-mode (`-p`) job exits before an aside can land, so for those jobs U12's launcher reads the verdict file instead. U6 owns the file's path and format (`omp/extension/lib/stop-verdict.ts`, keyed by session id), and U12 imports that reader;
    - `stop_hook_active` carries over.
  - The hov `asyncRewake` Stop hook is not shimmed, because `hov-mail.ts` timers cover wake.
  - File the upstream request for a configurable `session_stop` budget.
- **Test scenarios:**
  - An edit triggers the auto-format hook with a PostToolUse payload.
  - A failed bash call reaches the papercut log hook.
  - A prompt that names a skill gets the skill-mention-resolver context.
  - Compaction appends the compact-preserve keep-list.
  - A stop with verify-on-stop returns within 30 s, and its verdict arrives later as an aside.
  - A Stop hook that crashes does not wedge the session.
- **Verification:** `bun test omp/extension/test` and `bash hooks/tests/run.sh` pass.

### U7. Mods

- **Goal:** each of the five mods has an omp outcome.
- **Requirements:** R9.
- **Dependencies:** PR1.
- **Files:** `omp/extension/modules/30-mods-loop-breaker.ts`, `omp/extension/modules/31-mods-x-mcp-budget.ts`, `omp/hov-omp.yml`, `omp/README.md` (dropped-mod notes).
- **Approach:**
  - loop-breaker: ported as a `tool_call` ring buffer that hints on the second identical failing call and blocks the third, sharing state rules with `hooks/PreToolUse/loop-guard.js`.
  - x-mcp-budget: ported on `mcp__x_*` names, with the same UTC-day ledger file.
  - idle-compact: becomes overlay settings `compaction.idleThresholdTokens: 100000` and `compaction.idleTimeoutSeconds`.
  - read-ceiling-pager: dropped while omp's read tool caps output itself; revisit if a session floods.
  - agent-radar: dropped, because its band and pane are Claude UI; U9's roster and U15's statusline cover the need.
- **Test scenarios:**
  - Three identical failing `bash` calls give a hint, then a block.
  - The X budget blocks the call that crosses the daily cap, and the ledger is shared with Claude Code.
  - The overlay carries the idle-compaction keys.
- **Verification:** `bun test omp/extension/test` passes.

### U8. Memory and compaction

- **Goal:** omp sessions use the same per-project memory folder as Claude Code, and compact at the same window.
- **Requirements:** R14.
- **Dependencies:** PR1.
- **Files:** `omp/extension/modules/40-memory.ts`, `omp/AGENTS.md` (memory section), `omp/hov-omp.yml`.
- **Approach:**
  - Turn omp's own memory backend off, so there is one memory.
  - At session start, the module computes Claude Code's project key from the cwd, using the same transform as `~/.claude/projects/<key>`, and adds that folder's `MEMORY.md` index as a context message.
  - The AGENTS.md section states how to write a memory file and update the index, in the existing frontmatter format.
  - `before_agent_start` system-prompt edits append to `event.systemPrompt`, because handlers chain (`runner.ts:3110-3164`).
  - The compaction window matches `autoCompactWindow` 300000 through omp's compaction settings.
- **Test scenarios:**
  - A session in `~/SITES/hov-stack` loads the hov-stack memory index.
  - A cwd with no memory folder loads nothing and raises no error.
  - A memory written from omp appears in the next Claude Code session's index.
- **Verification:** `bun test omp/extension/test` passes. Live check: omp answers a question only a memory file holds.

### PR3: Fleet interchange

Waits on: PR1 merged. Separate PR because its `plugins/hov/` changes ship as a member release with a VERSION bump (KTD10). It can be built in parallel with PR2, because entry modules are separate files (KTD2). It merges after PR2, because U12 imports U6's Stop-verdict reader.

### U9. Per-session identity and presence

- **Goal:** every omp session has its own hov name and publishes a live roster row.
- **Requirements:** R10, via KTD6.
- **Dependencies:** PR1.
- **Files:**
  - `plugins/hov/scripts/hov`: `identify()` accepts `HOV_SESSION_ID` beside `CLAUDE_CODE_SESSION_ID`, near `:973-990`;
  - `plugins/hov/omp/hov-mail.ts`: falls back to `omp-<sid8>` and calls `pi.setSessionName`;
  - `plugins/hov/omp/hov-fleet.ts` (new presence writer);
  - `omp/extension/modules/45-fleet.ts`, which imports the presence writer (U4's mail module already loads `hov-mail.ts`);
  - `plugins/hov/mcp/omp.mcp.json`: takes `HOV_AS` from the environment instead of `--as omp`;
  - `plugins/hov/VERSION`;
  - `plugins/hov/tests/`.
- **Approach:**
  - The presence file `~/.local/state/hov/omp/<sessionId>.json` holds the row keys hov reads: `sessionId`, `name`, `state`, `status`, `pid`, `cwd`, plus `harness: omp`.
  - It updates on `agent_start` and `agent_end`, and on a heartbeat. It is deleted on shutdown.
  - Subagents never write one.
- **Test scenarios:**
  - Two omp sessions with different `HOV_AS` values get separate mailboxes.
  - A presence file appears within one heartbeat and flips working or idle with turns.
  - `kill -9` leaves a stale file that the reader drops (U10).
  - The `hov` unit tests pass with the new identity source.
- **Verification:** `python3 -m pytest plugins/hov/tests` and `release/scripts/plugin-ci.sh plugins/hov` pass.

### U10. One roster: `hov-agents`, send and restart

- **Goal:** `hov ls`, `hov send` and restart treat omp sessions like Claude Code sessions.
- **Requirements:** R10, R12 (restart).
- **Dependencies:** U9.
- **Files:** `plugins/hov/scripts/hov-agents` (new), `plugins/hov/scripts/hov` (`AGENTS_CMD_DEFAULT` at `:263-264`, `restart_session` near `:3227`, `ls` output gains `harness`), `plugins/hov/VERSION`, `plugins/hov/tests/test_reach.py`.
- **Approach:**
  - `hov-agents` prints Claude Code's rows plus omp presence rows.
  - Members without omp must see no change (R16). hov reads the listing as one JSON list: output that does not parse yields no rows, and a nonzero exit marks the listing as not answered (`hov:818-826`). So `hov-agents` runs `claude agents --json` first (passing `--all` through, which replaces `AGENTS_ALL_CMD_DEFAULT` too) and passes its rows and exit status through unchanged. An omp presence file or lease probe that fails or times out drops only omp rows, and with no presence folder `hov-agents` adds nothing.
  - A presence row counts as live only while `omp session lease --json -- <id>` lists it as `held`, or its pid is alive.
  - Finished omp sessions come from session file headers, with `state: done` and no `pid` or `status`.
  - Restart for an omp row runs `hov-omp --session-id <id>` in the row's `cwd`.
- **Test scenarios:**
  - A synthetic omp row appears in `hov ls --json` with `harness: omp` and a non-null `send_to`.
  - A held row is live; a free row with a session file is `done` and restartable.
  - `hov send` to a finished omp session runs the omp restart command (stubbed).
  - Claude Code rows are unchanged, including when an omp presence file is corrupt or the lease probe hangs, and on a host with no presence folder.
- **Verification:** `python3 -m pytest plugins/hov/tests/test_reach.py` passes. Live check: one Claude Code session and one omp session in two worktrees both appear in `hov ls --repo hov-stack --json`.

### U11. Archive, search and pickup

- **Goal:** omp transcripts are searchable beside Claude Code's, and a session can move between the two harnesses.
- **Requirements:** R11, via KTD7.
- **Dependencies:** PR1.
- **Files:**
  - `scripts/session-archive.py` (`DEFAULT_ROOTS` at `:143-149`);
  - `scripts/session-search.py` (`pi_docs` at `:545-587`, and the Pi-only branches near `:806-816`);
  - `tools/hov-search/src/` (`evidence.rs:441-582`, `db.rs:103-114`, `main.rs:66`, `mcp.rs:399,407`);
  - `scripts/session-handoff.py` (`:51-56`, `:687`);
  - their tests.
- **Approach:**
  - Add the `omp` root at depth 1, and an `omp` source alias in the Rust enum.
  - Mask the 256-byte title slot in the archive's prefix proof.
  - Handoff from Claude Code to omp uses omp's own `--from-claude` import (`docs/cli-reference.md:91`) when it carries the session faithfully, and the existing handoff document otherwise.
  - Handoff from omp to Claude Code reuses the Pi branch.
- **Test scenarios:**
  - A fixture omp JSONL is indexed and found by a phrase search in both engines.
  - A title rewrite does not break the archived prefix proof.
  - `/pickup` of a Claude Code session from omp, and of an omp session from Claude Code, each produce a resumable session.
- **Verification:** `python3 -m pytest` on the session-search tests, and `cargo test` in `tools/hov-search`, pass.

### U12. Bounded background jobs

- **Goal:** `hov launch --harness omp` runs a job to completion and reports its outcome line.
- **Requirements:** R12.
- **Dependencies:** U10, and U6 for the Stop-verdict reader.
- **Files:** `plugins/hov/scripts/hov` (the `launch` path gains `--harness`), `omp/extension/modules/50-result-line.ts`, `plugins/hov/VERSION`, `plugins/hov/tests/`.
- **Approach:**
  - The launch runs `hov-omp -p` (or `--mode rpc` for jobs that wait on mail) under `HOV_JOB=1`, with a wall-clock limit on the process. With no usable provider, `omp -p` printed nothing and waited until killed (Appendix E), so a job that hits the limit reports `failed: timed out`.
  - The result-line module checks the final message for a `result:`, `needs input:` or `failed:` line. When one is missing it returns `continue` once, and it reports the line to the launcher with `hov status`.
  - Direct-mail wakes charge the same wake budget the Claude path uses (`hov:3103-3262`).
  - After a `-p` job exits, the launcher waits, within the job's limit, for any detached Stop verdict file the job left (U6). A `block` verdict restarts the session once with the verdict as its prompt, through the restart path `hov send` already uses, before the outcome is reported. A second `block` is reported as the job's outcome.
- **Test scenarios:**
  - A stub job that prints `result: ok` reports it.
  - A stub job that leaves a `block` verdict file is restarted with the verdict, and its second outcome is the one reported.
  - A job missing the line is asked once and then reported as `failed: missing result line`, so every outcome is one of R12's three.
  - A stub `omp` that never exits is killed at the limit and reported as `failed: timed out`.
  - The wake budget refuses the 13th wake in an hour.
  - Live: mail to an idle rpc job starts a turn.
- **Verification:** `python3 -m pytest plugins/hov/tests` and `bun test omp/extension/test` pass.

### PR4: Orchestration

Waits on: PR1 merged. Workflow children run through the eval kernel's `agent` and `workpool` (KTD8), and the schedule tool wakes through an aside, so nothing here needs PR3's fleet work. It can run in parallel with PR2 and PR3. Separate PR because the eval-kernel spike can fail without holding back other work.

### U13. Workflows on the eval kernel

- **Goal:** the hov workflow scripts in daily use run on omp.
- **Requirements:** R13, via KTD8.
- **Dependencies:** PR1.
- **Files:** `omp/workflow-shim.js`, `omp/extension/modules/60-workflow.ts` (a `/workflow` command), `omp/agents/` (worker agents for each model tier), `workflows/` (no changes expected).
- **Approach:**
  - Execution note: spike first. Run `workflows/review-adversarial-first.js` through the shim on omp 19.4.11, and record what breaks.
  - The shim maps `agentType` and model tiers to omp agents and roles. It does not journal for resume; a failed run is rerun.
  - If the spike shows the kernel cannot hold a multi-agent run, port the workflows in daily use to omp task-agent skills and record why.
- **Test scenarios:**
  - A fixture workflow with two parallel agents and a schema returns validated objects.
  - `export const meta` is accepted after the shim's rewrite.
  - A failed agent resolves to `null` and does not reject the run.
- **Verification:** `bun test omp/extension/test` passes. Live check: `/workflow review-adversarial-first` completes on a small diff.

### U14. Claude-only primitives

- **Goal:** each Claude-only primitive that hov skills name has an omp path, stated once in the AGENTS.md mapping table.
- **Requirements:** R13.
- **Dependencies:** PR1.
- **Files:** `omp/extension/modules/70-schedule.ts` (a `schedule_wakeup` tool using `ctx.setTimeout` and an aside wake), `omp/AGENTS.md` (mapping table).
- **Approach:**
  - ScheduleWakeup becomes the new tool.
  - `/loop` and goal mode map to omp's native goal mode.
  - Monitor becomes omp background bash plus `wait`.
  - advisor becomes the `@advisor` role through `hov-omp -p`.
  - Plan mode maps to omp's own `/plan` mode, read-only exploration before execution (`slash-commands/builtin-modes.ts:300`, setting `plan.enabled`).
  - Effort levels use omp's thinking levels.
  - Skill text is not edited. omp main sessions read the mapping table, and Claude Code members see no change (R16). Skills that name these primitives are found by grep, and the table must cover each one.
- **Test scenarios:**
  - `schedule_wakeup 60` starts a turn about 60 s later in an idle session.
  - The grep list of skills naming Claude-only primitives is fully covered by the mapping table.
  - The overlay leaves `plan.enabled` on, and `/plan` is listed in an omp session.
- **Verification:** `bun test omp/extension/test` passes.

### PR5: Daily-driver finish

Waits on: PR3 merged, and PR4 merged for U17. Separate PR because the switch is the operator's call (KD2) and should not hold back the parity work.

### U15. Terminal and statusline

- **Goal:** omp sessions launch, title and pick like Claude Code sessions in WezTerm, and the statusline shows the hov name and model lane.
- **Requirements:** R15.
- **Dependencies:** PR3.
- **Files:** `windows/wezterm.lua` (launch menu, agent detection and title parsing at `:91-125`, `:736-740`, `:911-934`, `:1018-1025`, `:1224-1272`), `omp/hov-omp.yml` (`statusLine`), `omp/README.md` (keybinding notes).
- **Approach:**
  - WezTerm entries run `hov-omp`.
  - Agent detection recognises omp's process and title.
  - The statusline shows the hov name, the model and the pool's 7-day reconnect date when omp exposes it.
- **Test scenarios:**
  - The WezTerm picker lists a running omp session.
  - The statusline shows the hov name and the model.
- **Verification:** `windows/wezterm.lua` has no test suite today (`windows/tests/` covers only the skill sync), so the live check is the verification: the operator opens omp from the launch menu, and the tab title and picker show it.

### U16. Retired

The operator's 2026-12-11 ruling (KD3) moved the router lane into PR1: `models.yml` and the private overlay in U2, the router key in U3. The extension-registered provider this unit planned cannot send plain API-key requests (KTD9). The Gemini API-key and Anthropic API-key lanes are out of scope.

### U17. Default-harness switch

- **Goal:** `HOV_DEFAULT_HARNESS=omp` makes new sessions start in omp everywhere hov-stack starts one.
- **Requirements:** R15, R16, governed by KD2.
- **Dependencies:** U10, U12, U15, and U13 and U14: the switch makes omp the default for everyday sessions, and those sessions use workflows and the Claude-only primitives.
- **Files:** `plugins/hov/scripts/hov` (the launch default), `windows/wezterm.lua` (default entry), `scripts/session-handoff.py` (default target), `README.md`, `plugins/hov/VERSION`.
- **Approach:**
  - The setting is read in the three places that start sessions, and it defaults to Claude Code when unset.
  - The operator sets it in the private overlay env file.
- **Test scenarios:**
  - Unset: `hov launch` starts Claude Code.
  - Set to `omp`: `hov launch` and the WezTerm default start `hov-omp`.
  - Set to an unknown value: an error names the valid values.
  - Set to `omp`: `session-handoff.py` defaults its target to omp.
- **Verification:** `python3 -m pytest plugins/hov/tests` and `python3 -m pytest tests/test_session_handoff.py` pass. Live check: the WezTerm default entry starts `hov-omp`.

---

## Verification Contract

| Check | Command | Applies to |
|---|---|---|
| Repo setup and layout | `bash tests/repo/setup.test.sh`, `bash tests/repo/layout.test.sh` | every PR |
| Hook tests | `bash hooks/tests/run.sh` | U4, U6 |
| omp shell tests | `bash tests/repo/omp-setup.test.sh`, `omp-overlay.test.sh`, `omp-launcher.test.sh` | U1–U3 |
| Extension tests | `bun test omp/extension/test` | U4, U6–U8, U12–U14 |
| hov plugin | `python3 -m pytest plugins/hov/tests`, `release/scripts/plugin-ci.sh plugins/hov` | U9, U10, U12, U17 |
| Session search and handoff | session-search pytest, `python3 -m pytest tests/test_session_handoff.py`, `cargo test` in `tools/hov-search` | U11, U17 (handoff only) |
| WezTerm | live check only; no suite exists | U15, U17 |
| Claude-side suite | `bash tests/run-claude-tests.sh` | every PR |
| Public safety | `bash scripts/public-safety-scan.sh` | every PR |

Live checks need omp 19.4.11 and a pool sign-in on the operator host; CI covers everything except them. A PR states which live checks it ran and which it did not.

The week-of-use measure in Success Criteria is read on #1240 after PR5 lands. It is a measure, not a merge gate (KD2).

## Definition of Done

- Every unit's verification passes, and its live check has been run or is named as not run.
- The repository has no `omp/sync.sh` or `omp/lib/render.js`, and no pool-boundary code (KD1).
- `#1237` is closed as superseded by this plan's PR1 units.
- Each `plugins/hov/` change shipped with a VERSION bump.
- Code from abandoned approaches (for example a failed workflow-shim path) is removed from the diff, not left behind.
- Appendix A's Status column matches what shipped: each row is working, dropped with its reason, or deferred as Scope Boundaries names it.

---

## Appendix

### A. Parity matrix (the 25 surfaces)

Implementing PRs update the Status column as rows ship.

| # | Surface | Unit | Plan | Status |
|---|---|---|---|---|
| 1 | Rules (CLAUDE.md, overlay, rules files) | U2 | `@` imports in place | planned |
| 2 | Skills | U2, U3 | custom directory plus plugin dirs | planned |
| 3 | Plugins | U3 | Claude Code's own plugin dirs | planned |
| 4 | Slash commands | U3 | from plugin dirs | planned |
| 5 | Subagent definitions | U2 | omp-native `omp/agents/` | planned |
| 6 | MCP servers | U3 | `omp/plugin` plus private overlay | planned |
| 7 | Blocking guards | U4 | hook shim | planned |
| 8 | Mail delivery and wake | U4, U9 | mail module now, per-session names in U9 | planned |
| 9 | Session archive and search | U11 | Pi parser reuse | planned |
| 10 | Detached sessions and Agents view | U12, later | bounded jobs | planned; resident rpc sessions deferred (Scope Boundaries) |
| 11 | Non-blocking hooks | U6 | hook shim | planned |
| 12 | ScheduleWakeup and `/loop` | U14 | `schedule_wakeup`, goal mode | planned |
| 13 | Workflow tool | U13 | eval kernel shim | planned |
| 14 | Plan mode | U14 | omp's own `/plan` mode | planned |
| 15 | Compaction | U8 | omp settings plus keep-list | planned |
| 16 | Memory | U8 | same folder, injected index | planned |
| 17 | Mods | U7 | port, setting or drop | planned; read-ceiling-pager and agent-radar dropped (U7) |
| 18 | Statusline | U15 | omp `statusLine` | planned |
| 19 | WezTerm | U15 | launch, title, picker | planned |
| 20 | `/pickup` and handoff | U11 | both directions | planned |
| 21 | Roster (`hov ls`) | U10 | `hov-agents` | planned |
| 22 | Model routing | U2, U3 | two lanes (KD3): pool default, router fallback | planned |
| 23 | Effort levels | U14 | omp thinking levels | planned |
| 24 | Advisor | U14 | `@advisor` role | planned |
| 25 | Managed deny floor | U4 | shim checks `permissions.deny` | planned |

### B. Hook inventory to confirm under omp

| Hook | Event | Unit | Expected under omp |
|---|---|---|---|
| dcg | PreToolUse | U4 | runs as is |
| `hov-hooks bash-all` (7 in 1) | PreToolUse | U4 | runs as is; stdout is the verdict channel |
| loop-guard, peer-loop-guard | PreToolUse | U4 | confirm their transcript reads against omp JSONL |
| settings-guard | PreToolUse | U4 | add omp config paths |
| canonical-worktree-route-guard | PreToolUse | U4 | runs as is |
| auto-format | PostToolUse | U6 | runs as is |
| papercut log | PostToolUseFailure | U6 | runs as is |
| skill-mention-resolver | UserPromptSubmit | U6 | context arrives as a message |
| settings-apply, gateway-models-refresh | SessionStart | U6 | Claude-only: skip |
| launchpad-advisory | SessionStart | U6 | runs as is |
| compact-preserve | PreCompact | U6 | through `session.compacting` |
| verify-on-stop (270 s) | Stop | U6 | detached |
| hov plugin hooks | several | U3 | skipped; U4's mail module covers delivery |

### C. Corrections to #1237

- omp never reads `~/.claude`. Rules must come in through `~/.omp/agent/AGENTS.md` imports (KTD1).
- dcg alone is not guard parity. All PreToolUse hooks run through the shim (KTD5), which also removes the need for `dcg install --omp` and its `reap_superseded()` pin.
- No YAML merge engine is needed. The overlay is read in place (KTD1).
- setup must gate on the omp version, not on presence (U1).
- The session archive needs the title-slot mask and the Rust indexer alias (U11), and session-handoff needs omp in both directions.
- `disabledProviders` must also list omp's `agents` discovery source. Without it, on a WSL host omp loads skill copies from the Windows home ahead of hov-stack's skill-plugins (KTD1, Appendix E).

### D. Sources

- omp at `can1357/oh-my-pi@v19.4.11` (commit 466650e): the docs and source paths cited above.
- The Google AI Ultra provider definition in the same tree, `packages/catalog/src/compat/rules/providers/google-ai-ultra.kdl`, added in 19.4.10 (`packages/catalog/CHANGELOG.md`).
- omp issues #22437 (working sign-in, unobservable quota) and #19343, #19526, #21048 (Antigravity-route suspensions).
- hov-stack issues #1237 (Slice 1 spec this plan corrects) and #1240 (umbrella).

### E. Scratch install check (2026-12-11)

`@oh-my-pi/pi-coding-agent@19.4.11` installed into a scratch folder and run with a scratch `HOME` whose `.claude` links to the operator's real `~/.claude`. There was no sign-in and no model call; each probe was a trusted extension that read the system prompt in `before_agent_start` and exited. The installed 18.13.1 was not touched.

| Check | Result |
|---|---|
| Overlay through `PI_CONFIG_FILES` | `omp config get` returned the overlay's `disabledProviders`, `skills.customDirectories`, `tools.approvalMode` and `extensionHandlers.toolCallTimeoutMs` values |
| `@~/` imports in `~/.omp/agent/AGENTS.md` | CLAUDE.md and the tools rules file were inlined; a missing import stayed as literal text |
| `RULES.md` | present in the print-mode system prompt (subagents not checked) |
| Flat skills in `~/.claude/skills` | 144 found as `custom:user` |
| Skills nested in a skill-plugin folder | 0 found by the custom scan; all found with `--plugin-dir` on that folder |
| `agents` source under WSL | 71 skills from the Windows home's `.agents/skills`; 0 once `agents` is in `disabledProviders`; a repo `AGENTS.md` still loaded |
| `--plugin-dir` under `--trusted-extension` | a uniquely named plugin skill reached the system prompt only with the flag |
| Trusted entry that throws | startup aborted, exit 1, `Trusted extension failed to load` |
| `write` tool schema | `{path, content}`, both required |
| `google-ai-ultra` models before sign-in | none listed |
| `omp -p` with no signed-in provider | no output; killed by the 60 s timeout. Bounded jobs (U12) need their own timeout. |

Not checked here: the pool itself (sign-in, quota, model quality), subagent `tool_call` routing, and any hook running through the shim. Those need a sign-in on the operator host and are U1–U4 live checks.
