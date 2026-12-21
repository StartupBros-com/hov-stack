#!/usr/bin/env bash
# wt-sweep — safe, reusable git-worktree fleet cleanup.
#
#   DRY_RUN=1 (default) prints the plan; DRY_RUN=0 executes.
#   PUSH=1 also pushes preserved branches to origin (default 0 = keep local).
#   WT_SWEEP_ALLOW_TMP=1 also sweeps worktrees under /tmp (test suites only; never
#   set it on the timer -- a live job's scratch lives there).
#   ROOT=<dir> sweeps exactly that one directory of repos. Default is ~/SITES
#     AND $HOME's direct children, so repos outside ~/SITES — dotfiles most of
#     all — are swept too; see lib/wt-roots.sh and issue #511.
#   ONLY=<name> restrict to one repo. ACTIVE_MIN=120 — skip worktrees touched
#   within this many minutes (assumed owned by a live session).
#   IDLE_RELEASE_HOURS=24 — a worktree held only by a session transcript that has
#   not named it for this many hours may be released (see Policy); 0 turns that off.
#   FRESH_WORK_HOURS=24 — a worktree whose newest uncommitted or unshipped work is
#   younger than this many hours is skipped, whatever the session check found
#   (see Policy); 0 turns that off. A whole number of at most 9 digits, read as
#   decimal (08 is 8), or the sweep refuses to run.
#
# Policy (smart-selective, zero-loss):
#   clean & all commits on remote ............ remove worktree
#   has unique work (tracked OR untracked), not abandoned .. WIP-commit ALL changes (add -A), keep branch local, remove worktree
#   abandoned (>14d old & >150 behind, <2 unpushed, no untracked) .. bundle to ~/.claude/git-archive/<repo>/, remove worktree, delete branch
#   no remote configured ..................... bundle --all as backup, leave worktree in place
#   recently active / under /tmp or .claude/jobs ..... SKIP (a live job owns it)
#   any live process has its cwd inside ...... SKIP (/proc scan — mtime alone is not liveness)
#   a docker container bind-mounts it ........ SKIP (lib/docker_mounts.py, running or exited;
#                                               docker that cannot answer holds: hov-stack#1413)
#   locked (git worktree lock) ............... SKIP, before any other check
#   a Claude Code job/session holds it ....... SKIP (lib/wt_session_hold.py; a done job holds the
#                                               worktree it is bound to for WT_RESUMABLE_HOURS (24)
#                                               after its last turn, then only warns: hov-stack#793)
#     held only by a transcript that has not named it for IDLE_RELEASE_HOURS
#     (hov-stack#644) ........................ remove, on the clean path, only when it is on a
#                                               branch, `git status` is clean, every ignored file
#                                               is a cache or a rescued deliverable, and HEAD is
#                                               on origin/<default> or wt-done reconciles it to a
#                                               merged PR; otherwise SKIP. Plan and apply agree.
#   uncommitted or unshipped work under FRESH_WORK_HOURS old (hov-stack#721)
#                                     ........ SKIP, before the WIP-commit and bundle paths: a
#                                               session that drives a worktree only through script
#                                               files or another harness names it in no tool call,
#                                               so the session check above cannot see it. Newest
#                                               work is the newest mtime among the paths git status
#                                               lists, or HEAD's commit time when it is unshipped.
#                                               Gitignored files and edits inside a nested
#                                               checkout or submodule are not seen; a file dated
#                                               in the future holds until that date. The guard
#                                               reads no DRY_RUN, but a branch wt-done reconciles
#                                               counts as shipped in a plan and is re-counted on
#                                               apply, so an apply can hold one the plan removed.
#   before ANY removal ........................ copy ignored .claude/deliverables/ files to the
#                                               main checkout; a detached HEAD on the preserve
#                                               path is pinned at refs/heads/recovered/... first
#
# Branches are NEVER force-deleted while they hold >=2 unpushed commits.
# Removing a worktree never deletes commits — the branch persists in the repo.
# Destructive steps run ONLY after their preservation step (bundle / WIP commit) succeeds.
set -uo pipefail
# ROOT is deliberately NOT defaulted here — lib/wt-roots.sh owns the default so
# this script and wt-new.sh cannot silently drift apart again (issue #511).
DRY_RUN="${DRY_RUN:-1}"; PUSH="${PUSH:-0}"
ONLY="${ONLY:-}"; ACTIVE_MIN="${ACTIVE_MIN:-120}"; IDLE_RELEASE_HOURS="${IDLE_RELEASE_HOURS:-24}"
FRESH_WORK_HOURS="${FRESH_WORK_HOURS:-24}"
# A value that is not a whole number would make the guard's test error to false,
# which reads as "old enough" and silently turns the guard off. Leading zeros are
# read as decimal: bash arithmetic would take 08 as bad octal and 010 as 8. More
# than 9 digits is refused rather than left to overflow.
case $FRESH_WORK_HOURS in
  ''|*[!0-9]*|??????????*) echo "wt-sweep: FRESH_WORK_HOURS must be a whole number of hours, at most 9 digits (got '$FRESH_WORK_HOURS'); nothing swept" >&2; exit 2 ;;
