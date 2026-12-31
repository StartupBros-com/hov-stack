#!/usr/bin/env bash
# tests/setup-sync.test.sh: `./setup --sync [--no-pull]` (#670, step 3), the one command that
# brings the checkout up to date and merges settings.json right after it, under one lock.
#
# Every case builds its own world on a scratch HOME: a bare origin, a seed working tree that
# pushes successor commits, a clone that ./setup installed from (so settings.json has setup's
# record), and nothing from the real HOME or the real ~/.claude. No network: curl and minisign
# are stubs, claude is not on PATH, and --no-dcg keeps dcg out. Covered:
#   - current, and moved: a successor that adds a hook file and the template's registration of
#     it lands both, the gate stamp is written, the lock is gone, the result file says so
#   - refusals leave HEAD, settings.json and the lock directory as they were, with a result
#     that says the fix: a checkout the config dir does not lead into (identity), a
#     settings.json the merge cannot plan (preflight), a local edit an incoming change
#     collides with, no record of setup creating settings.json (adopt sentence, exit 1)
#   - the lock: a live holder is skipped (exit 0, no result file), waited for under
#     HOV_SYNC_LOCK_WAIT, a dead holder's lock and a 15-minute-old one are taken
#   - HOV_UPDATE=notice reports and moves nothing; HOV_UPDATE=off and --no-pull still link and
#     merge after a hand `git pull`
#   - option conflicts exit 2
#   - a regular file where a link would go is left alone, nothing is backed up; a dangling link
#     is pointed at ours
#   - hov-guard's programs are rebuilt when their source moved, and a failed build is a warning
#   - the owner route (sync.sh keeps the record): the role is read under set -u, the plan runs
#     before the move and a refusal stops it, apply runs after it; with no role it is blocked
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
umask 022
WORK=$(mktemp -d) || exit 1
cleanup() {
  # Stand-ins for a lock holder, left behind by a failed case.
  [ -z "${holder_pid:-}" ] || kill "$holder_pid" 2>/dev/null || :
  rm -rf "$WORK"
}
trap cleanup EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
pass=0
ok() { pass=$((pass + 1)); echo "ok $pass - $*"; }

mkdir -p "$WORK/bin" "$WORK/tmp"
real_node=$(mise which node 2>/dev/null || command -v node)
ln -s "$(readlink -f "$real_node")" "$WORK/bin/node"
ln -s "$(readlink -f "$(command -v git)")" "$WORK/bin/git"
printf '#!/bin/sh\necho "curl: (6) Could not resolve host" >&2\nexit 6\n' > "$WORK/bin/curl"
printf '#!/bin/sh\nexit 1\n' > "$WORK/bin/minisign"
chmod +x "$WORK/bin/curl" "$WORK/bin/minisign"
BASE_PATH=$WORK/bin:/usr/bin:/bin
# run_clean <home> [VAR=val...] <cmd...>
run_clean() {
  local h=$1; shift
  env -i HOME="$h" PATH="$BASE_PATH" TMPDIR="$WORK/tmp" LANG=C.UTF-8 "$@"
}
gitc() { git -c user.name=t -c user.email=t@example.invalid -c commit.gpgsign=false "$@"; }

