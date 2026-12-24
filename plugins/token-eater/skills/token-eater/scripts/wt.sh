#!/usr/bin/env bash
# wt.sh — token-eater worktree lifecycle: isolation, concurrency, and cleanup.
#
# Vendors the best practices from the compound-engineering `ce-worktree`
# (worktree-manager.sh) and `wt-sweep.sh` so token-eater is self-contained for
# users who do not have those skills installed.
#
# Isolation: each chore runs in its own worktree on a branch cut from a COMMITTED
# ref, so the user's main checkout (and any uncommitted WIP) is never touched and
# they can keep working. Concurrency: worktree/branch names are keyed by run-id, and
# the brief git ref operations are serialized with a per-repo flock, so parallel
# token-eater sessions cannot corrupt each other.
#
# Subcommands:
#   create  <repo> <run-id> <chore-slug> [base-ref]   -> prints the new worktree path
#   cleanup <repo> <worktree> keep|drop                -> remove worktree; keep or drop the branch
#   sweep   <repo>                                      -> remove orphaned te worktrees (DRY_RUN=1 default)
# Both keep a worktree that holds uncommitted changes, a .env, commits on no branch or another
# worktree, and list them; cleanup then exits 1.
set -euo pipefail

WORKTREE_SUBDIR=".claude/worktrees"          # the user's on-disk convention
ACTIVE_MIN="${ACTIVE_MIN:-120}"              # skip worktrees touched within this many minutes (live)

die() { echo "wt.sh: $*" >&2; exit 2; }
repo_root() { git -C "$1" rev-parse --show-toplevel 2>/dev/null || die "not a git repo: $1"; }

# Run git ref-mutating ops under a short-held per-repo lock (avoids index.lock races
# between parallel token-eater sessions). flock is optional — degrade if absent.
with_lock() {
  local repo="$1"; shift
  local lock; lock="$(git -C "$repo" rev-parse --git-common-dir)/token-eater.lock"
  case "$lock" in /*) : ;; *) lock="$repo/$lock" ;; esac
  if command -v flock >/dev/null 2>&1; then
    ( flock -x -w 30 9 || die "timed out acquiring repo lock"; "$@" ) 9>"$lock"
  else
    "$@"
  fi
}

cmd_create() {
  local repo run_id slug base
  repo="$(repo_root "${1:?repo}")"; run_id="${2:?run-id}"; slug="${3:?chore-slug}"; base="${4:-HEAD}"
  local branch="token-eater/${run_id}-${slug}"
  local wt="$repo/$WORKTREE_SUBDIR/te-${run_id}-${slug}"

  # keep the worktree dir AND the run-artifact dir out of the index (idempotent), so a
  # user's `git add .` can never stage worktrees or run artifacts (prompt/schema/result/
  # gate logs under .token-eater/runs/) into a chore PR. Written to .git/info/exclude, NOT
  # .gitignore: appending to .gitignore dirtied the user's working tree — a direct
  # violation of "your checkout and uncommitted work are never touched". info/exclude lives
  # in the shared git dir, so it covers the main checkout AND every worktree, invisibly.
  local excl
  excl="$(git -C "$repo" rev-parse --git-path info/exclude 2>/dev/null || true)"
  case "$excl" in ''|/*) : ;; *) excl="$repo/$excl" ;; esac
  if [ -n "$excl" ]; then
    mkdir -p "$(dirname "$excl")" 2>/dev/null || true
    for ig in "$WORKTREE_SUBDIR/" ".token-eater/"; do
      if ! { [ -f "$excl" ] && grep -qxF "$ig" "$excl"; }; then
        printf '%s\n' "$ig" >> "$excl" 2>/dev/null || true
      fi
    done
  fi

  # branch from a COMMITTED ref (never the dirty working tree) so main is untouched
  with_lock "$repo" git -C "$repo" worktree add -q -b "$branch" "$wt" "$base" \
    || die "worktree add failed (branch $branch may already exist)"

  # --- set the worktree up to actually run the gate (ce-worktree + the deps fix) ---
  # 1. env files: INTENTIONALLY NOT copied. The autonomous service (and the repo's own gate/install
  #    scripts) run in this worktree; copying real .env/.env.* secrets here would expose DB creds / API
  #    keys to a third-party coding service and risk them landing in commits/PRs/telemetry. A gate that
  #    genuinely needs env is a future opt-in (cf. --install-deps), not a silent default.
  # 2. dependencies (symlink, so the gate's tsc/vitest/pytest resolve) + exclude from change detection
  local exclude; exclude="$(git -C "$wt" rev-parse --git-path info/exclude)"
  for dep in node_modules .venv venv; do
    if [ -e "$repo/$dep" ] && [ ! -e "$wt/$dep" ]; then
      ln -s "$repo/$dep" "$wt/$dep" 2>/dev/null && printf '%s\n' "$dep" >> "$exclude"
    fi
  done

  echo "$wt"
}

# The .env files git ignores in a worktree, those inside wholly ignored folders included: status
# names only the folder. Installed dependencies are left out, since some packages ship a .env.
ignored_env() {  # <worktree>
  GIT_LITERAL_PATHSPECS=0 git -C "$1" ls-files --others --ignored --exclude-standard -- ':(glob)**/.env*' \
      ':(exclude,glob)**/node_modules/**' ':(exclude,glob)**/.venv/**' ':(exclude,glob)**/venv/**' |
  while IFS= read -r f; do
    case "$f" in  # a folder here is a repository of its own, which git does not look into
      */) find "$1/$f" -name '.env*' ! -type d ! -path '*/node_modules/*' || exit 1 ;;
      *) echo "$f" ;;
    esac
  done
}

