#!/usr/bin/env bash
# shellcheck disable=SC2034,SC2154,SC2329
# (the per-tool variables and apply_env are shared with lib/py-env-upgrade.sh)
# uv-tool-update.sh — upgrade `uv tool` installs and their dependencies, held back by a
# release-age floor. Run by tool-update.sh (so tools-auto-update.timer covers it) and by hand.
#
# Ceremony Test (HARNESS.md § Doctrine):
#   consumer    — tool-update.sh, hence tools-auto-update.timer (daily), and the operator.
#   gate        — the same floors, major hold, plan, verify and roll-back as pipx-update.sh
#                 (shared code: lib/py-env-upgrade.sh): only versions uploaded at least
#                 UV_TOOL_UPDATE_MIN_AGE_DAYS (3) ago, a new major of the tool or of any
#                 dependency only once UV_TOOL_UPDATE_MAJOR_AGE_DAYS (14) old, and a
#                 failed verification puts the venv back to its pre-upgrade freeze. A tool
#                 listed in the overlay file tool-smoke (`<name> <argv...>`) also has its
#                 smoke command run before and after, under a timeout: passing before and
#                 failing after is a failed verification. No console script is run for a
#                 tool that is not listed (see lib/py-env-upgrade.sh for why it is opt-in).
#                 The floor reaches `uv tool upgrade` as UV_EXCLUDE_NEWER, which uv
#                 prefers over the date its receipt recorded at install time.
#   defect      — nothing scheduled ran `uv tool upgrade`: a tool installed with
#                 `uv tool install` kept whatever resolved on the day it was installed
#                 until someone re-ran ./setup, and ./setup reaches only the uv tools
#                 hov-stack itself offers.
#   delete-when — uv gains a release-age floor and a scheduled refresh of its own.
#
# Skipped, never upgraded:
#   - a name listed in the overlay file uv-tool-update-skip (one per line, # comments;
#     the overlay directory is $HOV_STACK_OVERLAY or ~/.config/hov-stack). Use it for a
#     tool something else depends on at run time, or one whose own upgrade path matters
#     (a uv-installed pipx, for example). pipx-update-skip is a separate file for the
#     pipx pass: a name is skipped in a pass only when listed for that pass.
#   - any tool whose uv-receipt.toml names a git, path, url or editable source, a version
#     specifier, a marker, or a requirement uv cannot upgrade in place, or that carries
#     constraints, overrides or build constraints. `uv tool upgrade` would re-resolve or
#     keep those on terms the plan (built from the requirements alone) does not see.
#   - a tool with no readable receipt.
#
# One tool failing never stops the others. Exit 1 only when a real upgrade of a
# non-skipped tool failed or was rolled back, or the environment is wrong (no uv).
#
# Usage:  uv-tool-update.sh [tool...]    plan: print what would change, change nothing
#         DRY_RUN=0 uv-tool-update.sh    upgrade
#         uv-tool-update.sh --any-installed
#                                        exit 0 if uv has at least one tool installed,
#                                        1 if none, 2 if the receipts cannot be read (a run
#                                        would FAIL, so the gate lets it); no network
# Env:    UV_TOOL_UPDATE_MIN_AGE_DAYS    floor, default 3
#         UV_TOOL_UPDATE_MAJOR_AGE_DAYS  floor for a new major version, default 14
#         UV_TOOL_UPDATE_SKIP_FILE       overrides the overlay skip file path
#         TOOL_SMOKE_FILE                overrides the overlay tool-smoke file path
#         TOOL_SMOKE_TIMEOUT             seconds a smoke command may run, default 30

set -uo pipefail

DRY_RUN=${DRY_RUN:-1}
MIN_AGE_DAYS=${UV_TOOL_UPDATE_MIN_AGE_DAYS:-3}
MAJOR_AGE_DAYS=${UV_TOOL_UPDATE_MAJOR_AGE_DAYS:-14}
OVERLAY=${HOV_STACK_OVERLAY:-$HOME/.config/hov-stack}
SKIP_FILE=${UV_TOOL_UPDATE_SKIP_FILE:-$OVERLAY/uv-tool-update-skip}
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

UV=$(find_cmd uv) || UV=""
if [ -z "$UV" ]; then
  [ "$ANY_INSTALLED" = 1 ] && exit 1
  echo "uv: not installed — skipped"; exit 0
fi

TOOLS_DIR=$("$UV" tool dir 2>/dev/null </dev/null)
if [ -z "$TOOLS_DIR" ]; then
  [ "$ANY_INSTALLED" = 1 ] && exit 1
  echo "FAIL: uv tool dir gave no directory"; exit 1
