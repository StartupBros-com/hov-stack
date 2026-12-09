#!/bin/sh
# Launcher for agy-papercut-log.js (Antigravity CLI PostToolUse hook).
# Runs on matcher "*". Fast-paths in pure POSIX shell: any payload without
# `"error"` skips spawning node altogether (<1ms). Never blocks; always emits
# '{}' (valid protojson no-op) and exits 0.
#
# Test hook: HOV_AGY_NODE_CANDIDATES (space-separated) replaces the list of
# absolute node paths tried after `command -v node`.

noop() {
  printf '{}\n'
  exit 0
}

payload=$(cat)
case "$payload" in
  *'"error"'*) ;;
  *) noop ;;
esac

here=${0%/*}
[ "$here" = "$0" ] && here=.
hook="$here/agy-papercut-log.js"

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

printf '%s' "$payload" | "$node" "$hook" >/dev/null 2>&1 || true
noop
