#!/bin/sh
# Launcher for agy-guard.js. agy fails open on a missing command or a crash, so
# this prints the fallback decision itself whenever node is absent, node exits
# non-zero, or its stdout is not a decision object. Builtins only on the fallback
# path, so it stays correct with a minimal PATH.
#
# Test hook: HOV_AGY_NODE_CANDIDATES (space-separated) replaces the list of
# absolute node paths tried after `command -v node`.

fallback() {
  if [ "${HOV_AGY_ADAPTER:-}" = "1" ]; then
    printf '%s\n' '{"decision":"deny","reason":"agy-guard launcher could not run the guard (adapter run)."}'
  else
    printf '%s\n' '{"decision":"force_ask","reason":"agy-guard launcher could not run the guard (direct session)."}'
  fi
  exit 0
}

here=${0%/*}
[ "$here" = "$0" ] && here=.
guard="$here/agy-guard.js"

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
[ -n "$node" ] || fallback
[ -f "$guard" ] || fallback

out=$("$node" "$guard") || fallback
case $out in
  '{'*'"decision"'*) printf '%s\n' "$out" ;;
  *) fallback ;;
esac
