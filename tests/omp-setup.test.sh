#!/usr/bin/env bash
# tests/omp-setup.test.sh: ./setup's omp section (plan U1, U2) on clean HOMEs, with a stub omp.
#
#   - no omp on PATH: setup and --check print no omp row and make no ~/.omp
#   - omp below omp/OMP_VERSION's minimum: the row is a skip naming scripts/omp-update.sh, the run
#     goes on, and nothing is linked
#   - omp that will not start on the only bun there (too old): setup's skip and
#     scripts/omp-update.sh (--check, and after an install) carry omp's own reason and the newest
#     bun found, and nothing is linked; with a newer ~/.bun/bin/bun beside the stale one first on
#     PATH, setup runs omp on the newer one and links, and --check passes
#   - omp at the pin: AGENTS.md, RULES.md, each omp/agents file and ~/.local/bin/hov-omp are links
#     into this checkout (never copies), the summary names hov-omp, and --check is ok
#   - a second run moves nothing
#   - the private overlay's omp/models.yml is linked as ~/.omp/agent/models.yml when it exists
#   - a file of the user's own at a link path is left byte-identical and named; a link to
#     nothing is replaced and its old target shown
#   - --check on a HOME setup never linked names the missing links and writes nothing
#   - PI_CODING_AGENT_DIR moves the agent dir, as it does for omp
#   - --sync refreshes a link that went missing and says so
#
# Runs offline: no dcg (--no-dcg), no claude, stub curl and minisign, a PATH of node, git and
# the base system plus the stub omp.
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
WORK=$(mktemp -d) || exit 1
trap 'rm -rf "$WORK"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $*"; }

mkdir -p "$WORK/bin" "$WORK/omp-old" "$WORK/omp-pin"
real_node=$(mise which node 2>/dev/null || command -v node)
ln -s "$(readlink -f "$real_node")" "$WORK/bin/node"
ln -s "$(readlink -f "$(command -v git)")" "$WORK/bin/git"
printf '#!/bin/sh\necho "curl: (6) Could not resolve host: github.com" >&2\nexit 6\n' > "$WORK/bin/curl"
printf '#!/bin/sh\nexit 1\n' > "$WORK/bin/minisign"
pin=$(awk '$1 == "pin" { print $2 }' "$ROOT/omp/OMP_VERSION")
min=$(awk '$1 == "min" { print $2 }' "$ROOT/omp/OMP_VERSION")
[ -n "$pin" ] && [ -n "$min" ] || fail "omp/OMP_VERSION names no pin or min"
# stub_omp <dir> <version>: an omp that answers --version and fails anything else, so a run
# that asks omp for more than its version shows up.
stub_omp() {
  cat > "$1/omp" <<EOF
#!/bin/sh
if [ "\$1" = --version ]; then echo "omp/$2"; exit 0; fi
echo "stub omp: unexpected call: \$*" >&2
exit 9
EOF
  chmod +x "$1/omp" "$WORK/bin/curl" "$WORK/bin/minisign"
}
stub_omp "$WORK/omp-old" 18.13.1
stub_omp "$WORK/omp-pin" "$pin"
BASE_PATH=$WORK/bin:/usr/bin:/bin
unset CLAUDE_CONFIG_DIR XDG_CONFIG_HOME HOV_STACK_OVERLAY PI_CODING_AGENT_DIR OMP_OVERLAY_DIR BUN_INSTALL

# run_setup <home> <path-prefix or ""> <log> [setup args...]; sets rc.
run_setup() {
  local h=$1 pre=$2 log=$3
  shift 3
  mkdir -p "$h"
  rc=0
  HOME=$h PATH=${pre:+$pre:}$BASE_PATH bash "$ROOT/setup" --no-dcg "$@" > "$log" 2>&1 || rc=$?
}
# links_of <home>: every symlink under ~/.omp and ~/.local/bin/hov-omp with its target, sorted.
links_of() {
  find "$1/.omp" "$1/.local/bin/hov-omp" -type l -printf '%p -> %l\n' 2>/dev/null | sort
}

