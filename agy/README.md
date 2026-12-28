# agy/: Antigravity CLI (`agy`) customization

This directory is the single source of truth for Antigravity CLI (`agy`) setup in
`hov-stack`. It works for both open-source installs (via `./setup`) and hosts
with a private overlay under `~/.config/hov-stack/agy/` (resolved via
`HOV_STACK_OVERLAY` / `XDG_CONFIG_HOME`).

```bash
bash agy/sync.sh check
bash agy/sync.sh install
bash agy/sync.sh reconcile-dcg
```

## Managed files

| Live file | Source | Merge strategy |
| --- | --- | --- |
| `~/.gemini/config/hooks.json` | dynamic (`dcg`, `agy-guard.sh`, optional `hov-mail`, optional `<overlay>/agy/hooks.json`) | managed groups placed first in order; unrelated user groups kept |
| `~/.gemini/config/AGENTS.md` | `agy/AGENTS.md` + optional `<overlay>/agy/AGENTS.private.md` | replaced whole; refused over 24,000 bytes (`agy` per-file cap) |
| `~/.gemini/config/skills.json` | `$HOV_STACK` plugin skill roots + optional `<overlay>/agy/skills.json` | replaced whole with absolute paths (`agy` does not expand `~`) |
| `~/.gemini/config/mcp_config.json` | `hov` (when on `PATH`) + optional `<overlay>/agy/mcp.json` | merged into `mcpServers` by name; other servers kept |
| `~/.gemini/antigravity-cli/settings.json` | guarded autonomy defaults + optional `<overlay>/agy/settings.json` | 3-way volatile merge; UI keys untouched; user overrides respected |

Every replacement backs up pre-existing modified files into
`~/.hov-stack-backups/agy-sync-<timestamp>/`, writes atomically with mode
`0600`, and refuses to overwrite non-regular paths (symlinks or directories).

## Guarded autonomy seed

Three keys in `~/.gemini/antigravity-cli/settings.json` let agy work without
asking first: `toolPermission: "always-proceed"`, `allowNonWorkspaceAccess: true`
and `artifactReviewPolicy: "always-proceed"`. They are written **only** where
`hooks/agy/agy-guard.sh` is in place and the guard that judges each command is one
this install puts in agy: `dcg`, or this checkout's own hov-guard (built, and switched
on in the overlay's `env` file).

- To keep agy asking, set `toolPermission` to `request-review`, in that file or in
  agy's `/config`. What you chose yourself stays, before the first install and after.
- When neither guard is left, the next `./setup` or `--sync` takes the three keys back.

The hov-guard plugin needs none of them. It tells agy to run a command that it could read and
has nothing against without asking, so when the plugin is off, agy asks again at once. `./setup` turns this on
by writing `on` to `~/.local/share/hov-guard/agy-approve`; `off` in that file, or any
`toolPermission` in agy's settings, turns it off.

`./setup` installs the hov-guard plugin in agy from this checkout (`agy plugin list` shows
it), and again when the checkout has a newer version. It does not where
`HOV_GUARD_COMMANDS=on` runs the in-tree copy through `agy-guard.sh`, and one you
turned off stays off.

Personal preferences (`model`, `colorScheme`, `trustedWorkspaces`,
`altScreenMode`, etc.) are never modified. Public defaults also seed
`statusLine` (`statusline-stack/agy-statusline.sh`), dynamic terminal `title`
(`statusline-stack/agy-title.sh`), and `clearScrollbackOnResize: false`. After
initial seeding, a base record at
`${XDG_STATE_HOME:-~/.local/state}/hov-stack/agy-settings-base.json` lets later
syncs respect any deliberate change you make in `/settings` or `/title`.

## Private host overlay (`<overlay>/agy/`)

Every file under `~/.config/hov-stack/agy/` is individually optional:

- `AGENTS.private.md` — appended after `agy/AGENTS.md`.
- `hooks.json` — extra named hook groups appended after `dcg` and `hov-stack-guard` (cannot override those two reserved groups).
- `skills.json` — `{"entries": [...]}` appended to the public skill roots (relative paths resolve against `<overlay>/agy/`, leading `~/` expands to `$HOME`).
- `mcp.json` — extra MCP server entries (set a server to `null` to opt out of a default).
- `settings.json` — extra managed keys merged into the volatile settings seed.

## DCG promotion safety

`agy` requires the resolved versioned `dcg` executable path (not the
`~/.local/bin/dcg` symlink) and fails open on missing hook binaries.
`scripts/dcg-update.sh` calls `agy/sync.sh reconcile-dcg` right after a green
promote and pins any version still named in `~/.gemini/config/hooks.json` inside
`reap_superseded()`.