# world <name> [stub-sync]: sets S (the world), H (home), C (the clone ./setup installed from),
# SEED (the working tree that pushes successors). With stub-sync, sync.sh is a logging stub.
world() {
  local name=$1 f
  S=$WORK/$name H=$WORK/$name/home C=$WORK/$name/clone SEED=$WORK/$name/seed
  mkdir -p "$S" "$H" "$SEED"
  git init -q --bare "$S/origin.git"
  git -C "$S/origin.git" symbolic-ref HEAD refs/heads/main
  # This working tree as it is on disk, tracked and untracked, minus what it lacks.
  while IFS= read -r -d '' f; do
    [ -f "$ROOT/$f" ] || [ -L "$ROOT/$f" ] || continue
    case $f in .claude/*|tests/*|docs/*|release/*) continue ;; esac
    printf '%s\0' "$f"
  done < <(cd "$ROOT" && git ls-files -z --cached --others --exclude-standard) > "$S/files.list"
  # One tar for the whole tree: a mkdir and a cp per file cost half a minute a world.
  (cd "$ROOT" && tar --null -T "$S/files.list" -cf -) | tar -xf - -C "$SEED"
  rm -f "$S/files.list"
  if [ "${2:-}" = stub-sync ]; then
    cat > "$SEED/sync.sh" <<'EOF'
#!/usr/bin/env bash
printf '%s|%s\n' "$*" "$CLAUDE_HOME" >> "$CLAUDE_HOME/../sync-calls"
case "$*" in
  *--plan*) exit "${SYNC_PLAN_RC:-0}" ;;
  'role refresh')
    echo "role: ${SYNC_ROLE_STATUS:-nothing to change}"
    exit "${SYNC_ROLE_RC:-0}" ;;
esac
echo "settings: ${SYNC_STATUS:-applied 2}"
exit "${SYNC_APPLY_RC:-0}"
EOF
    chmod +x "$SEED/sync.sh"
  fi
  git init -q "$SEED"
  git -C "$SEED" symbolic-ref HEAD refs/heads/main
  gitc -C "$SEED" add -A
  gitc -C "$SEED" commit -q -m seed
  git -C "$SEED" remote add origin "$S/origin.git"
  git -C "$SEED" push -q origin main
  git clone -q "$S/origin.git" "$C"
  run_clean "$H" bash "$C/setup" --no-dcg > "$S/install.log" 2>&1 < /dev/null \
    || { sed 's/^/    | /' "$S/install.log"; fail "$name: the install itself failed"; }
  [ -f "$H/.claude/.hov-stack/setup-settings-base.json" ] || fail "$name: setup kept no record of settings.json"
}
# advance <file> <text>: a successor commit pushed to origin.
advance() {
  mkdir -p "$SEED/$(dirname "$1")"
  printf '%s\n' "$2" >> "$SEED/$1"
  gitc -C "$SEED" add -A
  gitc -C "$SEED" commit -q -m "successor $1"
  git -C "$SEED" push -q origin main
}
# A successor that ships a hook file and registers it in the template.
advance_hook() {
  mkdir -p "$SEED/hooks/SessionStart"
  printf '// a hook added upstream\n' > "$SEED/hooks/SessionStart/successor-hook.js"
  node -e '
    const fs = require("fs");
    const p = process.argv[1];
    const s = JSON.parse(fs.readFileSync(p, "utf8"));
    s.hooks.SessionStart.push({ hooks: [{ type: "command", command: "\"$HOME/.claude/hooks/bin/node-hook\" \"$HOME/.claude/hooks/SessionStart/successor-hook.js\"", timeout: 5 }] });
    fs.writeFileSync(p, JSON.stringify(s, null, 2) + "\n");
  ' "$SEED/settings.json"
  gitc -C "$SEED" add -A
  gitc -C "$SEED" commit -q -m "successor hook"
  git -C "$SEED" push -q origin main
}
# sy [VAR=val...] <args...>: ./setup --sync from the clone, on the world's home. Output in $OUT, status in $RC.
OUT= RC=0
sy() {
  local envs=()
  while [ "$#" -gt 0 ]; do
    case $1 in *=*) envs+=("$1"); shift ;; *) break ;; esac
  done
  RC=0
  OUT=$(run_clean "$H" ${envs[@]+"${envs[@]}"} bash "$C/setup" "$@" 2>&1 < /dev/null) || RC=$?
}
head_of() { git -C "${1:-$C}" rev-parse HEAD; }
result_state() { cut -f2 "$H/.claude/.hov-stack/sync-result"; }
no_lock() { [ ! -e "$H/.claude/.hov-stack/sync.lock" ] || fail "$1: the lock directory was left behind"; }
settings_sum() { cksum < "$H/.claude/settings.json"; }

# ---- 1. current -------------------------------------------------------------------------------
world current
before=$(head_of)
sy --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "current: exit $RC"; }
grep -q '^sync: current: hov-stack is up to date at ' <<<"$OUT" || { echo "$OUT"; fail "current: no current line"; }
[ "$(result_state)" = current ] || fail "current: result file says $(result_state)"
[ "$(head_of)" = "$before" ] || fail "current: HEAD moved"
[ -f "$H/.claude/.hov-stack/settings-apply.stamp" ] || fail "current: no gate stamp after the merge step"
no_lock current
ok "current: nothing upstream is exit 0, a current result, a gate stamp and no lock"

# ---- 2. moved: a successor adds a hook file and its registration ------------------------------
world moved
before=$(head_of)
advance_hook
sy --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "moved: exit $RC"; }
grep -q '^sync: moved: hov-stack updated ' <<<"$OUT" || { echo "$OUT"; fail "moved: no moved line"; }
[ "$(head_of)" = "$(head_of "$SEED")" ] || fail "moved: HEAD is not the successor"
[ "$(head_of)" != "$before" ] || fail "moved: HEAD did not move"
grep -q 'successor-hook.js' "$H/.claude/settings.json" || fail "moved: the registration did not merge"
[ -f "$H/.claude/hooks/SessionStart/successor-hook.js" ] || fail "moved: the hook file is not reachable through ~/.claude/hooks"
[ "$(result_state)" = moved ] || fail "moved: result file says $(result_state)"
after=$(head_of)
grep -Fq -- "--history ${before:0:12} ${after:0:12}" "$H/.claude/.hov-stack/sync-result" || fail "moved: next session has no checkout history range"
no_lock moved
stamp=$(cat "$H/.claude/.hov-stack/settings-apply.stamp")
want=$(run_clean "$H" CLAUDE_HOME="$H/.claude" node -e '
  const { gateHash } = require(process.argv[1]);
  process.stdout.write(gateHash({ cfg: process.argv[2], home: process.env.HOME, env: process.env }));
' "$C/lib/settings-apply.js" "$H/.claude")
[ "$stamp" = "$want" ] || fail "moved: the gate stamp ($stamp) is not the hash the hook compares with ($want)"
# The session-start gate has nothing left to do: no sync.sh, no setup call.
sy --sync
grep -q '^sync: current: ' <<<"$OUT" || fail "moved: a second sync is not current"
ok "moved: a successor's hook file and registration land together, the stamp is written, the lock is gone"

# ---- 3. identity: a checkout the config dir does not lead into --------------------------------
world identity
git clone -q "$S/origin.git" "$S/other"
advance README.md "an upstream line"
sum=$(settings_sum)
rm -f "$H/.claude/.hov-stack/sync-result"
RC=0
OUT=$(run_clean "$H" bash "$S/other/setup" --sync 2>&1 < /dev/null) || RC=$?
[ "$RC" = 1 ] || { echo "$OUT"; fail "identity: exit $RC, wanted 1"; }
grep -q '^sync: blocked: .*does not lead into this checkout' <<<"$OUT" || { echo "$OUT"; fail "identity: wrong refusal"; }
[ "$(head_of "$S/other")" != "$(head_of "$SEED")" ] || fail "identity: the other clone moved"
[ ! -e "$H/.claude/.hov-stack/sync-result" ] || fail "identity: a result file was written"
no_lock identity
[ "$(settings_sum)" = "$sum" ] || fail "identity: settings.json changed"
ok "identity: a run from a clone the config dir does not lead into is blocked (exit 1) and touches nothing"
# An overlay in a linked git worktree is a change not merged yet: every session shares settings.json.
git init -q "$S/private"
mkdir "$S/private/hov-stack"
printf '{"env":{"HOV_FIXTURE_OVERLAY":"on"}}\n' > "$S/private/hov-stack/settings.json"
gitc -C "$S/private" add hov-stack
gitc -C "$S/private" commit -q -m overlay
git -C "$S/private" worktree add -q --detach "$S/trial"
before=$(head_of)
for var in HOV_STACK_OVERLAY="$S/trial/hov-stack" XDG_CONFIG_HOME="$S/trial"; do
  sy "$var" --sync
  [ "$RC" = 1 ] || { echo "$OUT"; fail "trial overlay: $var: exit $RC, wanted 1"; }
  grep -Fq "sync: blocked: the overlay in use is in the git worktree $S/trial" <<<"$OUT" || { echo "$OUT"; fail "trial overlay: $var: wrong refusal"; }
  [ "$(head_of)" = "$before" ] || fail "trial overlay: $var: HEAD moved"
  [ "$(settings_sum)" = "$sum" ] || fail "trial overlay: $var: settings.json changed"
  [ ! -e "$H/.claude/.hov-stack/sync-result" ] || fail "trial overlay: $var: a result file was written"
done
no_lock "trial overlay"
sy HOV_STACK_OVERLAY="$S/private/hov-stack" --sync
[ "$RC" = 0 ] && grep -q HOV_FIXTURE_OVERLAY "$H/.claude/settings.json" || { echo "$OUT"; fail "trial overlay: the same overlay in its main checkout did not merge"; }
ok "trial overlay: --sync refuses one in a linked git worktree and merges it from the main checkout"

# ---- 4. preflight: a settings.json the merge cannot plan leaves HEAD where it was -------------
world preflight
advance README.md "an upstream line"
printf '[1, 2]\n' > "$H/.claude/settings.json"
before=$(head_of)
sum=$(settings_sum)
sy --sync
[ "$RC" = 1 ] || { echo "$OUT"; fail "preflight: exit $RC, wanted 1"; }
grep -q '^sync: blocked: .*the checkout was not moved' <<<"$OUT" || { echo "$OUT"; fail "preflight: wrong refusal"; }
[ "$(head_of)" = "$before" ] || fail "preflight: the checkout moved under a settings.json it cannot merge"
[ "$(settings_sum)" = "$sum" ] || fail "preflight: settings.json changed"
[ "$(result_state)" = blocked ] || fail "preflight: result file says $(result_state)"
no_lock preflight
ok "preflight: a settings.json that cannot be merged blocks the move (HEAD unmoved, file untouched)"

# ---- 5. collision: a local edit an incoming change collides with ------------------------------
world collision
advance README.md "an upstream line"
printf 'my own edit\n' >> "$C/README.md"
before=$(head_of)
sum=$(cksum < "$C/README.md")
sy --sync
[ "$RC" = 1 ] || { echo "$OUT"; fail "collision: exit $RC, wanted 1"; }
grep -q '^sync: blocked: .*a local change collides' <<<"$OUT" || { echo "$OUT"; fail "collision: wrong refusal"; }
[ "$(head_of)" = "$before" ] || fail "collision: HEAD moved"
[ "$(cksum < "$C/README.md")" = "$sum" ] || fail "collision: the local edit was changed"
if grep -q -e 'error:' -e 'would be overwritten' <<<"$OUT"; then fail "collision: git's own text reached the output: $OUT"; fi
if grep -q -e 'error:' -e 'would be overwritten' "$H/.claude/.hov-stack/sync-result"; then fail "collision: git's own text reached the result file"; fi
no_lock collision
ok "collision: a colliding local edit blocks the move and is left byte-identical"

# Even with a clean status, a new upstream file can replace ignored local state.
world ignored
advance draft.txt incoming
printf '/draft.txt\n' >> "$C/.git/info/exclude"
printf 'private\n' > "$C/draft.txt"
before=$(head_of)
sy --sync
[ "$RC" = 1 ] && [ "$(result_state)" = blocked ] || { echo "$OUT"; fail 'ignored collision not blocked'; }
[ "$(head_of)" = "$before" ] || fail 'ignored collision moved HEAD'
[ "$(cat "$C/draft.txt")" = private ] || fail 'ignored draft was changed'
no_lock ignored
ok 'sync preserves an ignored file in the way of an upstream addition'

# ---- 6. no record: blocked with the adopt sentence --------------------------------------------
world norecord
advance README.md "an upstream line"
rm -f "$H/.claude/.hov-stack/setup-settings-base.json"
before=$(head_of)
sum=$(settings_sum)
sy --sync
[ "$RC" = 1 ] || { echo "$OUT"; fail "norecord: exit $RC, wanted 1"; }
grep -q '^sync: blocked: hov-stack not updated: .*no record of ./setup creating it.*setup --adopt --yes' <<<"$OUT" \
  || { echo "$OUT"; fail "norecord: the adopt sentence is missing"; }
[ "$(head_of)" = "$before" ] || fail "norecord: HEAD moved"
[ "$(settings_sum)" = "$sum" ] || fail "norecord: settings.json changed"
no_lock norecord
ok "no record: blocked with the adopt sentence, exit 1, nothing moved"

# ---- 7. the lock ------------------------------------------------------------------------------
world lock
mkdir -p "$H/.claude/.hov-stack"
sleep 600 & holder_pid=$!
lock=$H/.claude/.hov-stack/sync.lock
mkdir "$lock"; echo "$holder_pid" > "$lock/pid"
advance README.md "an upstream line"
before=$(head_of)
rm -f "$H/.claude/.hov-stack/sync-result"
sy HOV_SYNC_LOCK_WAIT=0 --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "lock: a live holder exits $RC, wanted 0"; }
grep -q "^sync: skipped (another sync is running, pid $holder_pid)" <<<"$OUT" || { echo "$OUT"; fail "lock: wrong skip line"; }
[ "$(head_of)" = "$before" ] || fail "lock: HEAD moved while another sync held the lock"
[ ! -e "$H/.claude/.hov-stack/sync-result" ] || fail "lock: a skipped run wrote a result"
[ -d "$lock" ] || fail "lock: a live holder's lock was removed"
# Waits for a holder that lets go.
( sleep 2; rm -rf "$lock" ) &
sy HOV_SYNC_LOCK_WAIT=20 --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "lock: the wait ended in exit $RC"; }
grep -q '^sync: moved: ' <<<"$OUT" || { echo "$OUT"; fail "lock: it did not run after the holder let go"; }
no_lock lock
# A holder that died: the lock is stale.
kill "$holder_pid" 2>/dev/null || :; wait "$holder_pid" 2>/dev/null || :
mkdir "$lock"; echo "$holder_pid" > "$lock/pid"
sy HOV_SYNC_LOCK_WAIT=0 --sync
[ "$RC" = 0 ] && grep -q '^sync: current: ' <<<"$OUT" || { echo "$OUT"; fail "lock: a dead holder's lock was not taken"; }
no_lock lock
# A live holder whose lock is 20 minutes old is stale too (a hung run).
sleep 600 & holder_pid=$!
mkdir "$lock"; echo "$holder_pid" > "$lock/pid"
touch -d '20 minutes ago' "$lock"
sy HOV_SYNC_LOCK_WAIT=0 --sync
[ "$RC" = 0 ] && grep -q '^sync: current: ' <<<"$OUT" || { echo "$OUT"; fail "lock: a 20-minute-old lock was not taken"; }
no_lock lock
kill "$holder_pid" 2>/dev/null || :; wait "$holder_pid" 2>/dev/null || :; holder_pid=
ok "lock: a live young holder is skipped without a result, waited for, and a dead or 20-minute-old one is taken"

# ---- 8. HOV_UPDATE=notice ---------------------------------------------------------------------
world notice
advance README.md "an upstream line"
before=$(head_of)
sum=$(settings_sum)
sy HOV_UPDATE=notice --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "notice: exit $RC"; }
grep -q '^sync: notice: hov-stack is 1 commit(s) behind .*: ./setup --update brings it current' <<<"$OUT" || { echo "$OUT"; fail "notice: wrong line"; }
[ "$(head_of)" = "$before" ] || fail "notice: HEAD moved"
[ "$(settings_sum)" = "$sum" ] || fail "notice: settings.json changed"
[ "$(result_state)" = notice ] || fail "notice: result file says $(result_state)"
ok "HOV_UPDATE=notice: says how far behind, moves nothing"

# ---- 9. HOV_UPDATE=off and --no-pull still link and merge -------------------------------------
world nopull
advance_hook
before=$(head_of)
sy HOV_UPDATE=off --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "off: exit $RC"; }
grep -q '(no pull)' <<<"$OUT" || { echo "$OUT"; fail "off: not reported as no pull"; }
[ "$(head_of)" = "$before" ] || fail "off: HEAD moved under HOV_UPDATE=off"
git -C "$C" pull -q --ff-only
sy HOV_UPDATE=off --sync --no-pull
[ "$RC" = 0 ] || { echo "$OUT"; fail "no-pull: exit $RC"; }
grep -q 'successor-hook.js' "$H/.claude/settings.json" || fail "no-pull: the registration did not merge after a hand pull"
grep -q '^sync: current: .*merged 1 change' <<<"$OUT" || { echo "$OUT"; fail "no-pull: wrong result line"; }
ok "HOV_UPDATE=off and --no-pull: no pull, but the hand-pulled template still merges"

# ---- 10. option conflicts ---------------------------------------------------------------------
world conflicts
for combo in "--sync --check" "--sync --update" "--sync --adopt" "--sync --yes" "--no-pull"; do
  # shellcheck disable=SC2086
  sy $combo
  [ "$RC" = 2 ] || { echo "$OUT"; fail "conflicts: '$combo' exits $RC, wanted 2"; }
done
ok "option conflicts: --sync with --check/--update/--adopt/--yes, and --no-pull alone, exit 2"

# ---- 11. links: a file of the user's own stays, a dangling link is repointed ------------------
world links
mine=
dangling=
while IFS= read -r -d '' l; do
  case $l in "$H/.claude/hooks"|*/hooks/*) continue ;; esac
  if [ -z "$mine" ]; then mine=$l; elif [ -z "$dangling" ]; then dangling=$l; break; fi
done < <(find "$H/.claude" -maxdepth 2 -type l -lname "$C/*" -print0)
[ -n "$mine" ] && [ -n "$dangling" ] || fail "links: setup linked fewer than two paths"
target=$(readlink "$dangling")
rm -f "$mine"; printf 'my own file\n' > "$mine"
rm -f "$dangling"; ln -s "$S/nowhere" "$dangling"
ls "$H/.hov-stack-backups" > "$S/backups-before" 2>/dev/null || :
sy --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "links: exit $RC"; }
[ "$(cat "$mine")" = "my own file" ] && [ ! -L "$mine" ] || fail "links: the user's own file at $mine was touched"
grep -q "left alone, not hov-stack's: .*$(basename "$mine")" <<<"$OUT" || { echo "$OUT"; fail "links: the left-alone path is not named"; }
grep -q 'path(s) left alone' <<<"$OUT" || fail "links: the result does not count the left-alone path"
[ "$(readlink "$dangling")" = "$target" ] || fail "links: the dangling link was not pointed at ours"
ls "$H/.hov-stack-backups" > "$S/backups-after" 2>/dev/null || :
cmp -s "$S/backups-before" "$S/backups-after" || fail "links: a sync backed something up under ~/.hov-stack-backups"
ok "links: a regular file at a link destination is left alone and counted, a dangling link is repointed, nothing is backed up"

# ---- 12. the owner route (sync.sh keeps the record) -------------------------------------------
world owner stub-sync
printf '{}\n' > "$H/.claude/.hov-stack/settings-base.json"
roles=$S/hosts.tsv
printf '%s\tworkstation\n' "$(hostname -s)" > "$roles"
advance README.md "an upstream line"
before=$(head_of)
sy DOTFILES_ROLE_FILE="$roles" --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "owner: exit $RC"; }
grep -q '^sync: moved: .*merged 2 change(s) into settings.json' <<<"$OUT" || { echo "$OUT"; fail "owner: wrong result: $OUT"; }
[ "$(head_of)" != "$before" ] || fail "owner: HEAD did not move"
calls=$(cat "$H/sync-calls")
[ "$(grep -c -- '--plan --quiet' <<<"$calls")" -ge 1 ] || fail "owner: the plan did not run before the move"
grep -q -- "^apply-settings --quiet|$H/.claude\$" <<<"$calls" || { echo "$calls"; fail "owner: the apply did not run after the move"; }
grep -q -- "^role refresh|$H/.claude\$" <<<"$calls" || fail 'owner: sync did not refresh role units'
sy DOTFILES_ROLE_FILE="$roles" SYNC_ROLE_RC=1 SYNC_ROLE_STATUS="refresh failed fixture" --sync --no-pull
[ "$RC" = 0 ] && grep -q '^sync: warning: .*refresh failed fixture' <<<"$OUT" || { echo "$OUT"; fail 'owner: role refresh failure is not a warning'; }
ok 'owner sync calls role refresh and reports its failure as a warning'
# A refused plan stops the move.
advance README.md "another upstream line"
before=$(head_of)
rm -f "$H/sync-calls"
sy DOTFILES_ROLE_FILE="$roles" SYNC_PLAN_RC=3 --sync
[ "$RC" = 1 ] || { echo "$OUT"; fail "owner: a refused plan exits $RC, wanted 1"; }
grep -q '^sync: blocked: .*apply-settings --plan exits 3' <<<"$OUT" || { echo "$OUT"; fail "owner: the refusal does not say why"; }
[ "$(head_of)" = "$before" ] || fail "owner: the checkout moved past a refused plan"
grep -q -- '--plan' "$H/sync-calls" && ! grep -q -- '^apply-settings --quiet' "$H/sync-calls" || fail "owner: the apply ran past a refused plan"
# A skipped apply (sync.sh's own lock) is reported as failed.
sy DOTFILES_ROLE_FILE="$roles" SYNC_STATUS="skipped (another apply is running)" --sync
[ "$RC" = 1 ] && grep -q '^sync: failed: .*skipped (another apply' <<<"$OUT" || { echo "$OUT"; fail "owner: a skipped apply is not a failure"; }
# A held-back merge on the owner route is a warning (exit 0), not a quiet success.
sy DOTFILES_ROLE_FILE="$roles" SYNC_STATUS="applied 1; 1 conflict(s), see sync.sh check" --sync
[ "$RC" = 0 ] && grep -q '^sync: warning: .*the merge left something for you: applied 1; 1 conflict(s)' <<<"$OUT" || { echo "$OUT"; fail "owner: a conflict is not a warning"; }
sy DOTFILES_ROLE_FILE="$roles" SYNC_STATUS="applied 1" --sync
grep -q '^sync: current: ' <<<"$OUT" || { echo "$OUT"; fail "owner: a clean apply is not current"; }
# No role on this host: sync.sh's merge does not run here, so neither does setup's.
: > "$S/empty.tsv"
advance README.md "a third upstream line"
before=$(head_of)
sy DOTFILES_ROLE_FILE="$S/empty.tsv" --sync
[ "$RC" = 1 ] || { echo "$OUT"; fail "owner: no role exits $RC, wanted 1"; }
grep -q '^sync: blocked: .*no workstation or satellite role' <<<"$OUT" || { echo "$OUT"; fail "owner: no-role refusal missing"; }
[ "$(head_of)" = "$before" ] || fail "owner: no role, and the checkout moved"
ok "owner route: the role is read, the plan runs before the move (a refusal stops it), the apply after it; no role is blocked"

# ---- 13. refusals that need git state: one installed world, put back after each case ----------
world refusals
base=$(head_of)
restore() {  # restore: main at $base with its upstream, origin url as it was
  git -C "$C" checkout -q --detach 2>/dev/null || :
  git -C "$C" branch -q -f main "$base"
  git -C "$C" checkout -q main
  git -C "$C" branch -q --set-upstream-to=origin/main main
  git -C "$C" remote set-url origin "$S/origin.git"
  git -C "$C" config --unset core.sshCommand 2>/dev/null || :
}
expect_refusal() {  # expect_refusal <label> <state> <pattern>
  [ "$RC" = 1 ] || { echo "$OUT"; fail "$1: exit $RC, wanted 1"; }
  grep -q "^sync: $2: .*$3" <<<"$OUT" || { echo "$OUT"; fail "$1: wrong line (wanted $2: $3)"; }
  [ "$(result_state)" = "$2" ] || fail "$1: result file says $(result_state)"
  [ "$(head_of)" = "$4" ] || fail "$1: HEAD moved"
  no_lock "$1"
}
advance README.md "an upstream line"
# detached HEAD
git -C "$C" checkout -q --detach
before=$(head_of)
sy --sync
expect_refusal "detached" blocked 'HEAD is detached' "$before"
restore
# no upstream
git -C "$C" branch -q --unset-upstream main
before=$(head_of)
sy --sync
expect_refusal "no upstream" blocked 'has no upstream branch' "$before"
restore
# diverged: a commit of the user's own, and upstream moved
printf 'mine\n' > "$C/mine.txt"
git -C "$C" add mine.txt
gitc -C "$C" commit -q -m mine
before=$(head_of)
sy --sync
expect_refusal "diverged" blocked 'cannot fast-forward' "$before"
restore
# fetch failure: the credential in the origin URL stays out of everything
git -C "$C" remote set-url origin 'https://user:s3cr3t-token@127.0.0.1:9/x.git'
before=$(head_of)
sy --sync
expect_refusal "fetch failure" failed 'could not fetch' "$before"
if grep -q 's3cr3t-token' <<<"$OUT"; then fail "fetch failure: the URL's credential reached the output"; fi
if grep -q 's3cr3t-token' "$H/.claude/.hov-stack/sync-result"; then fail "fetch failure: the URL's credential reached the result file"; fi
restore
ok "refusals: a detached HEAD, a branch with no upstream and a diverged branch are blocked, a failed fetch is failed, HEAD unmoved each time and no URL credential shown"

# fetch cap: a fetch that hangs ends at HOV_SYNC_FETCH_TIMEOUT, with and without a `timeout` command
# The fake transports sleep through a link in this world, so the checks for a leftover match
# this run's processes only, not a sleep anywhere else on the host.
mkdir -p "$S/bin"
ln -s "$(command -v sleep)" "$S/bin/sleep"
printf '#!/bin/sh\nexec "%s/bin/sleep" 33\n' "$S" > "$S/hang-ssh"
chmod +x "$S/hang-ssh"
FARM=$WORK/farm
mkdir -p "$FARM"
for f in "$WORK/bin"/* /usr/bin/* /bin/*; do
  name=${f##*/}
  [ "$name" != timeout ] || continue
  [ -e "$FARM/$name" ] || [ -L "$FARM/$name" ] || ln -s "$f" "$FARM/$name"
