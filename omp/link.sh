#!/usr/bin/env bash
# Link hov-stack's omp layer into place, or check that it is (plan U1, U2). ./setup runs this
# beside the agy section; it also runs on its own.
#
#   omp/link.sh check|install
#
# Silent, exit 0, when there is no omp: neither hov-stack's installed release binary
# (lib/binary.sh) nor an omp on PATH. omp runs on the newest bun the host has (lib/bun.sh).
# When the omp on PATH is older than omp/OMP_VERSION's minimum, prints one line naming
# scripts/omp-update.sh and exits 3 without touching anything; when it does not start, the line
# carries omp's own reason (a bun too old, say) and what to do, and it exits 3 the same way.
# Otherwise it links, each only when the path is free or a link to nothing:
#   ~/.omp/agent/AGENTS.md     -> <checkout>/omp/AGENTS.md
#   ~/.omp/agent/RULES.md      -> <checkout>/omp/RULES.md
#   ~/.omp/agent/WATCHDOG.md   -> <checkout>/omp/WATCHDOG.md
#   ~/.omp/agent/agents/<name> -> <checkout>/omp/agents/<name>, one link per agent file
#   ~/.omp/agent/models.yml    -> <overlay>/omp/models.yml, when that private file exists
#   ~/.local/bin/hov-omp       -> <checkout>/bin/hov-omp
#   ~/.local/bin/omp           -> <checkout>/omp/bin/omp, once scripts/omp-update.sh installed
#                                 hov-stack's own omp binary (#1297)
# A path that holds anything else is the user's: it is left alone and what to do is printed. An
# AGENTS.md of the user's own that imports @<checkout>/omp/AGENTS.md counts as in place.
# Nothing is ever copied or rendered: omp reads the checkout in place.
#
# The agent dir is $PI_CODING_AGENT_DIR when set (omp's own override), else ~/.omp/agent. The
# overlay is $OMP_OVERLAY_DIR, else $HOV_STACK_OVERLAY/omp, else $XDG_CONFIG_HOME/hov-stack/omp,
# else ~/.config/hov-stack/omp.
#
# Output: progress lines, then one summary line last. Exit 0 in place (or omp absent), 1 when
# check finds something missing or install could not make a link, 3 when omp is too old.
set -uo pipefail

MODE=${1:-check}
case "$MODE" in
  check | install) ;;
  *) echo "usage: omp/link.sh check|install" >&2; exit 2 ;;
esac

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
STACK=$(cd "$HERE/.." && pwd -P)

# omp runs on the newest bun the host has, as bin/hov-omp starts it.
# shellcheck source=lib/bun.sh
. "$HERE/lib/bun.sh"
# Which omp: hov-stack's installed release binary, else the omp on PATH (lib/binary.sh). Silent
# when there is neither.
# shellcheck source=lib/binary.sh
. "$HERE/lib/binary.sh"
omp_resolve
[ "$OMP_BIN_KIND" != none ] || exit 0
omp_bun_first

min=$(omp_pin_field min)
omp_read_version
if [ -z "$OMP_HAVE" ]; then
  echo "omp does not start ($OMP_START_ERROR), so hov-stack left omp alone; $(omp_start_hint "$STACK")"
  exit 3
fi
have=$OMP_HAVE
if ! omp_version_ge "$have" "$min"; then
  echo "omp $have is older than $min, so hov-stack left omp alone; update it: bash $STACK/scripts/omp-update.sh"
  exit 3
fi

