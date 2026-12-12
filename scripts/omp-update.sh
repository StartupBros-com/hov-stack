#!/usr/bin/env bash
# Install the omp release that omp/OMP_VERSION pins, globally with pnpm, and check that the omp
# on PATH now reports it. omp's own `omp update` is never used: this pnpm install is the source
# of truth, so every host runs the release hov-stack was tested against.
#
#   bash scripts/omp-update.sh           install the pin (nothing to do when it is already there)
#   bash scripts/omp-update.sh --check   exit 0 when the omp on PATH is the pin, else 1
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
pin=$(awk '$1 == "pin" { print $2 }' "$ROOT/omp/OMP_VERSION")
if [ -z "$pin" ]; then
  echo "omp-update: no pin line in $ROOT/omp/OMP_VERSION" >&2
  exit 2
fi

# omp runs on the newest bun the host has, as bin/hov-omp starts it (omp/lib/bun.sh).
# shellcheck source=../omp/lib/bun.sh
. "$ROOT/omp/lib/bun.sh"
omp_bun_first

omp_version() {  # sets have to the version the omp on PATH reports; empty when absent or broken
  have="" OMP_START_ERROR=""
  command -v omp >/dev/null 2>&1 || return 0
  omp_read_version
  have=$OMP_HAVE
}

omp_version
case "${1:-}" in
  --check)
    if [ "$have" = "$pin" ]; then
      echo "omp $have is the pinned release"
      exit 0
    fi
    if [ -n "$OMP_START_ERROR" ]; then
      echo "omp does not start ($OMP_START_ERROR); $(omp_start_hint "$ROOT")"
      exit 1
    fi
    echo "omp is ${have:-not on PATH}; the pinned release is $pin: run bash $ROOT/scripts/omp-update.sh"
    exit 1
    ;;
  "") ;;
  *)
    echo "usage: omp-update.sh [--check]" >&2
    exit 2
    ;;
esac

if [ "$have" = "$pin" ]; then
  echo "omp $pin is already installed"
  exit 0
fi
# An omp that refuses every bun here is fixed by a newer bun, not by installing omp again.
case $OMP_START_ERROR in
  *"Bun runtime must be"*)
    echo "omp-update: omp does not start: $OMP_START_ERROR" >&2
    echo "omp-update: $(omp_start_hint "$ROOT"), then run this again" >&2
    exit 1 ;;
esac
command -v pnpm >/dev/null 2>&1 || { echo "omp-update: pnpm is not on PATH" >&2; exit 1; }
command -v bun >/dev/null 2>&1 || { echo "omp-update: omp runs on bun, and bun is not on PATH" >&2; exit 1; }

pnpm add -g "@oh-my-pi/pi-coding-agent@$pin"
hash -r
omp_version
now=$have
if [ -z "$now" ] && [ -n "$OMP_START_ERROR" ] && command -v omp >/dev/null 2>&1; then
  echo "omp-update: omp $pin is installed but does not start: $OMP_START_ERROR" >&2
  echo "omp-update: $(omp_start_hint "$ROOT")" >&2
  exit 1
fi
if [ "$now" != "$pin" ]; then
  echo "omp-update: after the install, omp --version reports '${now:-nothing}', not $pin." >&2
  echo "omp-update: the omp first on PATH is $(command -v omp || echo 'missing'); another install may shadow pnpm's." >&2
  exit 1
fi
echo "omp $pin installed"