done
[ ! -e "$FARM/timeout" ] || fail "fetch cap: the farm still has timeout"
git -C "$C" remote set-url origin 'ssh://hang.invalid/x.git'
git -C "$C" config core.sshCommand "$S/hang-ssh"
for variant in with-timeout without-timeout; do
  before=$(head_of)
  start=$(date +%s)
  if [ "$variant" = with-timeout ]; then sy HOV_SYNC_FETCH_TIMEOUT=2 --sync
  else sy PATH="$FARM" HOV_SYNC_FETCH_TIMEOUT=2 --sync
  fi
  elapsed=$(( $(date +%s) - start ))
  expect_refusal "fetch cap ($variant)" failed 'could not fetch' "$before"
  [ "$elapsed" -le 15 ] || fail "fetch cap ($variant): took $elapsed s for a 2 s cap"
  n=0; while pgrep -f "$S/bin/sleep" > /dev/null 2>&1 && [ "$n" -lt 30 ]; do sleep 0.1; n=$((n + 1)); done
  if pgrep -f "$S/bin/sleep" > /dev/null 2>&1; then fail "fetch cap ($variant): the hung fetch's child is still running"; fi
done
# A fetch whose group is stopped, as a hand run's terminal stops it when ssh reads it (SIGTTIN):
# the cap still ends it. The outer timeout keeps a regression from hanging the suite.
printf '#!/bin/sh\nkill -s TTIN 0\nexec "%s/bin/sleep" 34\n' "$S" > "$S/stop-ssh"
chmod +x "$S/stop-ssh"
git -C "$C" config core.sshCommand "$S/stop-ssh"
for variant in with-timeout without-timeout; do
  before=$(head_of)
  p=$BASE_PATH
  [ "$variant" = with-timeout ] || p=$FARM
  RC=0
  OUT=$(timeout 30 env -i HOME="$H" PATH="$p" TMPDIR="$WORK/tmp" LANG=C.UTF-8 HOV_SYNC_FETCH_TIMEOUT=2 \
    bash "$C/setup" --sync 2>&1 < /dev/null) || RC=$?
  if [ "$RC" = 124 ]; then
    pkill -KILL -f "$S/stop-ssh" 2>/dev/null || :
    pkill -KILL -f "$C fetch" 2>/dev/null || :
    fail "fetch cap, stopped ($variant): still waiting after 30 s for a 2 s cap"
  fi
  expect_refusal "fetch cap, stopped ($variant)" failed 'could not fetch' "$before"
  n=0
  while { pgrep -f "$S/stop-ssh" || pgrep -f "$S/bin/sleep"; } > /dev/null 2>&1 && [ "$n" -lt 30 ]; do sleep 0.1; n=$((n + 1)); done
  if { pgrep -f "$S/stop-ssh" || pgrep -f "$S/bin/sleep"; } > /dev/null 2>&1; then fail "fetch cap, stopped ($variant): the stopped transport is still there"; fi