display() {
  # SC2088: the tilde is a literal for human display, as in lib/link.sh's _lf_display.
  # shellcheck disable=SC2088
  case "$1" in "$HOME"/*) printf '~/%s' "${1#"$HOME"/}" ;; *) printf '%s' "$1" ;; esac
}

AGENT_DIR=${PI_CODING_AGENT_DIR:-$HOME/.omp/agent}
if [ -n "${OMP_OVERLAY_DIR:-}" ]; then
  OVERLAY_OMP=$OMP_OVERLAY_DIR
elif [ -n "${HOV_STACK_OVERLAY:-}" ]; then
  OVERLAY_OMP=$HOV_STACK_OVERLAY/omp
elif [ -n "${XDG_CONFIG_HOME:-}" ] && [ "${XDG_CONFIG_HOME#/}" != "$XDG_CONFIG_HOME" ]; then
  OVERLAY_OMP=$XDG_CONFIG_HOME/hov-stack/omp
else
  OVERLAY_OMP=$HOME/.config/hov-stack/omp
fi
CLI_DIR=$HOME/.local/bin

have_n=0 total=0 made=0 absent="" kept="" broken=""

# link_one <src> <dst> <what to do when the path is the user's> [<import line>]
# With an import line, a file of the user's own that holds that line counts as in place: omp
# expands @ imports in AGENTS.md as Claude Code does (discovery/at-imports.ts).
link_one() {
  local src=$1 dst=$2 hint=$3 import=${4:-} old
  total=$((total + 1))
  if [ -e "$dst" ] && [ "$dst" -ef "$src" ]; then
    have_n=$((have_n + 1))
  elif [ -n "$import" ] && [ -f "$dst" ] && grep -qxF -- "$import" "$dst"; then
    have_n=$((have_n + 1))
  elif [ -e "$dst" ]; then
    kept="$kept, $(display "$dst")"
    echo "left alone, not hov-stack's: $(display "$dst"). $hint"
  elif [ "$MODE" = check ]; then
    absent="$absent $(display "$dst")"
  else
    if ! mkdir -p "$(dirname "$dst")"; then
      broken="$broken $(display "$dst")"
      return 0
    fi
    if [ -L "$dst" ]; then
      old=$(readlink "$dst") || old="?"
      echo "$(display "$dst") pointed at $old, which is gone; it now points into hov-stack"
    fi
    if ln -sfn "$src" "$dst"; then
      have_n=$((have_n + 1)) made=$((made + 1))
      echo "linked $(display "$dst") -> $(display "$src")"
    else
      broken="$broken $(display "$dst")"
    fi
  fi
}

link_one "$STACK/omp/AGENTS.md" "$AGENT_DIR/AGENTS.md" \
  "To load hov-stack's rules in omp, add this line to it: @$STACK/omp/AGENTS.md" \
  "@$STACK/omp/AGENTS.md"
# omp reads RULES.md as an always-apply rule and expands no @ import in it (discovery/builtin.ts).
link_one "$STACK/omp/RULES.md" "$AGENT_DIR/RULES.md" \
  "omp sends RULES.md to subagents as written and expands no @ line in it: add the text of $STACK/omp/RULES.md to yours, or move yours aside."
# omp expands @ imports in WATCHDOG.md too (advisor-watchdog.md).
link_one "$STACK/omp/WATCHDOG.md" "$AGENT_DIR/WATCHDOG.md" \
  "To load hov-stack's advisor rubric in omp, add this line to it: @$STACK/omp/WATCHDOG.md" \
  "@$STACK/omp/WATCHDOG.md"
for agent in "$STACK"/omp/agents/*.md; do
  [ -f "$agent" ] || continue
  link_one "$agent" "$AGENT_DIR/agents/$(basename "$agent")" \
    "hov-stack's $(basename "$agent" .md) agent is not loaded; rename yours to use it."
done
if [ -f "$OVERLAY_OMP/models.yml" ]; then
  link_one "$OVERLAY_OMP/models.yml" "$AGENT_DIR/models.yml" \
    "The router lane lives in $(display "$OVERLAY_OMP/models.yml"): merge its providers.hov-router into yours, or move yours aside."
fi
link_one "$STACK/bin/hov-omp" "$CLI_DIR/hov-omp" \
  "hov-stack's launcher still runs as $STACK/bin/hov-omp."
# With hov-stack's own omp binary installed, omp on PATH becomes the wrapper that runs hov-omp on
# it (#1297), so omp started by name (Omarchy's agents panel) gets hov-stack's layer too.
wrapped=""
if [ "$OMP_BIN_KIND" = pinned ] || [ "$OMP_BIN_KIND" = installed ]; then
  wrapped=", $(display "$CLI_DIR")/omp"
  link_one "$STACK/omp/bin/omp" "$CLI_DIR/omp" \
    "omp started by name runs without hov-stack's layer: move yours aside so this path can run hov-omp."
fi

summary="omp $have: $have_n of $total links in place ($(display "$AGENT_DIR"), $(display "$CLI_DIR")/hov-omp$wrapped)"
[ "$have_n" -ne "$total" ] || summary="omp $have: hov-stack's rules, agents and launcher linked ($(display "$AGENT_DIR"), $(display "$CLI_DIR")/hov-omp$wrapped)"
[ "$made" -eq 0 ] || summary="$summary; $made linked now"
[ -z "$absent" ] || summary="$summary; not linked:$absent; run ./setup"
[ -z "$broken" ] || summary="$summary; could not link:$broken"
[ -z "$kept" ] || summary="$summary; left alone, not hov-stack's: ${kept#, }"
echo "$summary"
if [ -n "$absent" ] || [ -n "$broken" ]; then exit 1; fi
exit 0
