#!/usr/bin/env bash
# test.sh [<edition>]: starts the hooks of the edition as Claude Code does. Without a folder
# that holds a built one, it builds one from HEAD.
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d) || exit 1
trap 'chmod -R u+w "${tmp:?}"; rm -rf "${tmp:?}"' EXIT
failed=0
check() { # name, wanted, got
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1"; printf '  wanted: %s\n  got:    %s\n' "$2" "$3"; failed=1; fi
}
native() { printf '%s' "$1"; }
case $(uname -s) in MINGW* | MSYS*)
  native() { cygpath -w "$1"; }
  jq() { command jq --binary "$@"; } # or each line ends as Windows ends one
  ;;
esac
if [ -n "${1-}" ]; then cp -R "$1" "$tmp/plugin"; else bash build.sh "$tmp/plugin" HEAD; fi
mkdir "$tmp/project" "$tmp/env" "$tmp/locked"
printf '#!/bin/sh\nrm -rf "$1"\n' >"$tmp/project/clean.sh"
version=$(cat "$tmp/plugin/VERSION")

# run <event> <data folder> <input>: runs what hooks.json names for the event, in a shell
run() {
  local code=0 command
  command=$(jq -r --arg e "$1" '.hooks[$e][0].hooks[0].command' "$tmp/plugin/hooks/hooks.json")
  printf '%s' "$3" | env -u HOV_GUARD_RM -u HOV_GUARD_GIT -u PLUGIN_DATA HOME="$tmp/home" XDG_STATE_HOME="$tmp/state" HOV_GUARD_KEEP=off \
    CLAUDE_PLUGIN_ROOT="$(native "$tmp/plugin")" CLAUDE_PLUGIN_DATA="$(native "$tmp/$2")" CLAUDE_ENV_FILE="$(native "$tmp/env/sessionstart-hook-1.sh")" sh -c "$command" 2>&1 || code=$?
  echo "exit $code"
}
typed() { jq -cn --arg c "$1" --arg d "$(native "$tmp/project")" '{hook_event_name: "PreToolUse", session_id: "s", cwd: $d, tool_name: "Bash", tool_input: {command: $c}}'; }
start=$(jq -cn --arg d "$(native "$tmp/project")" '{hook_event_name: "SessionStart", session_id: "s", cwd: $d}')

check 'a session starts without a word' 'exit 0' "$(run SessionStart data "$start")"
check 'and has unpacked one program' 1 "$(find "$tmp/data" -name 'hov-guard*' -type f -path "*/$version-*" | wc -l | tr -d ' ')"
check 'scripts of the session find its rm' yes "$(. "$tmp/env/sessionstart-hook-1.sh" && case $(command -v rm) in */data/sessions/s/bin/rm) echo yes ;; esac)"
for command in 'ls -la' 'npm test' 'sh clean.sh x' 'for d in a b; do rm -rf "$d"; done' 'rm -rf build'; do
  check "it lets run, without a word: $command" 'exit 0' "$(run PreToolUse data "$(typed "$command")")"
done
for command in 'terraform destroy' 'dropdb -h nowhere.invalid orders'; do
  check "it refuses: $command" deny "$(run PreToolUse data "$(typed "$command")" | sed '$d' | jq -r .hookSpecificOutput.permissionDecision)"
done
check 'after a command it is started too' 'exit 0' "$(run PostToolUse data "$(typed 'ls' | jq -c '.hook_event_name = "PostToolUse"')")"
check 'a command can be what unpacks it' 'exit 0' "$(run PreToolUse late "$(typed 'ls')")"
drop=$(typed 'terraform destroy')
for round in 1 2 3; do
  for one in 1 2 3 4 5 6 7 8 9 10 11 12; do run PreToolUse "many at once $round" "$drop" >"$tmp/env/$round-$one" & done
done
wait
check 'many sessions can start at once' 36 "$(cat "$tmp/env"/[123]-* | grep -c '"permissionDecision":"deny"')"
check 'and none leaves a half-made file' '' "$(find "$tmp"/many* -name 'new.*')"

chmod 500 "$tmp/locked"
if [ ! -w "$tmp/locked" ]; then # root can write there all the same
  check 'where it cannot unpack, commands are refused' 'exit 2' "$(run PreToolUse locked/data "$(typed 'ls')" | tail -n 1)"
  check 'and the person is told' true "$(run SessionStart locked/data "$start" | sed '$d' | jq '.systemMessage | test("refuses every command")')"
fi
for packed in "$tmp/plugin/programs"/*.gz; do
  head -c 100000 "$packed" >"$tmp/part" && cp "$tmp/part" "$packed"
done
check 'with a damaged program, commands are refused' 'exit 2' "$(run PreToolUse damaged "$(typed 'ls')" | tail -n 1)"
check 'and it is not installed' '' "$(find "$tmp/damaged" -type f)"
rm "$tmp/plugin/programs"/*.gz
check 'on a system without a program, commands run' 'exit 0' "$(run PreToolUse none "$(typed 'ls')")"
check 'and the person is told that too' true "$(run SessionStart none "$start" | sed '$d' | jq '.systemMessage | test("not checking commands")')"
exit "$failed"