done
# A run that is itself killed mid-fetch (wt-done's cap, a hand kill) ends its fetch: the fetch
# has a process group of its own, so nothing else would reach the hung transport.
git -C "$C" config core.sshCommand "$S/hang-ssh"
env -i HOME="$H" PATH="$BASE_PATH" TMPDIR="$WORK/tmp" LANG=C.UTF-8 HOV_SYNC_FETCH_TIMEOUT=60 \
  bash "$C/setup" --sync > "$S/killed.log" 2>&1 < /dev/null &
kpid=$!
n=0
until pgrep -f "$S/bin/sleep" > /dev/null 2>&1; do
  [ "$n" -lt 100 ] || { kill -KILL "$kpid" 2>/dev/null || :; fail "fetch cap, killed: the transport never started"; }
  sleep 0.1; n=$((n + 1))
done
kill -TERM "$kpid"
wait "$kpid" 2>/dev/null || :
n=0; while pgrep -f "$S/bin/sleep" > /dev/null 2>&1 && [ "$n" -lt 30 ]; do sleep 0.1; n=$((n + 1)); done
if pgrep -f "$S/bin/sleep" > /dev/null 2>&1; then
  pkill -KILL -f "$S/bin/sleep" 2>/dev/null || :
  fail "fetch cap, killed: the fetch outlived the run that started it"
