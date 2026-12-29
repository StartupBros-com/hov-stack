#!/usr/bin/env bash
# build.sh <outdir>: puts together hov-guard as Anthropic's plugin directory lists it. That
# edition is for Claude Code alone and carries the programs that the plugin in
# plugins/hov-guard downloads: the same ones, by the hashes pinned there.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
plugin=$(cd "$here/../../../plugins/hov-guard" && pwd)
mkdir "$1" && out=$(cd "$1" && pwd)
mkdir "$out/.claude-plugin" "$out/hooks" "$out/programs"
bash "$plugin/release/stage-assets.sh" "$out/programs"
cp "$plugin/hooks/programs.sha256" "$out/programs/SHA256SUMS"
cp "$plugin/LICENSE" "$plugin/VERSION" "$here/README.md" "$out/"
cp "$plugin/.claude-plugin/icon.png" "$out/.claude-plugin/"
cp "$here/hooks.json" "$here/run.sh" "$out/hooks/"
chmod 755 "$out/hooks/run.sh"
# Claude Code finds hooks/hooks.json by itself, and the other agents are not served here.
jq 'del(.hooks) | .keywords -= ["codex", "omp", "antigravity"]' \
  "$plugin/.claude-plugin/plugin.json" >"$out/.claude-plugin/plugin.json"
