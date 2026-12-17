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
SCRIPT=$REPO/scripts/update-mcp-servers.sh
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

# -- 1. no list file: no extra work, exit status unchanged ---------------------
rm -f "$LIST"
run
is_eq "$?" 0 "no list file: exit 0"
omits "$(cat "$TMP/out")" "checkout-sync: " "no list file: nothing about checkout-sync is logged"
omits "$(cat "$UV_LOG")" "--locked" "no list file: no checkout sync ran"

# -- 2. a clean idle checkout with uv.lock fast-forwards and syncs -------------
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

# -- 3. no uv.lock: fast-forward without a sync --------------------------------
make_fixture nolock
echo "$TMP/nolock" >"$LIST"
run
is_eq "$?" 0 "no uv.lock: exit 0"
is_eq "$(subject "$TMP/nolock")" B "no uv.lock: fast-forwarded"
omits "$(cat "$UV_LOG")" "$TMP/nolock" "no uv.lock: uv was not run for it"

# -- 4. ~/ entries resolve against HOME ---------------------------------------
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

# -- 5. skips leave the checkout byte-identical and are not failures ----------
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

# -- 6. an unreadable process table counts as in use --------------------------
make_fixture blind lock
echo "$TMP/blind" >"$LIST"
rm -rf "$PROC" && mkdir -p "$PROC"
run
is_eq "$?" 0 "empty /proc: exit 0"
contains "$(cat "$TMP/out")" "SKIP $TMP/blind: in use (cannot inspect running processes" "empty /proc: skipped, not synced blind"
is_eq "$(subject "$TMP/blind")" A "empty /proc: HEAD unchanged"
make_proc "$PROC"

# -- 7. dry run reports and changes nothing -----------------------------------
make_fixture dry lock
echo "$TMP/dry" >"$LIST"
dry_before=$(tree_state "$TMP/dry")
run CHECKOUT_SYNC_DRY_RUN=1
is_eq "$?" 0 "dry run: exit 0"
contains "$(cat "$TMP/out")" "DRY-RUN $TMP/dry: would fast-forward" "dry run: the decision is reported"
is_eq "$(subject "$TMP/dry")" A "dry run: HEAD unchanged"
is_eq "$(tree_state "$TMP/dry")" "$dry_before" "dry run: tree unchanged"
is_eq "$(grep -c . "$UV_LOG")" 0 "dry run: no uv call, not even for the MCP target"

# -- 8. a real failure still fails the run ------------------------------------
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
printf 'relative/path\n' >"$LIST"
run
is_eq "$?" 1 "relative entry: exit 1"
contains "$(cat "$TMP/out")" "checkout-sync entry is not an absolute path" "relative entry: named"

echo "checkout-sync: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
