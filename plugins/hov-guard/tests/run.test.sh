#!/usr/bin/env bash
# hooks/run.sh with a stand-in for the program and for the release it comes from.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d) || exit 1
trap 'rm -rf "${tmp:?}"' EXIT
version=$(cat VERSION)
failed=0
check() { # name, wanted, got
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1"; printf '  wanted: %s\n  got:    %s\n' "$2" "$3"; failed=1; fi
}

os=$(uname -s | tr '[:upper:]' '[:lower:]') exe=
files=file://$tmp
case $os in mingw* | msys*)
  os=windows exe=.exe files=file:///$(cygpath -m "$tmp")
  jq() { command jq --binary "$@"; } # or each line ends as Windows ends one
  ;;
esac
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
  printf '%s' "$4" | CLAUDE_PLUGIN_DATA="$tmp/$1" HOV_GUARD_DOWNLOADS="$files/$2" sh "$tmp/plugin/hooks/run.sh" "$3" 2>&1 || code=$?
  echo "exit $code"
}
typed() { jq -cn --arg c "$1" --arg d "${2:-Remove nothing}" '{tool_name: "Bash", tool_input: {command: $c, description: $d}}'; }

check 'the first session downloads the program and runs it' $'--session-start: {"a":1}\nexit 0' "$(run data release --session-start '{"a":1}')"
check 'it is kept for the version and the system' "$version-$os-$arch/hov-guard$exe" "$(cd "$tmp/data" && find . -type f | sed 's|^\./||')"
check 'later calls need no download' $'--hook: {"a":2}\nexit 0' "$(run data empty --hook '{"a":2}')"
check 'after a command too' $'--hook: {"a":3}\nexit 0' "$(run data empty --after '{"a":3}')"
check 'which never downloads, and never complains' 'exit 0' "$(run none release --after "$(typed 'rm -rf x')")"
check 'a hook can be the first to download it' "--hook: $(typed 'rm -rf x')"$'\nexit 0' "$(run late release --hook "$(typed 'rm -rf x')")"
for session in 1 2 3 4 5 6 7 8 9 10 11 12; do run crowd release --hook "$(typed 'rm -rf x')" >"$tmp/started-$session" & done
wait
check 'many sessions can be first at once' 12 "$(cat "$tmp"/started-* | grep -c '^exit 0$')"
check 'and leave one program' "$version-$os-$arch/hov-guard$exe" "$(cd "$tmp/crowd" && find . -type f | sed 's|^\./||')"
# Here the other session is done while this one still downloads. It may be running its program by now.
mkdir "$tmp/bin"
cat >"$tmp/bin/curl" <<EOF
#!/bin/sh
printf '#!/bin/sh\necho "theirs: \$(cat)"\n' >"$tmp/overtaken/$version-$os-$arch/hov-guard$exe"
chmod +x "$tmp/overtaken/$version-$os-$arch/hov-guard$exe"
cat "$tmp/release/$name.gz"
EOF
chmod +x "$tmp/bin/curl"
check 'the program another session has put there meanwhile stays' "theirs: $(typed 'rm -rf x')"$'\nexit 0' \
  "$(PATH="$tmp/bin:$PATH" run overtaken release --hook "$(typed 'rm -rf x')")"

