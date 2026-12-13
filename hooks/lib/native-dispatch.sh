# shellcheck shell=sh
# hooks/lib/native-dispatch.sh — shared POSIX sh primitives for native-first
# hook and statusline launchers (issue #1251).
#
# Source with `. "<path>/native-dispatch.sh"` from any POSIX `/bin/sh` launcher.
# Pure shell builtins + `read` only: ZERO forks, ZERO subshells, safe under
# both `dash` and `bash --posix`.
#
# Functions:
#   hov_native_resolve <target> <root-dir> [bin-override]
#     Checks HOV_NATIVE_HOOKS kill switch and validates an atomic build
#     generation (`<bin>.current` -> immutable gen dir with `<target>`, `root`,
#     `files`): `[ -ef ]` checkout/root match and every listed source file
#     present and `! -nt` the executable.
#     Sets `_HOV_NATIVE_EXE`, `_HOV_NATIVE_ROOT`, and `_HOV_NATIVE_GEN` on
#     success (returns 0); clears all three on miss/stale/disabled (returns 1).
#
#   hov_native_route_lookup <gen-dir> <kind> <key>
#     Manifest-driven zero-fork route resolver over `<gen-dir>/routes`
#     (4-column TSV: `<kind>\t<key>\t<subcommand>\t<flags-or-dash>`).
#     Sets `_HOV_NATIVE_SUBCMD` and `_HOV_NATIVE_FLAGS` on match (returns 0);
#     clears both on miss or missing/unreadable routes file (returns 1).
#
#   hov_find_node [fallback-candidates]
#     Finds the first executable `node` on PATH outside version-manager shim
#     directories (`*/mise/shims`, `*/.asdf/shims`, `*/asdf/shims`) and `/mnt/*`
#     (WSL drvfs). If none is on PATH, tries optional whitespace-separated
#     candidate paths. Sets `_HOV_NODE_BIN` on success (returns 0), else clears
#     it (returns 1).
#
#   hov_native_exec <target> <root-dir> <bin-override> <fallback-script> [subcmd-and-args...]
#     One-line zero-fork dispatch primitive for simple single- or multi-call
#     POSIX launchers: resolves a fresh native generation via hov_native_resolve
#     and execs it with [subcmd-and-args...]; on miss/stale/kill-switch, execs
#     the first non-shim Node on PATH (via hov_find_node) on <fallback-script>
#     passing through any remaining args.
#
# Variables prefixed `_hnd_*` and `_HOV_NATIVE_*` / `_HOV_NODE_BIN` are owned
# by this library and reset before use so inherited env cannot steer dispatch.

hov_native_resolve() {
  _HOV_NATIVE_EXE=
  _HOV_NATIVE_ROOT=
  _HOV_NATIVE_GEN=
  _HOV_NATIVE_DISPATCH_GEN=
  case ${HOV_NATIVE_HOOKS:-1} in
    0 | false | FALSE | off | OFF | no | NO) return 1 ;;
  esac
  _hnd_target=$1
  _hnd_dir=$2
  _hnd_override=${3:-}
  [ -n "$_hnd_target" ] && [ -n "$_hnd_dir" ] || return 1
  if [ -n "$_hnd_override" ]; then
    _hnd_bin=$_hnd_override
  else
    _hnd_bin=${HOV_NATIVE_BIN_DIR:-${CLAUDE_CONFIG_DIR:-$HOME/.claude}/.hov-stack/bin}/$_hnd_target
  fi
  [ -r "$_hnd_bin.current" ] || return 1
  _hnd_gen=
  IFS= read -r _hnd_gen <"$_hnd_bin.current" || [ -n "$_hnd_gen" ] || return 1
  [ -n "$_hnd_gen" ] && [ -d "$_hnd_gen" ] || return 1
  _hnd_exe=$_hnd_gen/${_hnd_bin##*/}
  [ -f "$_hnd_exe" ] && [ -x "$_hnd_exe" ] && [ -r "$_hnd_gen/root" ] && [ -r "$_hnd_gen/files" ] || return 1
  if [ -r "$_hnd_gen/dispatch.sh" ]; then
    _hnd_d_root=
    # Buffered `.` read (~1 syscall in dash) replaces ~2,700 1-byte `read -r`
    # syscalls over `root`, `files`, and `routes`.
    # shellcheck disable=SC1091
    . "$_hnd_gen/dispatch.sh" 2>/dev/null || return 1
    _hnd_root=$_hnd_d_root
    [ -n "$_hnd_root" ] && [ "$_hnd_dir" -ef "$_hnd_root" ] || return 1
    _hnd_d_check_files || return 1
    _HOV_NATIVE_EXE=$_hnd_exe
    _HOV_NATIVE_ROOT=$_hnd_root
    _HOV_NATIVE_GEN=$_hnd_gen
    _HOV_NATIVE_DISPATCH_GEN=$_hnd_gen
    return 0
  fi
  _hnd_root=
  IFS= read -r _hnd_root <"$_hnd_gen/root" || [ -n "$_hnd_root" ] || return 1
  [ -n "$_hnd_root" ] && [ "$_hnd_dir" -ef "$_hnd_root" ] || return 1
  _hnd_ok=1
  _hnd_cnt=0
  while IFS= read -r _hnd_f || [ -n "$_hnd_f" ]; do
    [ -n "$_hnd_f" ] || continue
    _hnd_cnt=$((_hnd_cnt + 1))
    if [ ! -f "$_hnd_dir/$_hnd_f" ] || [ "$_hnd_dir/$_hnd_f" -nt "$_hnd_exe" ]; then
      _hnd_ok=0
      break
    fi
  done <"$_hnd_gen/files"
  [ "$_hnd_ok" = 1 ] && [ "$_hnd_cnt" -gt 0 ] || return 1
  _HOV_NATIVE_EXE=$_hnd_exe
  _HOV_NATIVE_ROOT=$_hnd_root
  _HOV_NATIVE_GEN=$_hnd_gen
  return 0
}

