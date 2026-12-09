#!/bin/sh
# Launcher for agy-statusline.mjs (Antigravity CLI statusLine command).
# Always exits 0 even if node is missing or the script fails so agy's
# 30-consecutive-failure statusline circuit breaker is never tripped.
#
# Test hook: HOV_AGY_NODE_CANDIDATES (space-separated) replaces the list of
# absolute node paths tried after `command -v node`.

here=${0%/*}
[ "$here" = "$0" ] && here=.
script="$here/agy-statusline.mjs"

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

[ -n "$node" ] || exit 0
[ -f "$script" ] || exit 0

"$node" "$script" 2>/dev/null || true
exit 0
