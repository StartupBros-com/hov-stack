#!/usr/bin/env bash
# pipx-update.sh — upgrade pipx-installed tools, held back by a release-age floor.
# Run by tool-update.sh (so tools-auto-update.timer covers it) and by hand.
#
# Ceremony Test (HARNESS.md § Doctrine):
#   consumer    — tool-update.sh, hence tools-auto-update.timer (daily), and the operator.
#   gate        — only versions uploaded at least PIPX_UPDATE_MIN_AGE_DAYS (3) ago are
#                 eligible, the same floor Renovate applies to the fleet's dependencies,
#                 and a new major only once PIPX_UPDATE_MAJOR_AGE_DAYS (14) old, as
#                 Renovate holds majors.
#                 Enforced by the resolver, not by this script: pipx runs on the uv
#                 backend, whose UV_EXCLUDE_NEWER hides every newer upload. The pip
#                 backend has no such floor. A tool's current version is never lowered
#                 when the floor sits below it.
#   defect      — an unattended `pipx upgrade-all` installs whatever PyPI published a
#                 minute ago, including a hijacked or yanked-late release, and moves
#                 tools across major versions unseen.
#   delete-when — pipx gains a release-age floor of its own.
#
# Skipped, never upgraded:
#   - a name listed in the overlay file pipx-update-skip (one per line, # comments;
#     the overlay directory is $HOV_STACK_OVERLAY or ~/.config/hov-stack). Use it for
#     a tool whose venv something else depends on at run time.
#   - any venv whose spec is not a plain PyPI requirement: a git URL, a local path, a
#     file, a pinned or ranged specifier. pipx upgrade would re-resolve those from
#     somewhere other than the floored index, or drop the pin.
#
# One tool failing never stops the others. Exit 1 only when a real upgrade of a
# non-skipped tool failed, or the environment is wrong (no uv, no pipx list). A tool
# whose target cannot be resolved (offline, index error) is reported and left alone.
#
# Usage:  pipx-update.sh [venv...]       plan: print current -> target, change nothing
#         DRY_RUN=0 pipx-update.sh       upgrade
#         pipx-update.sh --any-installed exit 0 if pipx lists at least one venv, else 1;
#                                        no network (tool-update.sh's timer gate)
# Env:    PIPX_UPDATE_MIN_AGE_DAYS       floor, default 3
#         PIPX_UPDATE_MAJOR_AGE_DAYS     floor for a new major version, default 14
#         PIPX_UPDATE_SKIP_FILE          overrides the overlay skip file path

set -uo pipefail

DRY_RUN=${DRY_RUN:-1}
MIN_AGE_DAYS=${PIPX_UPDATE_MIN_AGE_DAYS:-3}
MAJOR_AGE_DAYS=${PIPX_UPDATE_MAJOR_AGE_DAYS:-14}
OVERLAY=${HOV_STACK_OVERLAY:-$HOME/.config/hov-stack}
SKIP_FILE=${PIPX_UPDATE_SKIP_FILE:-$OVERLAY/pipx-update-skip}
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

say() { [ -x "$HERE/notify.sh" ] && "$HERE/notify.sh" "$1" "${2:-default}" >/dev/null 2>&1; return 0; }

# A systemd user service has no ~/.local/bin on PATH (see tool-update.sh).
find_cmd() {
  command -v "$1" 2>/dev/null && return 0
  [ -x "$HOME/.local/bin/$1" ] && printf '%s' "$HOME/.local/bin/$1"
}

ANY_INSTALLED=0
if [ "${1:-}" = --any-installed ]; then ANY_INSTALLED=1; shift; fi
want=("$@")

PIPX=$(find_cmd pipx) || PIPX=""
if [ -z "$PIPX" ]; then
  [ "$ANY_INSTALLED" = 1 ] && exit 1
  echo "pipx: not installed — skipped"; exit 0
fi

# name<TAB>package<TAB>version<TAB>reason. reason is empty for a plain PyPI requirement.
# package is the PyPI project name (the venv name differs under a pipx --suffix).
list_venvs() {
  "$PIPX" list --json | python3 -I -c '
import json, re, sys
plain = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?$")
for name, venv in sorted(json.load(sys.stdin)["venvs"].items()):
    main = venv["metadata"]["main_package"]
    spec = main["package_or_url"]
    # The kind only: a URL can carry a credential, a path names the host.
    kind = "url" if "://" in spec else "path" if "/" in spec else "pinned or ranged"
    reason = "" if plain.match(spec) else "spec is not a plain PyPI requirement: " + kind
    print("\t".join([name, spec.split("[")[0], main["package_version"], reason]))
'
}

venvs=$(list_venvs) || { echo "FAIL: pipx list --json failed"; exit 1; }
if [ "$ANY_INSTALLED" = 1 ]; then [ -n "$venvs" ]; exit; fi

UV=$(find_cmd uv) || UV=""
if [ -z "$UV" ]; then
  echo "FAIL: uv not found. The release-age floor needs the uv backend; refusing to upgrade without it."
  say "pipx-update: uv missing, nothing checked" input
  exit 1
fi

norm() { printf '%s' "$1" | tr 'A-Z_.' 'a-z--' | sed 's/--*/-/g'; }

