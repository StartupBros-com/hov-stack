#!/bin/sh
# Launcher for agy-verify-on-stop.js (Antigravity CLI Stop hook).
# Emits valid protojson ('{}' or '{"decision":"continue","reason":"..."}') and
# exits 0. Fails open to '{}' on missing node, crash, or non-JSON output so a
# broken hook never traps an agent loop.
#
# Test hook: HOV_AGY_NODE_CANDIDATES (space-separated) replaces the list of
# absolute node paths tried after `command -v node`.

noop() {
  printf '{}\n'
  exit 0
}

here=${0%/*}
[ "$here" = "$0" ] && here=.
hook="$here/agy-verify-on-stop.js"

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

out=$("$node" "$hook") || noop
case $out in
  '{'*'}') printf '%s\n' "$out" ;;
  *) noop ;;
esac
