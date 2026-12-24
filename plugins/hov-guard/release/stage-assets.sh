#!/usr/bin/env bash
# stage-assets.sh <outdir>: what a release carries besides the plugin's source, the programs
# that hooks/run.sh downloads. release/scripts/release-stage.sh runs it.
#   --pin <commit>  instead writes hooks/programs.sha256 for the guard's sources at that
#                   commit, which has to be on main. Run it to ship a newer guard.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
pins=$here/../hooks/programs.sha256
hashes() { (cd "$1" && for f in hov-guard-*; do printf '%s  %s\n' "$( (sha256sum "$f" 2>/dev/null || shasum -a 256 "$f") | cut -d' ' -f1)" "$f"; done); }

if [ "$1" = --pin ]; then
  commit=$(git -C "$here" rev-parse --verify "$2^{commit}")
  git -C "$here" merge-base --is-ancestor "$commit" origin/main || { echo "$commit is not on origin/main" >&2; exit 1; }
  work=$(mktemp -d) || exit 1; trap 'rm -rf "${work:?}"' EXIT
  "$here/build.sh" "$work" "$commit"
  { printf '# Built by release/build.sh from tools/hov-guard/redirects at\n# %s\n' "$commit"; hashes "$work"; } >"$pins"
  exit
fi

out=$1
commit=$(sed -n 's/^# \([0-9a-f]\{40\}\)$/\1/p' "$pins")
"$here/build.sh" "$out" "$commit"
diff <(grep -v '^#' "$pins") <(hashes "$out") || { echo "the programs built from $commit are not the ones hooks/programs.sha256 names" >&2; exit 1; }
gzip -9n "$out"/hov-guard-*
