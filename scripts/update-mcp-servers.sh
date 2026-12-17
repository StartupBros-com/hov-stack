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
# --no-autostash, then `uv sync --locked` when uv.lock exists. A skip is not a failure; a
# failed fetch, merge or sync is, and exits 1 like any required failure. No file, no work.
# CHECKOUT_SYNC_DRY_RUN=1 (or --dry-run) reports each checkout's decision from the refs
# already fetched and changes nothing: no fetch, no merge, no sync, and no MCP or cache step.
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
EXPECTED_ORIGIN="${EXPECTED_ORIGIN:-$(overlay_env_get HOV_MCP_EXPECTED_ORIGIN)}"
if [ -z "$EXPECTED_ORIGIN" ]; then
  printf 'ERROR: EXPECTED_ORIGIN is not set and the overlay env has no HOV_MCP_EXPECTED_ORIGIN; set it to the <owner>/<name> the MCP checkout must match\n' >&2
  exit 2
fi

PROC_ROOT="${CHECKOUT_SYNC_PROC_ROOT:-/proc}"
DRY_RUN="${CHECKOUT_SYNC_DRY_RUN:-0}"
[ "${1:-}" = --dry-run ] && DRY_RUN=1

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

# fast_forward_origin <dir> <label>: fetch + ff-only merge of the branch's origin upstream.
# Failures are required failures named with <label>.
fast_forward_origin() {
  local target=$1 label=$2 upstream

  # fetch + `merge --ff-only --no-autostash <upstream>`, not `pull --ff-only`
  # (dotfiles#481). The global git config (git/config.shared) sets pull.rebase
  # and both autoStash keys; under it `pull --ff-only` on a checkout whose local
  # edit overlaps the incoming diff does not refuse — it stashes, fast-forwards,
  # pops with conflict markers and still exits 0, so this script would count a
  # conflicted tree as a successful update. merge --no-autostash keeps the
  # contract lib/repo-update.sh documents for dotup: unrelated local edits are
  # tolerated, an overlapping one is refused with git's own message in the
  # journal. (`pull --no-autostash` would instead refuse on ANY dirt under
  # pull.rebase=true, before fetching.)
  #
  # The upstream is resolved first and must live on origin. A bare `pull`
  # followed whatever remote the branch tracked — a remote the origin-identity
  # check above never vetted — and merging `@{u}` after `fetch origin` would
  # silently stay stale if the branch tracked another remote. Named, refused.
  upstream=$("$GIT_BIN" -C "$target" rev-parse --abbrev-ref --symbolic-full-name '@{u}' 2>/dev/null) || upstream=
  case "$upstream" in
    '')
      required_failure "$label has no upstream branch to fast-forward from (detached HEAD or no tracking branch)"
      ;;
    origin/*)
      if ! "$GIT_BIN" -C "$target" fetch origin; then
        required_failure "$label fetch failed"
      elif ! "$GIT_BIN" -C "$target" merge --ff-only --no-autostash "$upstream"; then
        required_failure "$label fast-forward merge failed"
      fi
      ;;
    *)
      required_failure "$label branch tracks $upstream, not origin"
      ;;
  esac
}

update_target() {
  local target=$1 remote identity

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

  fast_forward_origin "$target" "MCP target"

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
  local dir=$1 default branch why old new upstream before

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

  old=$("$GIT_BIN" -C "$dir" rev-parse --short HEAD)
  if [ "$DRY_RUN" = 1 ]; then
    upstream=$("$GIT_BIN" -C "$dir" rev-parse --short '@{u}' 2>/dev/null) || upstream=$old
    printf 'checkout-sync: DRY-RUN %s: would fast-forward %s -> %s from the last fetch%s\n' \
      "$dir" "$old" "$upstream" "$([ -f "$dir/uv.lock" ] && printf ' and run uv sync --locked')"
    return
  fi

  before=$failures
  fast_forward_origin "$dir" "checkout-sync $dir"
  if [ "$failures" -eq "$before" ] && [ -f "$dir/uv.lock" ] &&
    ! "$UV_BIN" --directory "$dir" sync --locked; then
    required_failure "checkout-sync $dir dependency sync failed"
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
  local overlay list line dir
  overlay=$(overlay_dir) || return 0
  list=$overlay/checkout-sync
  [ -f "$list" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%%#*}
    line=${line#"${line%%[![:space:]]*}"}
    line=${line%"${line##*[![:space:]]}"}
    [ -n "$line" ] || continue
    case "$line" in
      \~/*) line=$HOME/${line#\~/} ;;
    esac
    case "$line" in
      /*) ;;
      *)
        required_failure "checkout-sync entry is not an absolute path"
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
