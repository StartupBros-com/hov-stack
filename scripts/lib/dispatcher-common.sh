#!/usr/bin/env bash
# dispatcher-common.sh: the one helper left from the always-on work dispatcher
# (issue #444; retired 2026-10-17, dotfiles#1872).
# Sourced, never executed: no `main`, and deliberately no `set -uo pipefail` of
# its own -- the caller already sets its own shell options, and sourcing this
# must not silently change them.
#
# Consumer: scripts/lib/wt-roots.sh.

# cfg_get KEY DEFAULT: grep a literal "^KEY=" line out of $CONFIG_FILE --
# deliberately never `source`d, since a config file is operator-owned but
# still external input (parse, don't eval). Lifted verbatim from
# dispatcher-tick.sh (since deleted); relies on the caller's own $CONFIG_FILE variable,
# exactly as before.
cfg_get() {
  local key="$1" dflt="$2" val=""
  if [ -f "$CONFIG_FILE" ]; then
    val=$(grep -E "^${key}=" "$CONFIG_FILE" 2>/dev/null | tail -n1 | cut -d= -f2-)
  fi
  printf '%s' "${val:-$dflt}"
}
