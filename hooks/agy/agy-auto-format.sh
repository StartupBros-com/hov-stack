#!/bin/sh
# Launcher for agy-auto-format.js (Antigravity CLI PostToolUse hook).
# PostToolUse auto-format is strictly non-blocking: on missing node, error, or
# unexpected output, emit '{}' (valid protojson no-op) and exit 0.
#
# Test hook: HOV_AGY_NODE_CANDIDATES (space-separated) replaces the list of
# absolute node paths tried after `command -v node`.

noop() {
  printf '{}\n'
  exit 0
}

here=${0%/*}
[ "$here" = "$0" ] && here=.
hook="$here/agy-auto-format.js"

node=$(command -v node 2>/dev/null)
if [ -z "$node" ]; then
  if [ -n "${HOV_AGY_NODE_CANDIDATES:-}" ]; then
    for c in $HOV_AGY_NODE_CANDIDATES; do
      if [ -x "$c" ]; then node=$c; break; fi
    done
  else
    for c in /usr/bin/node /usr/local/bin/node /opt/homebrew/bin/node "$HOME/.local/share/mise/shims/node"; do
      if [ -x "$c" ]; then node=$c; break; fi
    done
  fi
fi
[ -n "$node" ] || noop
[ -f "$hook" ] || noop

"$node" "$hook" >/dev/null 2>&1 || true
noop
