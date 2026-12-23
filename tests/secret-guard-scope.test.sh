#!/usr/bin/env bash
# sync.sh's guard_no_credentials: what it scans and what it skips.
#
# It refuses when credential material sits in the harness tree. Run from a main
# checkout it used to sweep .claude/worktrees (other agents' separate checkouts)
# and their node_modules, and refused on a dependency README's example key, so
# install never reached its own steps. It now prunes .git anywhere, every
# node_modules and exactly .claude/worktrees, and still refuses everywhere else.
#
# The function is lifted out of sync.sh and run against fixture trees, so the
# real checkout is never scanned. Key signatures are built from fragments so
# this file itself never matches the guard or a secrets scanner.
set -uo pipefail

HERE_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT
pass=0 fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }

sed -n '/^guard_no_credentials() {/,/^}/p' "$HERE_REPO/sync.sh" > "$TMP/guard.sh"
grep -q 'SECRET GUARD' "$TMP/guard.sh" || { echo "FAIL: could not lift guard_no_credentials out of sync.sh" >&2; exit 1; }

PEM="-----BEGIN RSA PRIV""ATE KEY-----"
SA="{\"type\": \"service""_account\", \"project_id\": \"x\"}"

# guard <tree>: run the lifted guard with HERE=<tree>; prints its stderr, returns its status.
guard() {
  # shellcheck disable=SC2034  # read by the sourced guard_no_credentials
  ( HERE=$1
    # shellcheck disable=SC1091
    . "$TMP/guard.sh"
    guard_no_credentials 2>&1 )
}
# Build a PATH without rg so we exercise the find+xargs+grep fallback identically.
NO_RG_BIN=$TMP/no-rg-bin
mkdir -p "$NO_RG_BIN"
for _tool in find xargs grep sed; do
  _p=$(command -v "$_tool" 2>/dev/null || true)
  [ -n "$_p" ] && ln -sf "$_p" "$NO_RG_BIN/$_tool"
done
guard_no_rg() {
  # shellcheck disable=SC2034  # read by the sourced guard_no_credentials
  ( PATH=$NO_RG_BIN
    HERE=$1
    # shellcheck disable=SC1091
    . "$TMP/guard.sh"
    guard_no_credentials 2>&1 )
}
# plant <tree> <relative path> <content>
plant() { mkdir -p "$(dirname "$1/$2")"; printf '%s\n' "$3" > "$1/$2"; }

