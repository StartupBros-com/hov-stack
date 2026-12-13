# shellcheck shell=bash
# shellcheck disable=SC2034  # the OMP_* variables set here are read by the scripts that source it
# omp/lib/bun.sh: which bun omp runs on, and what omp says when it will not start. Sourced by
# bin/hov-omp, omp/link.sh, scripts/omp-update.sh and scripts/harness-doctor.sh.
#
# omp refuses to start on a bun older than its package.json's engines.bun (19.4.11 and 19.5.1 need 1.4.4;
# packages/coding-agent/src/cli.ts checks it before anything else), and pnpm's omp launcher runs
# whichever bun is first on PATH. A host can hold more than one bun: bun's own installer puts
# ~/.bun/bin first on PATH in ~/.bashrc, and that copy goes stale beside mise's or a package
# manager's. So hov-stack runs omp on the newest bun the host has, without asking which.

# omp_version_ge A B: dotted version A is B or later (first three numbers; "1.4.5-canary.2" is 1.4.5).
omp_version_ge() {
  local IFS=. i x y
  local -a a b
  read -r -a a <<<"$1"
  read -r -a b <<<"$2"
  for i in 0 1 2; do
    x=${a[i]:-0} y=${b[i]:-0}
    x=${x%%[!0-9]*} y=${y%%[!0-9]*}
    x=${x:0:9} y=${y:0:9}  # keeps [ -gt ] inside the shell's integers
    [ "${x:-0}" -gt "${y:-0}" ] && return 0
    [ "${x:-0}" -lt "${y:-0}" ] && return 1
  done
  return 0
}

# _omp_probe CMD...: CMD with a 5-second limit (timeout, else perl's alarm, as on macOS; unbounded
# only where neither exists), so a wedged bun cannot hold up the launch, and with mise's
# auto-install off, so a mise shim for a version not installed fails instead of downloading it.
_omp_probe() {
  if command -v timeout >/dev/null 2>&1; then
    MISE_AUTO_INSTALL=0 timeout 5 "$@"
  elif command -v perl >/dev/null 2>&1; then
    MISE_AUTO_INSTALL=0 perl -e 'alarm shift; exec @ARGV' 5 "$@"
  else
    MISE_AUTO_INSTALL=0 "$@"
  fi
}

# _omp_bun_version PATH: the version that bun prints, or nothing when what it prints is not one
# (a mise shim in an untrusted folder prints an error; node standing in for bun prints v24...).
_omp_bun_version() {
  local v
  [ -x "$1" ] || return 0
  v=$(_omp_probe "$1" --version 2>/dev/null) || true
  v=${v%%$'\n'*}
  v=${v%%[[:space:]]*}
  case $v in [0-9]*.[0-9]*) printf '%s' "$v" ;; esac
}

# omp_bun_first: looks at three buns: the first on PATH, mise's (`mise which bun`), and
# $BUN_INSTALL/bin/bun (else ~/.bun/bin/bun). When one that answers with a version is newer than
# the first on PATH, its folder goes to the front of PATH, for omp and everything omp starts.
# PATH changes only then, so a mise shims folder (which would reorder every tool) never moves.
# Sets OMP_BUN and OMP_BUN_VERSION (the bun omp runs on; both empty when none answers),
# OMP_BUN_FIRST and OMP_BUN_FIRST_VERSION (the one first on PATH before), and OMP_BUN_MOVED (1
# when PATH changed, else 0). Prints nothing, and returns 0 whatever it finds.
omp_bun_first() {
  local first="" first_v="" best="" best_v="" cand v
  local -a cands=()
  OMP_BUN="" OMP_BUN_VERSION="" OMP_BUN_FIRST="" OMP_BUN_FIRST_VERSION="" OMP_BUN_MOVED=0
  first=$(type -P bun 2>/dev/null) || first=""  # the file on PATH, never an alias or function
  case $first in /* | "") ;; *) first=$PWD/$first ;; esac  # from a relative PATH entry
  [ -z "$first" ] || first_v=$(_omp_bun_version "$first")
  if command -v mise >/dev/null 2>&1; then
    cand=$(_omp_probe mise which bun 2>/dev/null) || cand=""
    case $cand in /*) cands+=("$cand") ;; esac
  fi
  cand=${BUN_INSTALL:-}
  case $cand in /*) ;; *) cand=$HOME/.bun ;; esac
  cands+=("$cand/bin/bun")
  best=$first best_v=$first_v
  for cand in "${cands[@]}"; do
    [ "$cand" = "$first" ] && continue
    [ -n "$first" ] && [ "$cand" -ef "$first" ] && continue
    case ${cand%/*} in *:*) continue ;; esac  # a folder PATH cannot hold
    v=$(_omp_bun_version "$cand")
    [ -n "$v" ] || continue
    if [ -z "$best_v" ] || ! omp_version_ge "$best_v" "$v"; then
      best=$cand best_v=$v
    fi
  done
  OMP_BUN_FIRST=$first OMP_BUN_FIRST_VERSION=$first_v
  [ -n "$best_v" ] || return 0
  OMP_BUN=$best OMP_BUN_VERSION=$best_v
  if [ "$best" != "$first" ]; then
    cand=${best%/*}
    PATH=${cand:-/}:$PATH
    export PATH
    hash -r
    OMP_BUN_MOVED=1
  fi
  return 0
}

# omp_read_version: runs `$OMP_BIN --version` (omp/lib/binary.sh's omp_resolve sets OMP_BIN; plain
# `omp` on PATH when it is unset) and sets OMP_HAVE to the release it reports. When it
# reports none, OMP_HAVE is empty and OMP_START_ERROR holds the first line omp printed (its own
# reason, such as "error: Bun runtime must be >= 1.4.4 (found v1.4.2). ..."), else a note that it
# printed nothing. Call omp_bun_first first. Returns 0.
omp_read_version() {
  local out
  OMP_HAVE="" OMP_START_ERROR=""
  out=$("${OMP_BIN:-omp}" --version 2>&1) || true
  OMP_HAVE=$(printf '%s\n' "$out" | sed -n 's#^omp/##p' | head -n 1)
  if [ -z "$OMP_HAVE" ]; then
    OMP_START_ERROR=$(printf '%s\n' "$out" | sed -n '/[^[:space:]]/{s/^[[:space:]]*//;p;q;}')
    [ -n "$OMP_START_ERROR" ] || OMP_START_ERROR="omp --version printed nothing"
  fi
  return 0
}

# omp_start_hint: one clause on what to do about OMP_START_ERROR. For a bun too old it names the
# newest bun omp_bun_first found; otherwise it names scripts/omp-update.sh (under $1, the checkout).
omp_start_hint() {
  case $OMP_START_ERROR in
    *"Bun runtime must be"*)
      if [ -n "$OMP_BUN" ]; then
        printf 'the newest bun found is %s (%s): update it to the version omp names' "$OMP_BUN_VERSION" "$OMP_BUN"
      else
        printf 'no bun on this host answers with a version: install the one omp names'
      fi ;;
    *) printf 'reinstall it: bash %s/scripts/omp-update.sh' "$1" ;;
  esac
}
