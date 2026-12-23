#!/usr/bin/env bash
# wt-done.test.sh — merge-anchored worktree closeout (issue #589).
#
# THE DEFECT THIS GUARDS
#   A squash merge plus GitHub's delete_branch_on_merge leaves a branch's commits
#   reachable from no durable ref. Claude Code's Agent View then refuses to remove
#   the worktree ("has commits that are not pushed anywhere") and wt-sweep scores
#   it as unshipped work, forever — measured 2026-08-28 at 69 stuck worktrees in
#   this repo alone. wt-done.sh reconciles the branch pointer to the PR's merge
#   commit so every consumer agrees the work landed.
#
#   The load-bearing property is NOT "it moves the pointer" — it is that it moves
#   the pointer ONLY when the branch tip is byte-identical to the commit GitHub
#   actually created. So the fixture below deliberately reproduces the state that
#   defeats every content-based heuristic (squash collapses the commits, THEN main
#   moves on), and half these checks are planted negatives: content drift, a dirty
#   worktree, no merged PR, and a merge commit that is not on the default branch
#   must each REFUSE and leave the pointer where it was. Without that pairing this
#   suite would pass just as happily against a script that reset unconditionally.
#
#   Hermetic: builds its own origin/repo/worktrees under mktemp and stubs `gh` on
#   PATH. It never touches the operator's tree, real remotes, or real gh.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../scripts/wt-done.sh"
[ -f "$SCRIPT" ] || { echo "FAIL: cannot find $SCRIPT"; exit 1; }

TMP="$(mktemp -d)" || exit 1
export WT_CLAUDE_HOME="$TMP/claude-home"  # the session check (hov-stack#384) never reads the real ~/.claude
export WT_HOLD_CACHE_DIR="$TMP/hold-cache"  # nor writes its transcript index to the real ~/.cache (#394)
export WT_DOCKER_BIN="$TMP/no-docker"       # nor asks the host's docker (#1413): absent reads as no container
trap 'rm -rf "$TMP"' EXIT

# `gh` stub: wt-done funnels every GitHub read through one function that prints
# "<pr> <merge-sha> <head-sha>". `pr list` (lookup by branch name) answers with
# STUB_GH_OUT. `api` (the commit->PR fallback) runs wt-done's own --jq filter, with
# real jq, over STUB_GH_API_JSON, a raw API-shaped response: the query is under
# test, not a canned answer to it. STUB_GH_CALLS records argv. STUB_GH_RACE names
# a worktree to commit to while "GitHub" answers, as a concurrent session would.
# STUB_GH_PR_BASE is the base the name-lookup PR merged into: like gh, `pr list
# --base <other>` then finds nothing. STUB_GH_API_FAIL makes `api` behave like gh on
# an HTTP error: the error body on stdout, --jq not applied, exit 1; STUB_GH_PR_FAIL
# does the same to `pr list`. STUB_GH_COMPARE_JSON is the raw compare response a
# shallow clone's ancestry fallback reads, again through wt-done's own --jq.
mkdir -p "$TMP/bin"
REAL_GIT=$(command -v git); export REAL_GIT
cat >"$TMP/bin/git" <<'STUB'
#!/usr/bin/env bash
if [ -n "${GIT_CALLS:-}" ]; then
  printf 'GIT_OPTIONAL_LOCKS=%s %s\n' "${GIT_OPTIONAL_LOCKS-}" "$*" >>"$GIT_CALLS"
