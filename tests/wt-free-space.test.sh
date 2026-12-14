#!/usr/bin/env bash
# wt-free-space.test.sh: wt-new.sh refuses a new worktree when the disk is nearly full.
#
# THE REGRESSION THIS GUARDS: on 2026-12-12 one campaign made 32 worktrees in two hours
# and took a workstation's disk to zero free. Nothing checked free space before a
# worktree was made. The load-bearing cases are the pairs either side of the floor
# (exactly 20 GiB proceeds, 1 KiB less refuses) and the end-to-end run, which proves the
# refusal happens before wt-new.sh creates a worktree or calls GitHub. A check that only
# warned, or that ran after `gh issue create`, would pass the unit cases and fail that one.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LIB="$HERE/../scripts/lib/wt-free-space.sh"
WT_NEW="$HERE/../scripts/wt-new.sh"
[ -f "$LIB" ] || { echo "FAIL: cannot find $LIB"; exit 1; }
# shellcheck source=/dev/null
. "$LIB"
declare -F wt_free_space_check >/dev/null || { echo "FAIL: wt_free_space_check not defined by $LIB"; exit 1; }

pass=0; fail=0
ok() { echo "  ok: $1"; pass=$((pass + 1)); }
bad() { echo "  FAIL: $1"; [ -n "${2:-}" ] && printf '        %s\n' "$2"; fail=$((fail + 1)); }
verdict() { # <name> <detail> <command...>: ok if the command succeeds, else bad
  local name="$1" detail="$2"; shift 2
  if "$@"; then ok "$name"; else bad "$name" "$detail"; fi
}
has() { # <haystack> <needle...>: every needle occurs in the haystack
  local hay="$1" n; shift
  for n in "$@"; do [[ "$hay" == *"$n"* ]] || return 1; done
}
lacks() { ! has "$@"; }

TMP="$(mktemp -d)" || exit 1
trap 'rm -rf "$TMP"' EXIT
BIN="$TMP/bin"; mkdir -p "$BIN"
# Fake df: FAKE_DF_KIB sets the "Available" column; FAKE_DF_MODE=fail exits 1,
# FAKE_DF_MODE=garbage prints an unreadable line.
cat >"$BIN/df" <<'EOF'
#!/usr/bin/env bash
case "${FAKE_DF_MODE:-}" in
  fail) echo "df: cannot read" >&2; exit 1 ;;
  garbage) echo "Filesystem 1024-blocks Used Available Capacity Mounted on"; echo "nonsense"; exit 0 ;;
esac
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/fake 999999999 1 ${FAKE_DF_KIB:?} 50% /"
EOF
# Fake gh: records any call, so the end-to-end case can prove GitHub was never touched.
cat >"$BIN/gh" <<EOF
#!/usr/bin/env bash
echo "gh \$*" >>"$TMP/gh-calls"
exit 1
EOF
chmod +x "$BIN/df" "$BIN/gh"

GIB=1048576 # KiB per GiB
REPO="$TMP/repo"
# The repo has a real (local, bare) origin and a stub route resolver, so that without the
# guard wt-new.sh gets all the way to `gh issue create` and `git worktree add`. Without
# them it would stop at "no origin remote" and the end-to-end checks would pass vacuously.
ORIGIN="$TMP/remote/example/probe.git"
cat >"$TMP/route-stub.py" <<'STUB'
import json
print(json.dumps({"classification": "unregistered", "mode": "observe", "route": "", "canonical_path": "", "canonical_missing": False}))
STUB
export REPO_ROUTE_RESOLVER="$TMP/route-stub.py"
if ! { git init -q --bare "$ORIGIN" && git -C "$ORIGIN" symbolic-ref HEAD refs/heads/main \
  && git init -q -b main "$REPO" && git -C "$REPO" -c user.name=t -c user.email=t@example.com commit -q --allow-empty -m init \
  && git -C "$REPO" remote add origin "$ORIGIN" && git -C "$REPO" push -q origin main \
  && git -C "$REPO" fetch -q origin; }; then
  echo "FAIL: fixture repo"; exit 1
fi

run() { # <kib or ''> <floor or ''> [mode] -> sets rc and err
  local kib="$1" floor="$2" mode="${3:-}"
  err=$(PATH="$BIN:$PATH" FAKE_DF_KIB="$kib" FAKE_DF_MODE="$mode" WT_NEW_MIN_FREE_GIB="$floor" \
    bash -c '. "$1"; wt_free_space_check "$2"' _ "$LIB" "$REPO" 2>&1)
  rc=$?
}
expect() { # <name> <want rc> <stderr must contain or ''> <stderr must be empty: 1|0>
  local name="$1" want="$2" needle="$3" empty="${4:-0}"
  if [ "$rc" != "$want" ]; then bad "$name" "want rc $want, got $rc; stderr: $err"; return; fi
  if [ -n "$needle" ] && [[ "$err" != *"$needle"* ]]; then bad "$name" "stderr lacks [$needle]: $err"; return; fi
  if [ "$empty" = 1 ] && [ -n "$err" ]; then bad "$name" "stderr should be empty: $err"; return; fi
  ok "$name"
}