# What this home folder holds from other machines and from other versions
other=darwin; [ "$os" = linux ] || other=linux
mkdir -p "$tmp/shared/$version-$other-$arch" "$tmp/shared/$version-$os-other"
for folder in "$tmp/shared"/*; do printf 'not for this system' >"$folder/hov-guard$exe"; chmod +x "$folder/hov-guard$exe"; done
check 'a program for another system is not run' $'--session-start: {}\nexit 0' "$(run shared release --session-start '{}')"
check 'nor when two processors share the folder' $'--hook: {}\nexit 0' "$(run shared empty --hook '{}')"
mkdir -p "$tmp/updated/0.0.1-$os-$arch"
printf '#!/bin/sh\necho "earlier $1: $(cat)"\n' >"$tmp/updated/0.0.1-$os-$arch/hov-guard$exe"
chmod +x "$tmp/updated/0.0.1-$os-$arch/hov-guard$exe"
check 'an update that cannot be downloaded yet leaves the earlier version on' $'earlier --session-start: {}\nexit 0' "$(run updated empty --session-start '{}')"
check 'and it checks commands' "earlier --hook: $(typed 'rm -rf x')"$'\nexit 0' "$(run updated empty --hook "$(typed 'rm -rf x')")"
check 'before and after' $'earlier --hook: {"a":4}\nexit 0' "$(run updated empty --after '{"a":4}')"
check 'until the next session has the new one' $'--session-start: {}\nexit 0' "$(run updated release --session-start '{}')"

told=$(run none empty --session-start '{}')
check 'without a download the person and the agent are told' true \
  "$(sed '$d' <<<"$told" | jq '(.systemMessage | test("not checking commands.*downloaded")) and .hookSpecificOutput.hookEventName == "SessionStart" and .hookSpecificOutput.additionalContext == .systemMessage')"
check 'and the session starts' 'exit 0' "$(tail -n 1 <<<"$told")"
for command in 'git status --short' 'ls -la' 'npm test' 'terraform plan' 'echo form' 'cat ~/.ssh/config' 'gh repo view' 'make 2>/dev/null' 'lsblk /dev/sda' 'rmdir a/src' 'rmdir my-repo' 'cat docs/ri -n'; do
  check "it lets run: $command" 'exit 0' "$(run none empty --hook "$(typed "$command")")"
done
for command in 'rm -rf ./build' 'hcloud server delete web' 'cd x && terraform destroy' $'cd x\nrm -rf y' 'psql -c "DROP TABLE a"' 'find . -delete' 'git reset --hard' 'mkfs.ext4 /dev/sdb' \
  'terraform apply -auto-approve' 'sudo lvremove -y vg/data' 'echo x > ~/.ssh/id_rsa' 'gh repo edit --visibility public' 'sudo fdisk /dev/sdb' 'cat x >/dev/nvme0n1' 'aws kms schedule-key-deletion --key-id a' 'echo "a \"description\": \"" && rm -rf y' \
  'rmdir /s /q build' 'rmdir build -Recurse -Force' 'rd -r -fo build' 'cmd //c "rd //s //q build"' 'ri -r -fo build' 'Remove-Item -Recurse build' 'Clear-Disk -Number 1' 'Format-Volume -DriveLetter D'; do
  check "it refuses: ${command//$'\n'/\\n}" 'exit 2' "$(run none empty --hook "$(typed "$command")" | tail -n 1)"
done

# A program that says nothing, as the real one does about a command it lets run
mkdir "$tmp/quiet"
printf '#!/bin/sh\ncat >/dev/null\n' >"$tmp/quiet/$name"
quiet=$( (sha256sum "$tmp/quiet/$name" 2>/dev/null || shasum -a 256 "$tmp/quiet/$name") | cut -d' ' -f1)
gzip -n "$tmp/quiet/$name"
cp "$tmp/plugin/hooks/programs.sha256" "$tmp/pins"
printf '%s  %s\n' "$quiet" "$name" >"$tmp/plugin/hooks/programs.sha256"
check 'a download in the middle of a session says what is not checked yet' true \
  "$(run midway quiet --hook "$(typed 'git clean -n')" | sed '$d' | jq '.hookSpecificOutput.hookEventName == "PreToolUse" and (.systemMessage | test("next new session"))')"
check 'once' 'exit 0' "$(run midway quiet --hook "$(typed 'git clean -n')")"
mv "$tmp/pins" "$tmp/plugin/hooks/programs.sha256"

# Codex and omp
turnoff() { sed -n 's/.*To turn the guard off: \([^"]*\).*/\1/p' | head -n 1; }
check 'in Claude Code it says how to turn it off there' 'claude plugin disable hov-guard@hov' "$(run none empty --session-start '{}' | turnoff)"
check 'in Codex' 'codex plugin remove hov-guard@hov' "$(PLUGIN_DATA="$tmp/none" run none empty --session-start '{}' | turnoff)"
for market in hov-codex claude-community; do # as Codex and Claude Code keep them
  mkdir -p "$tmp/plugins/cache/$market/hov-guard" && cp -R "$tmp/plugin" "$tmp/plugins/cache/$market/hov-guard/1"
done
check 'in Codex, from the branch for it' 'codex plugin remove hov-guard@hov-codex' \
  "$(CLAUDE_PLUGIN_DATA="$tmp/none" PLUGIN_DATA="$tmp/none" HOV_GUARD_DOWNLOADS="$files/empty" sh "$tmp/plugins/cache/hov-codex/hov-guard/1/hooks/run.sh" --session-start </dev/null | turnoff)"
check 'in Claude Code, from another marketplace' 'claude plugin disable hov-guard@claude-community' \
  "$(CLAUDE_PLUGIN_DATA="$tmp/none" HOV_GUARD_DOWNLOADS="$files/empty" sh "$tmp/plugins/cache/claude-community/hov-guard/1/hooks/run.sh" --session-start </dev/null | turnoff)"