fi

# name<TAB>package<TAB>requirements<TAB>reason. requirements is every plain requirement in
# the receipt (the tool, its extras, and each --with), space separated, ready for the
# resolver. reason is "-" when the receipt holds nothing but plain PyPI names.
list_tools() {
  python3 -I -c '
import os, sys, tomllib
root = sys.argv[1]
if not os.path.isdir(root):
    sys.exit(0)
for name in sorted(os.listdir(root)):
    receipt = os.path.join(root, name, "uv-receipt.toml")
    if not os.path.isfile(receipt):
        continue
    reason, reqs, pkg = "", [], name
    try:
        with open(receipt, "rb") as f:
            tool = tomllib.load(f)["tool"]
        reqlist = tool["requirements"]
        for k in ("constraints", "overrides", "build-constraint"):
            if tool.get(k) and not reason:
                reason = "receipt carries " + k + ", which the plan does not see"
        for i, r in enumerate(reqlist):
            extra = sorted(set(r) - {"name", "extras"})
            if extra and not reason:
                # The kind only: a URL can carry a credential, a path names the host.
                kind = next((k for k in ("git", "url", "path", "directory", "editable", "marker") if k in extra), "")
                reason = "requirement is not a plain PyPI name: " + (kind or "pinned or ranged")
            reqs.append(r["name"] + ("[" + ",".join(r["extras"]) + "]" if r.get("extras") else ""))
            if i == 0:
                pkg = r["name"]
    except Exception:
        reason = "uv-receipt.toml is unreadable"
    # "-" stands for an empty field: a tab is whitespace to `read`, so it would collapse.
    print("\t".join([name, pkg, " ".join(reqs) or "-", reason or "-"]))
' "$TOOLS_DIR"
}

tools=$(list_tools) || { echo "FAIL: could not read $TOOLS_DIR (python3 with tomllib, 3.11 or later, is needed)"; [ "$ANY_INSTALLED" = 1 ] && exit 2; exit 1; }
if [ "$ANY_INSTALLED" = 1 ]; then [ -n "$tools" ]; exit; fi

selected() {
  [ ${#want[@]} -eq 0 ] && return 0
  local w; for w in "${want[@]}"; do [ "$w" = "$1" ] && return 0; done; return 1
}

FLOOR=$(date -u -d "$MIN_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad floor"; exit 1; }
MAJOR_FLOOR=$(date -u -d "$MAJOR_AGE_DAYS days ago" +%Y-%m-%dT%H:%M:%SZ) || { echo "FAIL: bad major floor"; exit 1; }

echo "uv tool: release floor $FLOOR ($MIN_AGE_DAYS days; a new major $MAJOR_AGE_DAYS days)"

label="uv tool"
promote="$HOME/.claude/scripts/uv-tool-update.sh"
apply_env() { UV_EXCLUDE_NEWER=$tool_floor timeout 600 "$UV" tool upgrade "$name" </dev/null; }

# `uv tool upgrade` records the floor it ran under as the receipt's exclude-newer, and a
# later plain `uv tool upgrade` (./setup --update, or by hand) would be capped at that
# date. Put the option back to what the receipt held before the upgrade.
finish_env() {
  local orig
  orig=$(grep -m1 '^exclude-newer = ' "$snap/meta")
  sed -i '/^exclude-newer = /d' "$meta" || return 1
  [ -n "$orig" ] || return 0
  grep -q '^\[tool.options\]' "$meta" || printf '\n[tool.options]\n' >>"$meta"
  printf '%s\n' "$orig" >"$snap/line"
  sed -i '/^\[tool.options\]/r '"$snap/line" "$meta"
}

rc=0
done_list=()
while IFS=$'\t' read -r name pkg reqtext reason; do
  [ -z "$name" ] && continue
  selected "$name" || continue
  py=$TOOLS_DIR/$name/bin/python
  meta=$TOOLS_DIR/$name/uv-receipt.toml
  cur=unknown
  if [ -x "$py" ] && installed=$(env_version "$py" "$pkg"); then cur=$installed; fi

  if skipped_in_file "$SKIP_FILE" "$name" || skipped_in_file "$SKIP_FILE" "$pkg"; then
    echo "$name: $cur — skipped (listed in $SKIP_FILE)"; continue
  fi
  if [ "$reason" != - ]; then echo "$name: $cur — skipped ($reason)"; continue; fi
  read -r -a reqs <<<"$reqtext"
  process_tool
done <<<"$tools"

if [ ${#done_list[@]} -gt 0 ]; then
  say "uv tools auto-updated: ${done_list[*]}" complete
fi
exit $rc
