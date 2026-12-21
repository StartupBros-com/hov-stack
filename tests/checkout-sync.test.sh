#!/usr/bin/env bash
# Tests for the checkout-sync step of scripts/update-mcp-servers.sh: checkouts that run live
# from their default branch and that the overlay's `checkout-sync` file lists.
#
# The defect this guards: dependency fixes merged to such a checkout's main, but nothing
# pulled the checkout or re-synced its venv, so the fix never reached what ran. The risk
# the skips guard against is the opposite one: pulling code, or replacing a venv, under a
# process that is running from it.
#
# Hermetic: scratch HOME, overlay and GIT_CONFIG_GLOBAL, fixture bare upstreams and clones
# under mktemp, a stub uv that only logs, and a fixture /proc. Nothing touches the network
# or the operator's real checkouts.
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SCRIPT=${CHECKOUT_SYNC_TEST_SCRIPT:-$REPO/scripts/update-mcp-servers.sh}
TMP=$(mktemp -d /tmp/checkout-sync.XXXXXX) || exit 1
trap 'rm -rf "$TMP"' EXIT

pass=0 fail=0
ok() { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
contains() { case "$1" in *"$2"*) ok ;; *) bad "$3: missing '$2' in: $1" ;; esac; }
omits()    { case "$1" in *"$2"*) bad "$3: unexpectedly contained '$2'" ;; *) ok ;; esac; }
is_eq()    { if [ "$1" = "$2" ]; then ok; else bad "$3: expected '$2', got '$1'"; fi; }

REAL_GIT=$(command -v git)
export GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_GLOBAL=$TMP/gitconfig
cat >"$GIT_CONFIG_GLOBAL" <<'CFG'
[user]
	name = checkout-sync test
	email = test@example.invalid
[init]
	defaultBranch = main
CFG

HOME_T=$TMP/home
OVERLAY=$TMP/overlay
BIN=$TMP/bin
mkdir -p "$HOME_T/.npm/_npx" "$OVERLAY" "$BIN"
export EXPECTED_ORIGIN=acme-org/admin-tool

# git stub: answers the MCP target's origin-identity probe, everything else is real git.
cat >"$BIN/git" <<'STUB'
#!/usr/bin/env bash
case " $* " in
  *' remote get-url origin '*) printf 'git@github.com:acme-org/admin-tool.git\n' ;;
  *' ls-files '*) [ "${FAIL_LS:-0}" = 0 ] || exit 2; exec "${REAL_GIT:?}" "$@" ;;
  *) exec "${REAL_GIT:?}" "$@" ;;
esac
STUB
cat >"$BIN/uv" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"${UV_LOG:?}"
exit "${UV_STATUS:-0}"
STUB
printf '#!/usr/bin/env bash\nexit 0\n' >"$BIN/rm"
chmod +x "$BIN/"*

# make_fixture <name> [uv.lock]: upstream has A then B; the clone is left at A.
make_fixture() {
  local clone=$TMP/$1 up=$TMP/$1-upstream.git seed=$TMP/$1-seed
  git init -q --bare "$up"
  git init -q "$seed"
  printf 'one\n' >"$seed/f.txt"
  printf 'x\n' >"$seed/other.txt"
  [ "${2:-}" = lock ] && printf 'lock\n' >"$seed/uv.lock"
  git -C "$seed" add . && git -C "$seed" commit -q -m A && git -C "$seed" push -q "$up" HEAD:main
  git clone -q "$up" "$clone"
  printf 'two\n' >"$seed/f.txt"
  git -C "$seed" commit -q -am B && git -C "$seed" push -q "$up" HEAD:main
}
subject() { git -C "$1" log -1 --format=%s; }
short()   { git -C "$1" rev-parse --short HEAD; }
tree_state() { git -C "$1" status --porcelain --untracked-files=all | tr '\n' ' '; }

# Fixture /proc: pid 1 is a bystander so an empty table can be told from an idle host.
make_proc() { # $1 = dir
  rm -rf "$1" && mkdir -p "$1/1"
  printf 'sleep\0100\0' >"$1/1/cmdline"
  ln -s /usr/bin/sleep "$1/1/exe"
  ln -s / "$1/1/cwd"
}

MCP=$TMP/mcp
make_fixture mcp