check 'in omp' 'omp plugin uninstall hov-guard@hov' "$(HOV_GUARD_AGENT=omp run none empty --session-start '{}' | turnoff)"
check 'and what a refusal says too' 'codex plugin remove hov-guard@hov' "$(PLUGIN_DATA="$tmp/none" run none empty --hook "$(typed 'rm -rf x')" | turnoff)"

# agy, which runs a command when its hook fails or says nothing that is JSON
agy() { # <share folder> <release folder> <mode> <input>, with what an agent around it has set
  local code=0
  printf '%s' "$4" | XDG_DATA_HOME="$tmp/$1" PLUGIN_DATA="$tmp/data" CLAUDE_PLUGIN_DATA="$tmp/data" HOV_GUARD_DOWNLOADS="$files/$2" sh "$tmp/plugin/hooks/run.sh" "$3" agy 2>/dev/null || code=$?
  echo "exit $code"
}
called() { jq -cn --arg c "$1" '{hookEventName: "PreToolUse", toolCall: {name: "run_command", args: {CommandLine: $c}}}'; }
check 'agy: with no program a harmless command runs' $'{}\nexit 0' "$(agy no-agy empty --hook "$(called 'git status')")"
refusal=$(agy no-agy empty --hook "$(called 'rm -rf x')")
check 'agy: and one that looks like a delete is denied' true "$(sed '$d' <<<"$refusal" | jq '.decision == "deny" and (.reason | test("agy plugin disable hov-guard"))')"
check 'agy: in an answer, not with a failure' 'exit 0' "$(tail -n 1 <<<"$refusal")"
check 'agy: nothing else is said that it cannot read' $'{}\nexit 0 {}\nexit 0' "$(agy no-agy empty --session-start '{}') $(agy no-agy empty --after '{}')"
check 'agy: the program is kept in a folder of its own' $'--session-start: {}\nexit 0' "$(agy with-agy release --session-start '{}')"
check 'agy: whatever folder is set' "with-agy/hov-guard/$version-$os-$arch/hov-guard$exe" "$(cd "$tmp" && find with-agy -type f)"
printf '#!/bin/sh\nexit 1\n' >"$tmp/with-agy/hov-guard/$version-$os-$arch/hov-guard$exe"
broken=$(agy with-agy release --hook "$(called ls)")
check 'agy: a check that breaks denies the command' 'deny exit 0' "$(sed '$d' <<<"$broken" | jq -r .decision) $(tail -n 1 <<<"$broken")"

# PowerShell, where Claude Code runs the command when the hook fails with anything but 2
powershell() { # <data folder> <release folder> <input>
  local code=0
  printf '%s' "$3" | CLAUDE_PLUGIN_DATA="$tmp/$1" HOV_GUARD_DOWNLOADS="$files/$2" sh "$tmp/plugin/hooks/run.sh" --hook powershell 2>&1 || code=$?
  echo "exit $code"
}
check 'PowerShell: the program answers' $'--hook: {"a":4}\nexit 0' "$(powershell data empty '{"a":4}')"
check 'PowerShell: with no program one that looks like a delete is refused' 'exit 2' "$(powershell none empty "$(typed 'Remove-Item -Recurse x')" | tail -n 1)"
mkdir -p "$tmp/broken/$version-$os-$arch"
printf '#!/bin/sh\nexit 1\n' >"$tmp/broken/$version-$os-$arch/hov-guard$exe"
chmod +x "$tmp/broken/$version-$os-$arch/hov-guard$exe"
check 'PowerShell: a check that breaks refuses the command' 'the check itself failed exit 2' \
  "$(powershell broken release "$(typed ls)" | grep -o 'the check itself failed\|^exit 2' | xargs)"

mkdir "$tmp/wrong"
echo 'echo something else' | gzip -n >"$tmp/wrong/$name.gz"
check 'a program with another hash is not run' 'exit 2' "$(run bad wrong --hook "$(typed 'rm -rf x')" | tail -n 1)"
check 'and is not kept' '' "$(find "$tmp/bad" -type f)"

echo '# none' >"$tmp/plugin/hooks/programs.sha256"
check 'a system it has no program for is told' true "$(run other release --session-start '{}' | sed '$d' | jq '.systemMessage | test("no program for")')"
check 'and is left alone' 'exit 0' "$(run other release --hook "$(typed 'rm -rf x')")"

check 'all five programs are named' 'darwin-amd64 darwin-arm64 linux-amd64 linux-arm64 windows-amd64' \
  "$(sed -n 's/^[0-9a-f]\{64\}  hov-guard-//p' hooks/programs.sha256 | sort | xargs)"
exit "$failed"
