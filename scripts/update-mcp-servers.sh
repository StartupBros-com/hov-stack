#!/usr/bin/env bash
# Update the one supported host MCP checkout and its dependencies, then the live
# checkouts the overlay's `checkout-sync` file lists.
# Scheduled by mcp-servers-update.timer (Sunday 04:00).
#
# checkout-sync: <overlay>/checkout-sync names checkouts that run live from their default
# branch, one absolute or ~/ path per line, `#` comments allowed. Dependency fixes merge to
# those branches, but nothing else pulls the checkout or re-syncs its venv. Each one is
# skipped, with a logged reason, when it is not a git checkout, is not on its default
# branch, has tracked local changes, or is in use (a running process has its cwd, exe or
# an argv path under the checkout, /proc scanned). Otherwise: fetch, merge --ff-only
# --no-autostash, then `uv sync --locked` when uv.lock exists. The in-use scan runs again
# right before the merge and right before the sync; a checkout that became busy is skipped
# there, logged. A skip is not a failure; a failed or timed-out fetch (CHECKOUT_SYNC_FETCH_TIMEOUT
# seconds, default 60), merge or sync is, and exits 1 like any required failure. No file, no work.
# CHECKOUT_SYNC_DRY_RUN=1 (or --dry-run) fetches each listed checkout and reports its decision
# as old -> new from the fetched upstream, and exits with the status a real run would. It
# changes no working tree: no merge, no sync, and no MCP or cache step. It does not need the
# MCP checkout's expected origin.
set -uo pipefail

export PATH="$HOME/.local/bin:$HOME/.local/share/mise/shims:/usr/local/bin:/usr/bin:/bin"

MCP_TARGET="${MCP_TARGET:-$HOME/SITES/discord-mcp}"
NPX_CACHE_PATH="${NPX_CACHE_PATH:-$HOME/.npm/_npx}"
GIT_BIN="${GIT_BIN:-git}"
UV_BIN="${UV_BIN:-uv}"
RM_BIN="${RM_BIN:-rm}"
REALPATH_BIN="${REALPATH_BIN:-realpath}"
# No built-in origin: the checkout this updater may fast-forward is deployment-specific.
# An exported EXPECTED_ORIGIN wins, for one run; otherwise the HOV_MCP_EXPECTED_ORIGIN
# line of the overlay's env file answers. That is where a host sets it: the scheduled
# unit runs without the file in its environment, and `./setup --enable-units` overwrites a line
# edited into the unit. The overlay name is namespaced because claude-env.sh exports the
# file to every session command. Unset in both, the updater refuses before git.
HOV_ROOT="$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")/.."
# shellcheck source=lib/overlay.sh
. "$HOV_ROOT/lib/overlay.sh"
# shellcheck source=lib/repo-update.sh
. "$HOV_ROOT/lib/repo-update.sh"
PROC_ROOT="${CHECKOUT_SYNC_PROC_ROOT:-/proc}"
FETCH_TIMEOUT="${CHECKOUT_SYNC_FETCH_TIMEOUT:-60}"
DRY_RUN="${CHECKOUT_SYNC_DRY_RUN:-0}"
[ "${1:-}" = --dry-run ] && DRY_RUN=1

# The origin guard belongs to the MCP-target step. A dry run touches only the listed
# checkouts, so it does not need it.
EXPECTED_ORIGIN="${EXPECTED_ORIGIN:-$(overlay_env_get HOV_MCP_EXPECTED_ORIGIN)}"
if [ "$DRY_RUN" != 1 ] && [ -z "$EXPECTED_ORIGIN" ]; then
  printf 'ERROR: EXPECTED_ORIGIN is not set and the overlay env has no HOV_MCP_EXPECTED_ORIGIN; set it to the <owner>/<name> the MCP checkout must match\n' >&2
  exit 2
fi

failures=0

required_failure() {
  printf 'ERROR: %s\n' "$1" >&2
  failures=$((failures + 1))
}

