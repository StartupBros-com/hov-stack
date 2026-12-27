#!/usr/bin/env bash
# build.sh <outdir> <commit>: builds the plugin's five programs from the guard's sources at
# that commit. The same commit gives the same bytes on any machine.
set -euo pipefail
out=$(cd "$1" && pwd) commit=$2
cd "$(dirname "$0")/../../.."
src=$(mktemp -d) || exit 1
trap 'chmod -R u+w "${src:?}"; rm -rf "${src:?}"' EXIT
git archive "$commit" tools/hov-guard/redirects | tar -x -C "$src"
cd "$src/tools/hov-guard/redirects"
export CGO_ENABLED=0 GOTOOLCHAIN=go1.27.3 GOFLAGS=-mod=readonly GOAMD64=v1 GOARM64=v8.0 GOEXPERIMENT='' GOWORK=off
for target in linux/amd64 linux/arm64 darwin/amd64 darwin/arm64 windows/amd64; do
  GOOS=${target%/*} GOARCH=${target#*/} go build -trimpath -buildvcs=false -ldflags='-s -w' \
    -o "$out/hov-guard-${target%/*}-${target#*/}" .
done
