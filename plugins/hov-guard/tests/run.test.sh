#!/usr/bin/env bash
# hooks/run.sh with a stand-in for the program and for the release it comes from.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "${tmp:?}"' EXIT
version=$(cat VERSION)
failed=0
check() { # name, wanted, got
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1"; printf '  wanted: %s\n  got:    %s\n' "$2" "$3"; failed=1; fi
}

os=$(uname -s | tr '[:upper:]' '[:lower:]')
case $(uname -m) in x86_64 | amd64) arch=amd64 ;; *) arch=arm64 ;; esac
name=hov-guard-$os-$arch
mkdir -p "$tmp/plugin" "$tmp/release" "$tmp/empty"
cp -R hooks VERSION "$tmp/plugin/"
printf '#!/bin/sh\necho "$1: $(cat)"\n' >"$tmp/release/$name"
hash=$( (sha256sum "$tmp/release/$name" 2>/dev/null || shasum -a 256 "$tmp/release/$name") | cut -d' ' -f1)
gzip -n "$tmp/release/$name"
printf '# made up\n%s  %s\n' "$hash" "$name" >"$tmp/plugin/hooks/programs.sha256"

# run <data folder> <release folder> <mode> <input>: what the hook prints, then its exit code
run() {
  local code=0
  printf '%s' "$4" | CLAUDE_PLUGIN_DATA="$tmp/$1" HOV_GUARD_DOWNLOADS="file://$tmp/$2" sh "$tmp/plugin/hooks/run.sh" "$3" 2>&1 || code=$?
  echo "exit $code"
}
typed() { jq -cn --arg c "$1" '{tool_name: "Bash", tool_input: {command: $c}}'; }

check 'the first session downloads the program and runs it' $'--session-start: {"a":1}\nexit 0' "$(run data release --session-start '{"a":1}')"
check 'it is kept for the version' "$version/hov-guard" "$(cd "$tmp/data" && find . -type f | sed 's|^\./||')"
check 'later calls need no download' $'--hook: {"a":2}\nexit 0' "$(run data empty --hook '{"a":2}')"
check 'a hook can be the first to download it' "--hook: $(typed 'rm -rf x')"$'\nexit 0' "$(run late release --hook "$(typed 'rm -rf x')")"

told=$(run none empty --session-start '{}')
check 'without a download the person and the agent are told' true \
  "$(sed '$d' <<<"$told" | jq '(.systemMessage | test("not checking commands.*downloaded")) and .hookSpecificOutput.hookEventName == "SessionStart" and .hookSpecificOutput.additionalContext == .systemMessage')"
check 'and the session starts' 'exit 0' "$(tail -n 1 <<<"$told")"
for command in 'git status --short' 'ls -la' 'npm test' 'terraform plan' 'echo form'; do
  check "it lets run: $command" 'exit 0' "$(run none empty --hook "$(typed "$command")")"
done
for command in 'rm -rf ./build' 'hcloud server delete web' 'cd x && terraform destroy' $'cd x\nrm -rf y' 'psql -c "DROP TABLE a"' 'find . -delete' 'git reset --hard' 'mkfs.ext4 /dev/sdb'; do
  check "it refuses: ${command//$'\n'/\\n}" 'exit 2' "$(run none empty --hook "$(typed "$command")" | tail -n 1)"
done

mkdir "$tmp/wrong"
echo 'echo something else' | gzip -n >"$tmp/wrong/$name.gz"
check 'a program with another hash is not run' 'exit 2' "$(run bad wrong --hook "$(typed 'rm -rf x')" | tail -n 1)"
check 'and is not kept' '' "$(find "$tmp/bad" -type f)"

echo '# none' >"$tmp/plugin/hooks/programs.sha256"
check 'a system it has no program for is told' true "$(run other release --session-start '{}' | sed '$d' | jq '.systemMessage | test("no program for")')"
check 'and is left alone' 'exit 0' "$(run other release --hook "$(typed 'rm -rf x')")"

check 'all four programs are named' 'darwin-amd64 darwin-arm64 linux-amd64 linux-arm64' \
  "$(sed -n 's/^[0-9a-f]\{64\}  hov-guard-//p' hooks/programs.sha256 | sort | xargs)"
exit "$failed"
