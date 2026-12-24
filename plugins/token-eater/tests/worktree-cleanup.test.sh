#!/usr/bin/env bash
# wt.sh cleanup and sweep never delete unsaved work. Real git, throwaway repos,
# under /var/tmp because sweep skips every worktree below /tmp.
set -euo pipefail
WT="$(cd "$(dirname "$0")/.." && pwd)/skills/token-eater/scripts/wt.sh"
TMP="$(mktemp -d /var/tmp/te-wt.XXXXXX)" || exit 1
trap 'rm -rf "${TMP:?}"' EXIT
export HOME="$TMP" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
fails=0
ok() { if eval "$2"; then echo "ok $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }

git init -q --bare "$TMP/origin.git"
git init -q "$TMP/app"
cd "$TMP/app"
git config user.name t && git config user.email t@example.invalid
git symbolic-ref HEAD refs/heads/main
echo a > a && git add a && git commit -qm one
git remote add origin "$TMP/origin.git" && git push -q origin main

run() {  # <slug>: a worktree as a finished run leaves it, one commit, pushed
  wt="$(bash "$WT" create "$TMP/app" r "$1" origin/main)"
  (cd "$wt" && echo chore > chore && git add chore && git commit -qm chore && git push -q origin HEAD)
}
branch() { git -C "$TMP/app" show-ref -q --verify "refs/heads/token-eater/r-$1"; }
call() { rc=0; out="$(bash "$WT" "$@" 2>&1)" || rc=$?; }

run clean-keep; call cleanup "$TMP/app" "$wt" keep
ok "a clean worktree goes and its branch stays" '[ $rc = 0 ] && [ ! -e "$wt" ] && branch clean-keep'
run clean-drop; call cleanup "$TMP/app" "$wt" drop
ok "drop also takes the branch" '[ $rc = 0 ] && [ ! -e "$wt" ] && ! branch clean-drop'
call cleanup "$TMP/app" "$wt" keep
ok "a worktree that is already gone is no error" '[ $rc = 0 ]'

for mode in keep drop; do
  run "edited-$mode"; echo later >> "$wt/a"
  call cleanup "$TMP/app" "$wt" "$mode"
  ok "$mode leaves an edited file" '[ $rc = 1 ] && [ "$(tail -1 "$wt/a")" = later ] && branch "edited-$mode"'
  ok "$mode names the edited file" 'grep -q " M a" <<<"$out" && grep -q "worktree remove --force $wt" <<<"$out"'
done
run untracked; echo new > "$wt/new.txt"; git config status.showUntrackedFiles no
call cleanup "$TMP/app" "$wt" keep
ok "a new file counts, also where git status hides them" '[ $rc = 1 ] && [ "$(cat "$wt/new.txt")" = new ]'
git config --unset status.showUntrackedFiles

run detached
(cd "$wt" && git checkout -q --detach && echo b > b && git add b && git commit -qm "on no branch")
call cleanup "$TMP/app" "$wt" drop
ok "a commit on no branch counts" '[ $rc = 1 ] && [ -f "$wt/b" ] && grep -q "on no branch" <<<"$out"'
run outer; git worktree add -q -b inner "$wt/.claude/worktrees/inner"; echo new > "$wt/.claude/worktrees/inner/new.txt"
call cleanup "$TMP/app" "$wt" drop
ok "a worktree inside it counts" '[ $rc = 1 ] && [ -f "$wt/.claude/worktrees/inner/new.txt" ]'
ln -s "$TMP/app" "$TMP/link"
rel="${wt#"$TMP/app/"}"
for spelled in "$wt/" "$rel" "$TMP/link/$rel"; do
  call cleanup "$TMP/app" "$spelled" drop
  ok "a worktree inside it counts, typed as $spelled" '[ $rc = 1 ] && [ -f "$wt/.claude/worktrees/inner/new.txt" ]'
done
printf '*.log\ndist\n.env*\n' > "$TMP/ignore"; git config core.excludesFile "$TMP/ignore"
run ignored; mkdir "$wt/dist"; echo x > "$wt/dist/x"; echo x > "$wt/my.env.log"
call cleanup "$TMP/app" "$wt" keep
ok "build output git ignores does not count" '[ $rc = 0 ] && [ ! -e "$wt" ]'
for env in .env .env.local "sub dir/.env"; do
  run "env-${#env}"; mkdir -p "$(dirname "$wt/$env")"; echo K=1 > "$wt/$env"
  call cleanup "$TMP/app" "$wt" keep
  ok "an ignored $env counts" '[ $rc = 1 ] && [ -f "$wt/$env" ] && grep -q "\.env" <<<"$out"'
done
printf 'private/\n' > "$TMP/ignore"
for env in private/.env private/deep/.env.local; do
  run "whole-${#env}"; mkdir -p "$(dirname "$wt/$env")"; echo K=1 > "$wt/$env"
  call cleanup "$TMP/app" "$wt" keep
  ok "$env in a folder git ignores as a whole counts" '[ $rc = 1 ] && [ -f "$wt/$env" ] && grep -qF "$env" <<<"$out"'
done
printf 'node_modules/\n' > "$TMP/ignore"
run deps; mkdir -p "$wt/node_modules/pkg"; echo K=1 > "$wt/node_modules/pkg/.env"
call cleanup "$TMP/app" "$wt" keep
ok "a .env an installed package brought does not count" '[ $rc = 0 ] && [ ! -e "$wt" ]'
git config --unset core.excludesFile

printf '.env*\nbuild/\n' > "$TMP/ignore"; git config core.excludesFile "$TMP/ignore"
run tracked-venv; mkdir "$wt/venv"; echo k > "$wt/venv/keep"
(cd "$wt" && git add venv/keep && git commit -qm venv && git push -q origin HEAD); echo K=1 > "$wt/venv/.env"
call cleanup "$TMP/app" "$wt" keep
ok "an ignored .env in a tracked venv folder counts" '[ $rc = 1 ] && [ -f "$wt/venv/.env" ]'
run clone; mkdir -p "$wt/build/dep"; git init -q "$wt/build/dep"
call cleanup "$TMP/app" "$wt" keep
ok "a clone git ignores does not count by itself" '[ $rc = 0 ] && [ ! -e "$wt" ]'
run clone-env; mkdir -p "$wt/build/dep"; git init -q "$wt/build/dep"; echo K=1 > "$wt/build/dep/.env"
call cleanup "$TMP/app" "$wt" keep
ok "a .env in a clone git ignores counts" '[ $rc = 1 ] && [ -f "$wt/build/dep/.env" ]'
git config --unset core.excludesFile

printf 'build/\n' > "$TMP/ignore"; git config core.excludesFile "$TMP/ignore"
run renamed; git worktree add -q -b renamed "$wt/build/inner"; echo new > "$wt/build/inner/new.txt"
mv "$wt/build/inner" "$wt/build/renamed"
call cleanup "$TMP/app" "$wt" keep
ok "a worktree inside it counts after its folder was renamed" '[ $rc = 1 ] && [ -f "$wt/build/renamed/new.txt" ]'
git config --unset core.excludesFile

git clone -q -b main "$TMP/origin.git" "$TMP/moved"; git -C "$TMP/moved" config user.name t
git -C "$TMP/moved" config user.email t@example.invalid
mwt="$(bash "$WT" create "$TMP/moved" r m origin/main)"
git -C "$TMP/moved" worktree add -q -b inner "$mwt/.claude/worktrees/inner"
echo new > "$mwt/.claude/worktrees/inner/new.txt"
mv "$TMP/moved" "$TMP/moved-real"; ln -s "$TMP/moved-real" "$TMP/moved"
call cleanup "$TMP/moved" "$mwt" keep
ok "a worktree inside it counts after the repository moved behind a symlink" \
  '[ $rc = 1 ] && [ -f "$mwt/.claude/worktrees/inner/new.txt" ] && grep -q "another worktree" <<<"$out"'

run old-clean; old_clean="$wt"; run old-edited; echo later >> "$wt/a"
touch -t 202001010000 "$old_clean" "$wt"
call sweep "$TMP/app"
ok "a sweep changes nothing by default" '[ -d "$old_clean" ] && [ -d "$wt" ]'
DRY_RUN=0 call sweep "$TMP/app"
ok "a sweep takes the clean one" '[ $rc = 0 ] && [ ! -e "$old_clean" ] && branch old-clean'
ok "a sweep leaves the edited one" '[ "$(tail -1 "$wt/a")" = later ] && grep -q "kept $wt" <<<"$out"'

[ "$fails" = 0 ] || { echo "$fails failed"; exit 1; }
