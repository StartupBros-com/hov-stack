#!/usr/bin/env bash
# shellcheck disable=SC2034,SC2154,SC2329
# (the per-tool variables and apply_env are shared with lib/py-env-upgrade.sh)
# venv-update.sh — upgrade everything in the venvs the bundled data commands run from
# (gsc, ga4: the gsc venv; vastai: the vastai venv) except their top-level pins.
# Run by tool-update.sh (so tools-auto-update.timer covers it) and by hand.
#
# Ceremony Test (HARNESS.md § Doctrine):
#   consumer    — tool-update.sh, hence tools-auto-update.timer (daily), and the operator.
#   gate        — the same one pipx-update.sh runs, from the same shared code
#                 (lib/py-env-upgrade.sh): only versions uploaded at least
#                 PIPX_UPDATE_MIN_AGE_DAYS (3) ago, a new major only once
#                 PIPX_UPDATE_MAJOR_AGE_DAYS (14) old, enforced by the resolver
#                 (UV_EXCLUDE_NEWER on the planned `uv pip install --upgrade`); after the
#                 apply the same plan must come back empty and `uv pip check` must pass,
#                 and the venv's own `venv-install.sh <name> check` (pins held, modules
#                 import, bin/vastai executable) must pass if it passed before, or the
#                 venv goes back to its pre-upgrade `uv pip freeze`. An overlay tool-smoke
#                 line naming the venv replaces that smoke command.
#                 The pins are venv-install.sh's PINS, read through `venv-install.sh <name>
#                 show` and passed to the resolver as `==` requirements, so they hold and
#                 everything else moves. Renovate moves the pins (renovate.json); this
#                 pass moves what the pins pull in.
#   defect      — venv-install.sh's install is a no-op once the pins match, and nothing
#                 else touched these venvs, so every other package stayed at whatever
#                 resolved on install day: on one host pillow with dozens of open
#                 advisories, cryptography and opentelemetry-api with more.
#   delete-when — the gsc and vastai venvs stop existing, or venv-install.sh's install
#                 refreshes what the pins pull in.
#
# A missing venv is skipped (venv-install.sh builds it). One install or upgrade at a time per
# venv: the same lock venv-install.sh takes, so the two never run together; without flock
# the venv is skipped.
#
# Usage:  venv-update.sh [gsc|vastai...]    plan: print current -> target, change nothing
#         DRY_RUN=0 venv-update.sh          upgrade
#         venv-update.sh --any-installed    exit 0 if a venv exists, else 1; no network
# Env:    PIPX_UPDATE_MIN_AGE_DAYS, PIPX_UPDATE_MAJOR_AGE_DAYS, TOOL_SMOKE_FILE,
#         TOOL_SMOKE_TIMEOUT as in pipx-update.sh; VENV_UPDATE_LOCK_WAIT seconds to wait for
#         the venv's lock, default 600; VASTAI_VENV moves the vastai venv, as for the wrapper.

set -uo pipefail

DRY_RUN=${DRY_RUN:-1}
MIN_AGE_DAYS=${PIPX_UPDATE_MIN_AGE_DAYS:-3}
MAJOR_AGE_DAYS=${PIPX_UPDATE_MAJOR_AGE_DAYS:-14}
LOCK_WAIT=${VENV_UPDATE_LOCK_WAIT:-600}
HERE=$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)
INSTALLER=$HERE/../plugins/hov-stack/skills/hov-setup/scripts/venv-install.sh
# shellcheck source=lib/py-env-upgrade.sh disable=SC2034,SC2154,SC2329
. "$HERE/lib/py-env-upgrade.sh"

# The lib's smoke lookup stays: an overlay line wins. Without one, the smoke command is the
# installer's check, which runs no vendor binary (vastai contacts its service when started).
eval "lib_$(declare -f smoke_lookup)"
smoke_lookup() {
  lib_smoke_lookup "$@"
  if [ ${#SMOKE_ARGV[@]} -eq 0 ] && [ -z "$SMOKE_ERR" ]; then SMOKE_ARGV=(bash "$INSTALLER" "$name" check); fi
  return 0
}

say() { [ -x "$HERE/notify.sh" ] && "$HERE/notify.sh" "$1" "${2:-default}" >/dev/null 2>&1; return 0; }

# A systemd user service has no ~/.local/bin on PATH (see tool-update.sh).
find_cmd() {
  command -v "$1" 2>/dev/null && return 0
  [ -x "$HOME/.local/bin/$1" ] && printf '%s' "$HOME/.local/bin/$1"
}

ANY_INSTALLED=0
if [ "${1:-}" = --any-installed ]; then ANY_INSTALLED=1; shift; fi
want=("$@")

selected() {
  [ ${#want[@]} -eq 0 ] && return 0
  local w; for w in "${want[@]}"; do [ "$w" = "$1" ] && return 0; done; return 1
}

# name<TAB>venv<TAB>lock<TAB>pins for each selected venv whose interpreter exists.
list_venvs() {
  local n line v l p
  for n in gsc vastai; do
    selected "$n" || continue
    line=$(bash "$INSTALLER" "$n" show) || { echo "FAIL: venv-install.sh $n show failed" >&2; return 1; }
    IFS=$'\t' read -r v l p <<<"$line"
    if [ -x "$v/bin/python" ]; then printf '%s\t%s\t%s\t%s\n' "$n" "$v" "$l" "$p"; fi
  done
  return 0
}

venvs=$(list_venvs) || exit 1
if [ "$ANY_INSTALLED" = 1 ]; then [ -n "$venvs" ]; exit; fi
if [ -z "$venvs" ]; then echo "venv: no gsc or vastai venv — skipped"; exit 0; fi

UV=$(find_cmd uv) || UV=""
if [ -z "$UV" ]; then
  echo "FAIL: uv not found. The release-age floor needs uv; refusing to upgrade without it."
  say "venv-update: uv missing, nothing checked" input
  exit 1
fi
FLOCK=$(command -v flock 2>/dev/null || true)

FLOOR=$(date -u -d "$MIN_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad floor"; exit 1; }
MAJOR_FLOOR=$(date -u -d "$MAJOR_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad major floor"; exit 1; }
echo "venv: release floor $FLOOR ($MIN_AGE_DAYS days; a new major $MAJOR_AGE_DAYS days)"

label=venv
meta=""
promote="$HOME/.claude/scripts/venv-update.sh"
# The pins are `==` requirements, so they hold; every other package in the venv is free to move.
apply_env() {
  UV_EXCLUDE_NEWER=$tool_floor timeout 600 "$UV" pip install --upgrade --python "$py" "${reqs[@]}"
}

rc=0
done_list=()
while IFS=$'\t' read -r name venv lock pins; do
  [ -z "$name" ] && continue
  py=$venv/bin/python
  read -r -a reqs <<<"$pins"
  pkg=${reqs[0]%%==*}
  if [ -z "$FLOCK" ]; then echo "$name: skipped (flock is not installed, so the install lock cannot be taken)"; continue; fi
  exec 9>"$lock" || { echo "$name: FAIL: cannot open the lock $lock"; rc=1; continue; }
  if ! "$FLOCK" -w "$LOCK_WAIT" 9; then
    echo "$name: skipped (an install or upgrade has held $lock for over ${LOCK_WAIT}s)"; exec 9>&-; continue
  fi
  cur=$(env_version "$py" "$pkg") || cur="?"
  process_tool
  exec 9>&-
done <<<"$venvs"

if [ ${#done_list[@]} -gt 0 ]; then
  say "venv tools auto-updated: ${done_list[*]}" complete
fi
exit $rc
