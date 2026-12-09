#!/usr/bin/env bash
# Manage Antigravity CLI (agy) user customization files for hov-stack (public
# defaults + optional private host overlay under <overlay>/agy/).
#
#   hooks.json        managed PreToolUse (dcg, hov-stack-guard) + PreInvocation
#                     (hov-mail when hov >= 0.1.29 is on PATH) + overlay groups;
#                     unrelated user hook groups are preserved after them
#   AGENTS.md         hov-stack agy/AGENTS.md + optional <overlay>/agy/AGENTS.private.md
#   skills.json       hov-stack plugin skill roots + optional <overlay>/agy/skills.json
#   mcp_config.json   managed MCP servers (hov when on PATH + overlay) merged by name
#   settings.json     3-way volatile merge of guarded autonomy keys into
#                     ~/.gemini/antigravity-cli/settings.json (strictly gated on
#                     dcg + agy-guard.sh; UI preferences and user overrides kept)
#
# Pure bash + node (zero jq dependency; Linux and macOS compatible).
set -uo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
HOV_STACK_ROOT=$(cd "$HERE/.." && pwd -P)
MODE=${1:-check}

case "$MODE" in
  check | install | reconcile-dcg) ;;
  *)
    echo "usage: sync.sh check|install|reconcile-dcg" >&2
    exit 2
    ;;
esac

if ! command -v node >/dev/null 2>&1; then
  echo "agy/sync.sh requires node" >&2
  exit 1
fi

export HOV_STACK=${HOV_STACK:-$HOV_STACK_ROOT}
exec node "$HERE/lib/render.js" "$MODE"