fi
no_lock "fetch cap, killed"
restore
# The cap's value: 08 is eight seconds (not bad octal), and 0 is no cap, as for `timeout`.
for t in 08 0; do
  before=$(head_of)
  sy PATH="$FARM" HOV_SYNC_FETCH_TIMEOUT="$t" --sync
  [ "$RC" = 0 ] || { echo "$OUT"; fail "fetch cap $t: exit $RC, wanted 0"; }
  grep -q '^sync: moved: ' <<<"$OUT" || { echo "$OUT"; fail "fetch cap $t: wanted moved"; }
  [ "$(head_of)" != "$before" ] || fail "fetch cap $t: HEAD did not move"
  restore
done
ok "fetch cap: a hung fetch ends at HOV_SYNC_FETCH_TIMEOUT (2 s) as failed with HEAD unmoved, with and without a timeout command, stopped or not, nothing left running, and a killed run ends its fetch; 08 and 0 fetch"

# ---- 14. a merge that left something: warning, exit 0, the move still in the text --------------
world warning
before=$(head_of)
mkdir -p "$SEED/hooks/SessionStart"
node -e '
  const fs = require("fs");
  const p = process.argv[1];
  const s = JSON.parse(fs.readFileSync(p, "utf8"));
  s.hooks.SessionStart.push({ hooks: [{ type: "command", command: "\"$HOME/.claude/hooks/bin/node-hook\" \"$HOME/.claude/hooks/SessionStart/never-shipped.js\"", timeout: 5 }] });
  fs.writeFileSync(p, JSON.stringify(s, null, 2) + "\n");
' "$SEED/settings.json"
gitc -C "$SEED" commit -q -am "registers a hook it does not ship"
git -C "$SEED" push -q origin main
sy --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "warning: exit $RC, wanted 0"; }
grep -q '^sync: warning: hov-stack updated [0-9a-f]* -> [0-9a-f]* (1 commit(s)); .*hook(s) skipped' <<<"$OUT" || { echo "$OUT"; fail "warning: wrong line"; }
[ "$(result_state)" = warning ] || fail "warning: result file says $(result_state)"
[ "$(head_of)" = "$(head_of "$SEED")" ] || fail "warning: HEAD is not the successor"
# Planted negative: the same successor without the missing file is plain moved (a clean merge is not a warning).
world warningclean
advance_hook
sy --sync
grep -q '^sync: moved: ' <<<"$OUT" || { echo "$OUT"; fail "warning: a clean merge is not moved"; }
ok "warning: a merge that skipped a hook is warning (exit 0) and still names the move; a clean one is moved"

# ---- 15. a successor whose own merge fails: failed, and the move is in the text ---------------
world failmove
before=$(head_of)
printf 'process.exit(3);\n' > "$SEED/lib/settings-seed.js"
gitc -C "$SEED" commit -q -am "a seed renderer that fails"
git -C "$SEED" push -q origin main
sy --sync
[ "$RC" = 1 ] || { echo "$OUT"; fail "failmove: exit $RC, wanted 1"; }
grep -q '^sync: failed: hov-stack updated [0-9a-f]* -> [0-9a-f]* (1 commit(s)); hov-stack: settings.json was not merged' <<<"$OUT" || { echo "$OUT"; fail "failmove: wrong line"; }
[ "$(head_of)" = "$(head_of "$SEED")" ] || fail "failmove: the checkout is not at the successor"
[ "$(head_of)" != "$before" ] || fail "failmove: HEAD did not move"
no_lock failmove
ok "failed after a move: a successor whose merge fails leaves the checkout moved, and the failed result says so"

# ---- 16. two syncs racing for a stale lock both finish, none reports a lock it could not make -
world race
mkdir -p "$H/.claude/.hov-stack"
for round in 1 2 3 4 5; do
  # A pid that is certainly dead: a child that has already exited and been reaped.
  true & holder_pid=$!
  wait "$holder_pid" 2>/dev/null || :
  mkdir "$H/.claude/.hov-stack/sync.lock"
  echo "$holder_pid" > "$H/.claude/.hov-stack/sync.lock/pid"
  run_clean "$H" HOV_SYNC_LOCK_WAIT=30 bash "$C/setup" --sync > "$S/race1.out" 2>&1 < /dev/null & p1=$!
  run_clean "$H" HOV_SYNC_LOCK_WAIT=30 bash "$C/setup" --sync > "$S/race2.out" 2>&1 < /dev/null & p2=$!
  r1=0; r2=0
  wait "$p1" || r1=$?
  wait "$p2" || r2=$?
  holder_pid=
  [ "$r1" = 0 ] && [ "$r2" = 0 ] || { cat "$S/race1.out" "$S/race2.out"; fail "race round $round: exits $r1 and $r2"; }
  if grep -q 'could not make the lock' "$S/race1.out" "$S/race2.out"; then fail "race round $round: a run could not make the lock"; fi
  grep -q '^sync: current: ' "$S/race1.out" && grep -q '^sync: current: ' "$S/race2.out" || { cat "$S/race1.out" "$S/race2.out"; fail "race round $round: a run did not finish"; }
  no_lock race
done
ok "lock race: two syncs finding a dead holder's lock both finish (5 rounds), no lock left"

# ---- 17. the two lock races, made deterministic with stand-in mkdir and cat -------------------
# (a) mkdir of the lock fails once and leaves nothing behind: the owner released it in between.
#     The run retries instead of reporting a lock it could not make.
# (b) the pid file read for the stale judgement names a dead process, but by the time of the
#     reap a live run owns the lock: the reap must leave it alone.
world lockrace
real_mkdir=$(command -v mkdir) real_cat=$(command -v cat)
mkdir -p "$WORK/shim-mkdir" "$WORK/shim-cat"
cat > "$WORK/shim-mkdir/mkdir" <<EOF
#!/bin/sh
case "\$*" in *sync.lock) if [ ! -e "\$SHIM_DONE" ]; then : > "\$SHIM_DONE"; exit 1; fi ;; esac
exec $real_mkdir "\$@"
EOF
cat > "$WORK/shim-cat/cat" <<EOF
#!/bin/sh
case "\$*" in *sync.lock/pid) if [ ! -e "\$SHIM_DONE" ]; then : > "\$SHIM_DONE"; echo "\$SHIM_DEAD"; exit 0; fi ;; esac
exec $real_cat "\$@"
EOF
chmod +x "$WORK/shim-mkdir/mkdir" "$WORK/shim-cat/cat"
sy PATH="$WORK/shim-mkdir:$BASE_PATH" SHIM_DONE="$WORK/shim-a.done" HOV_SYNC_LOCK_WAIT=0 --sync
[ "$RC" = 0 ] && grep -q '^sync: current: ' <<<"$OUT" || { echo "$OUT"; fail "lockrace (a): a lock that vanished between mkdir and the check was not retried"; }
[ -e "$WORK/shim-a.done" ] || fail "lockrace (a): the stand-in mkdir never ran, so nothing was tested"
no_lock lockrace
true & dead_pid=$!; wait "$dead_pid" 2>/dev/null || :
mkdir -p "$H/.claude/.hov-stack"
sleep 600 & holder_pid=$!
lock=$H/.claude/.hov-stack/sync.lock
mkdir "$lock"; echo "$holder_pid" > "$lock/pid"
sy PATH="$WORK/shim-cat:$BASE_PATH" SHIM_DONE="$WORK/shim-b.done" SHIM_DEAD="$dead_pid" HOV_SYNC_LOCK_WAIT=0 --sync
[ -e "$WORK/shim-b.done" ] || fail "lockrace (b): the stand-in cat never ran, so nothing was tested"
grep -q "^sync: skipped (another sync is running, pid $holder_pid)" <<<"$OUT" || { echo "$OUT"; fail "lockrace (b): the run did not leave a live owner's lock alone"; }
[ -d "$lock" ] && [ "$($real_cat "$lock/pid")" = "$holder_pid" ] || fail "lockrace (b): the live owner's lock was reaped"
kill "$holder_pid" 2>/dev/null || :; wait "$holder_pid" 2>/dev/null || :; holder_pid=
ok "lock races: a lock gone between mkdir and the check is retried, and a stale judgement is re-checked so a live owner's lock is not reaped"

