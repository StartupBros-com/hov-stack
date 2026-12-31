#!/usr/bin/env bash
# The launcher and the hook, run the way Claude Code runs them.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "${tmp:?}"' EXIT
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
has() { case $1 in *"$2"*) ;; *) fail "$3: $1" ;; esac; }

sid=11111111-2222-3333-4444-555555555555
export HOME="$tmp/home dir" CLAUDE_CODE_SESSION_ID=$sid
unset CLAUDE_CONFIG_DIR
mkdir -p "$HOME/.claude/projects/-a-b"
python=$(python3 -c 'import sys; print(sys.executable)')
key="gh""p_a1B2a1B2a1B2a1B2a1B2a1B2a1B2a1B2a1B2"
printf '%s\n' '{"type":"user","timestamp":"2026-12-01T10:00:00Z","message":{"content":"the export goes to /srv/out42 → caf\u00e9, token '"$key"'"}}' \
  >"$HOME/.claude/projects/-a-b/$sid.jsonl"

# As a command, from another folder, with a locale that is not UTF-8.
out=$(cd "$tmp" && LC_ALL=C PYTHONIOENCODING=ascii "$root/bin/recall" export)
has "$out" '/srv/out42 → café' 'the passage comes back whole'
has "$out" '<redacted>' 'the key is masked'
case $out in *a1B2a1B2*) fail "a key was printed" ;; esac
ln -s "$root/bin/recall" "$tmp/linked"
has "$("$tmp/linked" -u export)" /srv/out42 'a link to the command works'

# No Python, or one that is too old or only a stub: say so, and never half run.
mkdir "$tmp/bin"
for tool in sh dirname readlink uname cat; do ln -s "$(command -v "$tool")" "$tmp/bin/$tool"; done
# The hook is what Claude Code would run: the one command its settings register, for compactions only.
command=$(python3 - "$root" <<'E'
import json, os, sys
root = sys.argv[1]
load = lambda p: json.load(open(os.path.join(root, p), encoding="utf-8"))
events = load(load(".claude-plugin/plugin.json")["hooks"])["hooks"]
assert list(events) == ["SessionStart"], events
[entry] = events["SessionStart"]
assert entry["matcher"] == "compact", entry
[hook] = entry["hooks"]
print(hook["command"])
E
) || fail 'hooks.json does not register one hook for compactions'
hook() { CLAUDE_PLUGIN_ROOT=$root sh -c "$command" </dev/null; }
old="exec '$python' -c 'import sys; sys.version_info = (3, 7, 9); exec(sys.argv[2])' \"\$@\""
for stub in none 'exit 9' "$old"; do
  rm -f "$tmp/bin/python3"
  [ "$stub" = none ] || { printf '#!/bin/sh\n%s\n' "$stub" >"$tmp/bin/python3"; chmod +x "$tmp/bin/python3"; }
  status=0; out=$(PATH="$tmp/bin" "$root/bin/recall" export 2>&1) || status=$?
  [ "$status" = 2 ] || fail "no Python should exit 2, not $status"
  has "$out" 'needs Python 3.8' 'no Python is said plainly'
  out=$(PATH="$tmp/bin" hook)
  has "$out" '"systemMessage"' 'the user is told, and the agent is not sent to a command that cannot run'
  case $out in *'WORDS'*) fail 'the note went out without Python' ;; esac
done

# The note, and the exact command it names.
rm -f "$tmp/bin/python3"; ln -s "$python" "$tmp/bin/python3"
has "$(PATH="$tmp/bin" hook)" 'run `recall -s WORDS` first' 'the note names the command'
printf '#!/bin/sh\necho someone else\n' >"$tmp/bin/recall"; chmod +x "$tmp/bin/recall"
note=$(PATH="$tmp/bin" hook)
has "$note" "run \`\"$root/bin/recall\" -s WORDS\` first" 'another recall on PATH is stepped around'
has "$note" "\`\"$root/bin/recall\" -u WORDS\`" 'in both places'

# Whoever ran hov-stack's setup hears it once, from there.
mkdir -p "$HOME/.claude/hooks/SessionStart"; : >"$HOME/.claude/hooks/SessionStart/compact-recall.js"
[ -z "$(PATH="$tmp/bin" hook)" ] || fail 'the note is doubled beside the whole harness'

echo 'hov-recall plugin: ok'
