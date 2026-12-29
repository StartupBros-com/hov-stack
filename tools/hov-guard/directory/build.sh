#!/usr/bin/env bash
# build.sh <outdir> [<commit>]: puts together hov-guard as Anthropic's plugin directory lists
# it. That edition is for Claude Code alone, carries its programs where the plugin in
# plugins/hov-guard downloads them, and never approves or changes a command. The programs are
# the ones of that plugin, by the hashes pinned there; to try out another commit, name it.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
plugin=$(cd "$here/../../../plugins/hov-guard" && pwd)
mkdir "$1" && out=$(cd "$1" && pwd)
mkdir "$out/.claude-plugin" "$out/hooks" "$out/programs"
if [ -z "${2-}" ]; then
  bash "$plugin/release/stage-assets.sh" "$out/programs"
  cp "$plugin/hooks/programs.sha256" "$out/programs/SHA256SUMS"
else
  bash "$plugin/release/build.sh" "$out/programs" "$2"
  (cd "$out/programs" && { sha256sum hov-guard-* 2>/dev/null || shasum -a 256 hov-guard-*; } >SHA256SUMS)
  gzip -9n "$out/programs"/hov-guard-*
fi
for program in "$out/programs"/*.gz; do
  gzip -dc "$program" | grep -ca -- '| --refuse |' >/dev/null || {
    echo "$(basename "$program") is from before --refuse. Release hov-guard first, or name a commit." >&2
    exit 1
  }
done
cp "$plugin/LICENSE" "$plugin/VERSION" "$here/README.md" "$out/"
cp "$plugin/.claude-plugin/icon.png" "$out/.claude-plugin/"
cp "$here/hooks.json" "$here/run.sh" "$out/hooks/"
chmod 755 "$out/hooks/run.sh"
# Claude Code finds hooks/hooks.json by itself, and the other agents are not served here.
jq 'del(.hooks) | .keywords -= ["codex", "omp", "antigravity"]' \
  "$plugin/.claude-plugin/plugin.json" >"$out/.claude-plugin/plugin.json"