# ---- 18. a reap acting on an old judgement must not remove the lock another run took since ----
# Run B judges a dead owner's lock stale and pauses where it is about to reap: a stand-in cat
# sleeps 2 s on B's second read of the pid file before answering with what it read. Run A starts
# during the pause, finds the same dead lock and takes it. Without the reap claim B then removes
# the lock A holds and both are inside at once. A stand-in git logs start and end around each
# fetch, which runs inside the lock, so the two fetches must come one after the other.
world reap
real_git=$(readlink -f "$(command -v git)")
mkdir -p "$WORK/shim-reap-cat" "$WORK/shim-reap-git"
cat > "$WORK/shim-reap-cat/cat" <<EOF
#!/bin/sh
case "\$*" in *sync.lock/pid)
  n=\$(( \$($real_cat "\$SHIM_COUNT" 2>/dev/null || echo 0) + 1 ))
  echo "\$n" > "\$SHIM_COUNT"
  if [ "\$n" = 2 ]; then
    rc=0; out=\$($real_cat "\$@" 2>/dev/null) || rc=\$?
    : > "\$SHIM_PAUSED"
    sleep 2
    [ "\$rc" != 0 ] || printf '%s\n' "\$out"
    exit "\$rc"
  fi ;;
esac
exec $real_cat "\$@"
EOF
cat > "$WORK/shim-reap-git/git" <<EOF
#!/bin/sh
case " \$* " in *" fetch "*)
  echo start >> "\$FETCH_LOG"
  sleep 4
  rc=0; $real_git "\$@" || rc=\$?
  echo end >> "\$FETCH_LOG"
  exit "\$rc" ;;
esac
exec $real_git "\$@"
EOF
chmod +x "$WORK/shim-reap-cat/cat" "$WORK/shim-reap-git/git"
mkdir -p "$H/.claude/.hov-stack"
true & dead_pid=$!; wait "$dead_pid" 2>/dev/null || :
lock=$H/.claude/.hov-stack/sync.lock
mkdir "$lock"; echo "$dead_pid" > "$lock/pid"
: > "$S/fetch.log"
run_clean "$H" PATH="$WORK/shim-reap-cat:$WORK/shim-reap-git:$BASE_PATH" SHIM_COUNT="$S/cat.count" \
  SHIM_PAUSED="$S/paused" FETCH_LOG="$S/fetch.log" HOV_SYNC_LOCK_WAIT=30 \
  bash "$C/setup" --sync > "$S/reap-b.out" 2>&1 < /dev/null & pb=$!
n=0; while [ ! -e "$S/paused" ] && [ "$n" -lt 100 ]; do sleep 0.1; n=$((n + 1)); done
[ -e "$S/paused" ] || { kill "$pb" 2>/dev/null || :; fail "reap: run B never reached its second read of the pid, so nothing was tested"; }
run_clean "$H" PATH="$WORK/shim-reap-git:$BASE_PATH" FETCH_LOG="$S/fetch.log" HOV_SYNC_LOCK_WAIT=30 \
  bash "$C/setup" --sync > "$S/reap-a.out" 2>&1 < /dev/null & pa=$!
ra=0; rb=0
wait "$pa" || ra=$?
wait "$pb" || rb=$?
[ "$ra" = 0 ] && [ "$rb" = 0 ] || { cat "$S/reap-a.out" "$S/reap-b.out"; fail "reap: exits $ra (A) and $rb (B)"; }
grep -q '^sync: current: ' "$S/reap-a.out" && grep -q '^sync: current: ' "$S/reap-b.out" || { cat "$S/reap-a.out" "$S/reap-b.out"; fail "reap: a run did not finish"; }
[ "$(tr '\n' ' ' < "$S/fetch.log")" = "start end start end " ] || { cat "$S/fetch.log"; fail "reap: the two runs were inside the lock at once (fetch log: $(tr '\n' ' ' < "$S/fetch.log"))"; }
no_lock reap
[ ! -e "$H/.claude/.hov-stack/sync.lock.reap" ] || fail "reap: the reap claim was left behind"
# An orphaned claim (a reaper that died holding it) older than a minute is cleared, and the dead
# owner's lock is then taken.
mkdir "$lock"; echo "$dead_pid" > "$lock/pid"
mkdir "$H/.claude/.hov-stack/sync.lock.reap"
touch -d '5 minutes ago' "$H/.claude/.hov-stack/sync.lock.reap"
sy HOV_SYNC_LOCK_WAIT=0 --sync
[ "$RC" = 0 ] && grep -q '^sync: current: ' <<<"$OUT" || { echo "$OUT"; fail "reap: an orphaned claim kept the dead owner's lock from being taken"; }
no_lock reap
[ ! -e "$H/.claude/.hov-stack/sync.lock.reap" ] || fail "reap: the orphaned claim was not cleared"
ok "reap claim: a run acting on an old stale judgement leaves the lock another run took since (the two never overlap), and an orphaned claim is cleared"

# ---- 19. the repository-route gate: --sync refuses what launchpad-freshen.sh refuses ----------
# A stub resolver stands in for the host's route registration. Each refusal leaves HEAD and the
# remote-tracking ref where they were (the gate runs before the fetch), exits 1 and says why in
# freshen's words; --no-pull never consults it; observe mode lets the move through.
world routegate
advance README.md "an upstream line"
gate_stub() { printf 'import json, sys\n%s\n' "$2" > "$S/route-$1.py"; }
gate_stub enforce 'print(json.dumps({"classification": "noncanonical-independent-clone", "mode": "enforce", "route": "r1", "canonical_path": "/srv/canonical"}))'
gate_stub unregistered 'print(json.dumps({"classification": "unregistered", "mode": "warn", "route": "r1"}))'
gate_stub missing 'print(json.dumps({"classification": "canonical-sibling", "mode": "observe", "route": "r1", "canonical_missing": True}))'
gate_stub unverified 'print(json.dumps({"classification": "unverified", "verified": False}))'
gate_stub broken 'sys.exit(3)'
gate_stub garbage 'print("not json")'
gate_stub observe 'print(json.dumps({"classification": "noncanonical-independent-clone", "mode": "observe", "route": "r1", "canonical_path": "/srv/canonical"}))'
before=$(head_of)
tracking=$(git -C "$C" rev-parse origin/main)
for gate_case in \
  'enforce|noncanonical-independent-clone for enrolled route; skipped mutation (canonical: /srv/canonical)' \
  'unregistered|enrolled route r1 has no authority registered on this host' \
  'missing|canonical launchpad is absent' \
  'unverified|repo route unverified; skipped before mutation' \
  'broken|repo-route resolver failed; skipped before mutation' \
  'garbage|repo-route resolver returned invalid JSON'; do
  gate_name=${gate_case%%|*} gate_want=${gate_case#*|}
  sy REPO_ROUTE_RESOLVER="$S/route-$gate_name.py" --sync
  expect_refusal "route gate ($gate_name)" blocked 'the repository-route gate refuses to fetch into or move ' "$before"
  grep -Fq "$gate_want" <<<"$OUT" || { echo "$OUT"; fail "route gate ($gate_name): the reason is not freshen's ($gate_want)"; }
  [ "$(git -C "$C" rev-parse origin/main)" = "$tracking" ] || fail "route gate ($gate_name): the fetch ran before the gate"
done
# The same stub refuses freshen too, with the same reason.
FOUT=$(env -i HOME="$H" PATH="$BASE_PATH" LANG=C.UTF-8 REPO_ROUTE_RESOLVER="$S/route-enforce.py" \
  FRESHEN_FETCH_TIMEOUT=1 bash "$C/scripts/launchpad-freshen.sh" --repo "$C" 2>&1 < /dev/null) || :
grep -Fq "WARN launchpad clone: noncanonical-independent-clone for enrolled route; skipped mutation (canonical: /srv/canonical)" <<<"$FOUT" \
  || { echo "$FOUT"; fail "route gate: freshen does not refuse with the same words"; }
# --no-pull merges without consulting the gate (nothing is fetched or moved).
sy REPO_ROUTE_RESOLVER="$S/route-enforce.py" --sync --no-pull
[ "$RC" = 0 ] && grep -q '^sync: current: ' <<<"$OUT" || { echo "$OUT"; fail "route gate: --no-pull was refused"; }
[ "$(head_of)" = "$before" ] || fail "route gate: --no-pull moved HEAD"
# The resolver needs python3 3.9 or later (3.8 fails on its first `dict | dict`). With no python3
# on PATH, or one that fails the version probe, --sync and freshen both refuse and say why. The
# stand-in for an old python3 fails only the probe and runs everything else, so without the probe
# the real resolver would let this clone move.
NOPY=$WORK/farm-nopy
mkdir -p "$NOPY"
for f in "$WORK/bin"/* /usr/bin/* /bin/*; do
  name=${f##*/}
  case $name in python3*) continue ;; esac
  [ -e "$NOPY/$name" ] || [ -L "$NOPY/$name" ] || ln -s "$f" "$NOPY/$name"