# The worktrees inside this one. Compared as folders, not as text: git may have recorded a path
# through a symlink, and the caller may have typed one.
inside() {  # <repo> <worktree>
  git -C "$1" worktree list --porcelain | sed -n 's/^worktree //p' | while IFS= read -r w; do
    # A listed folder that is gone may have been renamed by hand, with its files: go by git's record.
    p="$(cd -P -- "$w" 2>/dev/null && pwd -P)" || p="$w"
    while p="${p%/*}" && [ -n "$p" ]; do
      if [ "$p" -ef "$2" ]; then echo "another worktree $w"; break; fi
    done
  done
}

# Remove a worktree only when nothing in it would be lost. Never --force: another session may have
# worked there since the run. Files git ignores go with it, as with git's own `worktree remove`,
# except a .env: nobody can rebuild that one, and `create` never puts one there.
remove_wt() {  # <repo> <worktree>
  local left dir
  [ -d "$2" ] || return 0
  # The worktree's top folder, absolute: `git -C <repo>` would read a relative path from <repo>.
  dir="$(git -C "$2" rev-parse --show-toplevel)" && [ "$dir" -ef "$2" ] || dir=""
  if [ -n "$dir" ] && left="$({ git -C "$dir" status --porcelain --untracked-files=all --ignored=matching \
          | awk '!/^!! / || /[ \/"]\.env[^\/]*$/' \
        && ignored_env "$dir" | sed "s|^$dir/||; s/^/!! /"; } | awk '!seen[$0]++' \
      && git -C "$dir" log --format='commit on no branch: %h %s' HEAD --not --branches --tags --remotes \
      && inside "$1" "$dir")" \
    && [ -z "$left" ]; then
    with_lock "$1" git -C "$1" worktree remove "$dir" && return 0
    left="(git would not remove it, see above)"
  fi
  {
    echo "wt.sh: kept $2, removing it could lose this:"
    printf '%s\n' "${left:-(git could not read it, see above)}" | head -10 | sed 's/^/  /'
    echo "  Commit what is needed, or if nobody needs it: git -C $1 worktree remove --force ${dir:-$2}"
  } >&2
  return 1
}