esac
FRESH_WORK_HOURS=$(( 10#$FRESH_WORK_HOURS ))
# Preview reads must not refresh an index or acquire optional Git locks. Every
# mutation is separately routed through run(), but status itself may otherwise
# rewrite index metadata while answering a read-only question.
# Unconditional since dotfiles#1590: run()'s mutations take mandatory locks
# regardless, and a status probe killed mid-write under DRY_RUN=0 leaves a
# zero-byte index.lock that dcg will not let an agent remove.
export GIT_OPTIONAL_LOCKS=0
# Shared liveness implementation (fd+cwd+cmdline) — lib/proc_liveness.py, also
# used by reclaim-sweep.py (issue #378). Overridable so the test suite can point
# alive() at the checkout's copy (and at a broken path for the fail-closed case).
LIB="${WT_SWEEP_LIB:-$(dirname "$(readlink -f "$0")")/lib}"
# Root discovery is shared with wt-new.sh, and is the one thing that decides
# whether a repo is even a candidate — so it is sourced, not reimplemented.
. "$LIB/wt-roots.sh"
# Merged-PR anchors (refs/remotes/pr-merged/<branch>) written by wt-done.sh: the
# anchor-excluded unshipped count and the orphan listing are shared, not copied.
# shellcheck source=SCRIPTDIR/lib/wt-anchor.sh
. "$LIB/wt-anchor.sh" 2>/dev/null || { echo "wt-sweep: cannot load $LIB/wt-anchor.sh" >&2; exit 1; }
# Session holds, ignored-deliverable rescue and detached-HEAD pins (hov-stack#384).
# Missing lib = refuse to run: every removal below depends on it.
# shellcheck source=SCRIPTDIR/lib/wt-preserve.sh
. "$LIB/wt-preserve.sh" 2>/dev/null || { echo "wt-sweep: cannot load $LIB/wt-preserve.sh" >&2; exit 1; }
# Merge-anchored closeout (issue #589). A squash-merged branch whose remote ref
# GitHub auto-deleted has commits reachable from no durable ref, so `unp` below
# counts already-shipped work as unique and this sweep preserves it forever --
# 69 dotfiles worktrees were stuck exactly there on 2026-08-28. wt-done.sh proves
# the tip is byte-identical to the PR's merge commit and moves the pointer onto
# it; `unp` then reads 0 and the EXISTING clean-removal path below does the rest.
# Overridable so the test suite can point at a checkout copy, and simply skipped
# when absent -- an older wt-done (or none) must degrade to the old behaviour,
# never to an error.
WT_DONE="${WT_DONE_BIN:-$(dirname "$(readlink -f "$0")")/wt-done.sh}"
STAMP="$(date +%Y%m%d)"; AGE_ALIVE_DAYS=14; BEHIND_STALE=150
now=$(date +%s); declare -A seen locked
n_rm=0; n_keep=0; n_drop=0; n_bundle=0; n_skip=0; n_leave=0; n_route=0; n_anchor=0; n_resume=0
n_locked=0; n_idle=0
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
ROUTE_RESOLVER="${REPO_ROUTE_RESOLVER:-$HERE/repo-route.py}"
# This scan happens before `worktree prune` and every removal path. A verified,
# registered canonical common-dir may proceed to the existing safety gates even
# when the route also has independent clones. Independent or incompletely proven
# common-dirs remain excluded in every rollout mode.
# One scan per root. The result is a `|`-delimited set of git-common-dirs, so the
# roots' answers concatenate without re-parsing. EVERY root must scan cleanly: a
# resolver that cannot answer for one root leaves that root's repos unguarded, and
# sweeping the others anyway would be exactly the partial-coverage failure this
# whole change exists to remove.
#
# The two failure stages stay separate, and so do their two messages. Collapsing
# the resolver call into the parser's pipeline made "scan failed" unreachable --
# an unrunnable resolver just fed the parser empty stdin and came back as a parse
# error, losing the distinction between "the resolver did not run" and "the
# resolver answered something we do not trust". Both strings are a contract:
# repo-route-maintenance.test.sh greps for the second one verbatim.
ROUTE_SKIP_COMMON=""
while IFS= read -r _root; do
_scan=$(python3 "$ROUTE_RESOLVER" scan --sites-root "$_root" --format json 2>/dev/null) || {
  echo "WARN wt-sweep: repo-route scan failed; refusing all mutations (root: $_root)" >&2
  exit 1
}
_skip=$(printf '%s' "$_scan" | python3 -c '
import json, os, sys

def path(value):
 return (isinstance(value, str) and bool(value) and os.path.isabs(value)
         and os.path.normpath(value) == value)

def authority_evidence(entry, group_route):
 canonical=entry.get("canonical_path")
 recorded=entry.get("recorded_common_dir")
 identity=entry.get("canonical_identity")
 mode=entry.get("mode")
 if not (entry.get("verified") is True
         and entry.get("authority_registered") is True
         and entry.get("canonical_missing") is False
         and entry.get("route") == group_route
         and mode in {"observe", "warn", "enforce"}
         and isinstance(identity, str) and bool(identity)
         and path(canonical) and path(recorded)):
  return None
 return canonical, recorded, identity, mode

def canonical_proof(entry, group_route):
 classification=entry.get("classification")
 common=entry.get("common_dir")
 recorded=entry.get("recorded_common_dir")
 canonical=entry.get("canonical_path")
 top=entry.get("top_level")
 base=(authority_evidence(entry, group_route) is not None
       and path(common) and common == recorded
       and path(top) and entry.get("repo") == top)
 if not base:
  return False
 if classification == "canonical":
  return top == canonical and entry.get("git_dir") == common
 if classification == "canonical-sibling":
  return top != canonical
 return False

try:
 d=json.load(sys.stdin)
 if d.get("schema") != "repo-route-scan.v1": raise ValueError("unexpected scan schema")
 if d.get("verified") is not True: raise ValueError("scan unverified")
 groups=d.get("routes")
 if not isinstance(groups, list): raise ValueError("routes is not a list")
 out=[]
 for group in groups:
  if not isinstance(group, dict): raise ValueError("route group is not an object")
  route=group.get("route")
  if not isinstance(route, str) or not route: raise ValueError("route id missing")
  for field in ("unverified", "canonical_missing", "collision", "authority_missing"):
   if not isinstance(group.get(field), bool): raise ValueError("route flags incomplete")
  entries=group.get("entries")
  if not isinstance(entries, list) or not entries: raise ValueError("route entries incomplete")
  group_blocked=(group["unverified"] or group["canonical_missing"]
                 or group["authority_missing"])
  if not group_blocked:
   evidence=[authority_evidence(entry, route) for entry in entries]
   if any(item is None for item in evidence) or len(set(evidence)) != 1:
    group_blocked=True
  for entry in entries:
   if not isinstance(entry, dict) or not path(entry.get("common_dir")):
    raise ValueError("route entry common-dir missing or invalid")
   common=entry["common_dir"]
   if group_blocked or not canonical_proof(entry, route):
    out.append(common)
 print("|" + "|".join(sorted(set(out))) + "|")
except Exception as e:
 print("__ERROR__:" + str(e))
' 2>/dev/null) || _skip="__ERROR__"
# `__ERROR__*`, not `__ERROR__:*`. The `||` above sets a BARE `__ERROR__` with no
# colon when python itself cannot start, which the colon-anchored pattern never
# matched — so an unrunnable resolver fell through with an empty skip-list and
# swept every repo unguarded. A guard that cannot answer must refuse, not wave
# through; the colon form only ever caught the case where python ran fine.
case "$_skip" in
  ""|__ERROR__*) echo "WARN wt-sweep: repo-route scan result unverified; refusing all mutations (root: $_root)" >&2; exit 1 ;;
esac
ROUTE_SKIP_COMMON="$ROUTE_SKIP_COMMON$_skip"
done < <(wt_roots)

# On failure git's own reason follows the FAILED line, indented and capped at five
# lines: a bare "!! FAILED" left the journal silent on why a removal refused. Builtins
# print it, as at the hold lines below, so OnFailure's page (it selects by invocation id) has it.
run(){ local out line shown=0; if [ "$DRY_RUN" = 1 ]; then echo "      would: $*"; return 0; fi
  if out=$(eval "$@" 2>&1); then echo "      ok: $*"; return 0; fi
  echo "      !! FAILED: $*"
  [ -n "$out" ] && while [ $shown -lt 5 ] && IFS= read -r line; do echo "         $line"; shown=$((shown+1)); done <<<"$out"
  return 1; }
# The directories alive() spells each worktree through: WT_ALIAS_ROOTS when set, as
# for the session-hold helper (lib/wt-preserve.sh), else the repo roots (hov-stack#661).
if [ -n "${WT_ALIAS_ROOTS+x}" ]; then ALIAS_ROOTS=$WT_ALIAS_ROOTS
else ALIAS_ROOTS=$(wt_roots | paste -sd: -); fi
# ALIVE_BEGIN (extracted verbatim by tests/wt-sweep-alive.test.sh — keep markers)
# a worktree is live if ANY process holds an open fd inside it, has its cwd at/inside
# it, carries it in its environment, or names it in its cmdline. A daemon can hold a
# worktree via a --cwd FLAG while its own process cwd is elsewhere (detached,
# reparented to init), which /proc/*/cwd cannot see. Sweeping out from under one
# leaves an orphan writing forever: on 2026-08-06 a codex app-server-broker survived
# its swept worktree and wrote ~400 GiB over 15 days (37 GiB/day) into
# ~/.codex/logs_2.sqlite before anyone noticed. See scripts/agent-write-guard.py.
# All four signals live in ONE shared implementation, lib/proc_liveness.py, shared
# with reclaim-sweep.py (issue #378); it excludes its own pid, so it cannot match
# the path in its own argv.
# Erring toward "alive" only defers a sweep; erring the other way silently burns SSD
# endurance, so the asymmetry is intentional — and a checker that cannot answer
# (missing lib, unreadable /proc: rc>=2) reads as ALIVE, never as dead.
# ALIAS_ROOTS (set above this block) adds the spellings a renamed checkout's compat
# link gives a worktree, so a process handed the old one still holds it (#661).
alive(){ python3 "${LIB:?}/proc_liveness.py" --quiet --alias-roots="${ALIAS_ROOTS-}" -- "$1" >/dev/null 2>&1
  case $? in 0) return 0;; 1) return 1;;
    *) echo "      !! proc_liveness unavailable — treating as live: $1" >&2; return 0;; esac; }