done
[ ! -e "$NOPY/python3" ] || fail "route gate: the no-python3 farm still has python3"
real_py=$(PATH=$BASE_PATH command -v python3)
mkdir -p "$S/oldpy"
printf '#!/bin/sh\ncase "$*" in *version_info*) exit 1 ;; esac\nexec "%s" "$@"\n' "$real_py" > "$S/oldpy/python3"
chmod +x "$S/oldpy/python3"
for py_case in \
  "$NOPY|python3 is not on PATH, and the repo-route resolver needs 3.9 or later" \
  "$S/oldpy:$BASE_PATH|python3 here is older than 3.9 or does not run"; do
  py_path=${py_case%%|*} py_want=${py_case#*|}
  sy PATH="$py_path" --sync
  expect_refusal "route gate ($py_want)" blocked 'the repository-route gate refuses to fetch into or move ' "$before"
  grep -Fq "$py_want" <<<"$OUT" || { echo "$OUT"; fail "route gate: the reason is not '$py_want'"; }
  [ "$(git -C "$C" rev-parse origin/main)" = "$tracking" ] || fail "route gate ($py_want): the fetch ran before the gate"
  FOUT=$(env -i HOME="$H" PATH="$py_path" LANG=C.UTF-8 FRESHEN_FETCH_TIMEOUT=1 \
    bash "$C/scripts/launchpad-freshen.sh" --repo "$C" 2>&1 < /dev/null) || :
  grep -Fq "WARN launchpad clone: $py_want" <<<"$FOUT" || { echo "$FOUT"; fail "route gate: freshen does not refuse with '$py_want'"; }
done
# Planted negative: observe mode is not a refusal.
sy REPO_ROUTE_RESOLVER="$S/route-observe.py" --sync
[ "$RC" = 0 ] && grep -q '^sync: moved: ' <<<"$OUT" || { echo "$OUT"; fail "route gate: observe mode blocked the move"; }
[ "$(head_of)" = "$(head_of "$SEED")" ] || fail "route gate: observe mode did not move HEAD"
no_lock routegate
ok "route gate: enforce/warn refusals, an absent canonical, an unverified route, a failing or garbled resolver and no python3 3.9 block --sync before the fetch (exit 1, freshen's reason, which freshen prints too); --no-pull is not gated; observe moves"

# ---- rules: the sync refreshes Claude's tool instructions -----------------------------------
# A stale generated rules file (the header instructions.mjs writes, then a line no source has)
# stands for an instructions/*.md change that merged after the last full ./setup. The tools
# are stand-ins in their own folder (gh's line is the one written), and the generator's own
# fallback folders are switched off, so what this host has installed changes nothing.
world rules
RULES=$H/.claude/rules/hov-stack-tools.md
GEN=$C/plugins/hov-stack/skills/hov-setup/scripts/instructions.mjs
GH_LINE=$(cat "$C/plugins/hov-stack/skills/hov-setup/instructions/gh.md")
HDR='<!-- Generated by hov-stack: ./setup, ./setup --update and /hov-setup regenerate this file. Edits are lost. Lines come from plugins/hov-stack/skills/hov-setup/instructions/<offer>.md. -->'
mkdir -p "$H/.claude/rules" "$S/claude-ok" "$S/claude-bad" "$S/tools" "$S/off"
printf '#!/bin/sh\necho "[]"\n' > "$S/claude-ok/claude"
printf '#!/bin/sh\necho "plugin list failed" >&2\nexit 1\n' > "$S/claude-bad/claude"
printf '#!/bin/sh\nexit 0\n' > "$S/tools/gh"
printf '#!/bin/sh\nexit 0\n' > "$S/off/ast-grep"
chmod +x "$S/claude-ok/claude" "$S/claude-bad/claude" "$S/tools/gh" "$S/off/ast-grep"
# The data commands' line needs the links ./setup made in this home's ~/.local/bin on PATH.
RPATH=$S/claude-ok:$S/tools:$H/.local/bin:$BASE_PATH
printf '%s\n\n- a stale line from before the merge\n' "$HDR" > "$RULES"
# No claude on PATH: the step does not run and the file stays as it was.
sy HOV_SETUP_EXTRA_BIN_DIRS= --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "rules: no claude: exit $RC"; }
grep -q 'stale line' "$RULES" || fail "rules: no claude: the file changed"
if grep -q 'tool instructions' <<<"$OUT"; then echo "$OUT"; fail "rules: no claude: the step ran"; fi
# claude on PATH: the file is regenerated, the result says so and stays current.
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "rules: exit $RC"; }
[ "$(result_state)" = current ] || { echo "$OUT"; fail "rules: result file says $(result_state)"; }
grep -Fq 'tool instructions updated' <<<"$OUT" || { echo "$OUT"; fail "rules: the sync did not say it refreshed the file"; }
if grep -qs 'stale line' "$RULES"; then fail "rules: the stale line survived the sync"; fi
grep -Fqx -- "$GH_LINE" "$RULES" || { cat "$RULES"; fail "rules: gh's line is not in the synced file"; }
run_clean "$H" PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= node "$GEN" --config-dir "$H/.claude" --check > /dev/null \
  || fail "rules: the generator does not call the synced file current"
# Nothing changed since: nothing to say.
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync
if grep -q 'tool instructions' <<<"$OUT"; then echo "$OUT"; fail "rules: an unchanged file was reported"; fi
# --no-pull is settings-apply's foreground sync (a 15 s hook budget): it leaves the file alone.
printf '%s\n\n- a stale line\n' "$HDR" > "$RULES"
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync --no-pull
[ "$RC" = 0 ] || { echo "$OUT"; fail "rules: --no-pull is rc $RC"; }
if grep -q 'tool instructions' <<<"$OUT"; then echo "$OUT"; fail "rules: --no-pull ran the rules step"; fi
grep -Fqx -- '- a stale line' "$RULES" || { cat "$RULES"; fail "rules: --no-pull changed the file"; }
# An installed tool this PATH misses (a terminal's PATH that last wrote the file may have it)
# keeps the line the file has for it, while a merged line for gh still lands; then quiet.
AST_LINE=$(cat "$C/plugins/hov-stack/skills/hov-setup/instructions/ast-grep.md")
printf '%s\n\n- an old gh line\n%s\n' "$HDR" "$AST_LINE" > "$RULES"
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS="$S/off" --sync
[ "$RC" = 0 ] && [ "$(result_state)" = current ] || { echo "$OUT"; fail "rules: a tool off PATH is rc $RC, $(result_state)"; }
grep -Fq 'tool instructions updated' <<<"$OUT" || { echo "$OUT"; fail "rules: a tool off PATH did not update the file"; }
grep -Fqx -- "$AST_LINE" "$RULES" || { cat "$RULES"; fail "rules: a tool off PATH lost its line"; }
grep -Fqx -- "$GH_LINE" "$RULES" || { cat "$RULES"; fail "rules: gh's line did not land beside a tool off PATH"; }
if grep -Fq -- '- an old gh line' "$RULES"; then fail "rules: the old line stayed"; fi
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS="$S/off" --sync
if grep -q 'tool instructions' <<<"$OUT"; then echo "$OUT"; fail "rules: a current file with a tool off PATH was reported"; fi
# A tool off PATH whose line the file lacks is never added: a plain run (./setup's) leaves it
# out, and the next --sync agrees.
run_clean "$H" PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS="$S/off" node "$GEN" --config-dir "$H/.claude" > /dev/null \
  || fail "rules: the plain generator run failed"
