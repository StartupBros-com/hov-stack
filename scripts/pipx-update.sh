#!/usr/bin/env bash
# shellcheck disable=SC2034,SC2154,SC2329
# (the per-tool variables and apply_env are shared with lib/py-env-upgrade.sh)
# pipx-update.sh — upgrade pipx-installed tools and their dependencies, held back by a
# release-age floor.
# Run by tool-update.sh (so tools-auto-update.timer covers it) and by hand.
#
# Ceremony Test (HARNESS.md § Doctrine):
#   consumer    — tool-update.sh, hence tools-auto-update.timer (daily), and the operator.
#   gate        — only versions uploaded at least PIPX_UPDATE_MIN_AGE_DAYS (3) ago are
#                 eligible, the same floor Renovate applies to the fleet's dependencies,
#                 and a new major only once PIPX_UPDATE_MAJOR_AGE_DAYS (14) old, as
#                 Renovate holds majors.
#                 Enforced by the resolver, not by this script: the apply is the planned
#                 `uv pip install --upgrade` itself, whose UV_EXCLUDE_NEWER hides every
#                 newer upload; `pipx upgrade` then only brings pipx's record and app links
#                 up to the venv. A tool's current version is never lowered when the floor
#                 sits below it.
#                 The plan covers every package in the venv, not only the tool: a tool
#                 whose own version is current is upgraded when a dependency is stale,
#                 and a new major of a dependency waits the major floor too.
#                 After an apply the same plan must come back empty, `uv pip check` must
#                 pass and the tool's metadata and console scripts must be present, or
#                 the venv is put back to its pre-upgrade `uv pip freeze` and the run
#                 reports FAIL (shared code: lib/py-env-upgrade.sh).
#                 A console script is never run unless the tool opts in: a name listed in
#                 the overlay file tool-smoke, with the argv to run (`<name> <argv...>`,
#                 e.g. a --version or --help that loads nothing and needs no network), is
#                 run before the upgrade and again after it, under a timeout. Passing
#                 before and failing after rolls the upgrade back. The check exists
#                 because metadata, console scripts and `uv pip check` all pass for a tool
#                 whose upgraded dependency removed an API the tool imports.
#   defect      — an unattended `pipx upgrade-all` installs whatever PyPI published a
#                 minute ago, including a hijacked or yanked-late release, and moves
#                 tools across major versions unseen. This script itself compared only the
#                 tool's own version, so "current" hid stale dependencies (a filelock
#                 release with 30 OSV advisories survived in a tool reported current).
#   delete-when — pipx's own floor (`pipx upgrade --cooldown DAYS`, since pipx 1.21) also
#                 moves a tool's dependencies, holds a new major longer and rolls back an
#                 upgrade that fails its checks. In pipx 1.21.3 it does none of the three.
#
# Skipped, never upgraded:
#   - a name listed in the overlay file pipx-update-skip (one per line, # comments;
#     the overlay directory is $HOV_STACK_OVERLAY or ~/.config/hov-stack). Use it for
#     a tool whose venv something else depends on at run time.
#   - any venv whose spec is not a plain PyPI requirement: a git URL, a local path, a
#     file, a pinned or ranged specifier. pipx upgrade would re-resolve those from
#     somewhere other than the floored index, or drop the pin.
#   - a venv pipx itself holds back or installs its own way: `pipx pin` on the tool, a
#     lock file, recorded pip args (an index or flags), or its own `--cooldown`, on the tool
#     or on an injected package; or an injected package that is not a plain PyPI
#     requirement. The apply goes through uv, which would bypass each of those. Plain
#     injected packages are planned and upgraded with the tool, except one pinned with
#     `pipx pin --injected-only`: as pipx upgrade does, the tool still moves and that
#     package stays at its installed version.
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
#         TOOL_SMOKE_FILE                overrides the overlay tool-smoke file path
#         TOOL_SMOKE_TIMEOUT             seconds a smoke command may run, default 30

set -uo pipefail

DRY_RUN=${DRY_RUN:-1}
MIN_AGE_DAYS=${PIPX_UPDATE_MIN_AGE_DAYS:-3}
MAJOR_AGE_DAYS=${PIPX_UPDATE_MAJOR_AGE_DAYS:-14}
OVERLAY=${HOV_STACK_OVERLAY:-$HOME/.config/hov-stack}
SKIP_FILE=${PIPX_UPDATE_SKIP_FILE:-$OVERLAY/pipx-update-skip}
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=lib/py-env-upgrade.sh disable=SC2034,SC2154,SC2329
. "$HERE/lib/py-env-upgrade.sh"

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

