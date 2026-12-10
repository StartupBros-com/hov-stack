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

# fd 0 closed: fail closed immediately before any command substitution $(...).
{ true 3<&0; } 2>/dev/null || fallback

_ag_try_native() {
  case ${HOV_NATIVE_HOOKS:-1} in
    0 | false | FALSE | off | OFF | no | NO) return 1 ;;
  esac
  [ -z "${HOV_AGY_NODE_CANDIDATES:-}" ] || return 1
  _ag_ndir=$here/..
  _ag_nbin=${HOV_NATIVE_BIN:-${HOV_NATIVE_BIN_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.hov-stack/bin}/hov-hooks}
  [ -r "$_ag_nbin.current" ] || return 1
  _ag_ngen=
  IFS= read -r _ag_ngen <"$_ag_nbin.current" || [ -n "$_ag_ngen" ] || return 1
  [ -n "$_ag_ngen" ] && [ -d "$_ag_ngen" ] || return 1
  _ag_nexe=$_ag_ngen/${_ag_nbin##*/}
  [ -f "$_ag_nexe" ] && [ -x "$_ag_nexe" ] && [ -r "$_ag_ngen/root" ] && [ -r "$_ag_ngen/files" ] || return 1
  _ag_nroot=
  IFS= read -r _ag_nroot <"$_ag_ngen/root" || [ -n "$_ag_nroot" ] || return 1
  [ -n "$_ag_nroot" ] && [ "$_ag_ndir" -ef "$_ag_nroot" ] || return 1
  _ag_nok=1
  _ag_ncnt=0
  while IFS= read -r _ag_nf || [ -n "$_ag_nf" ]; do
    [ -n "$_ag_nf" ] || continue
    _ag_ncnt=$((_ag_ncnt + 1))
    if [ ! -f "$_ag_ndir/$_ag_nf" ] || [ "$_ag_ndir/$_ag_nf" -nt "$_ag_nexe" ]; then
      _ag_nok=0
      break
    fi
  done <"$_ag_ngen/files"
  [ "$_ag_nok" = 1 ] && [ "$_ag_ncnt" -gt 0 ] || return 1
  out=$("$_ag_nexe" agy-guard) || fallback
  case $out in
    '{'*'"decision"'*) printf '%s\n' "$out"; exit 0 ;;
    *) fallback ;;
  esac
}
_ag_try_native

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
