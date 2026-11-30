#!/usr/bin/env bash
# gh-repo-helpers.sh: sourced-only helpers shared by gh-templates-install.sh,
# wt-new.sh, claude-loop.sh, needs-human.sh, pr-land.sh, merge-freeze.sh and
# pro-gate-loop.sh. Not executable on its own.
# wt-sweep.sh / branch-triage.sh keep their inline copies for now; migrating
# them is a deferred pure-dedup refactor (see the harness-frontier blueprint in
# docs/plans/), deliberately not bundled with new-feature work.

# def_of <repo-path>: detected default branch (origin/HEAD, else main/master
# probe, else first origin branch, else "main").
def_of() {
  local repo="$1" ref b
  ref=$(git -C "$repo" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null) \
    && { echo "${ref#origin/}"; return; }
  for b in main master; do
    git -C "$repo" show-ref --verify --quiet "refs/remotes/origin/$b" && { echo "$b"; return; }
  done
  ref=$(git -C "$repo" for-each-ref --format='%(refname:short)' refs/remotes/origin 2>/dev/null \
        | grep -v '^origin/HEAD$' | head -1)
  if [ -n "$ref" ]; then echo "${ref#origin/}"; else echo main; fi
}

# owner_repo_of <repo-path>: "owner/name" from the origin URL, or EMPTY when
# the origin is not a remote URL. Callers must handle empty.
#
# The old one-line `sed -E 's#.*[:/]([^/]+/[^/.]+)(\.git)?$#\1#'` had two bugs,
# both found via issue 391 (2026-08-17):
#   1. `[^/.]+` forbade dots ANYWHERE in the repo name, so it silently failed
#      on this org's own `startupbros.com` and `willmitchell.com`.
#   2. On no match, `sed s###` passes the line through UNCHANGED — so a failure
#      returned the whole origin URL as if it were an "owner/repo" slug, and
#      wt-new.sh handed `git@github.com:Owner/repo.git` to `gh --repo`.
# Parameter expansion instead of a regex: no match means empty, loudly.
# A plain LOCAL PATH origin is supported on purpose: wt-new.test.sh's hermetic
# fixture points origin at a bare repo nested at .../fake/fake.git and expects
# "fake/fake" back (see that file's header). Do not add a "must be a remote
# URL" gate here — it breaks that fixture and real local-bare-repo clones.
owner_repo_of() {
  local url base owner
  url=$(git -C "$1" remote get-url origin 2>/dev/null) || return 0
  [ -n "$url" ] || return 0
  url=${url%.git}
  case "$url" in */*) ;; *) return 0 ;; esac  # need an owner segment
  base=${url##*/}      # repo name (dots allowed)
  owner=${url%/*}      # everything before the last '/'
  owner=${owner##*/}   # last path segment
  owner=${owner##*:}   # drop "host:" for scp-style git@host:owner/repo
  [ -n "$owner" ] && [ -n "$base" ] || return 0
  printf '%s/%s\n' "$owner" "$base"
}

# gh_repo_slug [<dir>]: the GitHub "owner/name" a script should act on for the
# checkout at <dir> (default: the current directory), canonical as gh reports it
# (an org rename resolves to the new name). Prints nothing and returns 1 when it
# cannot tell.
#
# A bare `gh repo view` is not enough: with no default set it picks among the
# remotes itself, and in a fork checkout with an `upstream` remote it picked the
# upstream (tombii/better-ccflare for a hov-router worktree, 2026-11-30), so
# pr-land.sh looked for the PR in the wrong repository. The order here:
#   1. the default `gh repo set-default` recorded, when one is set;
#   2. else the origin remote, canonicalized by `gh repo view <origin-url>`. A
#      failure there returns 1; it never falls through to another remote;
#   3. else (no origin, or an origin that is a local path) gh's own guess, as
#      before.
# Callers keep their own refusal for an empty answer.
gh_repo_slug() (
  local dir="${1:-.}" slug="" url=""
  cd "$dir" 2>/dev/null || return 1
  slug=$(gh repo set-default --view 2>/dev/null) || slug=""
  if [ -n "$slug" ]; then
    slug=$(gh repo view "$slug" --json nameWithOwner --jq .nameWithOwner 2>/dev/null) || slug=""
  else
    url=$(git remote get-url origin 2>/dev/null) || url=""
    case "$url" in
      *://*|[!/]*@*:*)
        slug=$(gh repo view "$url" --json nameWithOwner --jq .nameWithOwner 2>/dev/null) || slug="" ;;
      *) slug=$(gh repo view --json nameWithOwner --jq .nameWithOwner 2>/dev/null) || slug="" ;;
    esac
  fi
  [[ "$slug" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || return 1
  printf '%s\n' "$slug"
)

# for_each_repo <root> <callback> [only]: call <callback> <repo-path> <name>
# for each git repo directly under <root>, deduped by git-common-dir so multiple
# worktrees of one repo are visited once. The callback is invoked directly (no
# pipe/subshell), so counters it increments persist in the caller's scope.
for_each_repo() {
  local root="$1" cb="$2" only="${3:-}"
  local d name common
  declare -A _seen=()
  for d in "$root"/*/; do
    [ -e "${d}.git" ] || continue
    name=$(basename "$d")
    if [ -n "$only" ] && [ "$name" != "$only" ]; then continue; fi
    common=$(cd "$d" 2>/dev/null && realpath -m "$(git rev-parse --git-common-dir 2>/dev/null)" 2>/dev/null) || continue
    [ -n "$common" ] || continue
    [ -n "${_seen[$common]:-}" ] && continue
    _seen[$common]=1
    "$cb" "${d%/}" "$name"
  done
}

