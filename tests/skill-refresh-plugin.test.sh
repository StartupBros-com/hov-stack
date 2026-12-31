#!/usr/bin/env bash
# The skill-refresh plugin ships exact copies of the harness hook and its helpers, and a launcher that decides as node-hook does.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

while read -r source copy; do
  cmp "$source" "plugins/skill-refresh/$copy" || {
    echo "FAIL: the skill-refresh plugin is behind. Run: cp $source plugins/skill-refresh/$copy" >&2
    exit 1
  }
done <<'FILES'
hooks/PostToolUse/skill-refresh.js hooks/skill-refresh.js
hooks/lib/session-state.js lib/session-state.js
hooks/lib/stdin-read.js lib/stdin-read.js
hooks/lib/hook-output.js lib/hook-output.js
FILES

plugins/skill-refresh/tests/ci.sh
out=$(SKILL_REFRESH_PLUGIN="$PWD/plugins/skill-refresh" node --test --test-name-pattern='launcher|end together' hooks/tests/skill-watch.test.js) || { printf '%s\n' "$out"; exit 1; }
grep -Eq '^(#|ℹ) pass 2$' <<<"$out" || { printf 'FAIL: the two launcher tests did not both run\n%s\n' "$out" >&2; exit 1; }
echo 'skill-refresh plugin: ok'