hov_native_route_lookup() {
  _HOV_NATIVE_SUBCMD=
  _HOV_NATIVE_FLAGS=
  _hnd_rgen=$1
  _hnd_want_kind=$2
  _hnd_want_key=$3
  [ -n "$_hnd_rgen" ] && [ -n "$_hnd_want_kind" ] && [ -n "$_hnd_want_key" ] || return 1
  [ -r "$_hnd_rgen/routes" ] || return 1
  if [ "$_HOV_NATIVE_DISPATCH_GEN" = "$_hnd_rgen" ]; then
    _hnd_d_route_lookup "$_hnd_want_kind" "$_hnd_want_key"
    return $?
  fi
  if [ -r "$_hnd_rgen/dispatch.sh" ]; then
    # shellcheck disable=SC1091
    . "$_hnd_rgen/dispatch.sh" 2>/dev/null || return 1
    _HOV_NATIVE_DISPATCH_GEN=$_hnd_rgen
    _hnd_d_route_lookup "$_hnd_want_kind" "$_hnd_want_key"
    return $?
  fi
  _hnd_tab='	'
  while IFS=$_hnd_tab read -r _hnd_rk _hnd_rkey _hnd_rsub _hnd_rflags || [ -n "$_hnd_rk" ]; do
    if [ "$_hnd_rk" = "$_hnd_want_kind" ] && [ "$_hnd_rkey" = "$_hnd_want_key" ] && [ -n "$_hnd_rsub" ]; then
      _HOV_NATIVE_SUBCMD=$_hnd_rsub
      if [ "$_hnd_rflags" != "-" ]; then
        _HOV_NATIVE_FLAGS=$_hnd_rflags
      fi
      return 0
    fi
  done <"$_hnd_rgen/routes"
  return 1
}

hov_find_node() {
  _HOV_NODE_BIN=
  _hnd_cands=${1:-}
  _hnd_ifs=$IFS
  set -f
  IFS=:
  for _hnd_d in $PATH; do
    case $_hnd_d in
      '' | /mnt/* | */mise/shims | */mise/shims/ | */.asdf/shims | */.asdf/shims/ | */asdf/shims | */asdf/shims/) continue ;;
    esac
    if [ -f "$_hnd_d/node" ] && [ -x "$_hnd_d/node" ]; then
      _HOV_NODE_BIN=$_hnd_d/node
      break
    fi
  done
  IFS=$_hnd_ifs
  if [ -z "$_HOV_NODE_BIN" ] && [ -n "$_hnd_cands" ]; then
    for _hnd_c in $_hnd_cands; do
      if [ -f "$_hnd_c" ] && [ -x "$_hnd_c" ]; then
        _HOV_NODE_BIN=$_hnd_c
        break
      fi
    done
  fi
  set +f
  [ -n "$_HOV_NODE_BIN" ]
}

hov_native_exec() {
  _hnd_exec_target=$1
  _hnd_exec_root=$2
  _hnd_exec_override=$3
  _hnd_exec_script=$4
  shift 4
  if hov_native_resolve "$_hnd_exec_target" "$_hnd_exec_root" "$_hnd_exec_override"; then
    exec "$_HOV_NATIVE_EXE" "$@"
  fi
  if hov_find_node; then
    exec "$_HOV_NODE_BIN" "$_hnd_exec_script" "$@"
  fi
  exec node "$_hnd_exec_script" "$@"
}
