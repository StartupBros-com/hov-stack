#!/bin/sh
# Launcher for local-statusline.mjs (Claude Code HUD statusLine renderer).
# Native-first via shared `hooks/lib/native-dispatch.sh` (`hov-statusline`),
# with automatic non-shim Node.js fallback. Resolves symlinks (e.g.
# ~/.config/statusline-stack/local-statusline.sh -> <repo>/statusline-stack/...)
# so checkout identity (`[ -ef ]`) matches cleanly. Always exits 0 silently.

_ls_self=$0
if [ -L "$_ls_self" ] && command -v readlink >/dev/null 2>&1; then
  _ls_real=$(readlink -f "$_ls_self" 2>/dev/null) && [ -n "$_ls_real" ] && _ls_self=$_ls_real
fi
here=${_ls_self%/*}
[ "$here" = "$_ls_self" ] && here=.
script="$here/local-statusline.mjs"

_ls_lib=$here/../hooks/lib/native-dispatch.sh
[ -r "$_ls_lib" ] || _ls_lib=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/hooks/lib/native-dispatch.sh
_ls_have_lib=0
if [ -r "$_ls_lib" ]; then
  # shellcheck source=SCRIPTDIR/../hooks/lib/native-dispatch.sh
  . "$_ls_lib" && _ls_have_lib=1
fi

if [ "$_ls_have_lib" = 1 ] && hov_native_resolve hov-statusline "$here" "${HOV_STATUSLINE_NATIVE_BIN:-}"; then
  hov_find_node || true
  HOV_STATUSLINE_DIR=$_HOV_NATIVE_ROOT HOV_NODE_BIN=${_HOV_NODE_BIN:-node} "$_HOV_NATIVE_EXE" local-statusline 2>/dev/null || true
  exit 0
fi

node=
if [ "$_ls_have_lib" = 1 ]; then
  hov_find_node "/usr/bin/node /usr/local/bin/node /opt/homebrew/bin/node $HOME/.local/share/mise/shims/node" && node=$_HOV_NODE_BIN
fi
[ -n "$node" ] || node=$(command -v node 2>/dev/null)
[ -n "$node" ] || exit 0
[ -f "$script" ] || exit 0

"$node" "$script" 2>/dev/null || true
exit 0