# ALIVE_END
# stash create captures the working tree, with HEAD and the index as its
# first and second parents. It does not include untracked files.
still_captured(){
  local wt=$1 capture=$2 tip saved untracked
  tip=$(git -C "$wt" rev-parse --verify HEAD) &&
    saved=$(git -C "$wt" rev-parse --verify "$capture^1") && [ "$tip" = "$saved" ] &&
    git -C "$wt" diff --cached --quiet "$capture^2" -- &&
    git -C "$wt" diff --quiet --ignore-submodules=none "$capture" -- &&
    untracked=$(git -C "$wt" ls-files --others --exclude-standard) && [ -z "$untracked" ]
}

# Every removal goes through here. `worktree remove` deletes gitignored files with or
# without --force, and .claude/deliverables/ is ignored, so those are copied out first;
# a copy that fails or does not verify keeps the worktree (hov-stack#384).
remove_wt(){ # $1 repo  $2 worktree  [$3 bundled stash commit]
  if ! wt_rescue_deliverables "$1" "$2" "$DRY_RUN" "$STAMP"; then
    echo "      => SKIP (ignored deliverables could not be copied out; nothing removed)"
    n_skip=$((n_skip+1)); return 1
  fi
  # A bundle or WIP commit cannot save a flagged edit made during the sweep.
  if ! wt_skipped_clean "$2"; then
    echo "      => SKIP (hidden edits, populated submodule or index check failed; nothing removed)"
    n_skip=$((n_skip+1)); return 1
  fi
  # stash create leaves the archived edits in place. Commit only tracked
  # work locally so Git can still veto removal if another save arrives.
  if [ -n "${3:-}" ]; then
    if [ "$DRY_RUN" != 1 ] && ! still_captured "$2" "$3"; then
      echo "      => SKIP (worktree changed after capture or verification failed; nothing removed)"
      n_skip=$((n_skip+1)); return 1
    fi
    if [ "$br" = "$def" ] || ! run "git -C '$2' commit --no-verify -a -m 'wip: archived by wt-sweep $STAMP'"; then
      echo "      => SKIP (cannot make an archive commit on this branch; nothing removed)"
      n_skip=$((n_skip+1)); return 1
    fi
    # A save during commit could have made the new HEAD clean but different
    # from the bundle. Require the exact archived tree and sole parent.
    if [ "$DRY_RUN" != 1 ]; then
      local actual expected
      if ! actual=$(git -C "$2" log -1 --format='%T %P') ||
         ! expected=$(git -C "$2" log -1 --format='%T %P' "$3") ||
         [ "$actual" != "${expected% *}" ] || [ -z "$actual" ] || ! wt_skipped_clean "$2"; then
        echo "      => SKIP (archive commit differs from bundle or could not be verified; nothing removed)"
        n_skip=$((n_skip+1)); return 1
      fi
    fi
  fi
  run "git -C '$1' worktree remove '$2'"
}
def_of(){ local r="$1" d
  d=$(git -C "$r" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null|sed 's@^origin/@@')
  [ -z "$d" ] && for c in main master; do git -C "$r" rev-parse --verify -q "origin/$c">/dev/null 2>&1 && { d=$c;break;}; done
  [ -z "$d" ] && d=$(git -C "$r" branch -r 2>/dev/null|grep -v HEAD|head -1|sed 's@.*origin/@@;s/ //g')
  echo "${d:-main}"; }
