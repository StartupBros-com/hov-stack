#!/usr/bin/env bash
# jsm-policy-wrap.sh — thin CLI policy wrapper for jsm.
#
# Place ahead of ~/.local/bin/jsm on PATH (e.g. ~/.local/share/hov-stack/shims/jsm)
# to enforce retired-skills.txt on every `jsm install` (including inside
# third-party install-referenced-skills.sh scripts) and auto-compile projected
# skill trees after mutating jsm commands.
set -euo pipefail

SELF=$(readlink -f "${BASH_SOURCE[0]}")
SCRIPT_DIR=$(dirname "$SELF")
REAL_JSM=${JSM_REAL_BIN:-$HOME/.local/bin/jsm}
HOV_SKILLS_BIN=${HOV_SKILLS_BIN:-$HOME/.local/bin/hov-skills}

if [ -x "$HOV_SKILLS_BIN" ] && [ -x "$SCRIPT_DIR/hov-skills-run.sh" ]; then
  exec "$SCRIPT_DIR/hov-skills-run.sh" jsm-wrap --real-jsm "$REAL_JSM" -- "$@"
fi

exec "$REAL_JSM" "$@"