LIST=$OVERLAY/checkout-sync
UV_LOG=$TMP/uv.log
PROC=$TMP/proc
make_proc "$PROC"

# run [extra env...]: the updater against the fixture overlay, output in $TMP/out.
run() {
  : >"$UV_LOG"
  env REAL_GIT="$REAL_GIT" HOME="$HOME_T" HOV_STACK_OVERLAY="$OVERLAY" MCP_TARGET="$MCP" \
    NPX_CACHE_PATH="$HOME_T/.npm/_npx" GIT_BIN="$BIN/git" UV_BIN="$BIN/uv" RM_BIN="$BIN/rm" \
    UV_LOG="$UV_LOG" CHECKOUT_SYNC_PROC_ROOT="$PROC" "$@" bash "$SCRIPT" >"$TMP/out" 2>&1
}

# -- 1. no list file: no extra work, exit status unchanged
rm -f "$LIST"
run
is_eq "$?" 0 "no list file: exit 0"
omits "$(cat "$TMP/out")" "checkout-sync: " "no list file: nothing about checkout-sync is logged"
omits "$(cat "$UV_LOG")" "--locked" "no list file: no checkout sync ran"

# -- 2. a clean idle checkout with uv.lock fast-forwards and syncs
make_fixture ffwd lock
old=$(short "$TMP/ffwd")
{
  echo '# live checkouts'
  echo
  echo "  $TMP/ffwd   # trailing comment"
} >"$LIST"
run
is_eq "$?" 0 "listed checkout: exit 0"
is_eq "$(subject "$TMP/ffwd")" B "listed checkout: fast-forwarded to B"
new=$(short "$TMP/ffwd")
contains "$(cat "$TMP/out")" "checkout-sync: $TMP/ffwd: $old -> $new" "listed checkout: one log line with old -> new"
contains "$(cat "$UV_LOG")" "--directory $TMP/ffwd sync --locked" "listed checkout: uv sync --locked ran"

# -- 3. no uv.lock: fast-forward without a sync
make_fixture nolock
echo "$TMP/nolock" >"$LIST"
run
is_eq "$?" 0 "no uv.lock: exit 0"
is_eq "$(subject "$TMP/nolock")" B "no uv.lock: fast-forwarded"
omits "$(cat "$UV_LOG")" "$TMP/nolock" "no uv.lock: uv was not run for it"

# -- 4. ~/ entries resolve against HOME
make_fixture tilde lock
mkdir -p "$HOME_T/live"
mv "$TMP/tilde" "$HOME_T/live/tilde"
# shellcheck disable=SC2088 # the literal ~/ is the case under test
echo '~/live/tilde' >"$LIST"
run
# shellcheck disable=SC2088
is_eq "$?" 0 "~/ entry: exit 0"
# shellcheck disable=SC2088
is_eq "$(subject "$HOME_T/live/tilde")" B "~/ entry: fast-forwarded"

