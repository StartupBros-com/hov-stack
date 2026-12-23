---
name: cc-jsm-skill-manager
description: jsm (jeffreys-skills.md) + hov-skills immutable-upstream compiler; how skills update, overlay, and stay clean
metadata:
  node_type: memory
  type: project
  originSessionId: 81d85012-96cf-4e40-afe7-8220afea6378
---

Most third-party skills come from **`jsm`** (jeffreys-skills.md CLI, `~/.local/bin/jsm`, config `~/.config/jsm/config.toml`) and `npx skills` packs. On hosts migrated to **`hov-skills`** (`tools/hov-skills`, issues `#1394`–`#1405`), upstream stores are immutable and compiled atomically into each harness target:

- **Immutable upstream stores:** `jsm` installs pristine skills into `~/.local/share/jsm-upstream/skills` (`skills_dir = skills.claude_dir`, `disabled_mirrors = codex,gemini,cursor`), so `jsm verify` always sees pristine upstream hashes and nightly `jsm upgrade` never collides with local edits. `npx skills` packs live under `~/.local/share/skills-cli-upstream/.agents/` (`scripts/update-skills.sh` runs `npx skills update -g` with `HOME=` that dir, bypassing `mise/shims`, then compiles).
- **Compiler & targets:** `hov-skills compile` (wrapped by `scripts/hov-skills-run.sh` and delegated to by `scripts/skills-localize.sh`) applies Tier 1 (`preamble.md`), Tier 2 (`overlay.toml` anchored `[[replace]]`/`[[insert]]`), and Tier 3 (`.base/` 3-way merge) overlays from `skills-patches/` + `~/.config/hov-stack/skills-overlays/` (host overrides repo), injects scoped `> **Local tooling on this machine.**` redirects into `SKILL.md` (scanning all non-subagent `*.md`) and `subagents/*.md` from `tooling-map.toml`, and materializes owned skill dirs atomically into `~/.claude/skills`, `~/.agents/skills`, and `~/.gemini/config/skills` without touching first-party symlinks or unmanaged local dirs.
- **Policy shim:** `~/.local/share/hov-stack/shims/jsm` → `scripts/jsm-policy-wrap.sh` sits ahead of `~/.local/bin/jsm` on `PATH` (linked by `./setup`). It strips retired skills from `jsm install`, blocks `jsm install-all` / `ia` (set `HOV_SKILLS_ALLOW_RETIRED=1` only when intentionally fetching a retired base zip for `jsm-fork-vendor.sh`), and auto-compiles after mutating verbs.
- **Health & drift checks:** `hov-skills check` verifies on-disk compiled trees (and `hov-skills compile` self-heals out-of-band edits) and fails on a skill it refused to build because an entry it does not own is in the way (a link to a folder, or a name in `unmanaged_allow`, is deliberate and passes); `hov-skills doctor --fail-on unredirected-markdown,stale-overlays,version-lag,plugin-collisions` audits all targets and overlays (`scripts/harness-doctor.sh` runs both). Tier-3 merge conflicts persist to `~/.local/state/hov-skills/conflicts` and are surfaced nightly by `jsm-auto-update-wrapper.sh`.
- **Legacy fallback:** Hosts without `~/.local/share/jsm-upstream/skills` (or with `SKILLS_LOCALIZE_LEGACY=1`) stay on `scripts/skills-localize.sh`'s reversible `unapply`/`apply` layer over `~/.claude/skills` and `~/.agents/skills`.

**Pruning & sprawl control:** Keep `[auto_update] install_new = false` in `~/.config/jsm/config.toml` so newly-published catalog skills do not auto-install. Prune durably via `jsm uninstall <skill> --offline` (works headless without credential passphrase prompts) and add unwanted skills to `retired-skills.txt`. Never rebuild an emptied `jsm.db` with `jsm sync` or `jsm install-all` — reinstall kept skills explicitly.

**Failure alerts:** `jsm-auto-update-wrapper.sh` streams output and emits a bounded native journal marker with the invocation ID, stage, fixed cause and up to eight validated skill names. `unit-failure-alert.sh` retrieves that marker even after `ExecStopPost` runs `skills-localize.sh apply`.

Jeffrey's skills degrade gracefully when absent flywheel tools (`br`/`bv`/`bd`, `ntm`, `agent-mail`, `cass`, `cm`, `ubs`, `rch`, `slb`) are redirected to native equivalents (`gh issue`, Workflow/subagents, `hov-search`, native linters, `dcg`). See [[cc-mcp-architecture]].