# Orphan pr-merged anchors: the branch is gone (dropped by this sweep, or deleted by
# Agent View, ExitWorktree, or a human), so the anchor protects nothing. Deleting one
# never loses work -- it mirrors a server ref. Collected before acting, like the
# candidate list below.
prune_anchors(){ local a; local -a orphans
  mapfile -t orphans < <(wt_orphan_anchors "$1")
  for a in ${orphans[@]+"${orphans[@]}"}; do
    run "git -C '$1' update-ref -d '$a'" && n_anchor=$((n_anchor+1))
  done; }

# Collected up front rather than iterated as a stream: the loop body runs git
# commands that read stdin, which would eat a `while read` loop's input.
mapfile -t _candidates < <(wt_repo_candidates)

# Scope receipt. #511 survived 15 weekly green runs because the summary reported
# an OUTCOME (`removed:8`) and never its SCOPE -- and `removed:8` over the wrong
# root is indistinguishable from `removed:8` over the right one. Printing what was
# searched is what makes a future scope regression legible instead of silent.
printf 'roots: %s\n' "$(wt_roots | paste -sd' ' -)"
printf 'repos discovered: %d%s\n\n' "${#_candidates[@]}" \
  "$([ -n "$ONLY" ] && printf ' (ONLY=%s filter applies below)' "$ONLY")"