# -- 5. skips leave the checkout byte-identical and are not failures
make_fixture dirty lock
printf 'local\n' >"$TMP/dirty/other.txt"
before=$(tree_state "$TMP/dirty")
head_before=$(short "$TMP/dirty")
make_fixture offbranch lock
git -C "$TMP/offbranch" checkout -q -b topic
off_head=$(short "$TMP/offbranch")
make_fixture notgit lock
rm -rf "$TMP/notgit/.git"
mkdir -p "$TMP/plain"
make_fixture inuse_cwd lock
make_fixture inuse_exe lock
make_fixture inuse_arg lock
make_fixture sibling lock
mkdir -p "$TMP/sibling-old"
{
  echo "$TMP/dirty"
  echo "$TMP/offbranch"
  echo "$TMP/notgit"
  echo "$TMP/plain"
  echo "$TMP/missing"
  echo "$TMP/inuse_cwd"
  echo "$TMP/inuse_exe"
  echo "$TMP/inuse_arg"
  echo "$TMP/sibling"
} >"$LIST"
make_proc "$PROC"
mkdir -p "$PROC/200" "$PROC/201" "$PROC/202" "$PROC/203"
ln -s "$TMP/inuse_cwd/sub" "$PROC/200/cwd"
ln -s "$TMP/inuse_exe/.venv/bin/python" "$PROC/201/exe"
printf 'python\0-I\0%s/tools/run.py\0' "$TMP/inuse_arg" >"$PROC/202/cmdline"
# A process under a sibling directory that merely shares the prefix is not a user.
ln -s "$TMP/sibling-old/work" "$PROC/203/cwd"
printf 'tool\0--cfg=%s/x\0' "$TMP/sibling-old" >"$PROC/203/cmdline"
iu_before=$(tree_state "$TMP/inuse_cwd")
run
is_eq "$?" 0 "skips: exit 0, a skip is not a failure"
OUT=$(cat "$TMP/out")
contains "$OUT" "SKIP $TMP/dirty: has local changes" "dirty: skipped with its reason"
contains "$OUT" "SKIP $TMP/offbranch: on topic, not the default branch main" "off-branch: skipped with its reason"
contains "$OUT" "SKIP $TMP/notgit: not a git checkout" "stripped .git: skipped with its reason"
contains "$OUT" "SKIP $TMP/plain: not a git checkout" "plain dir: skipped with its reason"
contains "$OUT" "SKIP $TMP/missing: not a git checkout" "missing dir: skipped with its reason"
contains "$OUT" "SKIP $TMP/inuse_cwd: in use (pid 200 has its cwd under the checkout)" "in use by cwd: skipped"
contains "$OUT" "SKIP $TMP/inuse_exe: in use (pid 201 has its exe under the checkout)" "in use by exe (venv python): skipped"
contains "$OUT" "SKIP $TMP/inuse_arg: in use (pid 202 runs with an argument under the checkout)" "in use by argv path: skipped"
is_eq "$(subject "$TMP/dirty")" A "dirty: HEAD unchanged"
is_eq "$(short "$TMP/dirty")" "$head_before" "dirty: same commit"
is_eq "$(tree_state "$TMP/dirty")" "$before" "dirty: working tree byte-identical"
is_eq "$(cat "$TMP/dirty/other.txt")" local "dirty: the local edit is intact"
is_eq "$(short "$TMP/offbranch")" "$off_head" "off-branch: HEAD unchanged"
is_eq "$(git -C "$TMP/offbranch" symbolic-ref --short HEAD)" topic "off-branch: still on its branch"
is_eq "$(subject "$TMP/inuse_cwd")" A "in use (cwd): HEAD unchanged"
is_eq "$(tree_state "$TMP/inuse_cwd")" "$iu_before" "in use (cwd): tree unchanged"
is_eq "$(subject "$TMP/inuse_exe")" A "in use (exe): HEAD unchanged"
is_eq "$(subject "$TMP/inuse_arg")" A "in use (argv): HEAD unchanged"
is_eq "$(subject "$TMP/sibling")" B "sibling-prefix process does not block a checkout"
is_eq "$(grep -c -E "dirty|offbranch|inuse_" "$UV_LOG")" 0 "skips: uv sync never ran for a skipped checkout"
contains "$OUT" "MCP update completed successfully" "skips: the run still completes"

# -- 6. an unreadable process table counts as in use
make_fixture blind lock
echo "$TMP/blind" >"$LIST"
rm -rf "$PROC" && mkdir -p "$PROC"
run
is_eq "$?" 0 "empty /proc: exit 0"
contains "$(cat "$TMP/out")" "SKIP $TMP/blind: in use (cannot inspect running processes" "empty /proc: skipped, not synced blind"
is_eq "$(subject "$TMP/blind")" A "empty /proc: HEAD unchanged"
make_proc "$PROC"

