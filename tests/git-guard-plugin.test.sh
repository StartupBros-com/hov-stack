#!/usr/bin/env bash
# The git-guard plugin ships exact copies of the harness guard and its two helpers.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

while read -r source copy; do
  cmp "$source" "plugins/git-guard/$copy" || {
    echo "FAIL: the git-guard plugin is behind. Run: cp $source plugins/git-guard/$copy" >&2
    exit 1
  }
done <<'FILES'
hooks/PreToolUse/git-guard.js hooks/git-guard.js
hooks/lib/pretooluse-decision.js lib/pretooluse-decision.js
hooks/lib/hook-output.js lib/hook-output.js
FILES

plugins/git-guard/tests/ci.sh