normalized_github_identity() {
  local remote=$1 identity

  case "$remote" in
    git@github.com:*) identity=${remote#git@github.com:} ;;
    ssh://git@github.com/*) identity=${remote#ssh://git@github.com/} ;;
    https://github.com/*) identity=${remote#https://github.com/} ;;
    *) return 1 ;;
  esac

  identity=${identity%/}
  identity=${identity%.git}
  case "$identity" in
    */*/*|*[$'\t\r\n ']*|'') return 1 ;;
  esac
  printf '%s\n' "$identity"
}

# fetch_upstream <dir> <label> [timed]: resolve the branch's upstream (it must live on
# origin), then fetch origin. Sets UPSTREAM. Failures are required failures named with
# <label>; returns 1 on one. A listed checkout passes `timed`: its fetch goes through
# repo_fetch_origin under FETCH_TIMEOUT, so one hung remote cannot eat the unit's time. The
# MCP target keeps the plain GIT_BIN fetch.
fetch_upstream() {
  local target=$1 label=$2 timed=${3:-}

  # The upstream is resolved first and must live on origin. A bare `pull`
  # followed whatever remote the branch tracked — a remote the origin-identity
  # check above never vetted — and merging `@{u}` after `fetch origin` would
  # silently stay stale if the branch tracked another remote. Named, refused.
  UPSTREAM=$("$GIT_BIN" -C "$target" rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null) || UPSTREAM=
  case "$UPSTREAM" in
    '')
      required_failure "$label has no upstream branch to fast-forward from (detached HEAD or no tracking branch)"
      return 1
      ;;
    origin/*) ;;
    *)
      required_failure "$label branch tracks $UPSTREAM, not origin"
      return 1
      ;;
  esac
  if [ -n "$timed" ]; then
    if ! repo_fetch_origin "$target" "$FETCH_TIMEOUT"; then
      required_failure "$label fetch failed: $REPO_FETCH_WHY"
      return 1
    fi
  elif ! "$GIT_BIN" -C "$target" fetch origin; then
    required_failure "$label fetch failed"
    return 1
  fi
}

# merge_upstream <dir> <label>: `merge --ff-only --no-autostash` of $UPSTREAM.
#
# Not `pull --ff-only` (dotfiles#481). The global git config (git/config.shared) sets
# pull.rebase and both autoStash keys; under it `pull --ff-only` on a checkout whose local
# edit overlaps the incoming diff does not refuse — it stashes, fast-forwards, pops with
# conflict markers and still exits 0, so this script would count a conflicted tree as a
# successful update. merge --no-autostash keeps the contract lib/repo-update.sh documents
# for dotup: unrelated local edits are tolerated, an overlapping one is refused with git's
# own message in the journal.
merge_upstream() {
  local target=$1 label=$2

  if ! "$GIT_BIN" -C "$target" merge --ff-only --no-autostash --no-overwrite-ignore "$UPSTREAM"; then
    required_failure "$label fast-forward merge failed"
    return 1
  fi
}

update_target() {
  local target=$1 remote identity collision

  if [ ! -d "$target" ]; then
    required_failure "MCP target is missing"
    return
  fi

  if ! remote=$("$GIT_BIN" -C "$target" remote get-url origin 2>/dev/null); then
    required_failure "MCP target origin is missing or unreadable"
    return
  fi
  if ! identity=$(normalized_github_identity "$remote"); then
    required_failure "MCP target origin is malformed or unsupported"
    return
  fi
  if [ "$identity" != "$EXPECTED_ORIGIN" ]; then
    required_failure "MCP target origin is not approved"
    return
  fi

  # Normally sync even after a fetch or merge failure. But sync itself can
  # rewrite an ignored uv.lock that the merge just protected.
  if fetch_upstream "$target" "MCP target" && ! merge_upstream "$target" "MCP target" &&
    IFS= read -r -d '' collision < <(repo_ignored_collisions "$target" "$UPSTREAM" "$GIT_BIN"); then
    printf 'MCP target: skipping dependency sync to preserve ignored path %q\n' "${collision:-unknown}" >&2
    return
  fi

  # Preserve the established uv invocation shape used by this checkout.
  if ! "$UV_BIN" --directory "$target" sync; then
    required_failure "MCP target dependency sync failed"
  fi
}

# path_under <token> <dir>: true when <token> is <dir>, lies below it, or carries it as the
# value of an option (--x=<dir>/..., PATH-style a:<dir>/...). A sibling such as <dir>-old
# does not match.
path_under() {
  case "$1" in
    "$2" | "$2"/* | *[=:]"$2" | *[=:]"$2"/*) return 0 ;;
  esac
  return 1
}

# checkout_in_use <dir>: print why and return 0 when a process runs from <dir> (cwd, exe or
# an argv path below it; a venv inside it counts). A process table with nothing in it is
# unreadable, not idle, so it counts as in use.
checkout_in_use() {
  local dir=$1 p seen=0 link tok
  for p in "$PROC_ROOT"/[0-9]*; do
    [ -d "$p" ] || continue
    seen=$((seen + 1))
    for link in cwd exe; do
      tok=$(readlink "$p/$link" 2>/dev/null) || continue
      if path_under "$tok" "$dir"; then
        printf 'pid %s has its %s under the checkout\n' "${p##*/}" "$link"
        return 0
      fi
    done
    while IFS= read -r -d '' tok; do
      if path_under "$tok" "$dir"; then
        printf 'pid %s runs with an argument under the checkout\n' "${p##*/}"
        return 0
      fi
    done <"$p/cmdline" 2>/dev/null
  done
  if [ "$seen" -eq 0 ]; then
    printf 'cannot inspect running processes under %s\n' "$PROC_ROOT"
    return 0
  fi
  return 1
}