H=$WORK/h-none
run_setup "$H" "" "$WORK/none.log"
[ "$rc" = 0 ] || { cat "$WORK/none.log"; fail "setup with no omp exited $rc"; }
# mentions_omp <log>: omp as a whole word, outside the checkout's own path (a worktree may be
# named omp-something); setup's text has "compute", "completion" and the like.
mentions_omp() { sed "s|$ROOT||g" "$1" | grep -Eq '(^|[^A-Za-z])omp([^A-Za-z]|$)'; }
if mentions_omp "$WORK/none.log"; then cat "$WORK/none.log"; fail "setup with no omp on PATH mentioned omp"; fi
[ ! -e "$H/.omp" ] && [ ! -e "$H/.local/bin/hov-omp" ] || fail "setup with no omp made ~/.omp or hov-omp"
run_setup "$H" "" "$WORK/none-check.log" --check
if mentions_omp "$WORK/none-check.log"; then cat "$WORK/none-check.log"; fail "--check with no omp mentioned omp"; fi
ok "no omp on PATH: no omp row, no ~/.omp"

H=$WORK/h-old
run_setup "$H" "$WORK/omp-old" "$WORK/old.log"
[ "$rc" = 0 ] || { cat "$WORK/old.log"; fail "setup with an old omp exited $rc"; }
grep -q "omp 18.13.1 is older than $min" "$WORK/old.log" || { cat "$WORK/old.log"; fail "old omp: no skip line naming the minimum"; }
grep -q 'scripts/omp-update.sh' "$WORK/old.log" || fail "old omp: the skip does not name scripts/omp-update.sh"
grep -Eq 'omp[^a-z]+skipped' "$WORK/old.log" || { cat "$WORK/old.log"; fail "old omp: the row is not a skip"; }
[ ! -e "$H/.omp" ] && [ ! -e "$H/.local/bin/hov-omp" ] || fail "old omp: something was linked"
ok "omp 18.13.1: a skip naming scripts/omp-update.sh, nothing linked, the run goes on"

# An omp that, as omp's cli.ts does before anything else, refuses a bun on PATH older than 1.4.4.
mkdir -p "$WORK/omp-bun" "$WORK/oldbun"
cat > "$WORK/omp-bun/omp" <<EOF
#!/bin/sh
v=\$(bun --version 2>/dev/null)
case "\$v" in
  1.4.[0-3] | 1.[0-3].* | 0.* | "") echo "error: Bun runtime must be >= 1.4.4 (found v\$v). Please upgrade: bun upgrade" >&2; exit 1 ;;
