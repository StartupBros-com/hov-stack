#!/usr/bin/env bash
# jsm-policy-wrap.sh — thin CLI policy wrapper for jsm.
#
# Place ahead of ~/.local/bin/jsm on PATH (e.g. ~/.claude/.hov-stack/bin/jsm)
# to enforce retired-skills.txt on every `jsm install` (including inside
# third-party install-referenced-skills.sh scripts) and auto-compile projected
# skill trees after mutating jsm commands.
set -euo pipefail

SELF=$(readlink -f "${BASH_SOURCE[0]}")
REPO=$(cd "$(dirname "$SELF")/.." && pwd)
REAL_JSM=${JSM_REAL_BIN:-$HOME/.local/bin/jsm}
HOV_SKILLS_BIN=${HOV_SKILLS_BIN:-$HOME/.local/bin/hov-skills}
HOST_CONFIG_DIR=${HOV_SKILLS_HOST_DIR:-${XDG_CONFIG_HOME:-$HOME/.config}/hov-stack}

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

if [ -x "$HOV_SKILLS_BIN" ] && [ -f "$MANIFEST" ]; then
  exec "$HOV_SKILLS_BIN" --manifest "$MANIFEST" "${MAPS[@]}" jsm-wrap --real-jsm "$REAL_JSM" -- "$@"
fi

exec "$REAL_JSM" "$@"
