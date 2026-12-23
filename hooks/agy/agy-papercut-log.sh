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

_ap_lib=$here/../lib/native-dispatch.sh
_ap_have_lib=0
if [ -r "$_ap_lib" ]; then
  # shellcheck source=SCRIPTDIR/../lib/native-dispatch.sh
  . "$_ap_lib" && _ap_have_lib=1
fi

if [ "$_ap_have_lib" = 1 ] && [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ] \
  && hov_native_resolve hov-hooks "$here/.." "${HOV_NATIVE_BIN:-}"; then
  printf '%s' "$payload" | HOV_HOOKS_DIR=$_HOV_NATIVE_ROOT "$_HOV_NATIVE_EXE" agy-papercut-log >/dev/null 2>&1 || true
  noop
fi

node=
if [ "$_ap_have_lib" = 1 ]; then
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

printf '%s' "$payload" | "$node" "$hook" >/dev/null 2>&1 || true
noop