# -- 7. dry run fetches, reports old -> new from the fetched upstream, and changes no tree
make_fixture dry lock
echo "$TMP/dry" >"$LIST"
dry_before=$(tree_state "$TMP/dry")
dry_old=$(short "$TMP/dry")
dry_new=$(git -C "$TMP/dry-upstream.git" rev-parse --short main)
# The origin guard belongs to the MCP-target step: a dry run of the list runs without it.
run CHECKOUT_SYNC_DRY_RUN=1 EXPECTED_ORIGIN=
is_eq "$?" 0 "dry run: exit 0, and no EXPECTED_ORIGIN needed"
contains "$(cat "$TMP/out")" "DRY-RUN $TMP/dry: would fast-forward $dry_old -> $dry_new from origin/main; would run uv sync --locked" "dry run: target is the fetched upstream (A -> B)"
is_eq "$(subject "$TMP/dry")" A "dry run: HEAD unchanged"
is_eq "$(tree_state "$TMP/dry")" "$dry_before" "dry run: tree unchanged"
is_eq "$(git -C "$TMP/dry" rev-parse --short origin/main)" "$dry_new" "dry run: the fetch did update the remote-tracking ref"
is_eq "$(grep -c . "$UV_LOG")" 0 "dry run: no uv call, not even for the MCP target"
run EXPECTED_ORIGIN=
is_eq "$?" 2 "real run without EXPECTED_ORIGIN: still refused with exit 2"
make_fixture drynolock
echo "$TMP/drynolock" >"$LIST"
run CHECKOUT_SYNC_DRY_RUN=1 EXPECTED_ORIGIN=
contains "$(cat "$TMP/out")" "DRY-RUN $TMP/drynolock: would fast-forward" "dry run, no uv.lock: reported"
contains "$(cat "$TMP/out")" "no uv sync would run (no uv.lock)" "dry run, no uv.lock: says no sync would run"
omits "$(cat "$TMP/out")" "would run uv sync --locked" "dry run, no uv.lock: does not promise a sync"

make_fixture hidden lock
printf 'incoming\n' >"$TMP/hidden-seed/report"
git -C "$TMP/hidden-seed" add report && git -C "$TMP/hidden-seed" commit -qm C && git -C "$TMP/hidden-seed" push -q "$TMP/hidden-upstream.git" HEAD:main
printf '/report\n' >>"$TMP/hidden/.git/info/exclude"
printf 'draft\n' >"$TMP/hidden/report"
echo "$TMP/hidden" >"$LIST"
run CHECKOUT_SYNC_DRY_RUN=1 EXPECTED_ORIGIN=
is_eq "$?" 1 'dry run: ignored collision fails like a live update'
contains "$(cat "$TMP/out")" 'report' 'dry run: names the ignored collision'
omits "$(cat "$TMP/out")" 'would fast-forward' 'dry run: does not promise an impossible update'
run
is_eq "$?" 1 'listed checkout: ignored collision refused'
is_eq "$(cat "$TMP/hidden/report")" draft 'listed checkout: local bytes survive'
omits "$(cat "$UV_LOG")" "$TMP/hidden" 'listed checkout: refused merge skips dependency sync'
MCP=$TMP/hidden run
is_eq "$?" 1 'primary checkout: ignored collision refused'
omits "$(cat "$UV_LOG")" "$TMP/hidden" 'primary checkout: ignored collision skips dependency sync'

MCP=$TMP/hidden run FAIL_LS=1
is_eq "$?" 1 'failed collision probe: updater reports failure'
omits "$(cat "$UV_LOG")" "$TMP/hidden" 'failed collision probe: do not risk dependency sync'

# A local deletion one commit ahead is not an incoming addition.
make_fixture ahead
git -C "$TMP/ahead" fetch -q origin
git -C "$TMP/ahead" merge -q --ff-only --no-autostash --no-overwrite-ignore origin/main
git -C "$TMP/ahead" rm -q --cached f.txt && git -C "$TMP/ahead" commit -qm 'stop tracking'
printf '/f.txt\n' >>"$TMP/ahead/.git/info/exclude"
echo "$TMP/ahead" >"$LIST"
run CHECKOUT_SYNC_DRY_RUN=1 EXPECTED_ORIGIN=
is_eq "$?" 0 'dry run: already ahead is not blocked by a local ignored copy'
omits "$(cat "$TMP/out")" 'would fast-forward' 'dry run: ahead is a no-op'
run
is_eq "$?" 0 'listed checkout: ahead is a no-op'
is_eq "$(subject "$TMP/ahead")" 'stop tracking' 'listed checkout: local commit kept'

