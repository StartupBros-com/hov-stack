# shellcheck shell=bash
# shellcheck disable=SC2034  # the OMP_BIN* variables set here are read by the scripts that source it
# omp/lib/binary.sh: the omp release binary hov-stack installs, and which omp program hov-stack
# runs (#1297). Sourced by bin/hov-omp, omp/bin/omp, omp/link.sh, scripts/omp-update.sh,
# setup and scripts/harness-doctor.sh.
#
# scripts/omp-update.sh can install the release omp/OMP_VERSION pins, sha256-checked, as
# <root>/<version>/omp, where <root> is $XDG_DATA_HOME/hov-stack/omp (else
# ~/.local/share/hov-stack/omp). That is opt-in, for a machine whose OS does not keep omp current;
# omp/bin/omp, linked as ~/.local/bin/omp only then, runs bin/hov-omp on it. Everywhere else
# (Omarchy keeps omp current with `omarchy update`) the omp on PATH is used, as before.

_omp_bin_here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
command -v omp_version_ge >/dev/null 2>&1 || . "$_omp_bin_here/bun.sh"

# omp_version_file: the OMP_VERSION this checkout pins ($HOV_OMP_VERSION_FILE overrides, for tests).
omp_version_file() {
  printf '%s' "${HOV_OMP_VERSION_FILE:-$_omp_bin_here/../OMP_VERSION}"
}

# omp_pin_field pin|min: that line's value from omp_version_file.
omp_pin_field() {
  local f k v _rest
  f=${HOV_OMP_VERSION_FILE:-$_omp_bin_here/../OMP_VERSION}
  [ -r "$f" ] || return 0
  while read -r k v _rest; do
    if [ "$k" = "$1" ]; then printf '%s\n' "$v"; return 0; fi
  done <"$f"
}

# omp_pin_sha256 PLATFORM: the pinned release binary's sha256 for PLATFORM, or nothing.
omp_pin_sha256() {
  local f k p s _rest
  f=${HOV_OMP_VERSION_FILE:-$_omp_bin_here/../OMP_VERSION}
  [ -r "$f" ] || return 0
  while read -r k p s _rest; do
    if [ "$k" = "sha256" ] && [ "$p" = "$1" ]; then printf '%s\n' "$s"; return 0; fi
  done <"$f"
}

# omp_binary_root: the folder holding one <version>/omp per installed release.
omp_binary_root() {
  local d=${XDG_DATA_HOME:-}
  case $d in /*) ;; *) d=$HOME/.local/share ;; esac
  printf '%s/hov-stack/omp' "$d"
}

# omp_platform: the release asset suffix for this machine (linux-x64, linux-arm64, darwin-arm64,
# darwin-x64, linux-musl-x64, linux-musl-arm64), or nothing for one omp ships no binary for.
omp_platform() {
  local os arch libc="" f
  os=$(uname -s 2>/dev/null) arch=$(uname -m 2>/dev/null)
  case $arch in x86_64 | amd64) arch=x64 ;; aarch64 | arm64) arch=arm64 ;; *) return 0 ;; esac
  case $os in
    Linux)
      # musl's loader is the reliable tell; glibc hosts have none of these.
      for f in /lib/ld-musl-*.so.1; do [ -e "$f" ] && libc=musl- && break; done
      printf 'linux-%s%s' "$libc" "$arch" ;;
    Darwin) printf 'darwin-%s' "$arch" ;;
  esac
}

# omp_wrapper: the path of hov-stack's omp wrapper in this checkout.
omp_wrapper() {
  local base=${_omp_bin_here%/lib}
  if [ "$base" != "$_omp_bin_here" ] && [ -d "$base/bin" ]; then
    printf '%s/bin/omp' "$base"
    return 0
  fi
  printf '%s' "$(cd "$_omp_bin_here/../bin" 2>/dev/null && pwd -P)/omp"
}

# omp_resolve: sets OMP_BIN to the omp program hov-stack runs, and OMP_BIN_KIND to how it was
# found: "pinned" (the pinned release in omp_binary_root), "installed" (the newest other release
# there at or above the minimum; OMP_BIN_VERSION names it), "path" (an omp on PATH, the first that
# is not hov-stack's wrapper) or "none" (OMP_BIN empty). Never picks the wrapper: it runs
# bin/hov-omp, which runs OMP_BIN. Returns 0.
omp_resolve() {
  local root pin="" min="" vf k fval _rest v best="" best_v="" wrapper cand
  OMP_BIN="" OMP_BIN_KIND=none OMP_BIN_VERSION=""
  root=${XDG_DATA_HOME:-}
  case $root in /*) ;; *) root=$HOME/.local/share ;; esac
  root=$root/hov-stack/omp
  vf=${HOV_OMP_VERSION_FILE:-$_omp_bin_here/../OMP_VERSION}
  if [ -r "$vf" ]; then
    while read -r k fval _rest; do
      case $k in
        pin) [ -z "$pin" ] && pin=$fval ;;
        min) [ -z "$min" ] && min=$fval ;;
      esac
      [ -n "$pin" ] && [ -n "$min" ] && break
    done <"$vf"
  fi
  if [ -n "$pin" ] && [ -x "$root/$pin/omp" ]; then
    OMP_BIN=$root/$pin/omp OMP_BIN_KIND=pinned OMP_BIN_VERSION=$pin
    return 0
  fi
  for cand in "$root"/*/omp; do
    [ -x "$cand" ] || continue
    v=${cand%/omp}
    v=${v##*/}
    case $v in [0-9]*.[0-9]*) ;; *) continue ;; esac
    if [ -n "$min" ] && ! omp_version_ge "$v" "$min"; then continue; fi
    if [ -z "$best_v" ] || ! omp_version_ge "$best_v" "$v"; then best=$cand best_v=$v; fi
  done
  if [ -n "$best" ]; then
    OMP_BIN=$best OMP_BIN_KIND=installed OMP_BIN_VERSION=$best_v
    return 0
  fi
  wrapper=$(omp_wrapper)
  while IFS= read -r cand; do
    [ -n "$cand" ] || continue
    [ -e "$wrapper" ] && [ "$cand" -ef "$wrapper" ] && continue
    OMP_BIN=$cand OMP_BIN_KIND=path
    return 0
  done < <(type -aP omp 2>/dev/null)
  return 0
}