for dir in ${_candidates[@]+"${_candidates[@]}"}; do
  dir="${dir%/}"; git -C "$dir" rev-parse --git-dir >/dev/null 2>&1 || continue
  cdir=$(git -C "$dir" rev-parse --git-common-dir 2>/dev/null); case "$cdir" in /*) ;; *) cdir="$dir/$cdir";; esac
  cdir=$(realpath -m "$cdir" 2>/dev/null); [ -n "${seen[$cdir]:-}" ] && continue; seen[$cdir]=1
  repo=$(dirname "$cdir"); name=$(basename "$repo")
  [ -n "$ONLY" ] && [ "$name" != "$ONLY" ] && continue
  case "$ROUTE_SKIP_COMMON" in *"|$cdir|"*)
    echo "### $name (repo-route authority/collision guard; skipped before prune/removal)"
    n_route=$((n_route+1))
    # Say how to fix the most common cause: a route the policy declares and this host
    # never recorded an authority for. resolve reads state and never mutates git; any
    # failure here prints nothing extra and changes nothing else.
    _hint=$(python3 "$ROUTE_RESOLVER" resolve --repo "$repo" --format json 2>/dev/null | python3 -c '
import json, sys
try:
    r = json.load(sys.stdin)
    route, top = r.get("route"), r.get("top_level")
    ok = (r.get("verified") is True and r.get("classification") == "unregistered"
          and isinstance(route, str) and route and r.get("authority_registered") is False
          and isinstance(top, str) and top)
    if ok:
        mode = r.get("mode")
        print("%s\t%s\t%s" % (route, top, mode if isinstance(mode, str) and mode else "observe"))
except Exception:
    pass
' 2>/dev/null) || _hint=""
    if [ -n "$_hint" ]; then
      IFS=$'\t' read -r _hr _ht _hm <<<"$_hint"
      printf '    route %s is declared in the route policy but has no authority recorded on this host; if this is its only clone, record it with: python3 %q bootstrap --route %q --canonical-path %q --mode %q\n' \
        "$_hr" "$ROUTE_RESOLVER" "$_hr" "$_ht" "$_hm"
    fi
    continue ;;
  esac
  mapfile -t paths < <(git -C "$repo" worktree list --porcelain 2>/dev/null|awk '/^worktree /{print $2}')
  # `git worktree lock` is an owner's explicit "keep": honoured before anything else
  # looks at the worktree (hov-stack#644). Same field split as the paths above.
  locked=()
  while IFS=$'\t' read -r _lp _lr; do
    [ -n "$_lp" ] && locked[$_lp]=${_lr:-no reason given}
  done < <(git -C "$repo" worktree list --porcelain 2>/dev/null |
           awk '/^worktree /{w=$2} /^locked( |$)/{r=$0; sub(/^locked ?/, "", r); print w "\t" r}')
  # Before the worktree pass too, so a repo with no linked worktree left still sheds
  # the anchors of branches deleted since the last sweep.
  prune_anchors "$repo"
  (( ${#paths[@]} > 1 )) || continue
  run "git -C '$repo' worktree prune"
  def=$(def_of "$repo"); has_remote=0; git -C "$repo" remote 2>/dev/null|grep -q . && has_remote=1
  has_def=0; git -C "$repo" rev-parse --verify -q "origin/$def">/dev/null 2>&1 && has_def=1
  arch="$HOME/.claude/git-archive/$(basename "$repo")/$STAMP"
  echo "### $name (def=$def remote=$([ $has_remote = 1 ]&&echo yes||echo no))"
  for wt in "${paths[@]:1}"; do
    [ -d "$wt" ] || continue
    if [ -n "${locked[$wt]+set}" ]; then
      echo "  ~ skip (locked: ${locked[$wt]}): $(basename "$wt")"; n_locked=$((n_locked+1)); continue
    fi
    # --- skip live worktrees ---
    if [ "${WT_SWEEP_ALLOW_TMP:-0}" != 1 ]; then
      case "$wt" in */.claude/jobs/*|/tmp/*) echo "  ~ skip (job/tmp): $wt"; n_skip=$((n_skip+1)); continue;; esac
    fi
    mt=$(stat -c %Y "$wt" 2>/dev/null||echo 0); if (( (now-mt)/60 < ACTIVE_MIN )); then echo "  ~ skip (active <${ACTIVE_MIN}m): $(basename "$wt")"; n_skip=$((n_skip+1)); continue; fi
    if alive "$wt"; then echo "  ~ skip (held by live process): $(basename "$wt")"; n_skip=$((n_skip+1)); continue; fi
    # A container's processes run as root in their own mount namespace, so alive()
    # cannot see a bind mount; removing the worktree breaks the container at its
    # next start (hov-stack#1413).
    if chold=$(wt_container_hold "$wt"); then
      echo "  ~ skip ($chold): $(basename "$wt")"; n_skip=$((n_skip+1)); continue
    fi
    # A session idling in a worktree it entered shows up in neither check above
    # (hov-stack#384: a working job lost its worktree on 2026-11-03).
    # Unless the one hold left is a transcript that has not named it for
    # IDLE_RELEASE_HOURS (hov-stack#644): then it is released below, or skipped there.
    idle=0
    if hold=$(wt_session_hold "$wt" "" "$IDLE_RELEASE_HOURS"); then
      case $hold in
        'idle: '*) idle=1 ;;
        *) echo "  ~ skip (Claude session: $hold): $(basename "$wt")"; n_skip=$((n_skip+1)); continue ;;
      esac
    fi
    # Builtins only: journald files a line from a process that has already exited
    # (a `| sed`) without the unit's name, so `journalctl -u` never showed these.
    if [ $idle = 0 ] && [ -n "$hold" ]; then
      while IFS= read -r l; do echo "  ~ $l"; done <<<"$hold"
      n_resume=$((n_resume+1))
    fi
    base=$(basename "$wt"); bf="${base//\//_}"
    br=$(git -C "$wt" symbolic-ref --short HEAD 2>/dev/null||echo ""); det=0; [ -z "$br" ]&&det=1
    # A broken HEAD also breaks status. Diagnose the missing history first.
    # pr-merged anchors are excluded: wt-done has to re-prove that tip below
    # before the branch can be dropped. An unreadable count is never zero.
    if ! unp=$(wt_unshipped_count "$wt") || [ -z "$unp" ]; then
      echo "  ~ skip (cannot count unshipped commits; nothing removed): $(basename "$wt")"; n_skip=$((n_skip+1)); continue
    fi
    # A WIP commit must not finish an operation the owner left in progress.
    if ! g=$(git -C "$wt" rev-parse --absolute-git-dir) || [ ! -d "$g" ] ||
       [ -e "$g/MERGE_HEAD" ] || [ -e "$g/CHERRY_PICK_HEAD" ] || [ -e "$g/REVERT_HEAD" ] ||
       [ -e "$g/rebase-merge" ] || [ -e "$g/rebase-apply" ] || [ -e "$g/sequencer" ] || [ -e "$g/BISECT_LOG" ]; then
      echo "  ~ skip (Git operation in progress or metadata unavailable): $base"; n_skip=$((n_skip+1)); continue
    fi
    if ! porc=$(git -C "$wt" status --porcelain --untracked-files=normal); then
      echo "  ~ skip (cannot read status): $base"; n_skip=$((n_skip+1)); continue
    fi
    if grep -Eq '^(DD|AU|UD|UA|DU|AA|UU) ' <<<"$porc"; then
      echo "  ~ skip (unresolved index conflicts): $base"; n_skip=$((n_skip+1)); continue
    fi
    if ! wt_skipped_clean "$wt"; then
      echo "  ~ skip (hidden edits, populated submodule or index check failed; nothing removed): $base"; n_skip=$((n_skip+1)); continue
    fi
    trk=$(printf '%s' "$porc"|grep -vc '^??'); [ -z "$porc" ]&&trk=0
    unt=$(printf '%s' "$porc"|grep -c '^??'); [ -z "$porc" ]&&unt=0
    # An idle release never takes the WIP-commit, bundle or preserve paths: no session
    # is left to say what local state was for, so only a clean, cache-only worktree on
    # a branch goes on, and only to the clean path once it is proven shipped below.
    if [ $idle = 1 ]; then
      if [ $det = 1 ] || [ -n "$porc" ]; then
        echo "  ~ skip (Claude session, idle but not clean on a branch: ${hold#idle: }): $base"; n_skip=$((n_skip+1)); continue
      fi
      if ! extra=$(wt_cache_only "$wt"); then
        echo "  ~ skip (Claude session, idle but keeps ignored $extra: ${hold#idle: }): $base"; n_skip=$((n_skip+1)); continue
      fi
      echo "  ~ $hold"
    fi
    # HEAD as wt-done will see it. Its proof is spent below only while HEAD is still
    # this commit, so a commit landing after the proof is never force-removed with it.
    head0=$(git -C "$wt" rev-parse -q --verify HEAD 2>/dev/null)
    # Reconcile BEFORE the metrics are printed, so the DRY_RUN plan predicts what
    # DRY_RUN=0 will actually do instead of reporting a removal it would skip.
    # --reconcile-only: this loop already owns worktree removal, and it must stay
    # the single place that decides it.
    shipped_tip=0; rec_ok=0
    if [ "$unp" -gt 0 ] && [ $det = 0 ] && [ "$trk" = 0 ] && [ "$unt" = 0 ] && [ -x "$WT_DONE" ]; then
      # An idle-held worktree reads as held to wt-done too, unless it is told the window.
      rec_args=(--reconcile-only)
      [ $idle = 1 ] && rec_args+=(--idle-release-hours "$IDLE_RELEASE_HOURS")
      if rec_out=$(DRY_RUN="$DRY_RUN" "$WT_DONE" "${rec_args[@]}" "$wt" 2>&1); then
        rec_ok=1
        echo "      ~ merge-anchored reconcile: branch shipped via a merged PR (wt-done.sh)"
        # Proof A (GitHub's exact merged head; trees differ because main moved on): the
        # pointer stays put on purpose, so re-reading `unp` would still count shipped
        # commits as value and park the worktree in the preserve path below -- branch
        # kept as litter, or re-pushed under PUSH=1 (reproduced on a fixture, #842).
        # wt-done's whole-line machine line is the authority, exactly as in its own
        # full-mode disposal; grep -x so an echoed branch name can never collide.
        grep -qx 'WT_DONE_PROOF=head' <<<"$rec_out" && shipped_tip=1
        if [ "$DRY_RUN" = 1 ] || [ "$shipped_tip" = 1 ]; then unp=0
        elif ! unp=$(wt_unshipped_count "$wt") || [ -z "$unp" ]; then
          echo "      ~ skip (cannot count unshipped commits after reconcile; nothing removed)"; n_skip=$((n_skip+1)); continue
        fi
      fi
    fi
    [ $has_def = 1 ] && behind=$(git -C "$wt" rev-list --count "HEAD..origin/$def" 2>/dev/null) || behind=0; behind=${behind:-0}
    ct=$(git -C "$wt" log -1 --format=%ct 2>/dev/null||echo "$now"); age=$(( (now-ct)/86400 ))
    printf '  • %-44s trk:%s unt:%s unpush:%s behind:%s age:%sd\n' "${br:-$base}" "$trk" "$unt" "$unp" "$behind" "$age"
    # Shipped, for an idle release: HEAD is on origin/<default>, or wt-done proved it
    # against a merged PR. A branch that is merely pushed (unpush:0, no merge) stays.
    # Nothing here reads DRY_RUN, so a plan lists exactly what an apply removes.
    if [ $idle = 1 ]; then
      if [ "$unp" != 0 ] || { [ "$rec_ok" = 0 ] && [ "$shipped_tip" = 0 ] &&
           ! { [ $has_def = 1 ] && git -C "$wt" merge-base --is-ancestor HEAD "origin/$def" 2>/dev/null; }; }; then
        echo "      => SKIP (idle, but not proven shipped: not on origin/$def and no merged PR found; nothing removed)"
        n_skip=$((n_skip+1)); continue
      fi
      echo "      => release (idle ${IDLE_RELEASE_HOURS}h+, clean, cache-only, shipped)"
    fi

    if [ $has_remote = 0 ]; then
      run "mkdir -p '$arch'"; run "git -C '$wt' bundle create '$arch/$bf.bundle' --all"
      echo "      => keep in place (no remote; bundled)"; n_bundle=$((n_bundle+1)); n_leave=$((n_leave+1)); continue
    fi
    has_value=0; [ "$trk" -gt 0 ]&&has_value=1; [ "$unt" -gt 0 ]&&has_value=1; [ "$unp" -gt 0 ]&&has_value=1
    if [ $has_value = 0 ]; then
      # On the proof path unp was zeroed by wt-done's word, not counted, and wt-done ran
      # network round trips since trk/unt were read. Spend the proof only on the commit
      # it was about, in the state it was checked in.
      if [ "$shipped_tip" = 1 ] && [ "$DRY_RUN" != 1 ] &&
         { [ "$(git -C "$wt" rev-parse -q --verify HEAD 2>/dev/null)" != "$head0" ] ||
           ! latest=$(git -C "$wt" status --porcelain --untracked-files=normal) || [ -n "$latest" ]; }; then
        echo "      => SKIP (worktree changed after wt-done's proof; nothing removed)"; n_skip=$((n_skip+1)); continue
      fi
      if remove_wt "$repo" "$wt"; then
        n_rm=$((n_rm+1)); [ $idle = 1 ] && n_idle=$((n_idle+1))
        # Head-proof branches sit on no durable ref by construction, so `branch -d` would
        # refuse; -D is authorised by GitHub naming this exact tip as the commit it merged.
        # Counted as dropped, not preserved: the first draft of this path reported one
        # worktree as both `preserved-local:1` and `dropped:1`.
        if [ "$shipped_tip" = 1 ] && [ $det = 0 ] && [ "$br" != "$def" ] \
           && run "git -C '$repo' branch -D '$br'"; then n_drop=$((n_drop+1))
        else n_keep=$((n_keep+1)); fi
      fi
      continue
    fi
    # Fresh local work keeps the worktree, on both paths below (hov-stack#721). A job
    # that drives a worktree only through script files or another harness names it in
    # no tool call, and edits below the top directory leave its mtime alone, so every
    # check above can miss it. The stale path dates only HEAD, so a dirty worktree on
    # an old branch needs this too. Nothing here reads DRY_RUN (but see the reconcile
    # above: a plan counts a reconciled branch as shipped, an apply re-counts it).
    if [ "$FRESH_WORK_HOURS" -gt 0 ]; then
      if ! fresh=$(wt_newest_work "$wt" "$unp"); then
        echo "      => SKIP (cannot date local work: $fresh; nothing removed)"; n_skip=$((n_skip+1)); continue
      fi
      fresh_t=${fresh%%$'\t'*}
      # Asked as "old enough?" so that a test that errors keeps the worktree.
      if ! (( now - fresh_t >= FRESH_WORK_HOURS * 3600 )); then
        echo "      => SKIP (local work $(( (now - fresh_t) / 3600 ))h old, under FRESH_WORK_HOURS=${FRESH_WORK_HOURS}: ${fresh#*$'\t'}; nothing removed)"
        n_skip=$((n_skip+1)); continue
      fi
    fi
    # untracked files never qualify for the bundle-and-drop path (bundles hold commits, not untracked)
    stale=0; (( age>AGE_ALIVE_DAYS && behind>BEHIND_STALE && unp<2 && unt==0 )) && stale=1
    if [ $stale = 1 ]; then
      if [ "$trk" -gt 0 ] && [ "$br" = "$def" ]; then
        echo "      => SKIP (dirty default branch; no automatic commit or removal)"
        n_skip=$((n_skip+1)); continue
      fi
      ssha=""
      if [ "$trk" -gt 0 ]; then
        if [ "$DRY_RUN" = 1 ]; then
          echo "      would: capture tracked changes for the bundle (no stash objects written in dry run)"
          ssha="'<tracked-changes capture on apply>'"
        elif ! ssha=$(git -C "$wt" stash create "wt-sweep $STAMP") || [ -z "$ssha" ]; then
          echo "      => SKIP (tracked changes could not be captured — nothing removed)"
          n_skip=$((n_skip+1)); continue
        fi
      fi
      if run "mkdir -p '$arch'" && run "git -C '$wt' bundle create '$arch/$bf.bundle' HEAD $ssha"; then
        n_bundle=$((n_bundle+1))
        if remove_wt "$repo" "$wt" "$ssha"; then
          echo "      => DROP (abandoned; bundled to $arch/$bf.bundle)"
          n_rm=$((n_rm+1))
          [ $det = 0 ] && [ "$br" != "$def" ] && run "git -C '$repo' branch -D '$br'" && n_drop=$((n_drop+1))
        fi
      else
        echo "      => SKIP (bundle failed — nothing removed)"; n_skip=$((n_skip+1))
      fi
    else
      echo "      => preserve (branch kept local$([ $PUSH = 1 ]&&echo ', pushed'))"
      if [ "$trk" -gt 0 ] || [ "$unt" -gt 0 ]; then
        # Without --directory, Git lists nested checkouts, but not ordinary
        # folders, with a trailing slash. add -A would stage just a gitlink.
        if [ "$unt" -gt 0 ] && ! git -C "$wt" ls-files --others --exclude-standard -z |
          (while IFS= read -r -d '' entry; do case $entry in */) exit 1 ;; esac; done); then
          echo "      => SKIP (nested checkout or untracked listing failed; nothing staged)"
          n_skip=$((n_skip+1)); continue
        fi
        if ! run "git -C '$wt' add -A" || ! wt_skipped_clean "$wt" || ! run "git -C '$wt' commit --no-verify -m 'wip: archive before wt-sweep $STAMP'"; then
          echo "      => SKIP (WIP commit failed — nothing removed)"; n_skip=$((n_skip+1)); continue
        fi
      fi
      # A detached HEAD has no branch to keep: without a ref, the WIP commit and any
      # unshipped commits go with the worktree's reflog (hov-stack#384).
      if [ $det = 1 ] && ! wt_pin_detached "$repo" "$wt" "$STAMP" "$DRY_RUN"; then
        echo "      => SKIP (detached HEAD could not be pinned — nothing removed)"; n_skip=$((n_skip+1)); continue
      fi
      [ $PUSH = 1 ] && [ $det = 0 ] && run "git -C '$wt' push -u origin '$br'"
      remove_wt "$repo" "$wt" && { n_rm=$((n_rm+1)); n_keep=$((n_keep+1)); }
    fi
  done
  # Anchors of the branches this pass just dropped. A DRY_RUN plan cannot list
  # those (the branches still exist), and re-listing the pre-pass orphans would
  # double-count them.
  [ "$DRY_RUN" = 1 ] || prune_anchors "$repo"
