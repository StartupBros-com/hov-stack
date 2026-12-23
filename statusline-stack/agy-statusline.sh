#!/bin/sh
# Launcher for agy-statusline.mjs (Antigravity CLI statusLine command).
# Native-first via shared `hooks/lib/native-dispatch.sh` (`hov-statusline`),
# with automatic non-shim Node.js fallback. Always exits 0 even if node is
# missing or the script fails so agy's 30-consecutive-failure circuit breaker
# is never tripped.
#
# Test hook: HOV_AGY_NODE_CANDIDATES (space-separated) replaces the list of
# absolute node paths tried after PATH (and bypasses native dispatch so
# launcher fallback tests exercise the Node path).

here=${0%/*}
[ "$here" = "$0" ] && here=.
script="$here/agy-statusline.mjs"

_as_lib=$here/../hooks/lib/native-dispatch.sh
[ -r "$_as_lib" ] || _as_lib=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/lib/native-dispatch.sh
_as_have_lib=0
if [ -r "$_as_lib" ]; then
  # shellcheck source=SCRIPTDIR/../hooks/lib/native-dispatch.sh
  . "$_as_lib" && _as_have_lib=1
fi

if [ "$_as_have_lib" = 1 ] && [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ] \
  && hov_native_resolve hov-statusline "$here" "${HOV_STATUSLINE_NATIVE_BIN:-}"; then
  hov_find_node || true
  HOV_STATUSLINE_DIR=$_HOV_NATIVE_ROOT HOV_NODE_BIN=${_HOV_NODE_BIN:-node} "$_HOV_NATIVE_EXE" agy-statusline 2>/dev/null || true
  exit 0
fi

node=
if [ "$_as_have_lib" = 1 ]; then
  if [ -n "${HOV_AGY_NODE_CANDIDATES:-}" ]; then
    hov_find_node "$HOV_AGY_NODE_CANDIDATES" && node=$_HOV_NODE_BIN
  else
    hov_find_node "/usr/bin/node /usr/local/bin/node /opt/homebrew/bin/node $HOME/.local/share/mise/shims/node" && node=$_HOV_NODE_BIN
  fi
fi
if [ -z "$node" ] && [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ]; then
  node=$(command -v node 2>/dev/null)
fi

[ -n "$node" ] || exit 0
[ -f "$script" ] || exit 0

"$node" "$script" 2>/dev/null || true
exit 0