cmd_cleanup() {
  local repo wt mode
  repo="$(repo_root "${1:?repo}")"; wt="${2:?worktree}"; mode="${3:?keep|drop}"
  local branch; branch="$(git -C "$wt" symbolic-ref --short HEAD 2>/dev/null || echo "")"
  remove_wt "$repo" "$wt" || return 1
  if [ "$mode" = drop ] && [ -n "$branch" ] && [ "$branch" != "$(default_branch "$repo")" ]; then
    # never force-delete a branch holding real unpushed work (wt-sweep rule)
    local unpushed; unpushed="$(git -C "$repo" rev-list --count "$branch" --not --remotes 2>/dev/null || echo 0)"
    if [ "${unpushed:-0}" -lt 2 ]; then
      with_lock "$repo" git -C "$repo" branch -D "$branch" 2>/dev/null || true
    else
      echo "wt.sh: kept branch $branch ($unpushed unpushed commits — not force-deleting)" >&2
    fi
  fi
}

default_branch() {
  local b
  b="$(git -C "$1" symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null | sed 's@^origin/@@')"
  # `git symbolic-ref` can exit 0 with EMPTY output when origin/HEAD is unset (common on
  # repos set up via `git remote add` rather than `git clone`), so a trailing `|| echo main`
  # never fires. Probe the actual remote refs locally (no network) before defaulting.
  [ -z "$b" ] && git -C "$1" show-ref --verify -q refs/remotes/origin/main   && b=main
  [ -z "$b" ] && git -C "$1" show-ref --verify -q refs/remotes/origin/master && b=master
  echo "${b:-main}"
}

cmd_sweep() {
  local repo; repo="$(repo_root "${1:?repo}")"
  local dry="${DRY_RUN:-1}"; local now; now="$(date +%s)"
  git -C "$repo" worktree prune 2>/dev/null || true
  git -C "$repo" worktree list --porcelain 2>/dev/null | awk '/^worktree /{print $2}' | while read -r wt; do
    case "$wt" in *"/$WORKTREE_SUBDIR/te-"*) : ;; *) continue ;; esac   # only token-eater worktrees
    [ -d "$wt" ] || continue
    # skip live worktrees (a running session owns them)
    case "$wt" in */.claude/jobs/*|/tmp/*) echo "skip(job): $wt"; continue ;; esac
    local mt; mt="$(stat -c %Y "$wt" 2>/dev/null || stat -f %m "$wt" 2>/dev/null || echo 0)"   # GNU stat || BSD/macOS stat
    if (( (now - mt) / 60 < ACTIVE_MIN )); then echo "skip(active): $wt"; continue; fi
    if command -v lsof >/dev/null 2>&1 && lsof +D "$wt" >/dev/null 2>&1; then echo "skip(in-use): $wt"; continue; fi
    local branch unpushed
    branch="$(git -C "$wt" symbolic-ref --short HEAD 2>/dev/null || echo "")"
    unpushed="$(git -C "$wt" rev-list --count HEAD --not --remotes 2>/dev/null || echo 0)"
    if [ "$dry" = 1 ]; then
      echo "would remove orphan worktree, unless it holds unsaved work: $wt (branch $branch, $unpushed unpushed — branch kept)"
    else
      if remove_wt "$repo" "$wt"; then echo "removed: $wt (branch $branch preserved)"; fi
    fi
  done
  if [ "$dry" = 1 ]; then echo "(DRY_RUN — re-run with DRY_RUN=0 to apply)"; fi
}

case "${1:-}" in
  create)  shift; cmd_create  "$@" ;;
  cleanup) shift; cmd_cleanup "$@" ;;
  sweep)   shift; cmd_sweep   "$@" ;;
  *) die "usage: wt.sh create|cleanup|sweep ..." ;;
esac