# name<TAB>package<TAB>version<TAB>requirements<TAB>pinned<TAB>reason. reason is empty when the
# tool can be upgraded; it comes last because read collapses an empty tab-separated field, and
# pinned is "-" when empty for the same reason. package is the PyPI project name (the venv name
# differs under a pipx --suffix). requirements, space separated, are what the plan and the
# apply resolve together: the tool's spec with its extras, then each injected package not
# pinned with pipx pin, as pipx upgrade --include-injected would. pinned lists the injected
# specs that are; the loop adds each at its installed version.
list_venvs() {
  "$PIPX" list --json | python3 -I -c '
import json, re, sys
plain = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?$")

def held(p):
    # Each of these is a choice pipx keeps for one package, the tool or an injected one, and
    # an apply through uv would not.
    return ("installed from a lock file" if p.get("lock_file")
            else "installed with pip args this script does not pass to uv" if p.get("pip_args")
            else "given its own pipx cooldown" if p.get("cooldown_days")
            else "")

for name, venv in sorted(json.load(sys.stdin)["venvs"].items()):
    meta = venv["metadata"]
    main = meta["main_package"]
    spec = main["package_or_url"]
    inj = meta.get("injected_packages") or {}
    injected = [p.get("package_or_url") or "" for p in inj.values()]
    inj_held = next(("injected " + k + " is " + held(p) for k, p in sorted(inj.items()) if held(p)), "")
    inj_reqs = [p.get("package_or_url") or "" for p in inj.values() if not p.get("pinned")]
    # pipx upgrade leaves an injected package pinned with pipx pin --injected-only where it is.
    # The loop holds it at the version the venv has, which the pipx record can lag (a rollback,
    # or a hand install with pipx runpip). "-" stands for none: an empty field between tabs
    # would be read as part of the next one.
    pinned = " ".join(p.get("package_or_url") or "" for p in inj.values() if p.get("pinned")) or "-"
    # The kind only: a URL can carry a credential, a path names the host.
    kind = "url" if "://" in spec else "path" if "/" in spec else "pinned or ranged"
    reason = ("spec is not a plain PyPI requirement: " + kind if not plain.match(spec)
              else "pinned with pipx pin" if main.get("pinned")
              else held(main)
              or ("an injected package is not a plain PyPI requirement" if not all(map(plain.match, injected))
                  else inj_held))
    reqs = " ".join([spec] + inj_reqs) if not reason else spec.split("[")[0] if plain.match(spec) else name
    print("\t".join([name, spec.split("[")[0], main["package_version"], reqs, pinned, reason]))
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

selected() {
  [ ${#want[@]} -eq 0 ] && return 0
  local w; for w in "${want[@]}"; do [ "$w" = "$1" ] && return 0; done; return 1
}

FLOOR=$(date -u -d "$MIN_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad floor"; exit 1; }
VENVS_DIR=$("$PIPX" environment --value PIPX_LOCAL_VENVS 2>/dev/null)
[ -n "$VENVS_DIR" ] || { echo "FAIL: pipx environment gave no PIPX_LOCAL_VENVS"; exit 1; }

MAJOR_FLOOR=$(date -u -d "$MAJOR_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad major floor"; exit 1; }

echo "pipx: release floor $FLOOR ($MIN_AGE_DAYS days; a new major $MAJOR_AGE_DAYS days)"

label=pipx
promote="$HOME/.claude/scripts/pipx-update.sh"
# The apply is the plan without --dry-run: the same uv, floor, venv and requirements as
# plan_env. `pipx upgrade` alone is not: pipx 1.21 on the uv backend passes
# `--upgrade-package <tool>`, so uv keeps every installed dependency it can and a stale
# dependency never moves (pipx 1.18 re-resolved them all). pipx runs second, with nothing
# left to install, to record the tool's new version and link any app it added.
apply_env() {
  UV_EXCLUDE_NEWER=$tool_floor timeout 600 "$UV" pip install --upgrade --python "$py" "${reqs[@]}" &&
    PIPX_DEFAULT_BACKEND=uv UV_EXCLUDE_NEWER=$tool_floor timeout 120 "$PIPX" upgrade --include-injected "$name"
}

rc=0
done_list=()
while IFS=$'\t' read -r name pkg cur reqline pinned reason; do
  [ -z "$name" ] && continue
  selected "$name" || continue

  if skipped_in_file "$SKIP_FILE" "$name" || skipped_in_file "$SKIP_FILE" "$pkg"; then
    echo "$name: $cur — skipped (listed in $SKIP_FILE)"; continue
  fi
  if [ -n "$reason" ]; then echo "$name: $cur — skipped ($reason)"; continue; fi

  py=$VENVS_DIR/$name/bin/python
  meta=$VENVS_DIR/$name/pipx_metadata.json
  # The venv is the truth: a rolled-back upgrade leaves pipx's own record behind it.
  if [ -x "$py" ] && installed=$(env_version "$py" "$pkg"); then cur=$installed; fi
  read -r -a reqs <<<"$reqline"
  unread=""
  # Without an interpreter process_tool reports that, which says more than an unread pin.
  if [ "$pinned" != - ] && [ -x "$py" ]; then
    read -r -a pins <<<"$pinned"
    for spec in "${pins[@]}"; do
      if v=$(env_version "$py" "${spec%%\[*}"); then reqs+=("$spec==$v"); else unread=${spec%%\[*}; break; fi
    done
  fi
  if [ -n "$unread" ]; then
    echo "$name: $cur — skipped (injected $unread is pinned with pipx pin, and its installed version could not be read)"; continue
  fi
  process_tool
done <<<"$venvs"

if [ ${#done_list[@]} -gt 0 ]; then
  say "pipx tools auto-updated: ${done_list[*]}" complete
fi
exit $rc
