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

omp_version() {  # the version the omp on PATH reports, or nothing
  command -v omp >/dev/null 2>&1 || return 0
  omp --version 2>/dev/null | sed -n 's#^omp/##p' | head -n 1
}

have=$(omp_version)
case "${1:-}" in
  --check)
    if [ "$have" = "$pin" ]; then
      echo "omp $have is the pinned release"
      exit 0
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
command -v pnpm >/dev/null 2>&1 || { echo "omp-update: pnpm is not on PATH" >&2; exit 1; }
command -v bun >/dev/null 2>&1 || { echo "omp-update: omp runs on bun, and bun is not on PATH" >&2; exit 1; }

pnpm add -g "@oh-my-pi/pi-coding-agent@$pin"
hash -r
now=$(omp_version)
if [ "$now" != "$pin" ]; then
  echo "omp-update: after the install, omp --version reports '${now:-nothing}', not $pin." >&2
  echo "omp-update: the omp first on PATH is $(command -v omp || echo 'missing'); another install may shadow pnpm's." >&2
  exit 1
fi
echo "omp $pin installed"
