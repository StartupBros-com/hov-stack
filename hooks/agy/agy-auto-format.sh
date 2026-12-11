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

_af_lib=$here/../lib/native-dispatch.sh
_af_have_lib=0
if [ -r "$_af_lib" ]; then
  # shellcheck source=SCRIPTDIR/../lib/native-dispatch.sh
  . "$_af_lib" && _af_have_lib=1
fi

if [ "$_af_have_lib" = 1 ] && [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ] \
  && hov_native_resolve hov-hooks "$here/.." "${HOV_NATIVE_BIN:-}"; then
  HOV_HOOKS_DIR=$_HOV_NATIVE_ROOT "$_HOV_NATIVE_EXE" agy-auto-format >/dev/null 2>&1 || true
  noop
fi

node=
if [ "$_af_have_lib" = 1 ]; then
  if [ -n "${HOV_AGY_NODE_CANDIDATES:-}" ]; then
    hov_find_node "$HOV_AGY_NODE_CANDIDATES" && node=$_HOV_NODE_BIN
  else
    hov_find_node "/usr/bin/node /usr/local/bin/node /opt/homebrew/bin/node $HOME/.local/share/mise/shims/node" && node=$_HOV_NODE_BIN
  fi
fi
if [ -z "$node" ] && [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ]; then
  node=$(command -v node 2>/dev/null)
fi
[ -n "$node" ] || noop
[ -f "$hook" ] || noop

"$node" "$hook" >/dev/null 2>&1 || true
noop