# sync_checkout <path>: one listed checkout. Skips are logged and are not failures.
sync_checkout() {
  local dir=$1 default branch why old new label="checkout-sync $1" want_sync=0 before

  if [ "$("$GIT_BIN" -C "$dir" rev-parse --show-toplevel 2>/dev/null)" != "$dir" ]; then
    printf 'checkout-sync: SKIP %s: not a git checkout\n' "$dir"
    return
  fi
  default=$(repo_default_branch "$dir")
  branch=$("$GIT_BIN" -C "$dir" symbolic-ref --short -q HEAD) || branch=
  if [ "$branch" != "$default" ]; then
    printf 'checkout-sync: SKIP %s: on %s, not the default branch %s\n' "$dir" "${branch:-a detached HEAD}" "$default"
    return
  fi
  if [ -n "$("$GIT_BIN" -C "$dir" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
    printf 'checkout-sync: SKIP %s: has local changes\n' "$dir"
    return
  fi
  if why=$(checkout_in_use "$dir"); then
    printf 'checkout-sync: SKIP %s: in use (%s)\n' "$dir" "$why"
    return
  fi
  [ -f "$dir/uv.lock" ] && want_sync=1

  old=$("$GIT_BIN" -C "$dir" rev-parse --short HEAD)
  before=$failures
  fetch_upstream "$dir" "$label" timed || {
    printf 'checkout-sync: FAILED %s: %s -> %s\n' "$dir" "$old" "$old"
    return
  }
  if [ "$DRY_RUN" = 1 ]; then
    local collision
    if "$GIT_BIN" -C "$dir" merge-base --is-ancestor "$UPSTREAM" HEAD; then
      printf 'checkout-sync: DRY-RUN %s: already up to date at %s; %s\n' "$dir" "$old" \
        "$([ "$want_sync" = 1 ] && printf 'would run uv sync --locked' || printf 'no uv sync would run (no uv.lock)')"
      return
    fi
    if IFS= read -r -d '' collision < <(repo_ignored_collisions "$dir" "$UPSTREAM" "$GIT_BIN"); then
      required_failure "$label DRY-RUN: ignored path ${collision:-unknown} blocks fast-forward"
      return
    fi
    new=$("$GIT_BIN" -C "$dir" rev-parse --short "$UPSTREAM")
    printf 'checkout-sync: DRY-RUN %s: would fast-forward %s -> %s from %s; %s\n' \
      "$dir" "$old" "$new" "$UPSTREAM" \
      "$([ "$want_sync" = 1 ] && printf 'would run uv sync --locked' || printf 'no uv sync would run (no uv.lock)')"
    return
  fi

  # The scan above ran before a fetch that can take a while; a process may have started
  # since. Look again right before each step that changes the checkout.
  if why=$(checkout_in_use "$dir"); then
    printf 'checkout-sync: SKIP %s: in use before the merge (%s)\n' "$dir" "$why"
    return
  fi
  if merge_upstream "$dir" "$label" && [ "$want_sync" = 1 ]; then
    if why=$(checkout_in_use "$dir"); then
      printf 'checkout-sync: SKIP %s: merged, uv sync skipped, in use before the sync (%s)\n' "$dir" "$why"
      return
    fi
    "$UV_BIN" --directory "$dir" sync --locked || required_failure "$label dependency sync failed"
  fi
  new=$("$GIT_BIN" -C "$dir" rev-parse --short HEAD)
  if [ "$failures" -eq "$before" ]; then
    printf 'checkout-sync: %s: %s -> %s\n' "$dir" "$old" "$new"
  else
    printf 'checkout-sync: FAILED %s: %s -> %s\n' "$dir" "$old" "$new"
  fi
}

# sync_listed_checkouts: every path in <overlay>/checkout-sync. No overlay or no file: no work.
sync_listed_checkouts() {
  local overlay list line dir n=0 entry
  overlay=$(overlay_dir) || return 0
  list=$overlay/checkout-sync
  [ -f "$list" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    n=$((n + 1))
    line=${line%%#*}
    line=${line#"${line%%[![:space:]]*}"}
    line=${line%"${line##*[![:space:]]}"}
    [ -n "$line" ] || continue
    entry=$line
    case "$line" in
      \~/*) line=$HOME/${line#\~/} ;;
    esac
    case "$line" in
      /*) ;;
      *)
        required_failure "checkout-sync entry '$entry' (line $n) is not an absolute path"
        continue
        ;;
    esac
    dir=$("$REALPATH_BIN" -m -- "$line" 2>/dev/null) || dir=$line
    sync_checkout "$dir"
  done <"$list"
}

reset_npx_cache() {
  local cache_path=$1 cache_canonical home_canonical

  case "$cache_path" in
    /*) ;;
    *)
      required_failure "npx cache path must be absolute"
      return
      ;;
  esac

  if ! cache_canonical=$("$REALPATH_BIN" -m -- "$cache_path" 2>/dev/null) ||
    ! home_canonical=$("$REALPATH_BIN" -m -- "$HOME" 2>/dev/null); then
    required_failure "npx cache path could not be resolved safely"
    return
  fi
  if [ "$cache_canonical" = / ] || [ "$cache_canonical" = "$home_canonical" ]; then
    required_failure "refusing unsafe npx cache path"
    return
  fi

  # Cache clearing must stay local and deterministic: never download or invoke
  # a package for this operation.
  if ! "$RM_BIN" -rf -- "$cache_canonical"; then
    required_failure "npx cache reset failed"
  fi
}

if [ "$DRY_RUN" = 1 ]; then
  sync_listed_checkouts
  if [ "$failures" -ne 0 ]; then
    printf 'ERROR: checkout-sync dry run found %s required failure(s)\n' "$failures" >&2
    exit 1
  fi
  exit 0
fi

update_target "$MCP_TARGET"

sync_listed_checkouts

# This cleanup is useful but does not invalidate a successful repo update.
if ! "$UV_BIN" cache clean; then
  printf 'WARN: optional uv tool-cache cleanup failed\n' >&2
fi

reset_npx_cache "$NPX_CACHE_PATH"

if [ "$failures" -ne 0 ]; then
  printf 'ERROR: MCP update completed with %s required failure(s)\n' "$failures" >&2
  exit 1
fi

printf 'MCP update completed successfully\n'
