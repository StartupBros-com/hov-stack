#!/bin/sh
# Self-contained POSIX launcher for papercut plugin hooks.
#
#   sh "${CLAUDE_PLUGIN_ROOT}/hooks/run-hook.sh" "${CLAUDE_PLUGIN_ROOT}/hooks/<hook>.js"
#
# 1. Native fast path: when a fresh locally compiled `papercut-hooks` generation
#    exists for this exact plugin root (`<bin>.current`, `[ -ef ]` root match,
#    every listed source present and `! -nt` the executable), execs it directly
#    with zero Node.js startup. Set HOV_NATIVE_HOOKS=0 to force Node.
# 2. Non-shim Node fallback: walks PATH in pure POSIX sh skipping version-manager
#    shims (`*/mise/shims`, `*/.asdf/shims`, `*/asdf/shims`) and `/mnt/*` (WSL
#    drvfs) before falling back to bare `exec node "$@"`.

_pc_script=$1
_pc_sub=
_pc_root=
case $_pc_script in
  */hooks/read-ceiling-chunk.js)
    [ $# -eq 1 ] && _pc_sub=read-ceiling-chunk && _pc_root=${_pc_script%/hooks/read-ceiling-chunk.js} ;;
  */hooks/structured-output-unwrap.js)
    [ $# -eq 1 ] && _pc_sub=structured-output-unwrap && _pc_root=${_pc_script%/hooks/structured-output-unwrap.js} ;;
  */hooks/papercut-log.js)
    [ $# -eq 1 ] && _pc_sub=papercut-log && _pc_root=${_pc_script%/hooks/papercut-log.js} ;;
esac

_pc_try_native() {
  case ${HOV_NATIVE_HOOKS:-1} in
    0 | false | FALSE | off | OFF | no | NO) return ;;
  esac
  [ -n "$_pc_sub" ] && [ -n "$_pc_root" ] || return
  { true 3<&0; } 2>/dev/null || return
  _pc_bin=${PAPERCUT_NATIVE_BIN:-${HOV_NATIVE_BIN_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.hov-stack/bin}/papercut-hooks}
  [ -r "$_pc_bin.current" ] || return
  _pc_gen=
  IFS= read -r _pc_gen <"$_pc_bin.current" || [ -n "$_pc_gen" ] || return
  [ -n "$_pc_gen" ] && [ -d "$_pc_gen" ] || return
  _pc_exe=$_pc_gen/${_pc_bin##*/}
  [ -f "$_pc_exe" ] && [ -x "$_pc_exe" ] && [ -r "$_pc_gen/root" ] && [ -r "$_pc_gen/files" ] || return
  _pc_groot=
  IFS= read -r _pc_groot <"$_pc_gen/root" || [ -n "$_pc_groot" ] || return
  [ -n "$_pc_groot" ] && [ "$_pc_root" -ef "$_pc_groot" ] || return
  _pc_ok=1
  _pc_cnt=0
  while IFS= read -r _pc_f || [ -n "$_pc_f" ]; do
    [ -n "$_pc_f" ] || continue
    _pc_cnt=$((_pc_cnt + 1))
    if [ ! -f "$_pc_root/$_pc_f" ] || [ "$_pc_root/$_pc_f" -nt "$_pc_exe" ]; then
      _pc_ok=0
      break
    fi
  done <"$_pc_gen/files"
  [ "$_pc_ok" = 1 ] && [ "$_pc_cnt" -gt 0 ] || return
  exec "$_pc_exe" "$_pc_sub"
}
_pc_try_native

set -f
_pc_ifs=$IFS
IFS=:
for _pc_d in $PATH; do
  case $_pc_d in
    '' | /mnt/* | */mise/shims | */mise/shims/ | */.asdf/shims | */.asdf/shims/ | */asdf/shims | */asdf/shims/) continue ;;
  esac
  if [ -f "$_pc_d/node" ] && [ -x "$_pc_d/node" ]; then
    IFS=$_pc_ifs
    set +f
    exec "$_pc_d/node" "$@"
  fi
done
IFS=$_pc_ifs
set +f
exec node "$@"
