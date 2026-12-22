#!/usr/bin/env bash
# harness-doctor check 7b: a repo whose .claude/skills and .agents/skills hold different
# copies of one skill, or whose link between them does not lead to a folder, is warned
# about; one folder linked to the other, identical copies, and a repo with one folder are not.
#
# EXTRACTION: the real section body and helpers are sed-extracted from harness-doctor.sh
# (sourcing the whole doctor would audit this machine); HOME is a scratch tree.
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DOCTOR=$REPO/scripts/harness-doctor.sh
TMP=$(mktemp -d /tmp/doctor-repo-skill-copies.XXXXXX) || exit 1
trap 'rm -rf "$TMP" 2>/dev/null || true' EXIT

pass=0 fail=0
ok_() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
hasfrag() { case $1 in *"$2"*) ok_ ;; *) bad "$3: expected '$2' in: $1" ;; esac; }
lacksfrag() { case $1 in *"$2"*) bad "$3: '$2' should be absent in: $1" ;; *) ok_ ;; esac; }

for fn in sites_repos home_repos check5_repos; do
  sed -n "/^$fn() {/,/^}/p" "$DOCTOR" >> "$TMP/helpers.sh"
  grep -q "^$fn() {" "$TMP/helpers.sh" || { echo "FAIL: $fn not found in $DOCTOR" >&2; exit 1; }
done
sed -n '/^echo "== 7b\. /,/^echo "== 8\. /p' "$DOCTOR" | sed '$d' > "$TMP/section.sh"
grep -q '_rs_differ' "$TMP/section.sh" || { echo "FAIL: section 7b not found" >&2; exit 1; }
cat > "$TMP/run.sh" <<'SH'
WARNS=0
warn() { echo "WARN: $*"; WARNS=$((WARNS + 1)); }
ok()   { echo "  ok: $*"; }
. "$1"
mapfile -t SITES_REPOS < <(sites_repos)
mapfile -t CHECK5_REPOS < <(check5_repos)
. "$2"
SH

export HOME=$TMP/home
OK_LINE="ok: no repo gives its tools two versions of one skill"
own=git@github.com:StartupBros-com/hov-stack.git
skill() { mkdir -p "$1"; printf '%s\n' "$2" > "$1/SKILL.md"; }
mkrepo() { # mkrepo <name> <origin>: a repo with one .claude skill, "alpha"
  git init -q "$HOME/SITES/$1"
  git -C "$HOME/SITES/$1" remote add origin "$2"
  skill "$HOME/SITES/$1/.claude/skills/alpha" one
}
run() { bash "$TMP/run.sh" "$TMP/helpers.sh" "$TMP/section.sh" 2>"$TMP/stderr"; }
mkdir -p "$HOME/SITES"

# Honest controls, all in one run: every layout that gives each tool one version.
mkrepo only-claude "$own"
mkrepo linked "$own"
mkdir -p "$HOME/SITES/linked/.agents"
ln -s ../.claude/skills "$HOME/SITES/linked/.agents/skills"
mkrepo linked-each "$own"
mkdir -p "$HOME/SITES/linked-each/.agents/skills"
ln -s ../../.claude/skills/alpha "$HOME/SITES/linked-each/.agents/skills/alpha"
mkrepo same-copy "$own"
skill "$HOME/SITES/same-copy/.agents/skills/alpha" one
mkdir -p "$HOME/SITES/same-copy/.agents/skills/alpha/__pycache__" "$HOME/SITES/same-copy/.agents/skills/alpha/node_modules"
mkrepo other-names "$own"
skill "$HOME/SITES/other-names/.agents/skills/beta" two
git init -q "$HOME/SITES/no-skills"
mkrepo foreign https://github.com/someone-else/foreign.git
skill "$HOME/SITES/foreign/.agents/skills/alpha" two
out=$(run)
hasfrag "$out" "$OK_LINE" "controls: section reported ok"
lacksfrag "$out" "WARN" "controls: nothing warned"
[ ! -s "$TMP/stderr" ] && ok_ || bad "controls wrote to stderr: $(cat "$TMP/stderr")"

# Planted: two real copies that differ. Only the differing skill is named.
mkrepo drifted "$own"
skill "$HOME/SITES/drifted/.claude/skills/gamma" same
skill "$HOME/SITES/drifted/.agents/skills/gamma" same
skill "$HOME/SITES/drifted/.agents/skills/alpha" two
out=$(run)
hasfrag "$out" "WARN: drifted: .claude/skills and .agents/skills hold different copies of: alpha (" "drift: warned by repo and skill"
lacksfrag "$out" "gamma" "drift: an identical skill is not named"
lacksfrag "$out" "$OK_LINE" "drift: section not reported ok"
# The command the warning prints has to clear the warning.
fix=${out##*in the repo run: }
fix=${fix%%)*}
(cd "$HOME/SITES/drifted" && bash -c "$fix") || bad "drift: the printed command failed: $fix"
hasfrag "$(run)" "$OK_LINE" "drift: the printed command clears the warning"
rm -rf "$HOME/SITES/drifted"

# Planted: same SKILL.md, a bundled file differs.
mkrepo bundled "$own"
skill "$HOME/SITES/bundled/.agents/skills/alpha" one
printf 'x\n' > "$HOME/SITES/bundled/.agents/skills/alpha/extra.py"
hasfrag "$(run)" "WARN: bundled: " "bundled file: a difference beside SKILL.md is caught"
rm -rf "$HOME/SITES/bundled"

# Planted: the committed link as core.symlinks=false checks it out, made by git itself.
mkrepo src "$own"
mkdir -p "$HOME/SITES/src/.agents"
ln -s ../.claude/skills "$HOME/SITES/src/.agents/skills"
git -C "$HOME/SITES/src" add -A
git -C "$HOME/SITES/src" -c user.name=t -c user.email=t@example.com commit -q -m init
git clone -q -c core.symlinks=false "$HOME/SITES/src" "$HOME/SITES/textlink"
git -C "$HOME/SITES/textlink" remote set-url origin "$own"
{ [ -f "$HOME/SITES/textlink/.agents/skills" ] && [ ! -L "$HOME/SITES/textlink/.agents/skills" ]; } && ok_ ||
  bad "fixture: git did not write the link as a text file"
out=$(run)
hasfrag "$out" "WARN: textlink: .agents/skills is not a folder" "text link: warned"
lacksfrag "$out" "WARN: src" "text link: the working checkout is not warned"
rm -rf "$HOME/SITES/textlink"

# Planted: a dangling link.
ln -sfn ../nowhere "$HOME/SITES/src/.agents/skills"
hasfrag "$(run)" "WARN: src: .agents/skills is not a folder" "dangling link: warned"

echo "doctor repo skill copies: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