echo "wt_free_space_check: the floor"
run $((5 * GIB)) ""
expect "5 GiB free under the default 20 refuses" 1 "has 5.0 GiB free, under the 20 GiB floor"
verdict "the refusal names the override and what to clean" "$err" has "$err" "WT_NEW_MIN_FREE_GIB=0" "wt-sweep.sh" "reclaim-sweep.py"
verdict "the refusal counts this repo's worktrees" "$err" has "$err" "This repo has 1 worktrees"
run $((25 * GIB)) ""
expect "25 GiB free proceeds silently" 0 "" 1
run $((20 * GIB)) ""
expect "exactly 20 GiB free proceeds (the floor is inclusive)" 0 "" 1
run $((20 * GIB - 1)) ""
expect "1 KiB under 20 GiB refuses" 1 "under the 20 GiB floor"

echo "wt_free_space_check: the override"
run 0 0
expect "WT_NEW_MIN_FREE_GIB=0 proceeds with nothing free" 0 "" 1
run $((25 * GIB)) 50
expect "WT_NEW_MIN_FREE_GIB=50 raises the floor above 25 GiB free" 1 "under the 50 GiB floor"
run $((5 * GIB)) abc
expect "a non-number warns and still applies the default floor" 1 "is not a whole number of GiB; using 20"

echo "wt_free_space_check: an unreadable df proceeds with a warning"
run "" "" fail
expect "df failing warns and proceeds" 0 "could not read free space"
run "" "" garbage
expect "df printing garbage warns and proceeds" 0 "could not read free space"

echo "wt-new.sh end to end"
: >"$TMP/gh-calls"
out=$(cd "$TMP" && PATH="$BIN:$PATH" FAKE_DF_KIB=$((1 * GIB)) WT_NEW_MIN_FREE_GIB='' bash "$WT_NEW" "$REPO" probe-slug --new-issue "probe" 2>&1)
rc=$?
verdict "wt-new.sh exits 1 on a full disk" "rc=$rc: $out" [ "$rc" = 1 ]
verdict "wt-new.sh prints the refusal" "$out" has "$out" "refusing a new worktree"
verdict "GitHub was never called (no orphan issue)" "$(cat "$TMP/gh-calls")" [ ! -s "$TMP/gh-calls" ]

# Without an issue flag, the only thing left to stop is `git worktree add` itself.
out=$(cd "$TMP" && PATH="$BIN:$PATH" FAKE_DF_KIB=$((1 * GIB)) WT_NEW_MIN_FREE_GIB='' bash "$WT_NEW" "$REPO" probe-slug 2>&1)
rc=$?
verdict "wt-new.sh exits 1 on a full disk with no issue" "rc=$rc: $out" [ "$rc" = 1 ]
verdict "no worktree directory was made" "$out" [ ! -e "$REPO/.claude/worktrees/probe-slug" ]
verdict "no worktree was registered" "$(git -C "$REPO" worktree list)" [ "$(git -C "$REPO" worktree list | wc -l | tr -d ' ')" = 1 ]

# The same run with room to spare does create the worktree, so the fixture can reach it.
out=$(cd "$TMP" && PATH="$BIN:$PATH" FAKE_DF_KIB=$((50 * GIB)) WT_NEW_MIN_FREE_GIB='' bash "$WT_NEW" "$REPO" roomy-slug 2>&1)
rc=$?
verdict "with 50 GiB free wt-new.sh succeeds" "rc=$rc: $out" [ "$rc" = 0 ]
verdict "with 50 GiB free the worktree is created" "$out" [ -d "$REPO/.claude/worktrees/roomy-slug" ]

git -C "$REPO" worktree add -q "$TMP/adopted" -b adopted-branch >/dev/null 2>&1 || { echo "FAIL: fixture worktree"; exit 1; }
out=$(cd "$TMP" && PATH="$BIN:$PATH" FAKE_DF_KIB=$((1 * GIB)) WT_NEW_MIN_FREE_GIB='' bash "$WT_NEW" "$REPO" probe-slug --adopt "$TMP/adopted" 2>&1)
verdict "--adopt is never refused for space (it creates nothing)" "$out" lacks "$out" "refusing a new worktree"

echo
echo "wt-free-space: $pass passed, $fail failed"
[ "$fail" = 0 ]