done

# External-workspace advisory (dotfiles #908). A skill that emits a whole sibling bundle
# names it <project>__<skill>_workspace/ beside the repo: de-monolithize
# (<project>__demonolith_workspace/), and a campaign skill whose workspace holds one git
# checkout per campaign, each on a campaign/<name> branch of the project's remote.
# wt_roots yields the roots the repos live under (~/SITES, ~), so the bundles sit directly
# under each root. Past AGE_ALIVE_DAYS — the same threshold as an abandoned worktree — they
# are almost always forgotten. Warn only, never delete: the skill that made one says when it
# is consumed, and nothing here can know that. A link to a workspace is read as the folder it
# names, so each workspace is reported once.
n_ws=0; now=$(date +%s)
while IFS= read -r ws; do
  [ -n "$ws" ] && [ -d "$ws" ] || continue
  wsb=$(basename "$ws")
  [ -n "$ONLY" ] && [ "${wsb%%__*}" != "$ONLY" ] && continue   # ONLY=<repo> scopes this too
  # A workspace holding git checkouts is dated by its newest checkout: a commit touches
  # <checkout>/.git, while the workspace folder changes only when a sub-folder is added.
  checkouts=( "$ws"/*/.git )
  [ -e "${checkouts[0]}" ] || checkouts=()
  # An unreadable mtime reads as epoch 0, i.e. maximally old, the same way line ~160 treats
  # a worktree whose stat fails: a bundle we cannot date is a bundle to look at, not to hide.
  newest=$(stat -c %Y "$ws" "${checkouts[@]}" 2>/dev/null | sort -n | tail -1)
  age=$(( (now - ${newest:-0}) / 86400 ))
  if (( age > AGE_ALIVE_DAYS )); then
    if (( ${#checkouts[@]} )); then
      echo "  • external workspace ${ws} is ${age}d old (>${AGE_ALIVE_DAYS}d) and holds ${#checkouts[@]} git checkout(s): push what is not pushed, keep the files they leave out of git (a campaign record lists them under off-git/), then ask before deleting"
      # The state is computed here rather than left to a command for the reader: a campaign
      # record pushes HEAD:refs/heads/<branch> and sets no upstream, so `git log @{u}..` fails
      # in every one of them. --not --remotes counts against what the last fetch or push saw.
      for co in "$ws"/*/; do
        co=${co%/}
        if [ ! -e "$co/.git" ]; then
          echo "      $(basename "$co"): not in git, so it exists only here"
          continue
        fi
        dirty=$(git -C "$co" status --porcelain 2>/dev/null | wc -l)
        if git -C "$co" remote get-url origin >/dev/null 2>&1; then
          ahead=$(git -C "$co" rev-list --count --branches --not --remotes 2>/dev/null || echo '?')
          if [ "$ahead" = 0 ]; then where="origin has every commit"; else where="origin lacks ${ahead} commit(s)"; fi
        else
          where="no remote, so its $(git -C "$co" rev-list --count --branches 2>/dev/null || echo '?') commit(s) exist only here"
        fi
        echo "      $(basename "$co"): ${where}; ${dirty} uncommitted path(s)"
      done
    elif [ -e "$ws/.git" ]; then
      echo "  • external workspace ${ws} is ${age}d old (>${AGE_ALIVE_DAYS}d): bundle its history (git bundle create <archive>/<name>.bundle --all), verify it, then ask before deleting"
    else
      echo "  • external workspace ${ws} is ${age}d old (>${AGE_ALIVE_DAYS}d) and is not in git, so it exists only here: archive a copy (tar -czf <archive>/${wsb}.tgz -C $(dirname "$ws") ${wsb}), verify it, then ask before deleting"
    fi
    n_ws=$((n_ws+1))
  fi
done < <(wt_roots | while IFS= read -r r; do ls -d "$r"/*__*_workspace 2>/dev/null; done \
  | while IFS= read -r p; do readlink -f "$p"; done | sort -u)

echo; echo "===== wt-sweep $([ $DRY_RUN = 1 ]&&echo '(DRY RUN)') ====="
printf 'scope: %d repos under %s\n' "${#_candidates[@]}" "$(wt_roots | paste -sd' ' -)"
printf 'removed:%d  preserved-local:%d  dropped:%d  bundled:%d  kept-in-place:%d  skipped-active:%d  stale-workspaces:%d  skipped-route:%d  anchors-pruned:%d  resumable-warned:%d  locked:%d  released-idle:%d\n' \
  "$n_rm" "$n_keep" "$n_drop" "$n_bundle" "$n_leave" "$n_skip" "$n_ws" "$n_route" "$n_anchor" "$n_resume" "$n_locked" "$n_idle"
[ $DRY_RUN = 1 ] && echo "(dry run — re-run with DRY_RUN=0 to apply)"
# Exit status stays 0 (OnFailure= must not page weekly for a missing authority record),
# but the skip must not be silent either: the journal's stderr is what an operator reads.
(( n_route > 0 )) && echo "WARN wt-sweep: $n_route repo(s) skipped by the repo-route guard; the ### lines above name each fix" >&2
exit 0