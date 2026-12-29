#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
bash tests/run.test.sh
node --test tests/omp.test.js

# What a release will do: build the five programs and compare them with the pinned hashes.
out=$(mktemp -d) || exit 1
trap 'rm -rf "${out:?}"' EXIT
mkdir "$out/pinned" "$out/now"
bash release/stage-assets.sh "$out/pinned"
echo "ok   the pinned programs build again: $(ls "$out/pinned" | xargs)"

# 0.1.20 went out with notes about rules that its programs did not have: the pin had stayed
# behind. So a change that carries a release needs programs built from the sources as they
# are at HEAD. One that releases nothing may land while the pin is behind.
bash release/build.sh "$out/now" HEAD
gzip -9n "$out/now"/hov-guard-*
if diff -r "$out/pinned" "$out/now"; then
  echo "ok   the sources at HEAD make the pinned programs"
elif [ -n "${BASE_SHA:-}" ] && git diff --quiet "$BASE_SHA" HEAD -- VERSION docs/release-notes/pending; then
  echo "ok   the pinned programs are older than tools/hov-guard/redirects, but this change releases nothing"
else
  echo "The pinned programs are older than tools/hov-guard/redirects, so this release would not have what changed there." >&2
  echo "If this pull request changes redirects, land that first, in one of its own and without a release note." >&2
  echo "Then run: git fetch origin && bash plugins/hov-guard/release/stage-assets.sh --pin origin/main" >&2
  echo "and commit the pins together with the release note." >&2
  exit 1
fi