run_scope_suite() {
  local fn=$1 label=$2

  # 1. A clean tree passes (and succeeds under set -euo pipefail too).
  t=$TMP/${label}-clean; plant "$t" README.md "nothing here"
  out=$(set -euo pipefail; "$fn" "$t") && ok || bad "[$label] a clean tree was refused: $out"

  # 2. Another agent's worktree and its node_modules are not part of this tree.
  t=$TMP/${label}-worktrees; plant "$t" README.md "x"
  plant "$t" .claude/worktrees/other/node_modules/dotenv/README.md "$PEM"
  plant "$t" .claude/worktrees/other/keys/sa.json "$SA"
  out=$("$fn" "$t") && ok || bad "[$label] a key inside .claude/worktrees was refused: $out"

  # 3. node_modules at any depth is skipped.
  t=$TMP/${label}-node-modules; plant "$t" mods/pager/node_modules/pkg/README.md "$PEM"
  out=$("$fn" "$t") && ok || bad "[$label] a key inside a nested node_modules was refused: $out"

  # 4. .git stays skipped.
  t=$TMP/${label}-dotgit; plant "$t" .git/objects/leak "$PEM"
  out=$("$fn" "$t") && ok || bad "[$label] a key inside .git was refused: $out"

  # 5. A key anywhere else in the tree is refused and named.
  t=$TMP/${label}-leak; plant "$t" skills/x/leak.pem "$PEM"
  out=$("$fn" "$t"); rc=$?
  [ "$rc" -eq 1 ] && ok || bad "[$label] a key in the tree was not refused (rc=$rc)"
  case $out in *"SECRET GUARD"*"skills/x/leak.pem"*) ok ;; *) bad "[$label] the refusal does not name the file: $out" ;; esac

  # 6. Only the exact .claude/worktrees path is pruned: the rest of .claude, and a
  #    directory merely named worktrees elsewhere, are still scanned.
  t=$TMP/${label}-claude-other; plant "$t" .claude/settings/sa.json "$SA"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a key in .claude outside worktrees was not refused"
  t=$TMP/${label}-named-worktrees; plant "$t" docs/worktrees/leak.pem "$PEM"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a key under a docs/worktrees directory was not refused"
  t=$TMP/${label}-nested-claude-wt; plant "$t" docs/.claude/worktrees/leak.pem "$PEM"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a key under docs/.claude/worktrees was not refused"

  # 7. A file named like a pruned directory is still scanned.
  t=$TMP/${label}-file-named; plant "$t" scripts/node_modules "$PEM"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a FILE named node_modules was skipped"

  # 8. Cargo build caches under tools/*/target and .scriptc build dirs are skipped,
  #    while target/ outside tools/<crate>/target and files named target are still scanned.
  t=$TMP/${label}-cargo-target; plant "$t" tools/hov-search/target/debug/leak.pem "$PEM"
  plant "$t" .scriptc/obj.o "$PEM"
  plant "$t" hooks/.scriptc/cache.txt "$PEM"
  out=$("$fn" "$t") && ok || bad "[$label] a key inside tools/*/target or .scriptc was refused: $out"

  t=$TMP/${label}-docs-target; plant "$t" docs/target/leak.pem "$PEM"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a key under docs/target was not refused"
  t=$TMP/${label}-root-target; plant "$t" target/leak.pem "$PEM"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a key under top-level target/ was not refused"
  t=$TMP/${label}-nested-tools-target; plant "$t" tools/hov-search/src/target/leak.pem "$PEM"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a key under tools/hov-search/src/target was not refused"
  t=$TMP/${label}-file-target; plant "$t" tools/hov-search/target "$PEM"
  out=$("$fn" "$t"); [ $? -eq 1 ] && ok || bad "[$label] a FILE named tools/hov-search/target was skipped"

  # 9. Symlinks are never followed and binary files (with NUL) are skipped.
  t=$TMP/${label}-sym-bin; plant "$t" README.md "ok"
  plant "$TMP/${label}-outside" secret.pem "$PEM"
  ln -s "$TMP/${label}-outside/secret.pem" "$t/link.pem"
  printf '\000\001%s\n' "$PEM" > "$t/bin.dat"
  out=$("$fn" "$t") && ok || bad "[$label] symlink or binary file was refused: $out"
}

run_scope_suite guard default
run_scope_suite guard_no_rg fallback

# Verify that when rg exits 2 (broken/failing binary), guard_no_credentials fails closed
# via the find+grep fallback rather than silently passing.
FAIL_RG_BIN=$TMP/fail-rg-bin
mkdir -p "$FAIL_RG_BIN"
for _tool in find xargs grep sed; do
  _p=$(command -v "$_tool" 2>/dev/null || true)
  [ -n "$_p" ] && ln -sf "$_p" "$FAIL_RG_BIN/$_tool"
done
printf '#!/bin/sh\nexit 2\n' > "$FAIL_RG_BIN/rg"
chmod +x "$FAIL_RG_BIN/rg"
t=$TMP/rg-error-fallback; plant "$t" skills/x/leak.pem "$PEM"
out=$(
  PATH=$FAIL_RG_BIN
  # shellcheck disable=SC2034  # read by the sourced guard_no_credentials
  HERE=$t
  # shellcheck disable=SC1091
  . "$TMP/guard.sh"
  guard_no_credentials 2>&1
); rc=$?
[ "$rc" -eq 1 ] && ok || bad "[rg-error] broken rg failed open instead of falling back (rc=$rc): $out"
case $out in *"SECRET GUARD"*"skills/x/leak.pem"*) ok ;; *) bad "[rg-error] refusal did not name file: $out" ;; esac

echo "secret guard scope: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