esac
if [ "\$1" = --version ]; then echo "omp/$pin"; exit 0; fi
echo "stub omp: unexpected call: \$*" >&2
exit 9
EOF
chmod +x "$WORK/omp-bun/omp"
printf '#!/bin/sh\n[ "$1" = --version ] && { echo 1.4.2; exit 0; }\nexit 9\n' > "$WORK/oldbun/bun"
chmod +x "$WORK/oldbun/bun"
H=$WORK/h-oldbun
run_setup "$H" "$WORK/omp-bun:$WORK/oldbun" "$WORK/oldbun.log"
[ "$rc" = 0 ] || { cat "$WORK/oldbun.log"; fail "setup with omp on a bun too old exited $rc"; }
grep -qF "omp does not start (error: Bun runtime must be >= 1.4.4 (found v1.4.2)" "$WORK/oldbun.log" || { cat "$WORK/oldbun.log"; fail "bun too old: the skip does not carry omp's own reason"; }
grep -qF "the newest bun found is 1.4.2 ($WORK/oldbun/bun)" "$WORK/oldbun.log" || { cat "$WORK/oldbun.log"; fail "bun too old: the skip does not name the newest bun found"; }
if grep -qF 'of unknown version' "$WORK/oldbun.log"; then fail "bun too old: still reported as an omp of unknown version"; fi
grep -Eq 'omp[^a-z]+skipped' "$WORK/oldbun.log" || { cat "$WORK/oldbun.log"; fail "bun too old: the row is not a skip"; }
[ ! -e "$H/.omp" ] && [ ! -e "$H/.local/bin/hov-omp" ] || fail "bun too old: something was linked"
# scripts/omp-update.sh on the same host: --check, and an install (a pnpm that does nothing).
printf '#!/bin/sh\necho "pnpm $*"\n' > "$WORK/bin/pnpm"
chmod +x "$WORK/bin/pnpm"
upd() { rc=0; HOME=$H PATH=$WORK/omp-bun:$WORK/oldbun:$BASE_PATH bash "$ROOT/scripts/omp-update.sh" "$@" > "$WORK/upd.log" 2>&1 || rc=$?; }
upd --check
[ "$rc" = 1 ] && grep -qF "omp does not start (error: Bun runtime must be >= 1.4.4 (found v1.4.2)" "$WORK/upd.log" \
  && grep -qF "the newest bun found is 1.4.2" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "omp-update.sh --check on a bun too old: exit $rc"; }
upd
[ "$rc" = 1 ] && grep -qF "omp-update: omp does not start: error: Bun runtime must be >= 1.4.4" "$WORK/upd.log" \
  && grep -qF "the newest bun found is 1.4.2" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "omp-update.sh on a bun too old: exit $rc"; }
if grep -qF 'pnpm add' "$WORK/upd.log"; then cat "$WORK/upd.log"; fail "omp-update.sh reinstalled omp for a bun too old"; fi
if grep -qF 'may shadow' "$WORK/upd.log"; then cat "$WORK/upd.log"; fail "omp-update.sh blamed another install for a bun too old"; fi
mkdir -p "$H/.bun/bin"
printf '#!/bin/sh\n[ "$1" = --version ] && { echo 1.4.5; exit 0; }\nexit 9\n' > "$H/.bun/bin/bun"
chmod +x "$H/.bun/bin/bun"
run_setup "$H" "$WORK/omp-bun:$WORK/oldbun" "$WORK/newbun.log"
[ "$rc" = 0 ] || { cat "$WORK/newbun.log"; fail "setup with a newer ~/.bun/bin/bun exited $rc"; }
[ "$(readlink "$H/.local/bin/hov-omp")" = "$ROOT/bin/hov-omp" ] || { cat "$WORK/newbun.log"; fail "a newer ~/.bun/bin/bun beside the stale one: hov-omp was not linked"; }
upd --check
[ "$rc" = 0 ] && grep -qF "omp $pin is the pinned release" "$WORK/upd.log" || { cat "$WORK/upd.log"; fail "omp-update.sh --check with a newer ~/.bun/bin/bun: exit $rc"; }
rm -f "$WORK/bin/pnpm"
ok "omp on a bun too old: setup's skip and omp-update.sh carry omp's reason and the newest bun found; a newer ~/.bun/bin/bun is used, setup links and --check passes"