skipped_by_overlay() {
  [ -f "$SKIP_FILE" ] || return 1
  local line n; n=$(norm "$1")
  while IFS= read -r line; do
    line=${line%%#*}; line=$(printf '%s' "$line" | tr -d '[:space:]')
    [ -n "$line" ] && [ "$(norm "$line")" = "$n" ] && return 0
  done <"$SKIP_FILE"
  return 1
}

selected() {
  [ ${#want[@]} -eq 0 ] && return 0
  local w; for w in "${want[@]}"; do [ "$w" = "$1" ] && return 0; done; return 1
}

FLOOR=$(date -u -d "$MIN_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad floor"; exit 1; }
VENVS_DIR=$("$PIPX" environment --value PIPX_LOCAL_VENVS 2>/dev/null)
[ -n "$VENVS_DIR" ] || { echo "FAIL: pipx environment gave no PIPX_LOCAL_VENVS"; exit 1; }

MAJOR_FLOOR=$(date -u -d "$MAJOR_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad major floor"; exit 1; }

echo "pipx: release floor $FLOOR ($MIN_AGE_DAYS days; a new major $MAJOR_AGE_DAYS days)"

major() { printf '%s' "${1#*:}" | sed 's/^[vV]//; s/[^0-9].*//'; }

# Sets target to the version `pip install --upgrade` resolves for $pkg in $py under the
# floor $1 (empty when the resolver would not touch it). Returns 1, after saying so,
# when the resolver fails.
resolve_target() {
  local plan prc l want_n
  plan=$(UV_EXCLUDE_NEWER=$1 timeout 120 "$UV" pip install --dry-run --upgrade \
           --python "$py" "$pkg" 2>&1)
  prc=$?
  if [ $prc -ne 0 ]; then
    echo "$name: $cur (target unknown: $(printf '%s' "$plan" | tail -1)); leaving in place"
    return 1
  fi
  target=""
  want_n=$(norm "$pkg")
  while IFS= read -r l; do
    case $l in
      " + "*"=="*) l=${l# + }; [ "$(norm "${l%%==*}")" = "$want_n" ] && target=${l#*==} ;;
    esac
  done <<<"$plan"
  return 0
}

rc=0
done_list=()
while IFS=$'\t' read -r name pkg cur reason; do
  [ -z "$name" ] && continue
  selected "$name" || continue

  if skipped_by_overlay "$name" || skipped_by_overlay "$pkg"; then
    echo "$name: $cur — skipped (listed in $SKIP_FILE)"; continue
  fi
  if [ -n "$reason" ]; then echo "$name: $cur — skipped ($reason)"; continue; fi

  py=$VENVS_DIR/$name/bin/python
  [ -x "$py" ] || { echo "$name: $cur — skipped (no interpreter at $py)"; continue; }

  # Ask the resolver exactly what the upgrade would do. The same uv, the same floor
  # and the same venv as the upgrade below, so plan and apply cannot disagree.
  tool_floor=$FLOOR
  resolve_target "$tool_floor" || continue
  # A new major waits MAJOR_AGE_DAYS, as Renovate holds majors: re-resolve under the
  # longer floor, which may still land on the newest release of the current major.
  if [ -n "$target" ] && [ "$(major "$cur")" != "$(major "$target")" ]; then
    held=$target
    tool_floor=$MAJOR_FLOOR
    resolve_target "$tool_floor" || continue
    [ "$target" != "$held" ] && echo "$name: major $held held until $MAJOR_AGE_DAYS days old"
  fi

  if [ -z "$target" ] || [ "$target" = "$cur" ]; then echo "$name: $cur — current"; continue; fi
  if [ "$(printf '%s\n%s\n' "$cur" "$target" | sort -V | tail -1)" = "$cur" ]; then
    echo "$name: $cur (newest outside the floor $target) — ahead of floor, leaving alone"
    continue
  fi

  flag=""
  [ "$(major "$cur")" != "$(major "$target")" ] && flag=" MAJOR"

  if [ "$DRY_RUN" != "0" ]; then
    echo "WARN $name behind: $cur -> $target$flag (promote: DRY_RUN=0 $HOME/.claude/scripts/pipx-update.sh $name)"
    continue
  fi

  echo "$name: $cur -> $target$flag"
  if ! out=$(PIPX_DEFAULT_BACKEND=uv UV_EXCLUDE_NEWER=$tool_floor timeout 600 "$PIPX" upgrade "$name" 2>&1); then
    echo "  FAIL: pipx upgrade $name: $(printf '%s' "$out" | tail -3)"
    say "pipx upgrade $name FAILED ($cur -> $target)" input; rc=1; continue
  fi
  new=$("$py" -I -c 'import importlib.metadata as m, sys; print(m.version(sys.argv[1]))' "$pkg" 2>&1)
  if [ "$new" != "$target" ]; then
    echo "  FAIL: after upgrade $name reports '$new', expected $target"
    say "pipx upgrade $name: unexpected version '$new' (wanted $target)" input; rc=1; continue
  fi
  echo "  UPGRADED $name $cur -> $new$flag"
  done_list+=("$name $cur->$new$flag")
done <<<"$venvs"

if [ ${#done_list[@]} -gt 0 ]; then
  say "pipx tools auto-updated: ${done_list[*]}" complete
fi
exit $rc