if grep -Fqx -- "$AST_LINE" "$RULES"; then fail "rules: the plain run kept a tool off PATH"; fi
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS="$S/off" --sync
if grep -q 'tool instructions' <<<"$OUT"; then echo "$OUT"; fail "rules: a file without the off-PATH tool was reported"; fi
if grep -Fqx -- "$AST_LINE" "$RULES"; then fail "rules: --sync added a tool off PATH"; fi
# A rules file the user wrote, or a symlink there, is theirs: left alone, and quiet at every sync.
printf -- '- my own rules\n' > "$RULES"
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync
[ "$RC" = 0 ] && [ "$(result_state)" = current ] || { echo "$OUT"; fail "rules: the user's own file is rc $RC, $(result_state)"; }
if grep -q 'tool instructions' <<<"$OUT"; then echo "$OUT"; fail "rules: the user's own file was reported"; fi
[ "$(cat "$RULES")" = '- my own rules' ] || fail "rules: the user's own file changed"
mv "$RULES" "$S/own-rules.md" && ln -s "$S/own-rules.md" "$RULES"
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync
[ "$RC" = 0 ] && [ "$(result_state)" = current ] || { echo "$OUT"; fail "rules: a symlinked file is rc $RC, $(result_state)"; }
if grep -q 'tool instructions' <<<"$OUT"; then echo "$OUT"; fail "rules: a symlinked file was reported"; fi
[ -L "$RULES" ] && [ "$(cat "$S/own-rules.md")" = '- my own rules' ] || fail "rules: the symlinked file changed"
rm -f "$RULES"
# The case this is for: a merge changes gh's instruction line, and the sync that pulls it in
# writes the new line, so the next session reads it.
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync
grep -Fqx -- "$GH_LINE" "$RULES" || { cat "$RULES"; fail "rules: the file was not written back"; }
advance plugins/hov-stack/skills/hov-setup/instructions/gh.md '- gh line added by a merged change.'
sy PATH="$RPATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync
[ "$RC" = 0 ] && [ "$(result_state)" = moved ] || { echo "$OUT"; fail "rules: the merge is rc $RC, $(result_state)"; }
grep -Fqx -- '- gh line added by a merged change.' "$RULES" || { cat "$RULES"; fail "rules: the merged line did not reach the file"; }
grep -Fq 'tool instructions updated' <<<"$OUT" || { echo "$OUT"; fail "rules: the merge's sync did not name the update"; }
# claude cannot list the plugins: a warning, the sync still exits 0, and the file is untouched.
printf '%s\n\n- a stale line again\n' "$HDR" > "$RULES"
sum=$(cksum < "$RULES")
sy PATH="$S/claude-bad:$S/tools:$H/.local/bin:$BASE_PATH" HOV_SETUP_EXTRA_BIN_DIRS= --sync
[ "$RC" = 0 ] || { echo "$OUT"; fail "rules: a failed read failed the sync (exit $RC)"; }
[ "$(result_state)" = warning ] || { echo "$OUT"; fail "rules: a failed read is $(result_state), not a warning"; }
grep -Fq 'tool instructions not refreshed' <<<"$OUT" || { echo "$OUT"; fail "rules: the warning does not say what failed"; }
[ "$(cksum < "$RULES")" = "$sum" ] || fail "rules: a failed read changed the file"
no_lock rules
ok "rules: --sync rewrites a stale rules/hov-stack-tools.md when claude is on PATH and says so once, and a merged instruction line reaches it; it changes nothing without claude, keeps (never adds) a tool off PATH, skips --no-pull, is quiet over the user's own file or a symlink, and a failed plugin read is a warning that changes nothing"

# ---- 21. hov-guard's programs follow the checkout ----------------------------------------------
# They are compiled, so a moved checkout ran the old ones until something else rebuilt them: a
# merged guard fix could sit unused for hours. A stand-in go keeps the version that the card
# names and copies its main.go to its output, so an installed program says which version it came
# from. $S/go-fault says how it goes wrong.
world guard
kept_guard() {  # kept_guard <version>: what go has of it
  mkdir -p "$S/kept/$1/cmd/hov-rm" "$S/kept/$1/cmd/hov-git" "$S/kept/$1/cmd/hov-guard"
  echo "// hov-guard $1" | tee "$S/kept/$1/cmd/hov-rm/main.go" "$S/kept/$1/cmd/hov-git/main.go" > "$S/kept/$1/cmd/hov-guard/main.go"
  printf 'var cloudTools = map[string]bool{\n\t"hcloud": true,\n}\n' > "$S/kept/$1/cmd/hov-guard/cloud.go"
}
kept_guard 1.0.0 && kept_guard 1.0.1
cat > "$S/go" <<EOF
#!/bin/sh
echo go >> "$S/go-calls"
if [ "\$1" = mod ]; then printf '{"Dir": "%s"}\n' "$S/kept/\${4##*@v}"; exit; fi
while [ \$# -gt 0 ]; do [ "\$1" != -o ] || { out=\$2; shift; }; pkg=\$1; shift; done
case "\$(cat "$S/go-fault" 2>/dev/null):\$pkg" in
  all:*) echo "go: fetching https://proxy.example/secret" >&2; exit 1 ;;
  git:./cmd/hov-git) exit 1 ;;
  hang:*) sleep 600 ;;
esac
cat "\$pkg/main.go" > "\$out"
EOF
chmod +x "$S/go"
LIB=$H/.local/lib/hov-guard
advance_guard() {  # advance_guard <version>: the card on main names it
  mkdir -p "$SEED/.claude-plugin"
  printf '{"plugins":[{"name":"hov-guard","source":{"url":"https://github.com/StartupBros-com/hov-guard.git"},"metadata":{"version":"%s"}}]}\n' "$1" > "$SEED/.claude-plugin/marketplace.json"
  gitc -C "$SEED" add .claude-plugin/marketplace.json
  gitc -C "$SEED" commit -q -m "card $1"
  git -C "$SEED" push -q origin main
}
advance_guard 1.0.0
sy GO="$S/go" --sync
[ "$RC" = 0 ] && [ ! -e "$S/go-calls" ] && [ ! -e "$LIB" ] || { echo "$OUT"; fail "guard: built on a host that does not use it"; }
mkdir -p "$LIB/bin" && printf 'an older rm\n' > "$LIB/bin/rm" && chmod +x "$LIB/bin/rm"
sy GO="$S/go" --sync --no-pull
[ ! -e "$S/go-calls" ] || { echo "$OUT"; fail "guard: --no-pull, which a session start waits for, built"; }
sy GO="$S/go" --sync
[ "$(result_state)" = current ] && grep -Fq 'hov-guard rebuilt' <<<"$OUT" || { echo "$OUT"; fail "guard: stale programs were not rebuilt"; }
grep -Fq 'hov-guard 1.0.0' "$LIB/decide" || fail "guard: the installed check is not the version on the card"
sy GO="$S/go" --sync
if grep -Fq hov-guard <<<"$OUT"; then echo "$OUT"; fail "guard: spoke with nothing changed"; fi
printf 'one from another build\n' > "$LIB/decide"
sy GO="$S/go" --sync
grep -Fq 'hov-guard 1.0.0' "$LIB/decide" || { echo "$OUT"; fail "guard: a program something else replaced was called current"; }
advance_guard 1.0.1
for fault in all git hang; do
  echo "$fault" > "$S/go-fault"
  sy GO="$S/go" HOV_SYNC_BUILD_TIMEOUT=2 --sync
  [ "$RC" = 0 ] && [ "$(result_state)" = warning ] || { echo "$OUT"; fail "guard: a failed build ($fault) is rc $RC, $(result_state)"; }
  grep -Fq 'hov-guard was not rebuilt whole' <<<"$OUT" || { echo "$OUT"; fail "guard: a failed build ($fault) was not said"; }
  case $fault in
    git) grep -Fq 'the git stand-in did not build' <<<"$OUT" || { echo "$OUT"; fail "guard: the part that failed was not named"; } ;;
    *) if grep -Fq proxy.example <<<"$OUT"; then echo "$OUT"; fail "guard: go's text is in the result"; fi ;;
  esac
  [ "$(head_of)" = "$(head_of "$SEED")" ] || fail "guard: a failed build ($fault) stopped the move"
  no_lock "guard, $fault"
  [ -z "$(find "$H/.claude/.hov-stack" -name '.hov-guard.*')" ] || fail "guard: a log was left behind ($fault)"
done
rm -f "$S/go-fault"
sy GO="$S/go" --sync
[ "$(result_state)" = current ] || { echo "$OUT"; fail "guard: the next sync is $(result_state)"; }
grep -Fq 'hov-guard 1.0.1' "$LIB/decide" || { echo "$OUT"; fail "guard: the next sync did not try the build again"; }
no_lock guard
ok "guard: --sync rebuilds hov-guard's programs where they are installed, also one that something else replaced; a build that fails, in part or by hanging, is a warning that names the part, and is tried again; never under --no-pull"

# ---- no detached sync outlived the run --------------------------------------------------------
if pgrep -f "$WORK/.*/setup --sync" > /dev/null 2>&1; then
  fail "a setup --sync from this suite is still running"
fi
ok "no sync process left running"

echo "# $pass cases passed"