H=$WORK/h-pin
mkdir -p "$H/.config/hov-stack/omp"
printf 'providers: {}\n' > "$H/.config/hov-stack/omp/models.yml"
run_setup "$H" "$WORK/omp-pin" "$WORK/pin.log"
[ "$rc" = 0 ] || { cat "$WORK/pin.log"; fail "setup with omp $pin exited $rc"; }
expect=(
  "$H/.omp/agent/AGENTS.md|$ROOT/omp/AGENTS.md"
  "$H/.omp/agent/RULES.md|$ROOT/omp/RULES.md"
  "$H/.omp/agent/WATCHDOG.md|$ROOT/omp/WATCHDOG.md"
  "$H/.omp/agent/models.yml|$H/.config/hov-stack/omp/models.yml"
  "$H/.local/bin/hov-omp|$ROOT/bin/hov-omp"
)
for a in "$ROOT"/omp/agents/*.md; do expect+=("$H/.omp/agent/agents/$(basename "$a")|$a"); done
[ "${#expect[@]}" -ge 7 ] || fail "omp/agents holds fewer agents than the plan's two"
for e in "${expect[@]}"; do
  dst=${e%%|*} src=${e#*|}
  [ -L "$dst" ] || { cat "$WORK/pin.log"; fail "omp $pin: $dst is not a link"; }
  [ "$(readlink "$dst")" = "$src" ] || fail "omp $pin: $dst points at $(readlink "$dst"), not $src"
done
regular=$(find "$H/.omp" -type f | wc -l | tr -d ' ')
[ "$regular" = 0 ] || fail "omp $pin: setup wrote $regular plain file(s) under ~/.omp; it must only link"
grep -q 'start it with hov-omp' "$WORK/pin.log" || { cat "$WORK/pin.log"; fail "omp $pin: the summary does not name hov-omp"; }
grep -Eq 'omp[^a-z]+ok' "$WORK/pin.log" || { cat "$WORK/pin.log"; fail "omp $pin: the row is not ok"; }
ok "omp $pin: rules, agents, the overlay's models.yml and hov-omp linked in place, no copies"

before=$(links_of "$H")
run_setup "$H" "$WORK/omp-pin" "$WORK/pin2.log"
[ "$rc" = 0 ] || { cat "$WORK/pin2.log"; fail "second setup run exited $rc"; }
[ "$(links_of "$H")" = "$before" ] || fail "a second run changed the omp links"
if grep -q 'linked ~/' "$WORK/pin2.log"; then cat "$WORK/pin2.log"; fail "a second run linked something again"; fi
ok "a second run moves nothing"

run_setup "$H" "$WORK/omp-pin" "$WORK/pin-check.log" --check
grep -Eq 'omp[^a-z]+ok' "$WORK/pin-check.log" || { cat "$WORK/pin-check.log"; fail "--check after a run: the omp row is not ok"; }
ok "--check after a run: omp ok"

H=$WORK/h-user
mkdir -p "$H/.omp/agent/agents"
printf '# my own rules\n' > "$H/.omp/agent/AGENTS.md"
mine=$(sha256sum < "$H/.omp/agent/AGENTS.md")
ln -s "$WORK/gone/RULES.md" "$H/.omp/agent/RULES.md"
run_setup "$H" "$WORK/omp-pin" "$WORK/user.log"
[ "$rc" = 0 ] || { cat "$WORK/user.log"; fail "setup over a user's AGENTS.md exited $rc"; }
[ ! -L "$H/.omp/agent/AGENTS.md" ] && [ "$(sha256sum < "$H/.omp/agent/AGENTS.md")" = "$mine" ] \
  || fail "the user's own AGENTS.md was changed"
grep -q "left alone, not hov-stack's: ~/.omp/agent/AGENTS.md" "$WORK/user.log" || { cat "$WORK/user.log"; fail "the kept AGENTS.md is not named"; }
grep -qF "@$ROOT/omp/AGENTS.md" "$WORK/user.log" || fail "the kept AGENTS.md line does not give the import to add"
[ "$(readlink "$H/.omp/agent/RULES.md")" = "$ROOT/omp/RULES.md" ] || fail "a RULES.md link to nothing was not replaced"
grep -q "pointed at $WORK/gone/RULES.md, which is gone" "$WORK/user.log" || { cat "$WORK/user.log"; fail "the replaced link's old target is not shown"; }
ok "a user's own AGENTS.md is kept byte-identical and named; a link to nothing is replaced"

# The import the kept line asks for: the file counts as in place from then on.
printf '%s\n' "# my own rules" "@$ROOT/omp/AGENTS.md" > "$H/.omp/agent/AGENTS.md"
run_setup "$H" "$WORK/omp-pin" "$WORK/user-import.log" --check
grep -Eq 'omp[^a-z]+ok' "$WORK/user-import.log" || { cat "$WORK/user-import.log"; fail "an AGENTS.md importing hov-stack's is not in place"; }
if grep -q "left alone, not hov-stack's: ~/.omp/agent/AGENTS.md" "$WORK/user-import.log"; then fail "an AGENTS.md importing hov-stack's is still named as left alone"; fi
# RULES.md gets no @ expansion in omp, so its hint never offers an import line.
printf '# my own floor\n' > "$H/.omp/agent/RULES.md.mine"
rm "$H/.omp/agent/RULES.md"
mv "$H/.omp/agent/RULES.md.mine" "$H/.omp/agent/RULES.md"
run_setup "$H" "$WORK/omp-pin" "$WORK/user-rules.log"
grep -q "left alone, not hov-stack's: ~/.omp/agent/RULES.md. omp sends RULES.md to subagents as written" "$WORK/user-rules.log" \
  || { cat "$WORK/user-rules.log"; fail "a user's own RULES.md is not named with the text-copy hint"; }
if grep -qF "@$ROOT/omp/RULES.md" "$WORK/user-rules.log"; then fail "the RULES.md hint offers an @ import omp would not expand"; fi
ok "an AGENTS.md that imports hov-stack's counts as in place; a user's RULES.md gets a hint omp can follow"

H=$WORK/h-never
run_setup "$H" "$WORK/omp-pin" "$WORK/never-check.log" --check
grep -Eq 'omp[^a-z]+missing' "$WORK/never-check.log" || { cat "$WORK/never-check.log"; fail "--check on a never-run HOME: the omp row is not missing"; }
grep -q 'not linked: ~/.omp/agent/AGENTS.md' "$WORK/never-check.log" || fail "--check does not name the missing AGENTS.md link"
[ ! -e "$H/.omp" ] && [ ! -e "$H/.local/bin/hov-omp" ] || fail "--check wrote under ~/.omp or ~/.local/bin"
ok "--check on a never-linked HOME names the missing links and writes nothing"

H=$WORK/h-agentdir
mkdir -p "$H"
rc=0
HOME=$H PATH=$WORK/omp-pin:$BASE_PATH PI_CODING_AGENT_DIR=$H/elsewhere bash "$ROOT/omp/link.sh" install > "$WORK/agentdir.log" 2>&1 || rc=$?
[ "$rc" = 0 ] || { cat "$WORK/agentdir.log"; fail "link.sh with PI_CODING_AGENT_DIR exited $rc"; }
[ "$(readlink "$H/elsewhere/AGENTS.md")" = "$ROOT/omp/AGENTS.md" ] && [ ! -e "$H/.omp" ] \
  || fail "PI_CODING_AGENT_DIR did not move the agent dir"
ok "PI_CODING_AGENT_DIR moves the agent dir"

# --- --sync refreshes a missing link ----------------------------------------------------------------
# --no-pull: the checkout under test may be a branch that cannot fast-forward; the refresh after
# the move is what this case is about.
H=$WORK/h-pin
rm "$H/.omp/agent/RULES.md"
run_setup "$H" "$WORK/omp-pin" "$WORK/sync.log" --sync --no-pull
[ "$(readlink "$H/.omp/agent/RULES.md")" = "$ROOT/omp/RULES.md" ] || { cat "$WORK/sync.log"; fail "--sync did not relink a missing RULES.md"; }
grep -q 'omp links updated' "$WORK/sync.log" || { cat "$WORK/sync.log"; fail "--sync did not say it updated the omp links"; }
ok "--sync relinks a link that went missing and says so"

echo "PASS: omp setup ($pass checks)"