fi
exec "$REAL_GIT" "$@"
STUB
cat >"$TMP/bin/gh" <<'STUB'
#!/usr/bin/env bash
[ -n "${STUB_GH_CALLS:-}" ] && printf '%s\n' "$*" >>"$STUB_GH_CALLS"
[ -n "${STUB_GH_RACE:-}" ] && git -C "$STUB_GH_RACE" commit -q --allow-empty -m raced >/dev/null 2>&1
case "${1:-}" in
  api) if [ -n "${STUB_GH_API_FAIL:-}" ]; then
         printf '%s\n' '{"message":"Not Found","documentation_url":"https://docs.github.com/rest","status":"404"}'
         exit 1
       fi
       path="${2:-}"; jqf=""
       while [ $# -gt 0 ]; do [ "$1" = --jq ] && { jqf="$2"; break; }; shift; done
       case "$path" in
         */compare/*) printf '%s' "${STUB_GH_COMPARE_JSON:-null}" | jq -r "${jqf:-.}" ;;
         *)           printf '%s' "${STUB_GH_API_JSON:-[]}" | jq -r "${jqf:-.}" ;;
       esac ;;
  *)   if [ -n "${STUB_GH_PR_FAIL:-}" ]; then
         printf '%s\n' '{"message":"Bad credentials","documentation_url":"https://docs.github.com/rest","status":"401"}'
         exit 1
       fi
       base=""; prev=""
       for a in "$@"; do [ "$prev" = --base ] && base="$a"; prev="$a"; done
       [ -n "${STUB_GH_PR_BASE:-}" ] && [ -n "$base" ] && [ "$base" != "$STUB_GH_PR_BASE" ] && exit 0
       if [ "${4:-}" = demo-second ] && [ -n "${STUB_SECOND_PR:-}" ]; then
         printf '%s' "$STUB_SECOND_PR"
       else
         printf '%s' "${STUB_GH_OUT:-}"
       fi ;;
esac
STUB
chmod +x "$TMP/bin/git" "$TMP/bin/gh"

# `systemctl` stub: wt-done.sh must never call it (activation is a checkout
# fast-forward, not a unit start), so the stub only records its argv and exits
# with STUB_SYSTEMCTL_RC. A recorded call is a regression.
cat >"$TMP/bin/systemctl" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"${STUB_SYSTEMCTL_CALLS:-/dev/null}"
exit "${STUB_SYSTEMCTL_RC:-0}"
STUB
chmod +x "$TMP/bin/systemctl"
export PATH="$TMP/bin:$PATH"

# `skills-localize.sh` stub: after activating a checkout, wt-done asks the installed
# copy for its `sources` and runs `apply` when the checkout holds one (section 53b).
# Exported for the whole suite, so no closeout here reaches the host's real
# reconciler. SKILLS_SOURCES is empty unless a test sets it, so a fixture repo is not
# a skill source by default. SKILLS_CALLS records argv.
cat >"$TMP/skills-localize-stub" <<'STUB'
#!/usr/bin/env bash
printf '%s%s\n' "${SKILLS_TAG:-}" "$*" >>"${SKILLS_CALLS:-/dev/null}"
case "${1:-}" in
  sources)
    [ "${SKILLS_SOURCES_SLEEP:-0}" = 0 ] || sleep 5
    [ -z "${SKILLS_SOURCES:-}" ] || printf '%s\n' "$SKILLS_SOURCES"
    [ -z "${SKILLS_SOURCES_ERR:-}" ] || printf '%s\n' "$SKILLS_SOURCES_ERR" >&2
    exit "${SKILLS_SOURCES_RC:-0}" ;;
  apply)
    [ "${SKILLS_APPLY_SLEEP:-0}" = 0 ] || sleep 5
    printf '%s\n' "${SKILLS_APPLY_OUT:-skills-localize: done}"
    exit "${SKILLS_APPLY_RC:-0}" ;;
esac
exit 2
STUB
chmod +x "$TMP/skills-localize-stub"
export WT_DONE_SKILLS_LOCALIZE="$TMP/skills-localize-stub"

# Exercise the actual sibling freshener and its shared diagnosis library, but never
# consult the host's route registration for fixture repositories. Route refusal is
# also exercised below by changing the stub's classification (no guard is bypassed).
cat >"$TMP/route-stub.py" <<'STUB'
import json, os
print(json.dumps({"classification": os.environ.get("STUB_ROUTE_CLASS", "unregistered"),
                  "mode": "enforce", "route": "", "canonical_missing": False}))
STUB
export REPO_ROUTE_RESOLVER="$TMP/route-stub.py"

export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.invalid
export GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.invalid

pass=0; fail=0
ok(){ echo "  ok: $1"; pass=$((pass+1)); }
no(){ echo "  FAIL: $1"; fail=$((fail+1)); }
chk(){ if [ "$2" = "$3" ]; then ok "$1"; else no "$1 (want '$2', got '$3')"; fi; }
has(){ case "$2" in *"$3"*) ok "$1";; *) no "$1 (output lacked '$3')";; esac; }
hasnot(){ case "$2" in *"$3"*) no "$1 (output contained '$3')";; *) ok "$1";; esac; }

# Builds origin + repo + one feature worktree, squash-merges the feature onto
# main, then moves main ON — the exact end state that defeats every
# content-based heuristic (no patch-id survives the squash; no tree matches main
# any more). $2=1 adds a commit the squash never saw, for the drift negative.
# Echoes the squash commit sha.
mkfix(){
  local extra="${2:-0}" mainfirst="${3:-0}" d="$TMP/$1" s
  # Every fixture command is muted wholesale rather than per-command: `git merge
  # --squash` prints "Squash commit -- not updating HEAD" on STDOUT even under
  # -q, which the sha capture below would otherwise swallow, handing every test a
  # two-line garbage revision. Assignments inside the block still take effect.
  {
    mkdir -p "$d"
    git init --bare -q -b main "$d/origin.git"
    git init -q -b main "$d/repo"
    git -C "$d/repo" remote add origin "$d/origin.git"
    echo base >"$d/repo/base.txt"
    git -C "$d/repo" add -A && git -C "$d/repo" commit -qm base
    git -C "$d/repo" push -q -u origin main
    git -C "$d/repo" worktree add -q "$d/wt" -b feat main
    echo one >"$d/wt/one.txt";  git -C "$d/wt" add -A && git -C "$d/wt" commit -qm one
    echo two >"$d/wt/two.txt";  git -C "$d/wt" add -A && git -C "$d/wt" commit -qm two
    # $3=1 lands an unrelated commit on main BEFORE the squash, so the squash
    # commit is base+mainextra+feat while the branch tip is only base+feat. The
    # trees then differ although nothing on the branch is unshipped — exactly the
    # case tree equality alone cannot clear (issue #596).
    if [ "$mainfirst" = 1 ]; then
      echo mainextra >"$d/repo/mainextra.txt"
      git -C "$d/repo" add -A && git -C "$d/repo" commit -qm mainextra
    fi
    git -C "$d/repo" merge -q --squash feat
    git -C "$d/repo" commit -qm "squash: feat (#7)"
    s=$(git -C "$d/repo" rev-parse HEAD)
    echo later >"$d/repo/later.txt"
    git -C "$d/repo" add -A && git -C "$d/repo" commit -qm later
    git -C "$d/repo" push -q origin main
    git -C "$d/repo" fetch -q origin
    if [ "$extra" = 1 ]; then
      echo drift >"$d/wt/drift.txt"
      git -C "$d/wt" add -A && git -C "$d/wt" commit -qm drift
    fi
  } >/dev/null 2>&1
  echo "$s"
}

echo "wt-done.sh — merge-anchored closeout"

# --- fixture sanity: the state under test must actually be the broken one ------
S=$(mkfix sanity)
chk "fixture: branch tip is byte-identical to the squash commit" "" \
    "$(git -C "$TMP/sanity/wt" diff --stat "$S" HEAD)"
chk "fixture: yet 2 commits sit outside every remote ref (the bug)" 2 \
    "$(git -C "$TMP/sanity/wt" rev-list --count HEAD --not --remotes)"
# Pin that the heuristics measured on 2026-08-28 really do fail here, so this
# suite fails loudly if a future git makes one of them start working.
git -C "$TMP/sanity/wt" diff --quiet origin/main...HEAD \
  && no "fixture: TREE-SAME should NOT match after main moves on" \
  || ok "fixture: TREE-SAME does not match (why anchoring on main fails)"
chk "fixture: --cherry-pick does not match a squashed multi-commit branch" 2 \
    "$(git -C "$TMP/sanity/wt" rev-list --count --cherry-pick --right-only --no-merges origin/main...HEAD)"

# --- 1. dry run plans but never mutates ---------------------------------------
S=$(mkfix dry); export STUB_GH_OUT="7 $S"
before=$(git -C "$TMP/dry/wt" rev-parse HEAD)
: >"$TMP/dry.git-calls"
out=$(GIT_CALLS="$TMP/dry.git-calls" DRY_RUN=1 bash "$SCRIPT" "$TMP/dry/wt" 2>&1); rc=$?
chk "dry run exits 0" 0 "$rc"
chk "dry run leaves the pointer alone" "$before" "$(git -C "$TMP/dry/wt" rev-parse HEAD)"
has "dry run plans the reset" "$out" "reset --soft"
[ -d "$TMP/dry/wt" ] && ok "dry run leaves the worktree" || no "dry run leaves the worktree"
if grep -E -- ' (fetch|reset|update-ref)( |$)|worktree (prune|remove)| branch -[dD]( |$)' "$TMP/dry.git-calls" >/dev/null; then
  no "dry run invokes no mutating Git command"
else
  ok "dry run invokes no mutating Git command"
fi
if grep -v '^GIT_OPTIONAL_LOCKS=0 ' "$TMP/dry.git-calls" >/dev/null; then
  no "dry-run Git reads disable optional locks"
else
  ok "dry-run Git reads disable optional locks"
fi

# Cached state is the dry-run ceiling. Publish a fresh commit from a second clone
# whose tree exactly matches the feature tip, but do not fetch it into the fixture
# repo. A preview must refuse on the absent object; apply must fetch that real proof
# and reconcile without losing the worktree's content.
S=$(mkfix cachemiss)
git clone -q "$TMP/cachemiss/origin.git" "$TMP/cachemiss/updater"
git -C "$TMP/cachemiss/updater" config user.email test@example.test
git -C "$TMP/cachemiss/updater" config user.name test
git -C "$TMP/cachemiss/updater" rm -q later.txt
git -C "$TMP/cachemiss/updater" commit -qm "fresh remote merge proof"
git -C "$TMP/cachemiss/updater" push -q origin main
UNCACHED=$(git -C "$TMP/cachemiss/updater" rev-parse HEAD)
export STUB_GH_OUT="7 $UNCACHED"
git -C "$TMP/cachemiss/repo" cat-file -e "$UNCACHED^{commit}" 2>/dev/null \
  && no "fixture: remote merge proof starts absent locally" \
  || ok "fixture: remote merge proof starts absent locally"
: >"$TMP/cachemiss.git-calls"
out=$(GIT_CALLS="$TMP/cachemiss.git-calls" DRY_RUN=1 bash "$SCRIPT" --reconcile-only "$TMP/cachemiss/wt" 2>&1); rc=$?
chk "dry run refuses when proof is absent from cached objects" 1 "$rc"
has "cached-only refusal names the unavailable merge commit" "$out" "not present locally"
if grep -E -- ' (fetch|reset|update-ref)( |$)' "$TMP/cachemiss.git-calls" >/dev/null; then
  no "cached-only dry run performs no Git mutation"
else
  ok "cached-only dry run performs no Git mutation"
fi

: >"$TMP/cachemiss.git-calls"
out=$(GIT_CALLS="$TMP/cachemiss.git-calls" DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/cachemiss/wt" 2>&1); rc=$?
chk "apply fetches uncached proof and reconciles" 0 "$rc"
if grep -E -- ' fetch( |$)' "$TMP/cachemiss.git-calls" >/dev/null; then
  ok "apply performs a real fetch for uncached proof"
else
  no "apply performs a real fetch for uncached proof"
fi
chk "uncached proof moves HEAD to the remote merge commit" "$UNCACHED" \
    "$(git -C "$TMP/cachemiss/wt" rev-parse HEAD)"
has "uncached reconciliation reports tree proof" "$out" "tree identical"
has "uncached reconciliation reports success" "$out" "=> reconciled to $UNCACHED"
[ -d "$TMP/cachemiss/wt" ] && ok "uncached reconciliation keeps the worktree" \
                              || no "uncached reconciliation keeps the worktree"
chk "uncached reconciliation leaves tracked content intact" "one
two" \
    "$(printf '%s\n%s' "$(cat "$TMP/cachemiss/wt/one.txt")" "$(cat "$TMP/cachemiss/wt/two.txt")")"
chk "uncached reconciliation leaves the worktree clean" "" \
    "$(git -C "$TMP/cachemiss/wt" status --porcelain)"

# --- 2. reconcile-only moves the pointer and stops -----------------------------
S=$(mkfix rec); export STUB_GH_OUT="7 $S"
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/rec/wt" 2>&1); rc=$?
chk "reconcile exits 0" 0 "$rc"
chk "HEAD is now the merge commit" "$S" "$(git -C "$TMP/rec/wt" rev-parse HEAD)"
chk "0 commits outside remote refs (the guard now passes)" 0 \
    "$(git -C "$TMP/rec/wt" rev-list --count HEAD --not --remotes)"
chk "worktree still clean (--soft touched no files)" "" "$(git -C "$TMP/rec/wt" status --porcelain)"
[ -d "$TMP/rec/wt" ] && ok "--reconcile-only keeps the worktree" || no "--reconcile-only keeps the worktree"
chk "no file was lost: tree still matches the squash commit" "" \
    "$(git -C "$TMP/rec/wt" diff --stat "$S" HEAD)"

# --- 3. PLANTED NEGATIVE: content drift must refuse ----------------------------
S=$(mkfix drift 1); export STUB_GH_OUT="7 $S"
before=$(git -C "$TMP/drift/wt" rev-parse HEAD)
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/drift/wt" 2>&1); rc=$?
chk "refuses when the branch has content the PR never shipped" 1 "$rc"
chk "pointer unmoved after refusal" "$before" "$(git -C "$TMP/drift/wt" rev-parse HEAD)"
has "refusal names the reason" "$out" "content differs from"

# --- 4. PLANTED NEGATIVE: a dirty worktree must refuse -------------------------
S=$(mkfix dirty); export STUB_GH_OUT="7 $S"
echo scratch >"$TMP/dirty/wt/scratch.txt"
git -C "$TMP/dirty/wt" config status.showUntrackedFiles no
before=$(git -C "$TMP/dirty/wt" rev-parse HEAD)
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/dirty/wt" 2>&1); rc=$?
chk "refuses on local changes" 1 "$rc"
chk "pointer unmoved" "$before" "$(git -C "$TMP/dirty/wt" rev-parse HEAD)"
[ -f "$TMP/dirty/wt/scratch.txt" ] && ok "the local file survives" || no "the local file survives"

# A merge proves the branch tip, not edits hidden from git status.
S=$(mkfix hidden); export STUB_GH_OUT="7 $S"
WT="$TMP/hidden/wt"
git -C "$WT" update-index --assume-unchanged -- base.txt || exit 1
printf 'only here\n' >"$WT/base.txt"
before=$(git -C "$WT" rev-parse HEAD)
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$WT" 2>&1); rc=$?
chk "hidden edit: refuse even reconciliation" 1 "$rc"
chk "hidden edit: keep branch tip" "$before" "$(git -C "$WT" rev-parse HEAD)"
out=$(DRY_RUN=1 bash "$SCRIPT" "$WT" 2>&1); rc=$?
chk "hidden edit: refuse closeout" 1 "$rc"
hasnot "hidden edit: no removal planned" "$out" 'would: remove worktree'
printf 'base\n' >"$WT/base.txt"
out=$(DRY_RUN=1 bash "$SCRIPT" "$WT" 2>&1); rc=$?
chk "identical assumed file: closeout still available" 0 "$rc"

S=$(mkfix populated); export STUB_GH_OUT="7 $S"
WT="$TMP/populated/wt"
git -C "$WT" -c protocol.file.allow=always submodule add -q -- "$TMP/populated/repo" dep || exit 1
git -C "$WT" commit -qm 'local submodule' || exit 1
git -C "$WT" push -q origin HEAD || exit 1
out=$(DRY_RUN=1 bash "$SCRIPT" --reconcile-only "$WT" 2>&1); rc=$?
chk "populated submodule: allow reconciliation" 0 "$rc"
out=$(cd "$WT" && DRY_RUN=1 bash "$SCRIPT" 2>&1); rc=$?
chk "populated submodule: inside closeout may activate" 0 "$rc"
hasnot "populated submodule: do not promise disposal" "$out" 'safe to close ('
out=$(DRY_RUN=1 bash "$SCRIPT" "$WT" 2>&1); rc=$?
chk "populated submodule: refuse removal from outside" 1 "$rc"

# --- 5. PLANTED NEGATIVE: no merged PR must refuse -----------------------------
S=$(mkfix nopr); export STUB_GH_OUT=""
before=$(git -C "$TMP/nopr/wt" rev-parse HEAD)
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/nopr/wt" 2>&1); rc=$?
chk "refuses when no MERGED PR exists for the branch" 1 "$rc"
chk "pointer unmoved" "$before" "$(git -C "$TMP/nopr/wt" rev-parse HEAD)"
has "refusal names the reason" "$out" "no MERGED PR"

# --- 6. PLANTED NEGATIVE: merge commit not on the default branch ----------------
# A PR merged into some OTHER base would otherwise read as "shipped to main".
S=$(mkfix side)
echo unpushed >"$TMP/side/repo/unpushed.txt"
git -C "$TMP/side/repo" add -A && git -C "$TMP/side/repo" commit -qm unpushed
NS=$(git -C "$TMP/side/repo" rev-parse HEAD)
export STUB_GH_OUT="7 $NS" STUB_GH_CALLS="$TMP/side.calls"; : >"$STUB_GH_CALLS"
before=$(git -C "$TMP/side/wt" rev-parse HEAD)
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/side/wt" 2>&1); rc=$?
chk "refuses a merge commit that is not an ancestor of origin/main" 1 "$rc"
chk "pointer unmoved" "$before" "$(git -C "$TMP/side/wt" rev-parse HEAD)"
has "refusal names the reason" "$out" "not an ancestor of origin/main"
# A full clone's walk is the answer; only a shallow one asks GitHub (test 32).
hasnot "a full clone never asks GitHub about ancestry" "$(cat "$STUB_GH_CALLS")" "/compare/"
unset STUB_GH_CALLS

# --- 7. full closeout from outside removes worktree AND branch -----------------
S=$(mkfix full); export STUB_GH_OUT="7 $S"
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/full/wt" 2>&1); rc=$?
chk "full closeout exits 0" 0 "$rc"
[ -d "$TMP/full/wt" ] && no "worktree removed" || ok "worktree removed"
git -C "$TMP/full/repo" rev-parse --verify -q refs/heads/feat >/dev/null \
  && no "branch deleted" || ok "branch deleted with plain -d (git agreed it merged)"

# --- 8. never removes the ground underfoot ------------------------------------
# Also exercises the no-argument default target (the worktree holding $PWD).
S=$(mkfix inside); export STUB_GH_OUT="7 $S"
out=$(cd "$TMP/inside/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "invoked from inside, exits 0" 0 "$rc"
[ -d "$TMP/inside/wt" ] && ok "worktree preserved when invoked from inside" \
                        || no "worktree preserved when invoked from inside"
chk "but it still reconciled" 0 "$(git -C "$TMP/inside/wt" rev-list --count HEAD --not --remotes)"
has "says it is safe to close" "$out" "safe to close"

# --- 9. idempotent: a second run is a no-op, not an error ----------------------
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/rec/wt" 2>&1); rc=$?
chk "re-running on a reconciled worktree exits 0" 0 "$rc"
has "and says so" "$out" "already reconciled"

# --- 10. headRefOid proof carries a branch tree equality cannot clear ----------
# The gap that shipped in #589: an unrelated PR landing on main before the merge
# makes the trees differ, so proof B refuses a branch with nothing unshipped.
S=$(mkfix headonly 0 1)
TIP=$(git -C "$TMP/headonly/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP"
git -C "$TMP/headonly/wt" diff --quiet "$S" HEAD \
  && no "fixture: trees should DIFFER when main moved before the squash" \
  || ok "fixture: trees differ (tree equality alone would refuse this branch)"
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/headonly/wt" 2>&1); rc=$?
chk "headRefOid proof accepts it" 0 "$rc"
chk "pointer deliberately NOT moved (a reset would read dirty)" "$TIP" \
    "$(git -C "$TMP/headonly/wt" rev-parse HEAD)"
chk "worktree left clean" "" "$(git -C "$TMP/headonly/wt" status --porcelain)"
has "names the proof" "$out" "merged this exact tip"
has "emits the whole-line machine line wt-sweep reads" "$out" "WT_DONE_PROOF=head"

# --- 11. and full mode disposes of it -----------------------------------------
S=$(mkfix headrm 0 1)
TIP=$(git -C "$TMP/headrm/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP"
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/headrm/wt" 2>&1); rc=$?
chk "full closeout under headRefOid proof exits 0" 0 "$rc"
[ -d "$TMP/headrm/wt" ] && no "worktree removed" || ok "worktree removed"
git -C "$TMP/headrm/repo" rev-parse --verify -q refs/heads/feat >/dev/null \
  && no "branch deleted" || ok "branch deleted"
has "force is attributed to GitHub's record" "$out" "PR merged this exact tip"

# --- 12. PLANTED NEGATIVE: work committed AFTER the merge must refuse ----------
# The one case where a branch really does hold unshipped work. headRefOid names
# the OLD tip, so neither proof may fire.
S=$(mkfix after 0 1)
OLDTIP=$(git -C "$TMP/after/wt" rev-parse HEAD)
echo post >"$TMP/after/wt/post.txt"
git -C "$TMP/after/wt" add -A && git -C "$TMP/after/wt" commit -qm "work after the merge"
NEWTIP=$(git -C "$TMP/after/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $OLDTIP"
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/after/wt" 2>&1); rc=$?
chk "refuses when commits landed after the PR merged" 1 "$rc"
chk "pointer unmoved" "$NEWTIP" "$(git -C "$TMP/after/wt" rev-parse HEAD)"
[ -d "$TMP/after/wt" ] && ok "worktree NOT removed" || no "worktree NOT removed"
[ -f "$TMP/after/wt/post.txt" ] && ok "the unshipped work survives" || no "the unshipped work survives"
# Also the planted negative for proof C: the merged head is an ANCESTOR of this tip,
# not a descendant, so containment must not fire either.
has "refusal names all three failed proofs" "$out" "is not, and is not contained in, the commit PR #7 merged"
[ -z "$(git -C "$TMP/after/repo" for-each-ref refs/remotes/pr-merged)" ] \
  && ok "no anchor written for work the PR never saw" \
  || no "no anchor written for work the PR never saw"

# --- 12. inside run under headRefOid proof never asks a human for an outside run --
# Proof A cannot move the pointer, and the worktree it stands in cannot be removed
# from inside; disposal belongs to wt-sweep (via the WT_DONE_PROOF=head line),
# never to an operator re-running this script elsewhere (issue #842).
S=$(mkfix headin 0 1)
TIP=$(git -C "$TMP/headin/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP"
out=$(cd "$TMP/headin/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "inside run under headRefOid proof exits 0" 0 "$rc"
[ -d "$TMP/headin/wt" ] && ok "worktree preserved (not removing the ground underfoot)" \
                        || no "worktree preserved (not removing the ground underfoot)"
chk "pointer still NOT moved" "$TIP" "$(git -C "$TMP/headin/wt" rev-parse HEAD)"
has "names the sweep as the disposer" "$out" "wt-sweep removes worktree + branch"
hasnot "never asks for an outside re-run" "$out" "OUTSIDE"

# --- 13. activation: a checkout that already includes the merge is left alone --
S=$(mkfix actlive 0 1); TIP=$(git -C "$TMP/actlive/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP" STUB_SYSTEMCTL_CALLS="$TMP/actlive.calls"
: >"$STUB_SYSTEMCTL_CALLS"
out=$(cd "$TMP/actlive/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "already-live closeout exits 0" 0 "$rc"
has "reports the checkout as current" "$out" "activation: checkout current"
hasnot "never runs the freshener when already current" "$out" "activating checkout:"
chk "never calls systemctl" "" "$(cat "$STUB_SYSTEMCTL_CALLS")"

# --- 16. DRY_RUN plans the freshen and touches nothing ------------------------
S=$(mkfix actdry 0 1); TIP=$(git -C "$TMP/actdry/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP" STUB_SYSTEMCTL_CALLS="$TMP/actdry.calls"
: >"$STUB_SYSTEMCTL_CALLS"
git -C "$TMP/actdry/repo" reset -q --hard "$S~1"
before=$(git -C "$TMP/actdry/repo" rev-parse HEAD)
out=$(cd "$TMP/actdry/wt" && DRY_RUN=1 bash "$SCRIPT" 2>&1)
has "dry run names the checkout as not current" "$out" "activation: checkout NOT current"
has "dry run plans the freshener" "$out" "would: "
has "dry run plans the real freshener for this repo" "$out" "launchpad-freshen.sh --repo '$TMP/actdry/repo'"
chk "dry run moves nothing" "$before" "$(git -C "$TMP/actdry/repo" rev-parse HEAD)"
chk "dry run never calls systemctl" "" "$(cat "$STUB_SYSTEMCTL_CALLS")"

# --- 17. --reconcile-only (wt-sweep's call) never activates ---------------------
S=$(mkfix actrec 0 1); TIP=$(git -C "$TMP/actrec/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP" STUB_SYSTEMCTL_CALLS="$TMP/actrec.calls"
: >"$STUB_SYSTEMCTL_CALLS"
git -C "$TMP/actrec/repo" reset -q --hard "$S~1"
before=$(git -C "$TMP/actrec/repo" rev-parse HEAD)
out=$(cd "$TMP/actrec/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1)
hasnot "reconcile-only prints no activation line" "$out" "activation:"
chk "reconcile-only moves the checkout nowhere" "$before" "$(git -C "$TMP/actrec/repo" rev-parse HEAD)"

# --- 18. ordinary checkout: real safe fast-forward carries unrelated local state --
# Checkout currency is all this proves, not service restart or runtime deployment.
S=$(mkfix actnone 0 1); TIP=$(git -C "$TMP/actnone/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP" STUB_SYSTEMCTL_CALLS="$TMP/actnone.calls"; : >"$STUB_SYSTEMCTL_CALLS"
git -C "$TMP/actnone/repo" reset -q --keep "$S~1"
printf 'LOCAL WATCHER CURSOR\n' >"$TMP/actnone/repo/base.txt"
printf 'LOCAL UNTRACKED STATE\n' >"$TMP/actnone/repo/scratch.txt"
out=$(cd "$TMP/actnone/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "ordinary closeout exits 0" 0 "$rc"
has "ordinary checkout reports its exact current identity" "$out" \
  "activation: checkout current ($TMP/actnone/repo at $(git -C "$TMP/actnone/repo" rev-parse HEAD); includes $S)"
chk "ordinary checkout reports proven success once" 1 "$(grep -c -F 'activation: checkout current' <<<"$out")"
if git -C "$TMP/actnone/repo" merge-base --is-ancestor "$S" HEAD; then
  ok "canonical HEAD independently contains the known merge"
else
  no "canonical HEAD independently contains the known merge"
fi
has "real freshener carried an unrelated tracked edit" "$out" "carried 1 unrelated local edit(s)"
chk "unrelated tracked bytes survive" "LOCAL WATCHER CURSOR" "$(cat "$TMP/actnone/repo/base.txt")"
chk "unrelated untracked bytes survive" "LOCAL UNTRACKED STATE" "$(cat "$TMP/actnone/repo/scratch.txt")"
chk "branch worktree pointer remains the proven tip" "$TIP" "$(git -C "$TMP/actnone/wt" rev-parse HEAD)"
chk "ordinary repo never calls systemctl" "" "$(cat "$STUB_SYSTEMCTL_CALLS")"
unset STUB_SYSTEMCTL_CALLS

# ---- pr-merged anchors -----------------------------------------------------------
# Agent View / `claude rm` keep a worktree while `git rev-list HEAD --not --remotes`
# prints anything (Claude Code 2.1.280, function Rbn; `force` does not bypass it).
# Proof A/C cannot move the pointer, so wt-done mirrors GitHub's permanent
# refs/pull/<N>/head into refs/remotes/pr-merged/<N>. agate() is that exact gate.
agate(){ git -C "$1" rev-list --max-count=1 HEAD --not --remotes 2>/dev/null; }
# Publishes a commit as the fixture origin's refs/pull/<N>/head, the way GitHub
# holds a PR head after its branch is deleted. refs/pull/* is outside the fetch
# refspec, so the push leaves no remote-tracking ref behind in the fixture repo.
pullref(){ git -C "$TMP/$1/wt" push -q origin "$2:refs/pull/$3/head" >/dev/null 2>&1; }
anchors(){ git -C "$1" for-each-ref --format='%(refname)' refs/remotes/pr-merged; }

# --- 19. proof A: the anchor makes Agent View's gate pass, touching nothing ------
S=$(mkfix anch 0 1); TIP=$(git -C "$TMP/anch/wt" rev-parse HEAD)
pullref anch "$TIP" 7
export STUB_GH_OUT="7 $S $TIP"
[ -n "$(agate "$TMP/anch/wt")" ] && ok "fixture: Agent View gate refuses before" \
  || no "fixture: Agent View gate refuses before"
out=$(cd "$TMP/anch/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "inside run under proof A exits 0" 0 "$rc"
chk "anchor names the merged head" "$TIP" \
  "$(git -C "$TMP/anch/repo" rev-parse -q --verify refs/remotes/pr-merged/feat)"
chk "Agent View gate passes after the anchor" "" "$(agate "$TMP/anch/wt")"
chk "pointer unmoved" "$TIP" "$(git -C "$TMP/anch/wt" rev-parse HEAD)"
chk "no file touched" "" "$(git -C "$TMP/anch/wt" status --porcelain)"
has "tells the session Agent View can close it" "$out" "Agent View can close this worktree now"
[ -d "$TMP/anch/wt" ] && ok "inside run leaves its own worktree" || no "inside run leaves its own worktree"
# The bug is born at a prune (fetch.prune=true on this host), so the anchor must
# outlive exactly that.
git -C "$TMP/anch/repo" -c fetch.prune=true fetch -q origin >/dev/null 2>&1
git -C "$TMP/anch/repo" remote prune origin >/dev/null 2>&1
chk "anchor survives fetch --prune and remote prune" "" "$(agate "$TMP/anch/wt")"

# --- 20. an anchored tip still re-proves for disposal ----------------------------
# The anchor makes the tip closable, but plain `branch -d` can never agree after a
# squash, so a later run must reach the proof again rather than the
# already-reconciled path: the unshipped count excludes pr-merged/*.
out=$(cd "$TMP/anch/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
chk "reconcile-only on an anchored tip exits 0" 0 "$rc"
grep -qx 'WT_DONE_PROOF=head' <<<"$out" \
  && ok "anchored tip still yields the sweep's machine line" \
  || no "anchored tip still yields the sweep's machine line"
hasnot "anchored tip not mistaken for already reconciled" "$out" "already reconciled"
out=$(cd "$TMP" && DRY_RUN=0 bash "$SCRIPT" "$TMP/anch/wt" 2>&1); rc=$?
chk "outside run on an anchored tip exits 0" 0 "$rc"
[ -d "$TMP/anch/wt" ] && no "anchored worktree removed" || ok "anchored worktree removed"
git -C "$TMP/anch/repo" rev-parse --verify -q refs/heads/feat >/dev/null \
  && no "anchored branch deleted" || ok "anchored branch deleted"
has "-D attributed to the exact-tip record" "$out" "branch -D feat (PR merged this exact tip)"
# The anchor lives exactly as long as its branch (review P2: no unbounded refs).
chk "anchor dropped with its branch" "" "$(anchors "$TMP/anch/repo")"
has "says the anchor went with the branch" "$out" "dropped anchor refs/remotes/pr-merged/feat with its branch"

# --- 21. proof C via the commit lookup: pushed under another name, PR grew --------
# acme-app PR 2382: the worktree pushed HEAD:<shared PR branch> under a different
# local name, then more commits landed on the PR before it merged. `gh pr list
# --head <local branch>` finds nothing; the commit->PR endpoint finds the PR, whose
# merged head is a DESCENDANT of this tip and exists only on the server.
S=$(mkfix cont 0 1); TIP=$(git -C "$TMP/cont/wt" rev-parse HEAD)
pullref cont "$TIP" 7
PRHEAD=$(git -C "$TMP/cont/origin.git" commit-tree "$TIP^{tree}" -p "$TIP" -m "follow-up on the PR")
git -C "$TMP/cont/origin.git" update-ref refs/pull/7/head "$PRHEAD"
git -C "$TMP/cont/repo" cat-file -e "$PRHEAD" 2>/dev/null \
  && no "fixture: merged head starts absent locally" || ok "fixture: merged head starts absent locally"
# Anchor lifecycle plants. An orphan (its branch is gone, as after an Agent View
# close) and a stale pr-merged/feat/old whose D/F conflict would make the
# pr-merged/feat fetch fail must both be pruned before the fetch; an anchor whose
# branch still exists must survive.
git -C "$TMP/cont/repo" update-ref refs/remotes/pr-merged/ghost "$S"
git -C "$TMP/cont/repo" update-ref refs/remotes/pr-merged/feat/old "$S"
git -C "$TMP/cont/repo" branch -q keepme "$S"
git -C "$TMP/cont/repo" update-ref refs/remotes/pr-merged/keepme "$S"
# The commit->PR endpoint's raw answer, run through wt-done's real filter. Both
# decoys have head == this tip, so the head-match preference would pick either if
# its guard were gone: #9 was closed unmerged (GitHub still fills merge_commit_sha
# with a test merge), and #8 is a stacked child that merged into its parent's
# branch, whose merge commit is not on main and would refuse. #7, the parent that
# squash-merged into main, is the only PR that proves anything.
STUB_GH_API_JSON=$(printf '[%s,%s,%s]' \
  "{\"number\":9,\"merged_at\":null,\"merge_commit_sha\":\"$S\",\"head\":{\"sha\":\"$TIP\"},\"base\":{\"ref\":\"main\"}}" \
  "{\"number\":8,\"merged_at\":\"2026-09-20T00:00:00Z\",\"merge_commit_sha\":\"$TIP\",\"head\":{\"sha\":\"$TIP\"},\"base\":{\"ref\":\"stack-parent\"}}" \
  "{\"number\":7,\"merged_at\":\"2026-09-21T00:00:00Z\",\"merge_commit_sha\":\"$S\",\"head\":{\"sha\":\"$PRHEAD\"},\"base\":{\"ref\":\"main\"}}")
export STUB_GH_OUT="" STUB_GH_API_JSON STUB_GH_CALLS="$TMP/cont.calls"; : >"$STUB_GH_CALLS"
# Preview is cached-state-only: it cannot see the descendant, so it refuses and
# fetches nothing, the same contract as an uncached merge commit.
out=$(cd "$TMP/cont/wt" && DRY_RUN=1 bash "$SCRIPT" 2>&1); rc=$?
chk "preview refuses when the merged head is not cached" 1 "$rc"
git -C "$TMP/cont/repo" cat-file -e "$PRHEAD" 2>/dev/null \
  && no "preview fetched nothing" || ok "preview fetched nothing"
chk "preview wrote no anchor" "" \
  "$(git -C "$TMP/cont/repo" rev-parse -q --verify refs/remotes/pr-merged/feat)"
chk "preview pruned nothing either" 3 "$(anchors "$TMP/cont/repo" | wc -l | tr -d ' ')"
out=$(cd "$TMP/cont/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
chk "apply proves containment" 0 "$rc"
has "names the containment proof" "$out" "which contains this tip"
has "picked the PR merged into main, not the unmerged or stacked decoy" "$out" "PR #7 merged $PRHEAD"
grep -qF "api repos/{owner}/{repo}/commits/$TIP/pulls" "$STUB_GH_CALLS" \
  && ok "fell back to the commit->PR lookup for this tip" \
  || no "fell back to the commit->PR lookup for this tip"
chk "anchor names the merged head" "$PRHEAD" \
  "$(git -C "$TMP/cont/repo" rev-parse -q --verify refs/remotes/pr-merged/feat)"
chk "Agent View gate passes under proof C" "" "$(agate "$TMP/cont/wt")"
chk "pointer unmoved under proof C" "$TIP" "$(git -C "$TMP/cont/wt" rev-parse HEAD)"
grep -qx 'WT_DONE_PROOF=head' <<<"$out" \
  && ok "sweep machine line printed under proof C" || no "sweep machine line printed under proof C"
has "reports the orphans it pruned" "$out" "pruned 2 orphan anchor(s)"
chk "orphan and D/F-conflicting anchors pruned; live-branch anchor kept" \
  "$(printf 'refs/remotes/pr-merged/feat\nrefs/remotes/pr-merged/keepme')" "$(anchors "$TMP/cont/repo")"

# --- 21b. and full mode disposes of a proof-C worktree -----------------------------
# The containment path's own -D branch, which only the outside run reaches.
out=$(cd "$TMP" && DRY_RUN=0 bash "$SCRIPT" "$TMP/cont/wt" 2>&1); rc=$?
chk "outside run under proof C exits 0" 0 "$rc"
[ -d "$TMP/cont/wt" ] && no "proof-C worktree removed" || ok "proof-C worktree removed"
git -C "$TMP/cont/repo" rev-parse --verify -q refs/heads/feat >/dev/null \
  && no "proof-C branch deleted" || ok "proof-C branch deleted"
has "-D attributed to the containment record" "$out" "branch -D feat (PR merged a descendant of this tip)"
chk "anchor dropped with its branch; the live one stays" "refs/remotes/pr-merged/keepme" "$(anchors "$TMP/cont/repo")"
unset STUB_GH_API_JSON STUB_GH_CALLS

# --- 22. PLANTED NEGATIVE: GitHub's two records disagree -> no anchor, ever -------
# The PR API says it merged this tip, but the server's refs/pull/7/head names
# another commit. The anchor is the one claim Agent View reads, so it is never
# written -- not even transiently, since a run killed between a write and its
# rollback would leave the unproven claim behind. The git call log proves no
# command targeted the anchor ref. The disposal proof (A) is unaffected.
S=$(mkfix anchbad 0 1); TIP=$(git -C "$TMP/anchbad/wt" rev-parse HEAD)
git -C "$TMP/anchbad/origin.git" update-ref refs/pull/7/head "$S"
export STUB_GH_OUT="7 $S $TIP" GIT_CALLS="$TMP/anchbad.gitcalls"; : >"$GIT_CALLS"
out=$(cd "$TMP/anchbad/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset GIT_CALLS
chk "record mismatch still exits 0 under proof A" 0 "$rc"
has "names the disagreement" "$out" "refs/pull/7/head is $S"
has "says no anchor was written" "$out" "no anchor written"
chk "no git command ever targeted the anchor ref" 0 \
  "$(grep -c 'refs/remotes/pr-merged/feat' "$TMP/anchbad.gitcalls")"
chk "no anchor left behind" "" "$(anchors "$TMP/anchbad/repo")"
[ -n "$(agate "$TMP/anchbad/wt")" ] && ok "Agent View gate still refuses without an anchor" \
  || no "Agent View gate still refuses without an anchor"

# --- 23. no server ref (non-GitHub) or no server (offline): says which, writes nothing
S=$(mkfix anchoff 0 1); TIP=$(git -C "$TMP/anchoff/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP"
out=$(cd "$TMP/anchoff/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "missing server ref still exits 0 under proof A" 0 "$rc"
has "names the missing server ref" "$out" "origin has no refs/pull/7/head"
has "says Agent View still refuses" "$out" "no anchor, so Agent View still refuses"
has "inside message does not claim closability" "$out" "anchor not written"
hasnot "never claims Agent View can close it" "$out" "Agent View can close"
chk "no anchor without a server ref" "" "$(anchors "$TMP/anchoff/repo")"
git -C "$TMP/anchoff/repo" remote set-url origin "$TMP/anchoff/nowhere.git"
out=$(cd "$TMP/anchoff/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
chk "unreachable origin still exits 0 under proof A" 0 "$rc"
has "says the server could not be read" "$out" "could not read refs/pull/7/head (offline?)"
chk "no anchor while offline" "" "$(anchors "$TMP/anchoff/repo")"

# --- 24. preview under proof A plans the anchor and writes nothing ---------------
S=$(mkfix anchdry 0 1); TIP=$(git -C "$TMP/anchdry/wt" rev-parse HEAD)
pullref anchdry "$TIP" 7
export STUB_GH_OUT="7 $S $TIP"
out=$(cd "$TMP/anchdry/wt" && DRY_RUN=1 bash "$SCRIPT" 2>&1); rc=$?
chk "preview under proof A exits 0" 0 "$rc"
has "preview plans the verified anchor write" "$out" "update-ref refs/remotes/pr-merged/feat $TIP (once refs/pull/7/head is read and names it)"
chk "preview wrote no anchor" "" "$(anchors "$TMP/anchdry/repo")"

# --- 25. PLANTED NEGATIVE: the anchor lib is missing -> refuse, touch nothing -----
# Without it the unshipped count reads empty, "already reconciled", and the worktree
# would be removed. A copy of the script with no lib/ beside it is exactly that
# install state; the same fixture is then disposed by the intact script, so the
# refusal is the guard's doing and not the fixture's.
S=$(mkfix nolib 0 1); TIP=$(git -C "$TMP/nolib/wt" rev-parse HEAD)
mkdir -p "$TMP/nolibbin"; cp "$SCRIPT" "$TMP/nolibbin/wt-done.sh"
export STUB_GH_OUT="7 $S $TIP"
out=$(cd "$TMP" && DRY_RUN=0 bash "$TMP/nolibbin/wt-done.sh" "$TMP/nolib/wt" 2>&1); rc=$?
chk "missing lib exits 1" 1 "$rc"
has "names the missing lib" "$out" "wt-done: cannot load "
has "at the path beside the script" "$out" "nolibbin/lib/wt-anchor.sh"
[ -d "$TMP/nolib/wt" ] && ok "missing lib left the worktree" || no "missing lib left the worktree"
chk "missing lib left the branch" "$TIP" "$(git -C "$TMP/nolib/repo" rev-parse -q --verify refs/heads/feat)"
out=$(cd "$TMP" && DRY_RUN=0 bash "$SCRIPT" "$TMP/nolib/wt" 2>&1); rc=$?
[ -d "$TMP/nolib/wt" ] && no "same fixture is disposable with the lib present" \
  || ok "same fixture is disposable with the lib present"

# --- 26. PLANTED NEGATIVE: a commit lands while GitHub answers ---------------------
# The proof is about the tip read before the lookup. A session committing during the
# lookup made work no PR saw: no machine line for the sweep, nothing removed, and the
# new commit still on the branch.
S=$(mkfix race 0 1); TIP=$(git -C "$TMP/race/wt" rev-parse HEAD)
pullref race "$TIP" 7
export STUB_GH_OUT="7 $S $TIP" STUB_GH_RACE="$TMP/race/wt"
out=$(cd "$TMP/race/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset STUB_GH_RACE
chk "reconcile-only refuses a tip that moved mid-closeout" 1 "$rc"
has "names the change" "$out" "worktree changed during closeout"
grep -qx 'WT_DONE_PROOF=head' <<<"$out" \
  && no "no machine line for a moved tip" || ok "no machine line for a moved tip"
S=$(mkfix race2 0 1); TIP=$(git -C "$TMP/race2/wt" rev-parse HEAD)
pullref race2 "$TIP" 7
export STUB_GH_OUT="7 $S $TIP" STUB_GH_RACE="$TMP/race2/wt"
out=$(cd "$TMP" && DRY_RUN=0 bash "$SCRIPT" "$TMP/race2/wt" 2>&1); rc=$?
unset STUB_GH_RACE
chk "full mode refuses a tip that moved mid-closeout" 1 "$rc"
[ -d "$TMP/race2/wt" ] && ok "moved worktree not removed" || no "moved worktree not removed"
chk "the commit made during closeout is still on the branch" 1 \
  "$(git -C "$TMP/race2/repo" rev-list --count "$TIP..refs/heads/feat" 2>/dev/null)"

# --- 27. PLANTED NEGATIVE: proof C whose merged head cannot be fetched -------------
# The merged head exists on the server but under no ref this repo can fetch, so
# containment cannot be checked: refuse, write nothing, move nothing.
S=$(mkfix contoff 0 1); TIP=$(git -C "$TMP/contoff/wt" rev-parse HEAD)
# The tip's objects must reach the bare origin for commit-tree to build on them;
# the ref that carried them is then deleted, so the head is present but unfetchable.
pullref contoff "$TIP" 7
PRHEAD=$(git -C "$TMP/contoff/origin.git" commit-tree "$TIP^{tree}" -p "$TIP" -m "follow-up on the PR")
git -C "$TMP/contoff/origin.git" update-ref -d refs/pull/7/head
[ -n "$PRHEAD" ] && ok "fixture: merged head exists on the server" || no "fixture: merged head exists on the server"
STUB_GH_API_JSON=$(printf '[{"number":7,"merged_at":"2026-09-21T00:00:00Z","merge_commit_sha":"%s","head":{"sha":"%s"},"base":{"ref":"main"}}]' "$S" "$PRHEAD")
export STUB_GH_OUT="" STUB_GH_API_JSON
out=$(cd "$TMP/contoff/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset STUB_GH_API_JSON
chk "unfetchable merged head refuses" 1 "$rc"
has "refuses on containment, not on lookup" "$out" "is not contained in, the commit PR #7 merged"
chk "no anchor for an unchecked containment" "" "$(anchors "$TMP/contoff/repo")"
chk "pointer unmoved" "$TIP" "$(git -C "$TMP/contoff/wt" rev-parse HEAD)"

# --- 28. a stacked child found BY NAME falls through to the parent -----------------
# The local branch name matches a child PR (#8, head == tip) that merged into its
# parent's branch, not main. Found by name, its merge commit refuses the tip; the
# name lookup filters on the default branch, so the commit lookup finds the parent
# (#7, squash-merged into main, head a descendant of this tip) and proves C.
S=$(mkfix stackname 0 1); TIP=$(git -C "$TMP/stackname/wt" rev-parse HEAD)
pullref stackname "$TIP" 7
PRHEAD=$(git -C "$TMP/stackname/origin.git" commit-tree "$TIP^{tree}" -p "$TIP" -m "parent follow-up")
git -C "$TMP/stackname/origin.git" update-ref refs/pull/7/head "$PRHEAD"
[ -n "$PRHEAD" ] && ok "fixture: parent's merged head exists on the server" \
  || no "fixture: parent's merged head exists on the server"
STUB_GH_API_JSON=$(printf '[{"number":7,"merged_at":"2026-09-21T00:00:00Z","merge_commit_sha":"%s","head":{"sha":"%s"},"base":{"ref":"main"}}]' "$S" "$PRHEAD")
export STUB_GH_OUT="8 $TIP $TIP" STUB_GH_PR_BASE=stack-parent STUB_GH_API_JSON STUB_GH_CALLS="$TMP/stackname.calls"; : >"$STUB_GH_CALLS"
out=$(cd "$TMP/stackname/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
chk "stacked child by name: parent proves containment" 0 "$rc"
has "the name lookup asked for main only" "$(cat "$STUB_GH_CALLS")" "--base main"
has "proved through the parent PR" "$out" "PR #7 merged $PRHEAD, which contains this tip"
hasnot "never stopped at the child's merge commit" "$out" "is not an ancestor of origin/main"
chk "anchor names the parent's merged head" "$PRHEAD" \
  "$(git -C "$TMP/stackname/repo" rev-parse -q --verify refs/remotes/pr-merged/feat)"
unset STUB_GH_PR_BASE STUB_GH_API_JSON STUB_GH_CALLS

# --- 29. PLANTED NEGATIVE: a GitHub error body is not a PR line ---------------------
# On an HTTP error gh prints the error JSON to stdout, skips --jq, and exits 1. That
# once reached close_one as PR #{"message":"Not ... (hermes-profiles, #1361
# backfill). It must read as "no merged PR", never as a PR to reason about.
S=$(mkfix apierr 0 1); TIP=$(git -C "$TMP/apierr/wt" rev-parse HEAD)
export STUB_GH_OUT="" STUB_GH_API_FAIL=1
out=$(cd "$TMP/apierr/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset STUB_GH_API_FAIL
chk "an API error refuses" 1 "$rc"
has "reads as no merged PR" "$out" "not eligible"
hasnot "the error body never becomes a PR number" "$out" 'PR #{'
chk "no anchor on an API error" "" "$(anchors "$TMP/apierr/repo")"

# --- 30. a failing NAME lookup falls through to the commit lookup ------------------
# The same guard on the other lookup: an error body from `pr list` is not a PR line,
# so the commit lookup still runs and proves the tip (A, via PR #7).
S=$(mkfix nameerr 0 1); TIP=$(git -C "$TMP/nameerr/wt" rev-parse HEAD)
pullref nameerr "$TIP" 7
STUB_GH_API_JSON=$(printf '[{"number":7,"merged_at":"2026-09-21T00:00:00Z","merge_commit_sha":"%s","head":{"sha":"%s"},"base":{"ref":"main"}}]' "$S" "$TIP")
export STUB_GH_OUT="" STUB_GH_PR_FAIL=1 STUB_GH_API_JSON
out=$(cd "$TMP/nameerr/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset STUB_GH_PR_FAIL STUB_GH_API_JSON
chk "a name-lookup error still reaches the commit lookup" 0 "$rc"
has "proved through the commit lookup" "$out" "PR #7 merged this exact tip"
hasnot "the name-lookup error body never becomes a PR" "$out" 'PR #{'

# --- 31. PLANTED NEGATIVE: an OID that is not whole is not a PR line ---------------
# 41 hex is neither SHA-1 (40) nor SHA-256 (64). In a SHA-256 repo git would take it
# as an abbreviation of some other commit, so it must be rejected before git sees it.
S=$(mkfix shortoid 0 1); TIP=$(git -C "$TMP/shortoid/wt" rev-parse HEAD)
export STUB_GH_OUT="7 ${S}0 $TIP"
out=$(cd "$TMP/shortoid/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
chk "a 41-hex merge OID refuses" 1 "$rc"
has "reads as no merged PR" "$out" "not eligible"
hasnot "the malformed OID never reaches git" "$out" "${S}0"

# Shallows a fixture the way dotfiles was shallowed live: one depth-limited fetch
# into a full clone. Every object stays, but the walk from origin/main now stops at
# the fetched tip, so the squash commit behind it is unreachable locally.
shallowfix(){
  local d="$TMP/$1"
  {
    git clone -q "$d/origin.git" "$d/other"
    echo newer >"$d/other/newer.txt"
    git -C "$d/other" add -A && git -C "$d/other" commit -qm newer
    git -C "$d/other" push -q origin main
    git -C "$d/repo" fetch -q --depth=1 origin main
  } >/dev/null 2>&1
}

# --- 32. a shallow clone's failed walk is not a refusal when GitHub confirms ------
# dotfiles, 2026-09-23: a depth-limited fetch had cut the walk at #1224, so PR #1188
# and #886 refused as "not an ancestor of origin/main" while GitHub had main 106 and
# 272 commits ahead of their merge commits. Only a shallow clone asks GitHub, and it
# takes nothing but an exact "ahead 0" or "identical 0" from --jq.
S=$(mkfix shal 0 1); TIP=$(git -C "$TMP/shal/wt" rev-parse HEAD)
pullref shal "$TIP" 7
shallowfix shal
chk "fixture: the clone is shallow" true "$(git -C "$TMP/shal/repo" rev-parse --is-shallow-repository)"
git -C "$TMP/shal/repo" cat-file -e "$S^{commit}" \
  && ok "fixture: the squash commit is still local" || no "fixture: the squash commit is still local"
git -C "$TMP/shal/repo" merge-base --is-ancestor "$S" origin/main \
  && no "fixture: the local walk should NOT reach the squash commit" \
  || ok "fixture: the local walk cannot reach the squash commit (the live state)"
export STUB_GH_OUT="7 $S $TIP" STUB_GH_COMPARE_JSON='{"status":"ahead","ahead_by":2,"behind_by":0}'
export STUB_GH_CALLS="$TMP/shal.calls"; : >"$STUB_GH_CALLS"
out=$(cd "$TMP/shal/wt" && DRY_RUN=1 bash "$SCRIPT" 2>&1); rc=$?
chk "shallow preview exits 0" 0 "$rc"
has "preview plans the anchor" "$out" "update-ref refs/remotes/pr-merged/feat $TIP"
out=$(cd "$TMP/shal/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
chk "shallow clone, GitHub confirms: proof A closes it" 0 "$rc"
has "asked GitHub about this merge commit" "$(cat "$STUB_GH_CALLS")" "/compare/$S...main"
has "says where the answer came from" "$out" "GitHub confirms it is on main"
hasnot "never claims it is not an ancestor" "$out" "not an ancestor"
chk "anchor written" "$TIP" "$(git -C "$TMP/shal/repo" rev-parse -q --verify refs/remotes/pr-merged/feat)"
chk "Agent View gate passes" "" "$(agate "$TMP/shal/wt")"
unset STUB_GH_COMPARE_JSON STUB_GH_CALLS

# --- 33. PLANTED NEGATIVE: shallow, and GitHub does not confirm -> honest refusal --
# "diverged" is what GitHub says of a commit that is not on main. The refusal names
# the shallow clone, and nothing is anchored or moved.
S=$(mkfix shalno 0 1); TIP=$(git -C "$TMP/shalno/wt" rev-parse HEAD)
pullref shalno "$TIP" 7
shallowfix shalno
export STUB_GH_OUT="7 $S $TIP" STUB_GH_COMPARE_JSON='{"status":"diverged","ahead_by":2,"behind_by":3}'
out=$(cd "$TMP/shalno/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset STUB_GH_COMPARE_JSON
chk "shallow, not confirmed: refuses" 1 "$rc"
has "names the shallow clone as the reason" "$out" "shallow clone cannot reach PR #7 merge commit $S"
has "and that GitHub did not confirm" "$out" "GitHub did not confirm it is on main"
has "with what GitHub actually answered" "$out" "GitHub reports 'diverged 3'"
grep -qx 'WT_DONE_PROOF=head' <<<"$out" \
  && no "no machine line when unconfirmed" || ok "no machine line when unconfirmed"
chk "no anchor when unconfirmed" "" "$(anchors "$TMP/shalno/repo")"
chk "pointer unmoved" "$TIP" "$(git -C "$TMP/shalno/wt" rev-parse HEAD)"

# --- 34. PLANTED NEGATIVE: shallow, and the compare call errors -> refusal --------
# The error body arrives on stdout with exit 1; it must never read as confirmation.
S=$(mkfix shalerr 0 1); TIP=$(git -C "$TMP/shalerr/wt" rev-parse HEAD)
pullref shalerr "$TIP" 7
shallowfix shalerr
export STUB_GH_OUT="7 $S $TIP" STUB_GH_API_FAIL=1
out=$(cd "$TMP/shalerr/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset STUB_GH_API_FAIL
chk "shallow, compare errors: refuses" 1 "$rc"
has "names the unconfirmed ancestry" "$out" "GitHub did not confirm it is on main"
has "says the call failed, not that the commit is off main" "$out" "compare call failed: gh exit 1, Not Found"
chk "no anchor on a compare error" "" "$(anchors "$TMP/shalerr/repo")"

# --- 35. PLANTED NEGATIVE: shallow, and only tree equality (B) would hold ---------
# B moves the pointer onto the merge commit, then needs local walks (the post-reset
# count, branch -d, Agent View's gate) to agree it shipped; a clone that cannot reach
# the merge commit satisfies none of them. So even with GitHub's confirmation B is
# not attempted: an honest refusal, and the git call log shows no reset at all.
S=$(mkfix shaltree); TIP=$(git -C "$TMP/shaltree/wt" rev-parse HEAD)
shallowfix shaltree
chk "fixture: tip's tree still equals the squash commit's" "" "$(git -C "$TMP/shaltree/wt" diff --stat "$S" HEAD)"
export STUB_GH_OUT="7 $S" STUB_GH_COMPARE_JSON='{"status":"ahead","ahead_by":2,"behind_by":0}'
export GIT_CALLS="$TMP/shaltree.gitcalls"; : >"$GIT_CALLS"
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/shaltree/wt" 2>&1); rc=$?
unset STUB_GH_COMPARE_JSON GIT_CALLS
chk "shallow, B only: refuses" 1 "$rc"
has "says the content matches but the clone cannot verify a move" "$out" "this shallow clone cannot reach it, so a pointer move could not be verified"
chk "no reset was attempted" 0 "$(grep -c 'reset --soft' "$TMP/shaltree.gitcalls")"
chk "pointer unmoved" "$TIP" "$(git -C "$TMP/shaltree/wt" rev-parse HEAD)"
[ -d "$TMP/shaltree/wt" ] && ok "worktree kept" || no "worktree kept"
chk "branch kept" "$TIP" "$(git -C "$TMP/shaltree/repo" rev-parse -q --verify refs/heads/feat)"

# --- 36. PLANTED NEGATIVE: a default branch the compare URL cannot carry ------------
# 'main#release' is a valid ref name, but in a URL path '#' starts a fragment, so
# GitHub would be asked about 'main'. The stub would confirm (ahead 0), so only the
# name guard makes this refuse, and no compare call is ever made.
S=$(mkfix shalhash 0 1); TIP=$(git -C "$TMP/shalhash/wt" rev-parse HEAD)
pullref shalhash "$TIP" 7
shallowfix shalhash
git -C "$TMP/shalhash/repo" update-ref 'refs/remotes/origin/main#release' refs/remotes/origin/main
git -C "$TMP/shalhash/repo" symbolic-ref refs/remotes/origin/HEAD 'refs/remotes/origin/main#release'
export STUB_GH_OUT="7 $S $TIP" STUB_GH_COMPARE_JSON='{"status":"ahead","ahead_by":2,"behind_by":0}'
export STUB_GH_CALLS="$TMP/shalhash.calls"; : >"$STUB_GH_CALLS"
out=$(cd "$TMP/shalhash/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1); rc=$?
unset STUB_GH_COMPARE_JSON
chk "a '#' default branch refuses" 1 "$rc"
has "names why GitHub was not asked" "$out" "default branch name cannot be sent to GitHub unencoded"
hasnot "no compare call was made" "$(cat "$STUB_GH_CALLS")" "/compare/"
chk "no anchor for an unasked ancestry" "" "$(anchors "$TMP/shalhash/repo")"
unset STUB_GH_CALLS

# --- 38. PLANTED NEGATIVE: reconciled, but no merged PR -> n/a ------
# A pushed branch whose PR is still open (or was never opened) has nothing to activate.
S=$(mkfix actrecnopr 0 1)
git -C "$TMP/actrecnopr/wt" push -q origin feat >/dev/null 2>&1
export STUB_GH_OUT="" STUB_SYSTEMCTL_CALLS="$TMP/actrecnopr.calls"
: >"$STUB_SYSTEMCTL_CALLS"
git -C "$TMP/actrecnopr/repo" reset -q --hard "$S~1"
before=$(git -C "$TMP/actrecnopr/repo" rev-parse HEAD)
out=$(cd "$TMP/actrecnopr/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "no-PR reconciled closeout exits 0" 0 "$rc"
has "says there is no merge to activate" "$out" "activation: n/a (no merged PR for feat"
chk "never freshens without a merge" "$before" "$(git -C "$TMP/actrecnopr/repo" rev-parse HEAD)"

# --- 39. reconciled tip still resolves its PR and freshens the checkout --
S=$(mkfix actrecnone 0 1); TIP=$(git -C "$TMP/actrecnone/wt" rev-parse HEAD)
git -C "$TMP/actrecnone/wt" push -q origin feat >/dev/null 2>&1
git -C "$TMP/actrecnone/repo" reset -q --keep "$S~1"
export STUB_GH_OUT="7 $S $TIP" STUB_GH_CALLS="$TMP/actrecnone.gh"; : >"$STUB_GH_CALLS"
out=$(cd "$TMP/actrecnone/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "ordinary reconciled closeout exits 0" 0 "$rc"
has "ordinary closeout takes the reconciled path" "$out" "already reconciled"
has "reconciled path first names the checkout as not current" "$out" "activation: checkout NOT current"
has "ordinary reconciled closeout resolves its merged PR" "$(cat "$STUB_GH_CALLS")" "pr list --head feat --state merged"
has "ordinary reconciled closeout proves checkout currency" "$out" "activation: checkout current"
if git -C "$TMP/actrecnone/repo" merge-base --is-ancestor "$S" HEAD; then
  ok "reconciled path's canonical HEAD contains the merge"
else
  no "reconciled path's canonical HEAD contains the merge"
fi
unset STUB_GH_CALLS

# --- 40. --reconcile-only on the reconciled path still never activates ------------
S=$(mkfix actrecrec 0 1); TIP=$(git -C "$TMP/actrecrec/wt" rev-parse HEAD)
git -C "$TMP/actrecrec/wt" push -q origin feat >/dev/null 2>&1
export STUB_GH_OUT="7 $S $TIP" STUB_SYSTEMCTL_CALLS="$TMP/actrecrec.calls"
: >"$STUB_SYSTEMCTL_CALLS"
git -C "$TMP/actrecrec/repo" reset -q --hard "$S~1"
before=$(git -C "$TMP/actrecrec/repo" rev-parse HEAD)
out=$(cd "$TMP/actrecrec/wt" && DRY_RUN=0 bash "$SCRIPT" --reconcile-only 2>&1)
has "reconcile-only took the reconciled path" "$out" "already reconciled"
hasnot "reconcile-only prints no activation line there either" "$out" "activation:"
chk "reconcile-only moves the checkout nowhere there either" "$before" "$(git -C "$TMP/actrecrec/repo" rev-parse HEAD)"
unset STUB_SYSTEMCTL_CALLS

# --- 41. a refused removal says why ---------------------------------------------
# run() used to discard git's output, so a refused `worktree remove` printed only
# "!! FAILED" and the closing session had to guess. A locked worktree is a
# deterministic refusal; running from the main checkout reaches the removal.
S=$(mkfix rmlocked 0 1)
git -C "$TMP/rmlocked/wt" push -q origin feat >/dev/null 2>&1
git -C "$TMP/rmlocked/repo" worktree lock --reason "fixture lock" "$TMP/rmlocked/wt"
export STUB_GH_OUT=""
out=$(cd "$TMP/rmlocked/repo" && DRY_RUN=0 bash "$SCRIPT" "$TMP/rmlocked/wt" 2>&1); rc=$?
chk "a refused removal fails the closeout" 1 "$rc"
has "names the failed command" "$out" "!! FAILED: git -C '$TMP/rmlocked/repo' worktree remove"
has "and git's own reason" "$out" "cannot remove a locked working tree"
[ -d "$TMP/rmlocked/wt" ] && ok "locked worktree left in place" || no "locked worktree left in place"

# --- 42. PLANTED NEGATIVE: a commit lands while the reconciled path activates -------
# Activation puts a GitHub lookup and a bounded checkout freshen between the
# reconciled check and the removal. A plain `worktree remove` still succeeds on a clean
# tree after a new commit, so without a re-check the directory went with it.
S=$(mkfix recrace 0 1); TIP=$(git -C "$TMP/recrace/wt" rev-parse HEAD)
git -C "$TMP/recrace/wt" push -q origin feat >/dev/null 2>&1
export STUB_GH_OUT="7 $S $TIP" STUB_GH_RACE="$TMP/recrace/wt"
out=$(cd "$TMP" && DRY_RUN=0 bash "$SCRIPT" "$TMP/recrace/wt" 2>&1); rc=$?
unset STUB_GH_RACE
chk "fixture: the lookup raced a commit in" 1 \
  "$(git -C "$TMP/recrace/repo" rev-list --count "$TIP..refs/heads/feat" 2>/dev/null)"
chk "reconciled closeout refuses a tip that moved during activation" 1 "$rc"
has "took the already-reconciled path" "$out" "already reconciled"
has "names the change" "$out" "worktree changed during closeout"
[ -d "$TMP/recrace/wt" ] && ok "moved worktree not removed" || no "moved worktree not removed"

# --- 43. PLANTED NEGATIVE: a reused branch name finds an earlier merged PR ----------
# The name lookup is not tied to the tip. PR #7 merged some other head, and this tip is
# neither that head nor inside it, so that merge says nothing about this work: n/a, and
# never "live" for someone else's merge.
S=$(mkfix actrecold 0 1); TIP=$(git -C "$TMP/actrecold/wt" rev-parse HEAD)
git -C "$TMP/actrecold/wt" push -q origin feat >/dev/null 2>&1
git -C "$TMP/actrecold/repo" merge-base --is-ancestor "$TIP" "$S" \
  && no "fixture: the PR's head does not contain this tip" || ok "fixture: the PR's head does not contain this tip"
export STUB_GH_OUT="7 $S $S" STUB_SYSTEMCTL_CALLS="$TMP/actrecold.calls"
: >"$STUB_SYSTEMCTL_CALLS"
git -C "$TMP/actrecold/repo" reset -q --hard "$S~1"
before=$(git -C "$TMP/actrecold/repo" rev-parse HEAD)
out=$(cd "$TMP/actrecold/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1)
has "took the already-reconciled path" "$out" "already reconciled"
has "says the PR merged another tip" "$out" "activation: n/a (merged PR #7 for feat merged ${S:0:12}, not this tip ${TIP:0:12})"
hasnot "never reports an unrelated merge" "$out" "activation: checkout"
chk "never freshens for an unrelated merge" "$before" "$(git -C "$TMP/actrecold/repo" rev-parse HEAD)"

# --- 44. the merged head contains this tip: still this branch's merge --------------
# A follow-up commit pushed to the PR after this worktree's tip: the head GitHub merged
# descends from the tip, so its merge is this work's merge and is activated.
S=$(mkfix actrecdesc 0 1); TIP=$(git -C "$TMP/actrecdesc/wt" rev-parse HEAD)
git -C "$TMP/actrecdesc/wt" push -q origin feat >/dev/null 2>&1
PRHEAD=$(git -C "$TMP/actrecdesc/repo" commit-tree "$TIP^{tree}" -p "$TIP" -m "follow-up on the PR")
export STUB_GH_OUT="7 $S $PRHEAD" STUB_SYSTEMCTL_CALLS="$TMP/actrecdesc.calls"
: >"$STUB_SYSTEMCTL_CALLS"
git -C "$TMP/actrecdesc/repo" reset -q --keep "$S~1"
out=$(cd "$TMP/actrecdesc/wt" && DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
unset STUB_SYSTEMCTL_CALLS
chk "a head containing the tip exits 0" 0 "$rc"
has "took the already-reconciled path" "$out" "already reconciled"
has "names the checkout as not current first" "$out" "activation: checkout NOT current"
has "activates the containing PR's merge" "$out" "activation: checkout current"
chk "checkout now includes the merge" "$(git -C "$TMP/actrecdesc/repo" rev-parse origin/main)" "$(git -C "$TMP/actrecdesc/repo" rev-parse HEAD)"

# --- 45+. ordinary activation handoff: same public command, real fixture repos ---
# A temporary installed layout lets a logging sibling delegate to the REAL helper.
# Only the no-op/timeout negative controls substitute it; neither is live proof.
INSTALLED="$TMP/installed/scripts"
mkdir -p "$INSTALLED/lib" "$INSTALLED/../tools/hov-guard/redirects/keep"
cp "$HERE/../tools/hov-guard/redirects/keep/skipped.py" "$INSTALLED/../tools/hov-guard/redirects/keep/"
cp "$SCRIPT" "$INSTALLED/wt-done.sh"
cp "$HERE/../scripts/lib/wt-anchor.sh" "$INSTALLED/lib/wt-anchor.sh"
cp "$HERE/../scripts/lib/wt-preserve.sh" "$HERE/../scripts/lib/wt_session_hold.py" "$HERE/../scripts/lib/docker_mounts.py" "$INSTALLED/lib/"
export REAL_FRESHEN="$HERE/../scripts/launchpad-freshen.sh"
export FRESHEN_CALLS="$TMP/freshen.calls" STUB_SYSTEMCTL_CALLS="$TMP/ordinary.systemctl"
cat >"$INSTALLED/launchpad-freshen.sh" <<'STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FRESHEN_CALLS"
case "${STUB_FRESHEN_MODE:-}" in
  no-op) echo 'fixture freshener: deliberately exits 0 without updating'; exit 0 ;;
  timeout) exec sleep 10 ;;
esac
if [ -n "${STUB_FRESHEN_RACE:-}" ]; then
  printf 'POST-PROOF WORK\n' >"$STUB_FRESHEN_RACE/post-proof.txt"
  git -C "$STUB_FRESHEN_RACE" add post-proof.txt
  git -C "$STUB_FRESHEN_RACE" commit -qm 'concurrent commit during activation'
fi
exec bash "$REAL_FRESHEN" "$@"
STUB
chmod +x "$INSTALLED/launchpad-freshen.sh"
ORDINARY_SCRIPT="$INSTALLED/wt-done.sh"
ordinaryfix(){
  S=$(mkfix "$1" 0 1)
  C="$TMP/$1/repo"; W="$TMP/$1/wt"
  TIP=$(git -C "$W" rev-parse HEAD)
  git -C "$W" push -q origin feat
  git -C "$C" reset -q --keep "$S~1"
  before=$(git -C "$C" rev-parse HEAD)
  export STUB_GH_OUT="7 $S $TIP"
  : >"$FRESHEN_CALLS"; : >"$STUB_SYSTEMCTL_CALLS"
}
runordinary(){ (cd "$W" && DRY_RUN=0 bash "$ORDINARY_SCRIPT" "$@" 2>&1); }

# A collision is a refusal even with merge.autostash enabled. Retain the shared
# helper's path-level diagnosis, and verify neither HEAD, bytes nor stash moved.
ordinaryfix ordinary-conflict
# mainextra.txt is already tracked at the lagging base. Publish a later rewrite
# from another clone, so the dirty canonical path genuinely blocks the incoming ff.
git clone -q "$TMP/ordinary-conflict/origin.git" "$TMP/ordinary-conflict/updater"
printf 'INCOMING CODE\n' >"$TMP/ordinary-conflict/updater/mainextra.txt"
git -C "$TMP/ordinary-conflict/updater" add mainextra.txt
git -C "$TMP/ordinary-conflict/updater" commit -qm 'rewrite tracked file after merge'
git -C "$TMP/ordinary-conflict/updater" push -q origin main
printf 'LOCAL UNSAVED CODE\n' >"$C/mainextra.txt"
git -C "$C" config merge.autoStash true
stash_before=$(git -C "$C" stash list)
out=$(runordinary); rc=$?
chk "tracked collision never fails the closeout itself" 0 "$rc"
has "tracked collision retains real helper refusal" "$out" "ff-only merge failed"
has "tracked collision names its actual path" "$out" "mainextra.txt"
has "tracked collision reports not current" "$out" "!! activation: checkout not current"
hasnot "tracked collision never claims current" "$out" "activation: checkout current"
chk "tracked collision leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"
chk "tracked collision leaves local bytes unchanged" "LOCAL UNSAVED CODE" "$(cat "$C/mainextra.txt")"
chk "tracked collision never autostashes" "$stash_before" "$(git -C "$C" stash list)"
chk "ordinary helper gets --repo only, never --heal" "--repo $C" "$(cat "$FRESHEN_CALLS")"
chk "ordinary refusal never starts a service" "" "$(cat "$STUB_SYSTEMCTL_CALLS")"

ordinaryfix ordinary-untracked
printf 'LOCAL UNTRACKED DRAFT\n' >"$C/one.txt"
out=$(runordinary)
has "untracked collision retains differing-path diagnosis" "$out" "differs   one.txt"
has "untracked collision reports not current" "$out" "!! activation: checkout not current"
hasnot "untracked collision never claims current" "$out" "activation: checkout current"
chk "untracked collision leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"
chk "untracked collision leaves bytes unchanged" "LOCAL UNTRACKED DRAFT" "$(cat "$C/one.txt")"

ordinaryfix ordinary-nopr
export STUB_GH_OUT=""
out=$(runordinary)
has "ordinary reconciled tip without a PR says why" "$out" "no merged PR for feat"
chk "no merged PR never invokes the freshener" "" "$(cat "$FRESHEN_CALLS")"
chk "no merged PR leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"
hasnot "no merged PR never claims current" "$out" "activation: checkout current"

ordinaryfix ordinary-oldpr
export STUB_GH_OUT="7 $S $S"
out=$(runordinary)
has "ordinary reused branch rejects unrelated merged head" "$out" "not this tip ${TIP:0:12}"
chk "unrelated PR never invokes the freshener" "" "$(cat "$FRESHEN_CALLS")"
chk "unrelated PR leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"

ordinaryfix ordinary-missing-merge
export STUB_GH_OUT="7 0000000000000000000000000000000000000000 $TIP"
out=$(runordinary)
has "reconciled tip rejects an absent merge object" "$out" "not present locally"
chk "absent merge never invokes the freshener" "" "$(cat "$FRESHEN_CALLS")"
chk "absent merge leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"

ordinaryfix ordinary-merge-tip
# A previous --reconcile-only tree proof already moved this branch to its merge.
git -C "$W" reset -q --keep "$S"
out=$(runordinary)
has "merge-tip closeout takes the already-reconciled path" "$out" "already reconciled"
has "already-reconciled merge tip still freshens the checkout" "$out" "activation: checkout current"
if git -C "$C" merge-base --is-ancestor "$S" HEAD; then
  ok "merge-tip canonical HEAD independently contains its known merge"
else
  no "merge-tip canonical HEAD independently contains its known merge"
fi
chk "merge-tip proof invokes the normal helper once" "--repo $C" "$(cat "$FRESHEN_CALLS")"

ordinaryfix ordinary-offbase
export STUB_GH_OUT="7 $TIP $TIP"
out=$(runordinary)
has "reconciled tip rejects merge off the default branch" "$out" "not an ancestor of origin/main"
chk "off-default merge never invokes the freshener" "" "$(cat "$FRESHEN_CALLS")"
chk "off-default merge leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"

ordinaryfix ordinary-false-success
out=$(STUB_FRESHEN_MODE=no-op runordinary)
has "false-success control really invoked the helper" "$out" "deliberately exits 0 without updating"
has "zero exit without ancestry still reports not current" "$out" "!! activation: checkout not current"
hasnot "zero exit alone never proves current" "$out" "activation: checkout current"
chk "false-success helper leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"

ordinaryfix ordinary-timeout
out=$(WT_DONE_ACTIVATE_TIMEOUT=0.1 STUB_FRESHEN_MODE=timeout runordinary); rc=$?
chk "freshener timeout never fails closeout itself" 0 "$rc"
has "freshener timeout reports its real exit code" "$out" "rc=124"
has "freshener timeout reports not current" "$out" "!! activation: checkout not current"
hasnot "freshener timeout never claims current" "$out" "activation: checkout current"
chk "timeout leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"

ordinaryfix ordinary-dry
: >"$TMP/ordinary-dry.gitcalls"
out=$(cd "$W" && GIT_CALLS="$TMP/ordinary-dry.gitcalls" DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
has "ordinary preview prints the planned freshener" "$out" "would: $INSTALLED/lib/../launchpad-freshen.sh --repo '$C'"
chk "ordinary preview never invokes even the helper's dry run" "" "$(cat "$FRESHEN_CALLS")"
chk "ordinary preview leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"
if grep -E -- ' (fetch|reset|update-ref)( |$)|worktree (prune|remove)| branch -[dD]( |$)' "$TMP/ordinary-dry.gitcalls" >/dev/null; then
  no "ordinary preview invokes no mutating Git command"
else
  ok "ordinary preview invokes no mutating Git command"
fi
out=$(runordinary --reconcile-only)
hasnot "ordinary reconcile-only prints no activation" "$out" "activation:"
chk "ordinary reconcile-only never invokes the helper" "" "$(cat "$FRESHEN_CALLS")"
chk "ordinary reconcile-only leaves canonical HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"

ordinaryfix ordinary-current
git -C "$C" merge --ff-only -q origin/main
CURRENT=$(git -C "$C" rev-parse HEAD)
out=$(runordinary)
has "already-contained merge reports exact identity" "$out" "activation: checkout current ($C at $CURRENT; includes $S)"
chk "already-contained merge never invokes the helper" "" "$(cat "$FRESHEN_CALLS")"
chk "already-current HEAD is unchanged" "$CURRENT" "$(git -C "$C" rev-parse HEAD)"

# Delivery is scoped to the proved merge, even after a later commit. Only the
# installed reader runs, never a script supplied by the target checkout.
ordinaryfix ordinary-delivery
git -C "$C" merge --ff-only -q origin/main
mkdir -p "$C/plugins/demo" "$C/.claude-plugin" "$C/scripts"
cp "$HERE/../scripts/plugin-delivery-report.py" "$INSTALLED/"
echo 'raise RuntimeError("ran checkout report")' >>"$C/scripts/plugin-delivery-report.py"
echo first >>"$C/plugins/demo/run"
echo 0.1.0 >"$C/plugins/demo/VERSION"
git -C "$C" add plugins scripts && git -C "$C" commit -qm 'plugin base'
pin=$(git -C "$C" rev-parse HEAD)
printf '{"plugins":[{"name":"demo","source":{"source":"git-subdir","url":"%s","sha":"%s","path":"plugins/demo"}}]}\n' \
  "$(git -C "$C" remote get-url origin)" "$pin" >>"$C/.claude-plugin/marketplace.json"
echo next >>"$C/plugins/demo/run"
git -C "$C" add plugins .claude-plugin && git -C "$C" commit -qm 'fix(demo): update run'
merge=$(git -C "$C" rev-parse HEAD)
git -C "$C" commit --allow-empty -qm 'unrelated tip'
git -C "$C" push -q origin main
export STUB_GH_OUT="7 $merge $TIP"
out=$(runordinary); rc=$?
chk 'pending plugin delivery never fails closeout' 0 "$rc"
has 'closeout compares the PR merge against the latest pin' "$out" "plugin delivery: demo: pin excludes ${merge:0:8}"
hasnot 'never runs the checkout report' "$out" 'RuntimeError'
has 'an author gets a candidate without waiting a day' "$out" 'prepare_release.py demo 0.1.1'
echo later >>"$C/plugins/demo/run"
git -C "$C" commit -qam 'perf(demo): improve run'
second=$(git -C "$C" rev-parse HEAD)
git -C "$C" push -q origin main
git -C "$C" worktree add -q -b demo-second "$TMP/ordinary-delivery/second" "$second"
out=$(STUB_SECOND_PR="8 $second $second" runordinary "$W" "$TMP/ordinary-delivery/second")
has 'first merge keeps its own delivery result' "$out" "plugin delivery: demo: pin excludes ${merge:0:8}"
has 'second merge gets its own delivery result in the same checkout' "$out" "plugin delivery: demo: pin excludes ${second:0:8}"
has 'the next author sees both changes since the pin' "$out" "git diff $pin..$second -- plugins/demo/"
export STUB_GH_OUT="7 $S $TIP"
out=$(runordinary)
hasnot 'unrelated PR has no delivery chatter' "$out" 'plugin delivery:'

ordinaryfix ordinary-descendant
PRHEAD=$(git -C "$C" commit-tree "$TIP^{tree}" -p "$TIP" -m 'follow-up on same PR')
export STUB_GH_OUT="7 $S $PRHEAD"
out=$(runordinary)
has "reconciled ordinary descendant head activates its merge" "$out" "activation: checkout current"
if git -C "$C" merge-base --is-ancestor "$S" HEAD; then
  ok "descendant proof leaves canonical HEAD containing merge"
else
  no "descendant proof leaves canonical HEAD containing merge"
fi
chk "descendant proof invokes the normal helper once" "--repo $C" "$(cat "$FRESHEN_CALLS")"

ordinaryfix ordinary-route
out=$(STUB_ROUTE_CLASS=ambiguous runordinary)
has "ordinary activation preserves route refusal" "$out" "repo route ambiguous; skipped before mutation"
hasnot "route refusal never claims current" "$out" "activation: checkout current"
chk "route refusal leaves HEAD unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"

ordinaryfix ordinary-parked
git -C "$C" switch -q -c active-work
out=$(runordinary)
has "ordinary activation retains parked-branch refusal" "$out" "parked on 'active-work'"
chk "ordinary activation never switches an active checkout" active-work "$(git -C "$C" branch --show-current)"
chk "parked checkout HEAD is unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"
hasnot "parked checkout never claims current" "$out" "activation: checkout current"

# Tree-proof reconciliation moves the branch before activation. A new commit in
# the helper's network window must not let that now-stale proof remove the tree.
S=$(mkfix ordinary-tree-race)
C="$TMP/ordinary-tree-race/repo"; W="$TMP/ordinary-tree-race/wt"
git -C "$C" reset -q --keep "$S~1"
export STUB_GH_OUT="7 $S"
out=$(cd "$TMP" && STUB_FRESHEN_RACE="$W" DRY_RUN=0 bash "$ORDINARY_SCRIPT" "$W" 2>&1); rc=$?
chk "tree-proof closeout refuses a commit during activation" 1 "$rc"
has "tree-proof race names the stale proof" "$out" "worktree changed during closeout"
if [ -d "$W" ]; then
  ok "tree-proof race preserves the worktree"
  chk "tree-proof race preserves local work" "POST-PROOF WORK" "$(cat "$W/post-proof.txt")"
else
  no "tree-proof race preserves the worktree"
  no "tree-proof race preserves local work"
fi
chk "tree-proof race leaves the new commit on its branch" 1 "$(git -C "$C" rev-list --count "$S..refs/heads/feat")"

ordinaryfix ordinary-progress
printf '%s\n' "$S" >"$C/.git/MERGE_HEAD"
out=$(runordinary)
has "ordinary activation retains in-progress refusal" "$out" "rebase/merge in progress, not touched"
chk "in-progress checkout HEAD is unchanged" "$before" "$(git -C "$C" rev-parse HEAD)"
chk "in-progress state is untouched" "$S" "$(cat "$C/.git/MERGE_HEAD")"
hasnot "in-progress checkout never claims current" "$out" "activation: checkout current"
unset STUB_SYSTEMCTL_CALLS

# --- 46. a lock left by a killed git probe: stale ones are cleared before the reset --
# (dotfiles#1590). The branch ref lock is the one `reset --soft` must take, so
# without the clearance this closeout fails at the reset; the planted negative
# below shows exactly that for a FRESH lock, which the helper must keep.
unset STUB_SYSTEMCTL_CALLS STUB_SYSTEMCTL_FF
S=$(mkfix lockstale); export STUB_GH_OUT="7 $S"
LS_GD=$(realpath "$TMP/lockstale/repo/.git/worktrees/wt"); LS_CD=$(realpath "$TMP/lockstale/repo/.git")
for f in "$LS_GD/index.lock" "$LS_CD/refs/heads/feat.lock" "$LS_CD/packed-refs.lock"; do
  : >"$f"; touch -d "@$(( $(date +%s) - 120 ))" "$f"
done
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/lockstale/wt" 2>&1); rc=$?
chk "stale locks: closeout exits 0" 0 "$rc"
# the second count is masked: the plant and the helper read `date` separately
has "stale locks: index.lock cleared with its proof" "$(sed -E 's/\(([0-9]+)s old, /(Ns old, /' <<<"$out")" "cleared: $LS_GD/index.lock (Ns old, 0 bytes, no process holds it open, no git on this worktree)"
has "stale locks: the branch ref lock cleared" "$out" "cleared: $LS_CD/refs/heads/feat.lock ("
has "stale locks: packed-refs.lock cleared" "$out" "cleared: $LS_CD/packed-refs.lock ("
has "stale locks: the reset then succeeds" "$out" "=> reconciled to $S"
[ -d "$TMP/lockstale/wt" ] && no "stale locks: worktree removed" || ok "stale locks: worktree removed"
[ -e "$LS_CD/refs/heads/feat.lock" ] && no "stale locks: ref lock gone" || ok "stale locks: ref lock gone"
[ -e "$LS_CD/packed-refs.lock" ] && no "stale locks: packed-refs.lock gone" || ok "stale locks: packed-refs.lock gone"

# --- 47. PLANTED NEGATIVE: a fresh lock is kept and the reset refuses ----------
S=$(mkfix lockfresh); export STUB_GH_OUT="7 $S"
LF_CD=$(realpath "$TMP/lockfresh/repo/.git")
: >"$LF_CD/refs/heads/feat.lock"
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/lockfresh/wt" 2>&1); rc=$?
chk "fresh lock: closeout exits 1" 1 "$rc"
has "fresh lock: kept as fresh" "$out" "kept: $LF_CD/refs/heads/feat.lock (fresh: "
has "fresh lock: the reset refuses" "$out" "!! FAILED: reset --soft $S"
[ -e "$LF_CD/refs/heads/feat.lock" ] && ok "fresh lock: still present" || no "fresh lock: still present"
[ -d "$TMP/lockfresh/wt" ] && ok "fresh lock: worktree untouched" || no "fresh lock: worktree untouched"

# --- 48. dry run plans the clearance and removes nothing ------------------------
S=$(mkfix lockdry); export STUB_GH_OUT="7 $S"
LD_GD=$(realpath "$TMP/lockdry/repo/.git/worktrees/wt")
: >"$LD_GD/index.lock"; touch -d "@$(( $(date +%s) - 120 ))" "$LD_GD/index.lock"
out=$(DRY_RUN=1 bash "$SCRIPT" "$TMP/lockdry/wt" 2>&1)
has "dry run: plans the rm" "$out" "would: rm $LD_GD/index.lock ("
[ -e "$LD_GD/index.lock" ] && ok "dry run: lock untouched" || no "dry run: lock untouched"

# ---- what a removal must not lose (hov-stack#384) ---------------------------------
# `worktree remove` deletes gitignored files even without --force; .claude/deliverables/
# is ignored on the operator's machine (here via the shared info/exclude, which leaves
# the tracked tree, and so the merge proof, as every case above has it).

# --- 49. an ignored deliverable is copied out before the worktree goes ------------
S=$(mkfix deliv); export STUB_GH_OUT="7 $S"
printf '.claude/deliverables/\n' >>"$TMP/deliv/repo/.git/info/exclude"
mkdir -p "$TMP/deliv/wt/.claude/deliverables/seo"
printf 'the only copy\n' >"$TMP/deliv/wt/.claude/deliverables/seo/report.html"
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/deliv/wt" 2>&1); rc=$?
chk "deliverable: closeout exits 0" 0 "$rc"
has "deliverable: reports the copy" "$out" "ok: copied 1 ignored deliverable file(s) to $TMP/deliv/repo/.claude/deliverables/from-worktrees/wt"
[ -d "$TMP/deliv/wt" ] && no "deliverable: worktree removed" || ok "deliverable: worktree removed"
grep -qx 'the only copy' "$TMP/deliv/repo/.claude/deliverables/from-worktrees/wt/seo/report.html" 2>/dev/null \
  && ok "deliverable: the copy survived the removal" || no "deliverable: the copy survived the removal"

# --- 50. PLANTED NEGATIVE: a copy that cannot be made keeps the worktree ----------
S=$(mkfix delivfail); export STUB_GH_OUT="7 $S"
printf '.claude/deliverables/\n' >>"$TMP/delivfail/repo/.git/info/exclude"
mkdir -p "$TMP/delivfail/repo/.claude/deliverables" "$TMP/delivfail/wt/.claude/deliverables"
: >"$TMP/delivfail/repo/.claude/deliverables/from-worktrees"   # a file where the dir must go
printf 'must survive\n' >"$TMP/delivfail/wt/.claude/deliverables/report.md"
out=$(DRY_RUN=0 bash "$SCRIPT" "$TMP/delivfail/wt" 2>&1); rc=$?
chk "failed copy: closeout exits 1" 1 "$rc"
has "failed copy: says why" "$out" "REFUSE (ignored deliverables could not be copied out; worktree kept)"
grep -qx 'must survive' "$TMP/delivfail/wt/.claude/deliverables/report.md" 2>/dev/null \
  && ok "failed copy: worktree and deliverable kept" || no "failed copy: worktree and deliverable kept"
git -C "$TMP/delivfail/repo" rev-parse --verify -q refs/heads/feat >/dev/null \
  && ok "failed copy: branch kept" || no "failed copy: branch kept"

# --- 51. PLANTED NEGATIVE: a Claude session holding the worktree refuses an outside run
S=$(mkfix held); export STUB_GH_OUT="7 $S"
mkdir -p "$TMP/h-held/jobs/j1"
printf '{"state":"working","name":"idle ideation","cwd":"%s","worktreePath":"%s"}\n' \
  "$TMP/held/repo" "$TMP/held/wt" >"$TMP/h-held/jobs/j1/state.json"
before=$(git -C "$TMP/held/wt" rev-parse HEAD)
out=$(WT_CLAUDE_HOME="$TMP/h-held" DRY_RUN=0 bash "$SCRIPT" "$TMP/held/wt" 2>&1); rc=$?
chk "session hold: exits 1" 1 "$rc"
has "session hold: names the job" "$out" 'REFUSE (a Claude session holds this worktree: job j1 "idle ideation" is working)'
[ -d "$TMP/held/wt" ] && ok "session hold: worktree kept" || no "session hold: worktree kept"
chk "session hold: refused before the pointer moved" "$before" "$(git -C "$TMP/held/wt" rev-parse HEAD)"

# --- 52. from inside, the holding session is the caller and is not refused --------
S=$(mkfix heldin); export STUB_GH_OUT="7 $S"
mkdir -p "$TMP/h-heldin/jobs/j1"
printf '{"state":"working","name":"me","cwd":"%s","worktreePath":"%s"}\n' \
  "$TMP/heldin/repo" "$TMP/heldin/wt" >"$TMP/h-heldin/jobs/j1/state.json"
out=$(cd "$TMP/heldin/wt" && WT_CLAUDE_HOME="$TMP/h-heldin" DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "inside, held by itself: exits 0" 0 "$rc"
has "inside, held by itself: still reconciles" "$out" "safe to close"
hasnot "inside, held by itself: no session refusal" "$out" "a Claude session holds"

# --- 53. from outside, a transcript filed elsewhere that drives the worktree
#         refuses another session's run, and never the caller's own (#394) --------
S=$(mkfix heldfar); export STUB_GH_OUT="7 $S"
H="$TMP/h-heldfar"; T="$H/projects/-launch/sid-a.jsonl"
mkdir -p "$H/jobs/j1" "$(dirname "$T")"
printf '{"state":"working","name":"entered","sessionId":"sid-a","cwd":"%s","linkScanPath":"%s"}\n' \
  "$TMP/heldfar/repo" "$T" >"$H/jobs/j1/state.json"
printf '{"type":"user","cwd":"%s","message":{"role":"user","content":"go"}}\n' "$TMP/heldfar/wt" >"$T"
before=$(git -C "$TMP/heldfar/wt" rev-parse HEAD)
out=$(CLAUDE_CODE_SESSION_ID=sid-b WT_CLAUDE_HOME="$H" WT_HOLD_CACHE_DIR="$TMP/hold-cache" \
  DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/heldfar/wt" 2>&1); rc=$?
chk "transcript elsewhere, another caller: exits 1" 1 "$rc"
has "transcript elsewhere, another caller: names the transcript" "$out" \
  "job j1 \"entered\" is working; its transcript $T names $TMP/heldfar/wt"
chk "transcript elsewhere, another caller: pointer unmoved" "$before" "$(git -C "$TMP/heldfar/wt" rev-parse HEAD)"
out=$(CLAUDE_CODE_SESSION_ID=sid-a WT_CLAUDE_HOME="$H" WT_HOLD_CACHE_DIR="$TMP/hold-cache" \
  DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/heldfar/wt" 2>&1); rc=$?
chk "transcript elsewhere, the caller's own: exits 0" 0 "$rc"
hasnot "transcript elsewhere, the caller's own: no session refusal" "$out" "a Claude session holds"
chk "transcript elsewhere, the caller's own: pointer moved" "$S" "$(git -C "$TMP/heldfar/wt" rev-parse HEAD)"

# --- 53a. a done job bound to the worktree within its resumable window refuses
#          another caller's run, and never the job's own closeout (hov-stack#793)
S=$(mkfix heldresume); export STUB_GH_OUT="7 $S"
H="$TMP/h-heldresume"; T="$H/projects/-launch/sid-r.jsonl"
mkdir -p "$H/jobs/j1" "$(dirname "$T")"
printf '{"state":"done","name":"waiting","sessionId":"sid-r","cwd":"%s","linkScanPath":"%s","lastTerminalAt":"%s"}\n' \
  "$TMP/heldresume/repo" "$T" "$(date -u -d '-5 hours' +%Y-%m-%dT%H:%M:%S.000Z)" >"$H/jobs/j1/state.json"
printf '{"type":"worktree-state","worktreeSession":{"worktreePath":"%s","sessionId":"sid-r"},"sessionId":"sid-r"}\n' \
  "$TMP/heldresume/wt" >"$T"
touch -d '-5 hours' "$T"
before=$(git -C "$TMP/heldresume/wt" rev-parse HEAD)
out=$(CLAUDE_CODE_SESSION_ID=sid-b WT_CLAUDE_HOME="$H" WT_HOLD_CACHE_DIR="$TMP/hold-cache" \
  DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/heldresume/wt" 2>&1); rc=$?
chk "resumable done job, another caller: exits 1" 1 "$rc"
has "resumable done job, another caller: names the job and binding" "$out" \
  "job j1 \"waiting\" is done and can be resumed: its last turn ended 5.0h ago; its transcript $T binds it to $TMP/heldresume/wt"
chk "resumable done job, another caller: pointer unmoved" "$before" "$(git -C "$TMP/heldresume/wt" rev-parse HEAD)"
out=$(CLAUDE_CODE_SESSION_ID=sid-r WT_CLAUDE_HOME="$H" WT_HOLD_CACHE_DIR="$TMP/hold-cache" \
  DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/heldresume/wt" 2>&1); rc=$?
chk "resumable done job, its own closeout: exits 0" 0 "$rc"
hasnot "resumable done job, its own closeout: no session refusal" "$out" "a Claude session holds"
chk "resumable done job, its own closeout: pointer moved" "$S" "$(git -C "$TMP/heldresume/wt" rev-parse HEAD)"

# --- 53b. wt-sweep's idle window (hov-stack#644): a mention 48 hours old holds
#          a plain run, and no longer holds --reconcile-only --idle-release-hours 24 --
S=$(mkfix idlefar); export STUB_GH_OUT="7 $S"
H="$TMP/h-idlefar"; T="$H/projects/-launch/sid-a.jsonl"; WT="$TMP/idlefar/wt"
mkdir -p "$H/jobs/j1" "$(dirname "$T")"
printf '{"state":"working","name":"toucher","sessionId":"sid-a","cwd":"%s","linkScanPath":"%s"}\n' \
  "$TMP/idlefar/repo" "$T" >"$H/jobs/j1/state.json"
printf '{"type":"assistant","timestamp":"%s","cwd":"%s","message":{"role":"assistant","content":[{"type":"tool_use","id":"t1","name":"Read","input":{"file_path":"%s"}}]}}\n' \
  "$(date -u -d '-48 hours' +%Y-%m-%dT%H:%M:%S.000Z)" "$TMP" "$WT/one.txt" >"$T"
touch -d '-48 hours' "$T"
before=$(git -C "$WT" rev-parse HEAD)
out=$(CLAUDE_CODE_SESSION_ID=sid-b WT_CLAUDE_HOME="$H" WT_HOLD_CACHE_DIR="$TMP/hold-cache" \
  DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$WT" 2>&1); rc=$?
chk "idle mention, no window: exits 1" 1 "$rc"
has "idle mention, no window: refuses as held" "$out" "REFUSE (a Claude session holds this worktree: job j1 \"toucher\" is working; its transcript $T names $WT/one.txt)"
chk "idle mention, no window: pointer unmoved" "$before" "$(git -C "$WT" rev-parse HEAD)"
out=$(CLAUDE_CODE_SESSION_ID=sid-b WT_CLAUDE_HOME="$H" WT_HOLD_CACHE_DIR="$TMP/hold-cache" \
  DRY_RUN=0 bash "$SCRIPT" --reconcile-only --idle-release-hours 24 "$WT" 2>&1); rc=$?
chk "idle mention, 24h window: exits 0" 0 "$rc"
has "idle mention, 24h window: says it is idle" "$out" "note: idle: job j1 \"toucher\" is working; its transcript $T names $WT/one.txt; last named 48h ago"
hasnot "idle mention, 24h window: no session refusal" "$out" "a Claude session holds"
chk "idle mention, 24h window: reconciled" "$S" "$(git -C "$WT" rev-parse HEAD)"
out=$(bash "$SCRIPT" --idle-release-hours 24 "$WT" 2>&1); rc=$?
chk "--idle-release-hours without --reconcile-only: usage error" 2 "$rc"
has "--idle-release-hours without --reconcile-only: says so" "$out" "works only with --reconcile-only"
out=$(bash "$SCRIPT" --reconcile-only --idle-release-hours soon "$WT" 2>&1); rc=$?
chk "--idle-release-hours with a non-number: usage error" 2 "$rc"

echo
settingsfix() {
  export STUB_SYSTEMCTL_CALLS="$TMP/settings-systemctl.calls"
  ordinaryfix "$1"
  git -C "$C" reset -q --keep origin/main
  mkdir -p "$C/lib" "$C/hooks" "$TMP/$1/cfg"
  printf 'fixture\n' >"$C/lib/settings-apply.js"
  printf 'fixture\n' >"$C/hooks/fixture"
  cat >"$C/sync.sh" <<'SETTINGS_STUB'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$SETTINGS_CALLS"
[ "${SETTINGS_SLEEP:-0}" = 0 ] || sleep 5
echo "settings: ${SETTINGS_STATUS:-applied 2}"
exit "${SETTINGS_RC:-0}"
SETTINGS_STUB
  chmod +x "$C/sync.sh"
  git -C "$C" add sync.sh lib/settings-apply.js hooks/fixture
  git -C "$C" commit -qm 'settings activation fixture'
  git -C "$C" push -q origin main
  git -C "$C" reset -q --keep "$S~1"
  export CLAUDE_HOME="$TMP/$1/cfg" SETTINGS_CALLS="$TMP/$1/settings.calls"
  ln -s "$C/hooks" "$CLAUDE_HOME/hooks"
  : >"$SETTINGS_CALLS"
}
settingsfix settings-fresh
out=$(runordinary); rc=$?
chk 'settings post-freshen closeout succeeds' 0 "$rc"
chk 'settings post-freshen called exactly once' 'apply-settings --quiet' "$(cat "$SETTINGS_CALLS")"
has 'settings post-freshen reports apply' "$out" 'activation: settings applied 2'
chk 'settings retains one checkout current line' 1 "$(printf '%s\n' "$out" | grep -c -F 'activation: checkout current')"
: >"$SETTINGS_CALLS"
out=$(runordinary)
chk 'settings already-current called once' 'apply-settings --quiet' "$(cat "$SETTINGS_CALLS")"
: >"$SETTINGS_CALLS"
out=$(cd "$W" && DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
chk 'settings preview invokes nothing' '' "$(cat "$SETTINGS_CALLS")"
has 'settings preview prints command' "$out" "would: $C/sync.sh apply-settings"
out=$(SETTINGS_RC=1 runordinary); rc=$?
chk 'settings failure keeps closeout successful' 0 "$rc"
has 'settings failure is explicit' "$out" '!! activation: settings apply failed (rc=1;'
out=$(WT_DONE_SETTINGS_TIMEOUT=1 SETTINGS_SLEEP=1 runordinary)
has 'settings timeout is explicit' "$out" '!! activation: settings apply failed (rc=124;'
out=$(SETTINGS_STATUS='unchanged; 1 conflict(s), see sync.sh check' runordinary)
has 'settings conflict is explicit' "$out" '!! activation: settings unchanged; 1 conflict(s)'
# A member's install (./setup keeps the record, sync.sh none): closeout runs ./setup --sync --no-pull
# in place of sync.sh apply-settings, which would write the gate stamp and silence the backstop.
SETUP_CALLS="$TMP/settings-fresh/setup.calls"
export SETUP_CALLS
cat >"$C/setup" <<'SETUP_STUB'
#!/usr/bin/env bash
printf '%s|%s\n' "$*" "${CLAUDE_CONFIG_DIR:-}" >>"$SETUP_CALLS"
echo "sync: ${SETUP_STATE:-current}: fixture"
exit "${SETUP_RC:-0}"
SETUP_STUB
chmod +x "$C/setup"
mkdir -p "$CLAUDE_HOME/.hov-stack"
printf '{}\n' >"$CLAUDE_HOME/.hov-stack/setup-settings-base.json"
: >"$SETTINGS_CALLS"; : >"$SETUP_CALLS"
out=$(runordinary)
has 'member install: closeout runs setup --sync --no-pull on the config dir' "$(cat "$SETUP_CALLS")" "--sync --no-pull|$CLAUDE_HOME"
chk 'member install: sync.sh apply-settings is not run' '' "$(cat "$SETTINGS_CALLS")"
has 'member install: reports the sync line' "$out" 'activation: settings sync: current: fixture'
hasnot 'member install: a current sync is not flagged' "$out" '!! activation: settings'
out=$(SETUP_STATE=warning runordinary)
has 'member install: a warning is flagged' "$out" '!! activation: settings sync: warning: fixture'
out=$(SETUP_STATE=blocked SETUP_RC=1 runordinary)
has 'member install: a refusal is flagged' "$out" '!! activation: settings sync: blocked: fixture'
out=$(cd "$W" && DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
has 'member install: preview names setup' "$out" "would: $C/setup --sync --no-pull"
# Planted negatives: an owner host (sync.sh's record) and a host with no record keep sync.sh.
printf '{}\n' >"$CLAUDE_HOME/.hov-stack/settings-base.json"
: >"$SETTINGS_CALLS"; : >"$SETUP_CALLS"
out=$(runordinary)
chk 'owner host: sync.sh apply-settings still runs' 'apply-settings --quiet' "$(cat "$SETTINGS_CALLS")"
hasnot 'owner host: setup is not asked to merge' "$(cat "$SETUP_CALLS")" '--no-pull'
rm -f "$CLAUDE_HOME/.hov-stack/settings-base.json" "$CLAUDE_HOME/.hov-stack/setup-settings-base.json"
: >"$SETTINGS_CALLS"; : >"$SETUP_CALLS"
out=$(runordinary)
chk 'no-record host: sync.sh apply-settings still runs' 'apply-settings --quiet' "$(cat "$SETTINGS_CALLS")"
hasnot 'no-record host: setup is not asked to merge' "$(cat "$SETUP_CALLS")" '--no-pull'
rm -f "$C/setup"
unlink "$CLAUDE_HOME/hooks"
mkdir "$CLAUDE_HOME/hooks"
: >"$SETTINGS_CALLS"
out=$(runordinary)
chk 'non-harness repo does not apply' '' "$(cat "$SETTINGS_CALLS")"
hasnot 'non-harness repo has no settings activation line' "$out" 'activation: settings'
unset CLAUDE_HOME SETTINGS_CALLS

# Native refresh is optional, but a skipped compiler or timeout is not success.
settingsfix native-refresh
mkdir -p "$C/scripts" "$C/lib" "$CLAUDE_HOME/.hov-stack/bin"
: >"$C/lib/native-targets.js"
: >"$CLAUDE_HOME/.hov-stack/bin/hov-hooks.current"
cat >"$C/scripts/build-native.mjs" <<'NATIVE_FIXTURE'
import assert from 'node:assert/strict';
assert.deepEqual(process.argv.slice(2), ['--if-stale', '--best-effort']);
if (process.env.NATIVE_TEST === 'slow') setTimeout(() => {}, 5000);
else if (process.env.NATIVE_TEST === 'skip') console.log('native: skipped (no compiler)');
else console.log('hov-hooks: up-to-date');
NATIVE_FIXTURE
unset WT_DONE_SKIP_NATIVE WT_DONE_NATIVE_TIMEOUT HOV_NATIVE_BIN_DIR
out=$(runordinary)
has 'native activation reports success' "$out" 'activation: native (hov-hooks: up-to-date)'
out=$(NATIVE_TEST=skip runordinary); rc=$?
chk 'missing compiler never fails closeout' 0 "$rc"
has 'missing compiler warns instead of claiming success' "$out" '!! activation: native: skipped (no compiler)'
out=$(WT_DONE_NATIVE_TIMEOUT=0.2 NATIVE_TEST=slow runordinary); rc=$?
chk 'native timeout never fails closeout' 0 "$rc"
has 'native timeout honors the override' "$out" '!! activation: native rebuild failed (rc=124;'
out=$(cd "$W" && DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
has 'native preview reports the full rebuild budget' "$out" 'timeout --kill-after=5 600 node'
out=$(WT_DONE_SKIP_NATIVE=1 runordinary)
hasnot 'native opt-out skips the build' "$out" 'activation: native'
unset CLAUDE_HOME SETTINGS_CALLS

# Compiled Rust hov-search refresh mirrors native_activation: optional unless already installed,
# skipped compiler or timeout warns without failing closeout.
settingsfix hov-search-refresh
mkdir -p "$C/scripts" "$C/tools/hov-search" "$TMP/hov-search-refresh/bin"
: >"$C/tools/hov-search/Cargo.toml"
HS_BIN="$TMP/hov-search-refresh/bin/hov-search"
printf '#!/bin/sh\nexit 0\n' >"$HS_BIN"
chmod +x "$HS_BIN"
cat >"$C/scripts/install-hov-search.sh" <<'HS_FIXTURE'
#!/usr/bin/env bash
set -euo pipefail
case "${HS_TEST:-ok}" in
  slow) sleep 5 ;;
  skip) echo 'hov-search: skipped (cargo not on PATH)' ;;
  *) echo "hov-search: up-to-date ($*)" ;;
esac
HS_FIXTURE
chmod +x "$C/scripts/install-hov-search.sh"
unset WT_DONE_SKIP_HOV_SEARCH WT_DONE_HOV_SEARCH_TIMEOUT HOV_SEARCH_AUTO_BUILD
out=$(HOV_SEARCH_BIN="$HS_BIN" runordinary)
has 'hov-search activation reports up-to-date' "$out" 'activation: hov-search (hov-search: up-to-date'
out=$(HOV_SEARCH_BIN="$HS_BIN" HS_TEST=skip runordinary); rc=$?
chk 'missing cargo never fails closeout' 0 "$rc"
has 'missing cargo warns instead of claiming success' "$out" '!! activation: hov-search: skipped (cargo not on PATH)'
out=$(HOV_SEARCH_BIN="$HS_BIN" WT_DONE_HOV_SEARCH_TIMEOUT=0.2 HS_TEST=slow runordinary); rc=$?
chk 'hov-search timeout never fails closeout' 0 "$rc"
has 'hov-search timeout honors the override' "$out" '!! activation: hov-search rebuild failed (rc=124;'
out=$(cd "$W" && HOV_SEARCH_BIN="$HS_BIN" DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
has 'hov-search preview reports the full rebuild budget' "$out" 'timeout --kill-after=5 600 bash'
out=$(HOV_SEARCH_BIN="$HS_BIN" WT_DONE_SKIP_HOV_SEARCH=1 runordinary)
hasnot 'hov-search opt-out skips the build' "$out" 'activation: hov-search'
out=$(HOV_SEARCH_BIN="$TMP/hov-search-refresh/bin/missing-hov-search" runordinary)
hasnot 'uninstalled hov-search skips without building' "$out" 'activation: hov-search'
unset CLAUDE_HOME SETTINGS_CALLS HS_BIN

# hov-guard's rm stand-in is rebuilt the same way, and only where it is already installed:
# closeout never installs it or switches it on.
settingsfix hov-guard-rm-refresh
mkdir -p "$C/scripts" "$TMP/hov-guard-rm-refresh/bin"
HG_DIR="$TMP/hov-guard-rm-refresh/bin"
printf '#!/bin/sh\nexit 0\n' >"$HG_DIR/rm"
chmod +x "$HG_DIR/rm"
cat >"$C/scripts/install-hov-guard-rm.sh" <<'HG_FIXTURE'
#!/usr/bin/env bash
set -euo pipefail
case "${HG_TEST:-ok}" in
  slow) sleep 5 ;;
  skip) echo 'hov-guard rm: skipped (go not on PATH)' ;;
  *) echo "hov-guard rm: up-to-date ($*)" ;;
esac
HG_FIXTURE
chmod +x "$C/scripts/install-hov-guard-rm.sh"
unset WT_DONE_SKIP_HOV_GUARD_RM WT_DONE_HOV_GUARD_RM_TIMEOUT
out=$(HOV_GUARD_RM_DIR="$HG_DIR" runordinary)
has 'hov-guard rm activation reports up-to-date' "$out" "activation: hov-guard rm (hov-guard rm: up-to-date (--if-stale --best-effort --dir $HG_DIR)"
out=$(HOV_GUARD_RM_DIR="$HG_DIR" HG_TEST=skip runordinary); rc=$?
chk 'missing go never fails closeout' 0 "$rc"
has 'missing go warns instead of claiming success' "$out" '!! activation: hov-guard rm: skipped (go not on PATH)'
out=$(HOV_GUARD_RM_DIR="$HG_DIR" WT_DONE_HOV_GUARD_RM_TIMEOUT=0.2 HG_TEST=slow runordinary); rc=$?
chk 'hov-guard rm timeout never fails closeout' 0 "$rc"
has 'hov-guard rm timeout honors the override' "$out" '!! activation: hov-guard rm rebuild failed (rc=124;'
out=$(cd "$W" && HOV_GUARD_RM_DIR="$HG_DIR" DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
has 'hov-guard rm preview names the rebuild' "$out" "install-hov-guard-rm.sh' --if-stale --best-effort --dir '$HG_DIR'"
out=$(HOV_GUARD_RM_DIR="$HG_DIR" WT_DONE_SKIP_HOV_GUARD_RM=1 runordinary)
hasnot 'hov-guard rm opt-out skips the build' "$out" 'activation: hov-guard rm'
out=$(HOV_GUARD_RM_DIR="$TMP/hov-guard-rm-refresh/not-installed" runordinary)
hasnot 'a stand-in that was never installed is not built' "$out" 'hov-guard rm'
unset CLAUDE_HOME SETTINGS_CALLS HG_DIR

# --- 53b. skills activation: once the merge is current in a checkout that holds a
#          skills-localize input, the installed copy's `apply` runs; any other
#          checkout gets nothing. Until 2026-11-14 nothing on the merge path ran it,
#          so merged Codex forks, agents-layer copies and skills-patches overlays
#          stayed stale until the 03:00 jsm run. A failure is reported and never
#          fails the closeout, the same contract as the settings apply above.
skillsfix(){
  ordinaryfix "$1"
  CR=$(readlink -f "$C")
  export SKILLS_CALLS="$TMP/$1/skills.calls"
  : >"$SKILLS_CALLS"
}
two_calls=$(printf 'sources\napply')
# A preview of a checkout that is not current yet names both the freshen and the apply.
skillsfix skills-preview-stale
out=$(cd "$W" && SKILLS_SOURCES="$CR/plugins/hov-stack/skills" DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
has 'skills stale preview names the freshen' "$out" "launchpad-freshen.sh --repo '$C' (safe fast-forward"
has 'skills stale preview names the apply' "$out" "would: $WT_DONE_SKILLS_LOCALIZE apply ($CR/plugins/hov-stack/skills is in $C)"
chk 'skills stale preview only asks for sources' 'sources' "$(cat "$SKILLS_CALLS")"
skillsfix skills-fresh
# The sibling is a near-miss prefix: $CR-sibling is not inside $CR.
export SKILLS_SOURCES="$CR-sibling/skills
/elsewhere/skills
$CR/plugins/hov-stack/skills"
out=$(runordinary); rc=$?
chk 'skills post-freshen closeout succeeds' 0 "$rc"
chk 'skills post-freshen asks for sources, then applies once' "$two_calls" "$(cat "$SKILLS_CALLS")"
has 'skills post-freshen reports the apply' "$out" 'activation: skills applied (0 change(s), 0 fork(s) synced)'
chk 'skills post-freshen prints one skills line' 1 "$(printf '%s\n' "$out" | grep -c -F 'activation: skills')"
hasnot 'skills clean apply raises no alarm' "$out" '!! activation: skills'
: >"$SKILLS_CALLS"
out=$(runordinary)
chk 'skills already-current applies once' "$two_calls" "$(cat "$SKILLS_CALLS")"
: >"$SKILLS_CALLS"
out=$(cd "$W" && DRY_RUN=1 bash "$ORDINARY_SCRIPT" 2>&1)
chk 'skills preview only asks for sources' 'sources' "$(cat "$SKILLS_CALLS")"
has 'skills preview prints the apply it would run' "$out" "would: $WT_DONE_SKILLS_LOCALIZE apply ($CR/plugins/hov-stack/skills is in $C)"
out=$(SKILLS_APPLY_OUT="$(printf 'localized (claude): x/SKILL.md\nretired (moved to .trash): y\ndropped claude layer state: q\nretirement from retired-skills.txt: y\ndeployed codex fork: z\nskills-localize: done')" runordinary)
has 'skills apply counts changes and forks' "$out" 'activation: skills applied (3 change(s), 1 fork(s) synced)'
out=$(SKILLS_APPLY_RC=1 SKILLS_APPLY_OUT="$(printf 'ERROR: could not write claude x/SKILL.md\nskills-localize: completed WITH ERRORS')" runordinary); rc=$?
chk 'skills failure keeps the closeout successful' 0 "$rc"
has 'skills failure names rc and the first error' "$out" \
  "!! activation: skills apply failed (rc=1; 124 means timeout): ERROR: could not write claude x/SKILL.md; $WT_DONE_SKILLS_LOCALIZE --dry-run shows why"
out=$(WT_DONE_SKILLS_TIMEOUT=1 SKILLS_APPLY_SLEEP=1 runordinary); rc=$?
chk 'skills timeout keeps the closeout successful' 0 "$rc"
has 'skills timeout is explicit' "$out" '!! activation: skills apply failed (rc=124;'
out=$(SKILLS_APPLY_OUT="$(printf 'DRIFT: claude x/SKILL.md was edited after skills-localize wrote it - left alone\nconflict (codex): x/SKILL.md - upstream changed it; kept our side\nskills-localize: done')" runordinary)
has 'skills drift left after apply is explicit' "$out" \
  "!! activation: skills applied, but 2 problem line(s) remain (first: DRIFT: claude x/SKILL.md was edited after skills-localize wrote it - left alone); $WT_DONE_SKILLS_LOCALIZE --dry-run shows them"
out=$(SKILLS_APPLY_OUT="$(printf 'hov-skills compile (84.2ms): targets=3 compiled=2 unchanged=180 symlinked=0 removed=0 retired_skipped=0 skill_mds_localized=0 subagents_localized=0 tier1=0 tier2=0 tier3=0 (fast=0 merged=0 conflicts=0)\ndeployed codex fork: z\nskills-localize: done')" runordinary)
has 'skills apply reports hov-skills compiled/unchanged counts' "$out" \
  'activation: skills applied (hov-skills: 2 compiled, 180 unchanged, 1 fork(s) synced)'
out=$(SKILLS_APPLY_OUT="$(printf '  MERGE CONFLICT (kept ours): claude foo/SKILL.md\n  COLLISION: target claude: unowned bar\nskills-localize: done')" runordinary)
has 'skills apply surfaces indented hov-skills conflict and collision lines' "$out" \
  '!! activation: skills applied, but 2 problem line(s) remain'
: >"$SKILLS_CALLS"
out=$(SKILLS_SOURCES_RC=1 runordinary); rc=$?
chk 'skills sources failure keeps the closeout successful' 0 "$rc"
chk 'skills sources failure never applies' 'sources' "$(cat "$SKILLS_CALLS")"
has 'skills sources failure is reported, not taken as "not a source"' "$out" \
  "!! activation: skills not applied (skills-localize.sh sources failed, rc=1; 124 means timeout); run $WT_DONE_SKILLS_LOCALIZE apply"
out=$(WT_DONE_SKILLS_SOURCES_TIMEOUT=1 SKILLS_SOURCES_SLEEP=1 runordinary)
has 'skills sources timeout is reported' "$out" '!! activation: skills not applied (skills-localize.sh sources failed, rc=124;'
: >"$SKILLS_CALLS"
out=$(SKILLS_SOURCES_RC=2 runordinary)
chk 'skills older reconciler never applies' 'sources' "$(cat "$SKILLS_CALLS")"
has 'skills older reconciler says so' "$out" 'activation: skills n/a (the installed skills-localize.sh has no sources mode'
hasnot 'skills older reconciler is not an alarm' "$out" '!! activation: skills'
: >"$SKILLS_CALLS"
out=$(SKILLS_SOURCES="$CR-sibling/skills
ERROR: $CR/lib/overlay.sh is missing
/elsewhere/skills" runordinary)
chk 'non-source repo only asks for sources' 'sources' "$(cat "$SKILLS_CALLS")"
hasnot 'non-source repo has no skills line' "$out" 'activation: skills'
# Only stdout is the path list: a diagnostic on stderr that names a path inside the
# checkout is not an input.
: >"$SKILLS_CALLS"
out=$(SKILLS_SOURCES=/elsewhere/skills SKILLS_SOURCES_ERR="$CR/plugins/hov-stack/skills" runordinary)
chk 'sources stderr is not read as a path' 'sources' "$(cat "$SKILLS_CALLS")"
: >"$SKILLS_CALLS"
out=$(WT_DONE_SKILLS_LOCALIZE="$TMP/no-such-localize" runordinary); rc=$?
chk 'no installed reconciler: closeout succeeds' 0 "$rc"
hasnot 'no installed reconciler: no skills line' "$out" 'activation: skills'
# The default is the copy installed under CLAUDE_HOME, never one beside wt-done: a
# worktree's copy would deploy that worktree's files. The decoy sibling must not run.
mkdir -p "$TMP/skills-home/scripts"
cp "$TMP/skills-localize-stub" "$TMP/skills-home/scripts/skills-localize.sh"
printf '#!/usr/bin/env bash\nprintf "DECOY %%s\\n" "$*" >>"$SKILLS_CALLS"\n' >"$INSTALLED/skills-localize.sh"
chmod +x "$INSTALLED/skills-localize.sh"
: >"$SKILLS_CALLS"
out=$(unset WT_DONE_SKILLS_LOCALIZE; CLAUDE_HOME="$TMP/skills-home" SKILLS_TAG=x runordinary)
chk 'skills default runs the CLAUDE_HOME copy' "$(printf 'xsources\nxapply')" "$(cat "$SKILLS_CALLS")"
has 'skills default names the installed copy' "$out" 'activation: skills applied'
rm -f "$INSTALLED/skills-localize.sh"
# Format seam: the real script's `sources` output drives the gate (paths only, real
# paths, one per line). It runs under a fixture HOME and writes no state.
export REAL_LOCALIZE="$HERE/../scripts/skills-localize.sh" SEAM_HOME="$TMP/seam-home"
mkdir -p "$SEAM_HOME" "$C/plugins/hov-stack/skills" "$TMP/seam-elsewhere"
cat >"$TMP/skills-seam" <<'STUB'
#!/usr/bin/env bash
case "${1:-}" in
  sources) exec env -i PATH="$PATH" HOME="$SEAM_HOME" XDG_CONFIG_HOME="$SEAM_HOME/.config" \
             XDG_STATE_HOME="$SEAM_HOME/.local/state" SKILLS_LOCAL_DIR="$SEAM_LOCAL" \
             bash "$REAL_LOCALIZE" sources ;;
  *) printf '%s\n' "$*" >>"$SKILLS_CALLS"; echo 'skills-localize: done' ;;
esac
STUB
chmod +x "$TMP/skills-seam"
: >"$SKILLS_CALLS"
out=$(SEAM_LOCAL="$C/plugins/hov-stack/skills" WT_DONE_SKILLS_LOCALIZE="$TMP/skills-seam" runordinary)
chk 'seam: a skill folder inside the checkout applies' 'apply' "$(cat "$SKILLS_CALLS")"
: >"$SKILLS_CALLS"
out=$(SEAM_LOCAL="$TMP/seam-elsewhere" WT_DONE_SKILLS_LOCALIZE="$TMP/skills-seam" runordinary)
chk 'seam: no input inside the checkout, no apply' '' "$(cat "$SKILLS_CALLS")"
if [ ! -e "$SEAM_HOME/.local/state/skills-localize" ]; then ok 'seam: sources wrote no state'; else no 'seam: sources wrote no state'; fi
# Settings run before skills, each with its own line.
settingsfix skills-order
CR=$(readlink -f "$C")
out=$(SKILLS_SOURCES="$CR/x" runordinary)
chk 'settings line precedes the skills line' 'settings skills' \
  "$(printf '%s\n' "$out" | sed -n 's/^ *activation: \(settings\|skills\) .*/\1/p' | tr '\n' ' ' | sed 's/ $//')"
unset CLAUDE_HOME SETTINGS_CALLS SKILLS_SOURCES SKILLS_CALLS

# --- 54. a failed closeout fetch names git's reason, not "(offline?)" -----------
# repo_fetch_origin is sourced fail-soft from ../lib/repo-update.sh, so a wrong
# source path would quietly fall back; this asserts the wiring, not only the lib.
S=$(mkfix fetchwhy); export STUB_GH_OUT="7 $S"
git -C "$TMP/fetchwhy/repo" remote set-url origin "$TMP/fetchwhy/gone.git"
out=$(DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/fetchwhy/wt" 2>&1); rc=$?
has "a failed fetch names git's reason" "$out" \
    "fetch failed (fatal: '$TMP/fetchwhy/gone.git' does not appear to be a git repository); proceeding on cached refs"
hasnot "a failed fetch no longer guesses offline" "$out" "fetch failed (offline?)"
chk "reconciliation still proceeds on cached refs" 0 "$rc"

# --- 55. a docker container that bind-mounts the worktree (hov-stack#1413) -------
# On 2026-12-14 a removed worktree took a running Supabase stack's bind sources with
# it; at its next start docker re-created them as empty root-owned directories and
# Kong exited 127. From outside, wt-done refuses before anything moves; its twin
# with only a mount ABOVE the worktree is removed as before, so the guard cannot
# pass by refusing everything. A docker that cannot answer refuses too. From inside,
# it reconciles but must not call the worktree safe to close. --reconcile-only
# removes nothing and is not asked. The stand-in docker prints tab-separated
# "container state source" lines from DOCKER_ROWS as binds; DOCKER_DENY makes `ps`
# fail as a host without socket access does. Its answers are pinned in
# wt-container-hold.test.sh.
cat >"$TMP/fake-docker" <<'PY'
#!/usr/bin/env python3
import json, os, sys
rows = [l.split("\t") for l in os.environ.get("DOCKER_ROWS", "").splitlines() if l.strip()]
if sys.argv[1:2] == ["ps"]:
    if os.environ.get("DOCKER_DENY"):
        sys.exit(print("permission denied while trying to connect to the Docker daemon socket", file=sys.stderr) or 1)
    print("\n".join(r[0] for r in rows))
elif sys.argv[1:2] == ["inspect"]:
    for name, state, source in rows:
        print(json.dumps({"id": name, "name": "/" + name, "state": state,
                          "mounts": [{"Type": "bind", "Source": source, "Destination": "/m"}]}))
PY
chmod +x "$TMP/fake-docker"
S=$(mkfix cheld); export STUB_GH_OUT="7 $S"
before=$(git -C "$TMP/cheld/wt" rev-parse HEAD)
out=$(WT_DOCKER_BIN="$TMP/fake-docker" DOCKER_ROWS=$(printf 'sb_kong\trunning\t%s' "$TMP/cheld/wt/supabase/kong.yml") \
  DRY_RUN=0 bash "$SCRIPT" "$TMP/cheld/wt" 2>&1); rc=$?
chk "container hold, outside: exits 1" 1 "$rc"
has "container hold, outside: names the container" "$out" \
  "=> REFUSE (bind-mounted by docker container(s): sb_kong (running))"
[ -d "$TMP/cheld/wt" ] && ok "container hold, outside: worktree kept" || no "container hold, outside: worktree kept"
chk "container hold, outside: refused before the pointer moved" "$before" "$(git -C "$TMP/cheld/wt" rev-parse HEAD)"
git -C "$TMP/cheld/repo" rev-parse --verify -q refs/heads/feat >/dev/null \
  && ok "container hold, outside: branch kept" || no "container hold, outside: branch kept"

S=$(mkfix cfree); export STUB_GH_OUT="7 $S"
out=$(WT_DOCKER_BIN="$TMP/fake-docker" DOCKER_ROWS=$(printf 'up\trunning\t%s' "$TMP/cfree") \
  DRY_RUN=0 bash "$SCRIPT" "$TMP/cfree/wt" 2>&1); rc=$?
chk "mount above the worktree only: exits 0" 0 "$rc"
[ -d "$TMP/cfree/wt" ] && no "mount above the worktree only: worktree removed" \
                       || ok "mount above the worktree only: worktree removed"

S=$(mkfix cdeny); export STUB_GH_OUT="7 $S"
out=$(WT_DOCKER_BIN="$TMP/fake-docker" DOCKER_DENY=1 DRY_RUN=0 bash "$SCRIPT" "$TMP/cdeny/wt" 2>&1); rc=$?
chk "docker cannot answer, outside: exits 1" 1 "$rc"
has "docker cannot answer, outside: says so" "$out" "=> REFUSE (docker check unavailable (exit 2"
[ -d "$TMP/cdeny/wt" ] && ok "docker cannot answer, outside: worktree kept" \
                       || no "docker cannot answer, outside: worktree kept"

S=$(mkfix cin); export STUB_GH_OUT="7 $S"
out=$(cd "$TMP/cin/wt" && WT_DOCKER_BIN="$TMP/fake-docker" \
  DOCKER_ROWS=$(printf 'sb_studio\texited\t%s' "$TMP/cin/wt/supabase/snippets") DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "container hold, inside: exits 0" 0 "$rc"
chk "container hold, inside: still reconciled" 0 "$(git -C "$TMP/cin/wt" rev-list --count HEAD --not --remotes)"
has "container hold, inside: says it is not safe to close" "$out" \
  "!! not safe to close yet: bind-mounted by docker container(s): sb_studio (exited)."
hasnot "container hold, inside: never says safe to close" "$out" "=> safe to close"
hasnot "container hold, inside: never tells Agent View it can close" "$out" "Agent View can close"

# Pro review of #1415 (P2): proofs A and C anchor the tip before remove_worktree
# runs, and the anchor's success line used to say Agent View could close it. Each
# fixture publishes the PR's server ref so the anchor really is written.
S=$(mkfix cinhead 0 1); TIP=$(git -C "$TMP/cinhead/wt" rev-parse HEAD)
pullref cinhead "$TIP" 7
export STUB_GH_OUT="7 $S $TIP" STUB_GH_API_JSON=""
out=$(cd "$TMP/cinhead/wt" && WT_DOCKER_BIN="$TMP/fake-docker" \
  DOCKER_ROWS=$(printf 'sb_kong\trunning\t%s' "$TMP/cinhead/wt/supabase/kong.yml") DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "container hold, inside, proof A: exits 0" 0 "$rc"
has "container hold, inside, proof A: the anchor was written" "$out" "ok: anchored refs/remotes/pr-merged/feat"
has "container hold, inside, proof A: says it is not safe to close" "$out" \
  "!! not safe to close yet: bind-mounted by docker container(s): sb_kong (running)."
hasnot "container hold, inside, proof A: never tells Agent View it can close" "$out" "Agent View can close"

S=$(mkfix cincont 0 1); TIP=$(git -C "$TMP/cincont/wt" rev-parse HEAD)
pullref cincont "$TIP" 7
PRHEAD=$(git -C "$TMP/cincont/origin.git" commit-tree "$TIP^{tree}" -p "$TIP" -m "follow-up on the PR")
git -C "$TMP/cincont/origin.git" update-ref refs/pull/7/head "$PRHEAD"
export STUB_GH_OUT="7 $S $PRHEAD" STUB_GH_API_JSON=""
out=$(cd "$TMP/cincont/wt" && WT_DOCKER_BIN="$TMP/fake-docker" \
  DOCKER_ROWS=$(printf 'sb_kong\trunning\t%s' "$TMP/cincont/wt/supabase/kong.yml") DRY_RUN=0 bash "$SCRIPT" 2>&1); rc=$?
chk "container hold, inside, proof C: exits 0" 0 "$rc"
has "container hold, inside, proof C: proved by containment" "$out" "which contains this tip"
has "container hold, inside, proof C: the anchor was written" "$out" "ok: anchored refs/remotes/pr-merged/feat"
has "container hold, inside, proof C: says it is not safe to close" "$out" "!! not safe to close yet"
hasnot "container hold, inside, proof C: never tells Agent View it can close" "$out" "Agent View can close"

# A dry run returns before remove_worktree, so the warning has to come first.
S=$(mkfix cindry 0 1); TIP=$(git -C "$TMP/cindry/wt" rev-parse HEAD)
export STUB_GH_OUT="7 $S $TIP" STUB_GH_API_JSON=""
out=$(cd "$TMP/cindry/wt" && WT_DOCKER_BIN="$TMP/fake-docker" \
  DOCKER_ROWS=$(printf 'sb_kong\trunning\t%s' "$TMP/cindry/wt/supabase/kong.yml") DRY_RUN=1 bash "$SCRIPT" 2>&1); rc=$?
chk "container hold, inside dry run: exits 0" 0 "$rc"
has "container hold, inside dry run: says it is not safe to close" "$out" "!! not safe to close yet"
hasnot "container hold, inside dry run: plans no removal" "$out" "would: remove worktree"

S=$(mkfix crec); export STUB_GH_OUT="7 $S"
out=$(WT_DOCKER_BIN="$TMP/fake-docker" DOCKER_ROWS=$(printf 'sb_kong\trunning\t%s' "$TMP/crec/wt") \
  DRY_RUN=0 bash "$SCRIPT" --reconcile-only "$TMP/crec/wt" 2>&1); rc=$?
chk "container hold, --reconcile-only: exits 0" 0 "$rc"
hasnot "container hold, --reconcile-only: not refused" "$out" "REFUSE"
chk "container hold, --reconcile-only: reconciled" 0 "$(git -C "$TMP/crec/wt" rev-list --count HEAD --not --remotes)"

echo "wt-done: $pass passed, $fail failed"
[ "$fail" = 0 ] || exit 1
exit 0
