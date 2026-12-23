#!/bin/sh
# Launcher for agy-guard.js. agy fails open on a missing command or a crash, so
# this prints the fallback decision itself whenever node is absent, node exits
# non-zero, or its stdout is not a decision object. Builtins only on the fallback
# path, so it stays correct with a minimal PATH.
#
# Native dispatch (#1225): when a fresh locally built `hov-hooks` generation
# exists for this checkout (`<bin>.current`, `[ -ef ]` checkout match, every
# tracked source file present and `! -nt` the generation executable), runs
# `<exe> agy-guard` directly instead of starting Node.js. Set
# HOV_NATIVE_HOOKS=0 to force Node.js immediately.
#
# Test hook: HOV_AGY_NODE_CANDIDATES (space-separated) replaces the list of
# absolute node paths tried after `command -v node` (and bypasses native
# dispatch so launcher fallback tests exercise the Node path).

fallback() {
  if [ "${HOV_ADVISE_CHILD:-}" = "1" ]; then
    printf '%s\n' '{"decision":"deny","reason":"agy-guard launcher could not run the guard (hov-advise child run)."}'
  elif [ "${HOV_AGY_ADAPTER:-}" = "1" ]; then
    printf '%s\n' '{"decision":"deny","reason":"agy-guard launcher could not run the guard (adapter run)."}'
  else
    printf '%s\n' '{"decision":"force_ask","reason":"agy-guard launcher could not run the guard (direct session)."}'
  fi
  exit 0
}

here=${0%/*}
[ "$here" = "$0" ] && here=.
guard="$here/agy-guard.js"

# fd 0 closed: fail closed immediately before any command substitution $(...).
{ true 3<&0; } 2>/dev/null || fallback

_ag_lib=$here/../lib/native-dispatch.sh
_ag_have_lib=0
if [ -r "$_ag_lib" ]; then
  # shellcheck source=SCRIPTDIR/../lib/native-dispatch.sh
  . "$_ag_lib" && _ag_have_lib=1
fi

if [ "$_ag_have_lib" = 1 ] && [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ] \
  && hov_native_resolve hov-hooks "$here/.." "${HOV_NATIVE_BIN:-}"; then
  out=$(HOV_HOOKS_DIR=$_HOV_NATIVE_ROOT "$_HOV_NATIVE_EXE" agy-guard) || fallback
  case $out in
    '{'*'"decision"'*) printf '%s\n' "$out"; exit 0 ;;
    *) fallback ;;
  esac
fi

node=
if [ "$_ag_have_lib" = 1 ]; then
  if [ -n "${HOV_AGY_NODE_CANDIDATES:-}" ]; then
    hov_find_node "$HOV_AGY_NODE_CANDIDATES" && node=$_HOV_NODE_BIN
  else
    hov_find_node "/usr/bin/node /usr/local/bin/node /opt/homebrew/bin/node $HOME/.local/share/mise/shims/node" && node=$_HOV_NODE_BIN
  fi
fi
if [ -z "$node" ] && [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ]; then
  node=$(command -v node 2>/dev/null)
fi
[ -n "$node" ] || fallback
[ -f "$guard" ] || fallback

out=$("$node" "$guard") || fallback
case $out in
  '{'*'"decision"'*) printf '%s\n' "$out" ;;
  *) fallback ;;
esac
