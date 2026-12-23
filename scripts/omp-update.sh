#!/usr/bin/env bash
# Install the omp release omp/OMP_VERSION pins: the maker's release binary for this platform,
# checked against the sha256 pinned there, into hov-stack's own folder (omp/lib/binary.sh), where
# omp/bin/omp and bin/hov-omp run it (#1297). Opt-in, for a machine whose OS does not keep omp
# current: where it does (Omarchy's package or mise tool, updated by `omarchy update`), hov-stack
# uses that omp and this script is not needed. Nothing here touches PATH.
#
#   bash scripts/omp-update.sh           install the pin (nothing to do when it is already there)
#   bash scripts/omp-update.sh --check   exit 0 when the pinned binary is installed and intact, else 1
#
# Ceremony Test (HARNESS.md § Doctrine):
#   consumer    — an operator on a host with no OS updater for omp (omp/README.md, Install step
#                 1); harness-doctor 10e3 runs --check where it installed; omp/bin/omp and
#                 bin/hov-omp run what it installs.
#   gate        — the sha256 omp/OMP_VERSION pins for this platform, fail-closed (no line, no
#                 install); then `--version` on the staged copy must report the pin before it is
#                 renamed into place, so a failed check leaves the installed copy untouched.
#   defect      — the pnpm install this replaced needed pnpm and a matching bun, and ran a copy
#                 nothing verified; where no package manager updates omp, nothing pinned it.
#   delete-when — omp ships an installer that verifies, pins, and installs off PATH.
#
# Env: OMP_RELEASE_BASE_URL, the folder the omp-<platform> assets are under (default
# https://github.com/can1357/oh-my-pi/releases/download/v<pin>); tests point it at a file:// one.
# The release installed before the pin is kept, for going back by hand; older ones are removed.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
# shellcheck source=../omp/lib/binary.sh
. "$ROOT/omp/lib/binary.sh"

die() { echo "omp-update: $*" >&2; exit 1; }

mode=install
case "${1:-}" in
  --check) mode=check ;;
  "") ;;
  *) echo "usage: omp-update.sh [--check]" >&2; exit 2 ;;
esac

pin=$(omp_pin_field pin)
[ -n "$pin" ] || { echo "omp-update: no pin line in $(omp_version_file)" >&2; exit 2; }
platform=$(omp_platform)
[ -n "$platform" ] || die "omp ships no release binary for $(uname -s) $(uname -m)"
want=$(omp_pin_sha256 "$platform")
[ -n "$want" ] || die "omp/OMP_VERSION pins no sha256 for $platform; add one with the pin (see the comment there)"
root=$(omp_binary_root)
dest=$root/$pin/omp

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{ print $1 }'
  else
    shasum -a 256 "$1" | awk '{ print $1 }'
  fi
}

# version_of FILE: the release FILE --version reports, or nothing. Bounded: a wedged binary must
# not hang the install.
version_of() {
  local out
  if command -v timeout >/dev/null 2>&1; then
    out=$(timeout 60 "$1" --version 2>&1) || true
  else
    out=$(perl -e 'alarm shift; exec @ARGV' 60 "$1" --version 2>&1) || true
  fi
  printf '%s\n' "$out" | sed -n 's#^omp/##p' | head -n 1
}

# intact: the pinned binary is there, has the pinned bytes, and says it is the pin.
intact() {
  [ -x "$dest" ] && [ "$(sha256_of "$dest")" = "$want" ] && [ "$(version_of "$dest")" = "$pin" ]
}

if [ "$mode" = check ]; then
  if intact; then
    echo "omp $pin is the pinned release ($dest)"
    exit 0
  fi
  if [ -e "$dest" ]; then
    echo "omp $pin at $dest does not match its pinned sha256 or version: run bash $ROOT/scripts/omp-update.sh"
  else
    omp_resolve
    echo "omp $pin is not installed (${OMP_BIN:+running $OMP_BIN, }pinned release missing): run bash $ROOT/scripts/omp-update.sh"
  fi
  exit 1
fi

if intact; then
  echo "omp $pin is already installed ($dest)"
  exit 0
fi

command -v curl >/dev/null 2>&1 || die "curl is not on PATH"
base=${OMP_RELEASE_BASE_URL:-https://github.com/can1357/oh-my-pi/releases/download/v$pin}
url=$base/omp-$platform

mkdir -p "$root/$pin"
stage=$(mktemp "$root/$pin/.omp.XXXXXX") || die "cannot create a staging file in $root/$pin"
trap 'rm -f "$stage"' EXIT
echo "omp-update: downloading $url"
curl -fsSL --retry 2 -o "$stage" "$url" || die "download failed: $url"
got=$(sha256_of "$stage")
[ "$got" = "$want" ] || die "sha256 mismatch for omp-$platform $pin: got $got, pinned $want; nothing installed"
chmod 755 "$stage"
staged_v=$(version_of "$stage")
[ "$staged_v" = "$pin" ] || die "the downloaded omp reports '${staged_v:-nothing}', not $pin; nothing installed"
mv -f "$stage" "$dest"
trap - EXIT

# Keep the newest release older than the pin, for going back by hand; remove the rest of
# hov-stack's own copies. Nothing outside omp_binary_root is touched.
prev="" prev_v=""
for cand in "$root"/*/omp; do
  [ -x "$cand" ] || continue
  v=${cand%/omp}
  v=${v##*/}
  [ "$v" = "$pin" ] && continue
  case $v in [0-9]*.[0-9]*) ;; *) continue ;; esac
  omp_version_ge "$v" "$pin" && continue
  if [ -z "$prev_v" ] || ! omp_version_ge "$prev_v" "$v"; then prev=$cand prev_v=$v; fi
done
for cand in "$root"/*/omp; do
  [ -e "$cand" ] || continue
  v=${cand%/omp}
  v=${v##*/}
  [ "$v" = "$pin" ] || [ "$v" = "$prev_v" ] && continue
  case $v in [0-9]*.[0-9]*) rm -f "$cand" && rmdir "${cand%/omp}" 2>/dev/null || true ;; esac
done
echo "omp $pin installed ($dest)${prev:+; kept $prev_v for going back}"
