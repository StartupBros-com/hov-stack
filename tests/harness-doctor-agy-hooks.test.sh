#!/usr/bin/env bash
# Black-box contract for harness-doctor check 10e2: an agy hooks file may launch
# its guard through a POSIX shell ("/bin/sh <script>") so the script needs no exec
# bit. The check must read the script's name, require the shell to resolve and the
# script to be a readable file, and keep its direct-executable behaviour.
#
# Hermetic: agy, systemctl and hov-search are PATH stubs; every file is under /tmp.
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DOCTOR=$REPO/scripts/harness-doctor.sh
TMP=$(mktemp -d /tmp/doctor-agy-hooks.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0 fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
contains() { case "$1" in *"$2"*) ok ;; *) bad "$3: missing '$2'" ;; esac; }
omits() { case "$1" in *"$2"*) bad "$3: unexpectedly contained '$2'" ;; *) ok ;; esac; }

STUBBIN=$TMP/bin
mkdir -p "$STUBBIN" "$TMP/home/.claude" "$TMP/files/direct"
for n in systemctl hov-search agy; do printf '#!/usr/bin/env bash\nexit 0\n' >"$STUBBIN/$n"; chmod +x "$STUBBIN/$n"; done
JQ_DIR=$(dirname "$(command -v jq)")
NODE_DIR=$(dirname "$(command -v node 2>/dev/null || echo /usr/bin/node)")
TEST_PATH=$STUBBIN:$JQ_DIR:$NODE_DIR:/usr/bin:/bin

printf '#!/bin/sh\nexit 0\n' >"$TMP/files/dcg"; chmod +x "$TMP/files/dcg"
printf '#!/bin/sh\nexit 0\n' >"$TMP/files/agy-guard.sh"   # deliberately not executable
printf '#!/bin/sh\nexit 0\n' >"$TMP/files/direct/agy-guard.sh"; chmod +x "$TMP/files/direct/agy-guard.sh"

# hooks_file <name> <dcg-command> <guard-command>
hooks_file() {
  jq -n --arg d "$2" --arg g "$3" \
    '{dcg:{PreToolUse:[{matcher:"run_command",hooks:[{type:"command",command:$d}]}]},
      guard:{PreToolUse:[{matcher:"*",hooks:[{type:"command",command:$g}]}]}}' >"$TMP/$1.json"
  printf '%s' "$TMP/$1.json"
}

section_10e2() {
  HOME="$TMP/home" PATH="$TEST_PATH" AGY_HOOKS_FILE="$1" \
  CLAUDE_MEMORY_LIVE_ROOT="$TMP/home/.claude/projects" \
  CLAUDE_MANAGED_SETTINGS_LOCK="$TMP/home/.claude/installed-managed-settings.json" \
  HARNESS_DOCTOR_SKIP_TESTS=1 \
  SYNC_EXAMINED=1 SYNC_STATUS=0 CODEX_OUTPUT="in sync" CODEX_STATUS=0 \
  COLLISION_OUTPUT="" COLLISION_STATUS=0 SWEEP_OUTPUT="" SWEEP_STATUS=0 \
    bash "$DOCTOR" 2>&1 | sed -n '/== 10e2\./,/== 10f\./p'
}

DCG=$TMP/files/dcg
GUARD=$TMP/files/agy-guard.sh

# Shell-launched guard (non-executable script): clean.
out=$(section_10e2 "$(hooks_file shell "$DCG" "/bin/sh $GUARD")")
contains "$out" "ok: agy hooks run dcg and agy-guard.sh and every command resolves" "shell-launched guard"
omits "$out" "WARN:" "shell-launched guard"

# Shell-launched with an option before the script: still clean.
out=$(section_10e2 "$(hooks_file shell-opt "$DCG" "/bin/sh -e $GUARD")")
omits "$out" "WARN:" "shell with option"

# Shell-launched script missing: warned.
out=$(section_10e2 "$(hooks_file shell-missing "$DCG" "/bin/sh $TMP/files/nope/agy-guard.sh")")
contains "$out" "WARN: agy hook script is not a readable file: $TMP/files/nope/agy-guard.sh" "missing script"
omits "$out" "ok: agy hooks run" "missing script"

# Direct executable missing: warned.
out=$(section_10e2 "$(hooks_file direct-missing "$DCG" "$TMP/files/gone/agy-guard.sh")")
contains "$out" "WARN: agy hook executable does not resolve: $TMP/files/gone/agy-guard.sh" "direct missing"

# Direct executable present and executable: clean (existing behaviour).
out=$(section_10e2 "$(hooks_file direct "$DCG" "$TMP/files/direct/agy-guard.sh")")
omits "$out" "WARN:" "direct executable"

# No guard at all: warned.
out=$(section_10e2 "$(hooks_file noguard "$DCG" "/bin/sh $TMP/files/dcg")")
contains "$out" "no PreToolUse hook running agy-guard.sh" "no guard"

if [ "$fail" -ne 0 ]; then
  echo "FAILED — harness-doctor agy hooks: $pass passed, $fail failed" >&2
  exit 1
fi
echo "ok — harness-doctor agy hooks: $pass/$pass assertions passed"
