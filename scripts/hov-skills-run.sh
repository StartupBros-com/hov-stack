#!/usr/bin/env bash
# hov-skills-run.sh — shared invocation wrapper for hov-skills.
#
# Resolves the hov-stack repository root (--repo), the host or default
# skills-manifest.toml, and both public + host tooling-map.toml files so every
# caller (skills-localize.sh, update-skills.sh, harness-doctor.sh,
# jsm-policy-wrap.sh) shares one flag assembly path.
set -euo pipefail

SELF=$(readlink -f "${BASH_SOURCE[0]}")
REPO=${HOV_STACK_REPO:-$(cd "$(dirname "$SELF")/.." && pwd)}
HOV_SKILLS_BIN=${HOV_SKILLS_BIN:-$HOME/.local/bin/hov-skills}
HOST_CONFIG_DIR=${HOV_SKILLS_HOST_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/hov-stack}

# Ensure ~/.local/bin is visible to `hov-skills` capability probing even under
# systemd user units whose default PATH omits it (appended so caller/test PATH
# overrides still win).
case ":${PATH:-}:" in
  *":$HOME/.local/bin:"*) ;;
  *) export PATH="${PATH:+$PATH:}$HOME/.local/bin" ;;
esac

if [ ! -x "$HOV_SKILLS_BIN" ]; then
  echo "hov-skills-run: binary not found or not executable at $HOV_SKILLS_BIN" >&2
  exit 127
fi

MANIFEST=${HOV_SKILLS_MANIFEST:-}
if [ -z "$MANIFEST" ]; then
  if [ -f "$HOST_CONFIG_DIR/skills-manifest.toml" ]; then
    MANIFEST="$HOST_CONFIG_DIR/skills-manifest.toml"
  else
    MANIFEST="$REPO/tools/hov-skills/skills-manifest.toml"
  fi
fi

MAPS=()
[ -f "$REPO/tools/hov-skills/tooling-map.toml" ] && MAPS+=(--tooling-map "$REPO/tools/hov-skills/tooling-map.toml")
[ -f "$HOST_CONFIG_DIR/tooling-map.toml" ] && MAPS+=(--tooling-map "$HOST_CONFIG_DIR/tooling-map.toml")

exec "$HOV_SKILLS_BIN" --repo "$REPO" --manifest "$MANIFEST" "${MAPS[@]}" "$@"