# -- 8. a real failure still fails the run
make_fixture badsync lock
echo "$TMP/badsync" >"$LIST"
run UV_STATUS=1
is_eq "$?" 1 "uv sync failure: exit 1 so OnFailure pages"
contains "$(cat "$TMP/out")" "checkout-sync $TMP/badsync dependency sync failed" "uv sync failure: named"
make_fixture badfetch lock
git -C "$TMP/badfetch" remote set-url origin "$TMP/does-not-exist.git"
echo "$TMP/badfetch" >"$LIST"
run
is_eq "$?" 1 "fetch failure: exit 1"
contains "$(cat "$TMP/out")" "checkout-sync $TMP/badfetch fetch failed" "fetch failure: named"
is_eq "$(subject "$TMP/badfetch")" A "fetch failure: HEAD unchanged"
run CHECKOUT_SYNC_DRY_RUN=1 EXPECTED_ORIGIN=
is_eq "$?" 1 "dry run with a fetch failure: exit 1, as a real run"
printf '# one\n\nrelative/path\n' >"$LIST"
run
is_eq "$?" 1 "relative entry: exit 1"
contains "$(cat "$TMP/out")" "checkout-sync entry 'relative/path' (line 3) is not an absolute path" "relative entry: names the entry and its line"
run CHECKOUT_SYNC_DRY_RUN=1 EXPECTED_ORIGIN=
is_eq "$?" 1 "dry run with a malformed entry: exit 1, as a real run"
contains "$(cat "$TMP/out")" "entry 'relative/path' (line 3)" "dry run with a malformed entry: named"

# -- 9. a hung remote times out as a logged failure instead of eating the unit's budget
git config --global protocol.ext.allow always
make_fixture hung lock
git -C "$TMP/hung" remote set-url origin 'ext::sleep 20'
echo "$TMP/hung" >"$LIST"
SECONDS=0
run CHECKOUT_SYNC_FETCH_TIMEOUT=1
is_eq "$?" 1 "hung fetch: exit 1"
contains "$(cat "$TMP/out")" "checkout-sync $TMP/hung fetch failed: timed out after 1s" "hung fetch: named, with the timeout"
if [ "$SECONDS" -lt 15 ]; then ok; else bad "hung fetch: took ${SECONDS}s, the timeout did not bound it"; fi
is_eq "$(subject "$TMP/hung")" A "hung fetch: HEAD unchanged"

# -- 10. a process that appears after the first scan is caught before the merge and the sync
# A reference-transaction hook plays the process: it starts using the checkout the moment
# git updates the named ref, which is after the first scan.
arm_busy_on() { # $1 = checkout, $2 = ref whose update starts a process
  mkdir -p "$1/.git/hooks"
  cat >"$1/.git/hooks/reference-transaction" <<HOOK
#!/usr/bin/env bash
[ "\$1" = committed ] || exit 0
while read -r _ _ ref; do
  if [ "\$ref" = "$2" ]; then
    mkdir -p "\$CHECKOUT_SYNC_PROC_ROOT/400"
    ln -sfn "\$PWD/sub" "\$CHECKOUT_SYNC_PROC_ROOT/400/cwd"
  fi
done
HOOK
  chmod +x "$1/.git/hooks/reference-transaction"
}
make_fixture late_fetch lock
arm_busy_on "$TMP/late_fetch" refs/remotes/origin/main
echo "$TMP/late_fetch" >"$LIST"
make_proc "$PROC"
run
is_eq "$?" 0 "busy after the first scan: exit 0, a skip is not a failure"
contains "$(cat "$TMP/out")" "SKIP $TMP/late_fetch: in use before the merge (pid 400 has its cwd under the checkout)" "busy before the merge: skipped, logged"
is_eq "$(subject "$TMP/late_fetch")" A "busy before the merge: HEAD unchanged"
omits "$(cat "$UV_LOG")" "$TMP/late_fetch" "busy before the merge: no uv sync"
make_fixture late_sync lock
arm_busy_on "$TMP/late_sync" refs/heads/main
echo "$TMP/late_sync" >"$LIST"
make_proc "$PROC"
run
is_eq "$?" 0 "busy before the sync: exit 0"
contains "$(cat "$TMP/out")" "SKIP $TMP/late_sync: merged, uv sync skipped, in use before the sync (pid 400 has its cwd under the checkout)" "busy before the sync: skipped, logged"
omits "$(cat "$UV_LOG")" "$TMP/late_sync" "busy before the sync: no uv sync ran"
make_proc "$PROC"

echo "checkout-sync: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
