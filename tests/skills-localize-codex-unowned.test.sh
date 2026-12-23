#!/usr/bin/env bash
# skills-localize-codex-unowned.test.sh — in hov-skills mode, ~/.codex/skills must only
# hold allowlisted codex-skills.txt forks (plus symlinks, .system, and sbh when installed),
# never unowned stale copies or skills duplicating ~/.agents/skills. Scratch trees only.
# shellcheck disable=SC2016,SC2034
set -uo pipefail
unset HOV_STACK_OVERLAY XDG_CONFIG_HOME SKILLS_INSTALLED_PLUGINS
unset SKILLS_CLAUDE_DIR SKILLS_CODEX_DIR SKILLS_AGENTS_DIR SKILLS_PATCHES_DIR SKILLS_LOCALIZE_STATE
export CODEX_SKILLS_HOST_LIST="" RETIRED_SKILLS_HOST_LIST="" SKILL_PLUGINS_LIST=""

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SCRIPT=$REPO/scripts/skills-localize.sh
T=$(mktemp -d /tmp/skills-localize-codex-unowned.XXXXXX) || exit 1
trap 'rm -rf "$T"' EXIT

export HOME=$T/home
export SKILLS_DIR=$HOME/.claude/skills
export SKILLS_LOCAL_DIR=$T/local
export CODEX_SKILLS_DIR=$HOME/.codex/skills
export AGENTS_SKILLS_DIR=$HOME/.agents/skills
export CODEX_SKILLS_LIST=$T/codex.txt
export SKILLS_CODEX_ONLY_DIR=$T/codex-only
export HOV_SKILLS_BIN=$T/bin/hov-skills
export HOV_SKILLS_JSM_UPSTREAM=$HOME/.local/share/jsm-upstream/skills
export PATH=$T/bin:$PATH

mkdir -p "$SKILLS_DIR" "$SKILLS_LOCAL_DIR" "$CODEX_SKILLS_DIR/.system" \
  "$AGENTS_SKILLS_DIR/tdd" "$HOV_SKILLS_JSM_UPSTREAM" "$T/bin" \
  "$SKILLS_CODEX_ONLY_DIR/papercut" "$T/first-party/my-link"

# Stub hov-skills binary (check/compile succeed cleanly) and jsm binary.
printf '#!/bin/sh\necho "hov-skills check: OK"\nexit 0\n' > "$HOV_SKILLS_BIN"
chmod +x "$HOV_SKILLS_BIN"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/jsm"
chmod +x "$T/bin/jsm"
printf '#!/bin/sh\nexit 0\n' > "$T/bin/sbh"
chmod +x "$T/bin/sbh"

printf -- '---\nname: papercut\ndescription: codex-only\n---\nBody\n' \
  > "$SKILLS_CODEX_ONLY_DIR/papercut/SKILL.md"
printf 'papercut\n' > "$CODEX_SKILLS_LIST"
printf '# tdd compiled\n' > "$AGENTS_SKILLS_DIR/tdd/SKILL.md"
printf '# linked\n' > "$T/first-party/my-link/SKILL.md"
ln -s "$T/first-party/my-link" "$CODEX_SKILLS_DIR/my-link"
mkdir -p "$CODEX_SKILLS_DIR/sbh"
printf '# sbh\n' > "$CODEX_SKILLS_DIR/sbh/SKILL.md"

pass=0; fail=0
run() { rc=0; bash "$SCRIPT" "$@" > "$T/out" 2>&1 || rc=$?; }
ck() {
  if eval "$2"; then
    pass=$((pass + 1)); echo "PASS $1"
  else
    fail=$((fail + 1)); echo "FAIL $1"; sed 's/^/    | /' "$T/out"
  fi
}
out_has() { grep -qF -- "$1" "$T/out"; }

# 1. Clean state: allowlisted papercut + .system + first-party symlink + sbh -> check passes.
run apply
ck "apply exits 0" '[ "$rc" = 0 ]'
run check
ck "clean tree passes check" '[ "$rc" = 0 ] && ! out_has "DRIFT:"'

# 2. Plant unowned stale copy that duplicates ~/.agents/skills/tdd AND unowned stray copy.
mkdir -p "$CODEX_SKILLS_DIR/tdd" "$CODEX_SKILLS_DIR/stale-only"
printf '# old tdd\n' > "$CODEX_SKILLS_DIR/tdd/SKILL.md"
printf '# stale\n' > "$CODEX_SKILLS_DIR/stale-only/SKILL.md"
run check
ck "unowned copies fail check" '[ "$rc" = 1 ]'
ck "duplicate against agents flagged" 'out_has "DRIFT: $CODEX_SKILLS_DIR/tdd is an unowned plain copy duplicating $AGENTS_SKILLS_DIR/tdd"'
ck "stray unowned copy flagged" 'out_has "DRIFT: $CODEX_SKILLS_DIR/stale-only is an unowned plain copy not in codex-skills.txt"'

# 3. Clean them up -> green again.
rm -rf "${CODEX_SKILLS_DIR:?}/tdd" "${CODEX_SKILLS_DIR:?}/stale-only"
run check
ck "removing unowned copies restores clean check" '[ "$rc" = 0 ] && ! out_has "DRIFT:"'

# 4. Plant allowlisted fork ALSO present in ~/.agents/skills -> duplicate flagged.
mkdir -p "$AGENTS_SKILLS_DIR/papercut"
printf '# dup\n' > "$AGENTS_SKILLS_DIR/papercut/SKILL.md"
run check
ck "allowlisted fork duplicating agents fails check" '[ "$rc" = 1 ] && out_has "DRIFT: $CODEX_SKILLS_DIR/papercut is allowlisted in codex-skills.txt and also present in $AGENTS_SKILLS_DIR/papercut"'

echo "skills-localize-codex-unowned: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
