#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
bash tests/run.test.sh
node --test tests/omp.test.js

# What a release will do: build the four programs and compare them with the pinned hashes.
out=$(mktemp -d) || exit 1
trap 'rm -rf "${out:?}"' EXIT
bash release/stage-assets.sh "$out"
echo "ok   the pinned programs build again: $(ls "$out" | xargs)"
