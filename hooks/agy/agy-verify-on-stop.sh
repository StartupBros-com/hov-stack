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

# Claude Code owns verification in adapter runs. Drain even a large Stop payload
# before replying so the caller doesn't get a broken pipe while writing it.
if [ "${HOV_AGY_ADAPTER:-}" = 1 ]; then
  command -p cat >/dev/null
  noop
fi

here=${0%/*}
[ "$here" = "$0" ] && here=.
hook="$here/agy-verify-on-stop.js"

_av_lib=$here/../lib/native-dispatch.sh
_av_have_lib=0
if [ -r "$_av_lib" ]; then
  # shellcheck source=SCRIPTDIR/../lib/native-dispatch.sh
  . "$_av_lib" && _av_have_lib=1
fi

node=
if [ "$_av_have_lib" = 1 ]; then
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

out=$("$node" "$hook") || noop
case $out in
  '{'*'}') printf '%s\n' "$out" ;;
  *) noop ;;
esac
