#!/usr/bin/env bash
# git-bash.sh <hov-guard.exe>: a session of Claude Code on Windows, in Git Bash, with the
# plugin's program standing in for rm and git. Everything happens in a temporary folder.
set -uo pipefail
program=$(cygpath -m "$1")
top=$(mktemp -d) || exit 1
trap 'cd /; "$rm" -rf "${top:?}"' EXIT
rm=$(command -v rm) git=$(command -v git)
export CLAUDE_PLUGIN_DATA CLAUDE_ENV_FILE XDG_STATE_HOME
CLAUDE_PLUGIN_DATA=$(cygpath -w "$top/data") CLAUDE_ENV_FILE=$(cygpath -w "$top/sessionstart-hook-0.sh") XDG_STATE_HOME=$(cygpath -w "$top/state")
failed=0
is() { # name, wanted, got
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1"; printf '  wanted: %s\n  got:    %s\n' "$2" "$3"; failed=1; fi
}

mkdir -p "$top/data/1-windows-amd64" "$top/names" "$top/tools"
printf '#!/bin/sh\nprintf "<%%s>" "$@"\n' >"$top/tools/terraform" # a tool that is a script shows what reaches it
PATH=$PATH:$top/tools
cp "$program" "$top/data/1-windows-amd64/hov-guard.exe"
printf '{"hook_event_name": "SessionStart", "session_id": "s", "cwd": "%s"}' "$(cygpath -m "$top")" |
  "$top/data/1-windows-amd64/hov-guard.exe" --session-start || exit 1
. "$top/sessionstart-hook-0.sh"
for tool in rm git terraform; do
  is "$tool is the stand-in" yes "$([ "$(command -v "$tool")" -ef "$top/data/sessions/s/bin/$tool" ] && echo yes)"
done

# Git Bash fills in patterns and @files itself for a program that Windows starts.
cd "$top/names" || exit 1
printf 'i.tsx\n' >x
touch '[id].tsx' i.tsx a b 'a b' "it's" '$x' 'é' @x 'q%y' 'c^d' 'e&f' ./-dash '{a,b}'
rm '[id].tsx' @x
rm 'a b' "it's" '$x' 'é' 'q%y' 'c^d' 'e&f' ./-dash '{a,b}'
is 'each name is only itself' 'a b i.tsx x' "$(ls | xargs)"
rm not-there 2>/dev/null
is 'a failure of rm is handed on' 1 $?
rm ./*.tsx
is 'a pattern still works' 'a b x' "$(ls | xargs)"

odd=(plan 'C:\a\' 'my project' 'C:\x\\y' 'back\slash\' '"' "it's \\\"" '' '@x' '*' $'two\nlines' '$HOME' '`x`' 'é')
is 'odd words arrive as typed' "$(printf '<%s>' "${odd[@]}")" "$(terraform "${odd[@]}")"
terraform destroy >/dev/null 2>&1
is 'and a destroy does not reach it' 1 $?

# A tool that comes in the middle of a session, and a script that calls it.
hook() { printf '{"hook_event_name": "%s", "session_id": "s", "cwd": "%s", "tool_name": "Bash", "tool_input": {"command": "ls"}}' "$1" "$(cygpath -m "$top")" |
  "$top/data/1-windows-amd64/hov-guard.exe" --hook >/dev/null; }
printf '#!/bin/sh\necho "$1" >>"%s/calls"\n' "$top" >"$top/tools/hcloud"
printf 'hcloud version\nhcloud server delete web\n' >"$top/late.sh"
hook PostToolUse
sh "$top/late.sh" 2>/dev/null
is 'a script cannot delete a server with a tool that came late' version "$(xargs <"$top/calls")"

mkdir -p "$top/work/app/pages"
cd "$top/work/app" || exit 1
"$git" init -q .
"$git" config user.name t && "$git" config user.email t@example.com && "$git" config core.autocrlf false
printf 'one\n' >src.txt && printf 'two\n' >'pages/[id].txt'
git add src.txt pages
message=$'it\'s "quoted" \\ back $HOME *.txt é'
git commit -qm "$message"
is 'a commit message arrives as typed' "$message" "$(git log -1 --format=%s)"
printf 'from standard input\n' | git commit -q --allow-empty -F -
is 'and one from standard input' 'from standard input' "$(git log -1 --format=%s)"
is 'a pattern for git stays one' 'pages/[id].txt' "$(git ls-files 'pages/*.txt')"
printf 'edited\n' >src.txt && printf 'loose\n' >loose.txt && printf 'odd\n' >'odd [1].txt'
git diff --quiet
is 'an exit code of git is handed on' 1 $?
git reset -q --hard 2>/dev/null && git clean -fdq 2>/dev/null
is 'reset and clean ran' 'one no' "$(cat src.txt) $([ -e loose.txt ] && echo yes || echo no)"
for restore in .git/hov-guard/*/restore; do sh "$restore" >/dev/null; done
is 'and what they took comes back' 'edited loose odd' "$(cat src.txt loose.txt 'odd [1].txt' | xargs)"

# What a script calls reaches the check.
mkdir -p "$top/home/SITES/app" && "$git" -C "$top/home/SITES/app" init -q . && echo work >"$top/home/SITES/app/a.txt"
printf 'rm -rf "$1"\n' >"$top/clean.sh"
mkdir -p "$top/tmp" # or all of this would be in the folder for temporary files, where anything may go
said=$(TEMP=$(cygpath -w "$top/tmp") TMP=$(cygpath -w "$top/tmp") sh "$top/clean.sh" "$(cygpath -w "$top/home/SITES/app")" 2>&1)
is 'a script cannot remove a project' 'yes yes' "$([ -e "$top/home/SITES/app/a.txt" ] && echo yes || echo no) $(grep -q 'hov-guard refused this rm' <<<"$said" && echo yes || echo "$said")"
exit "$failed"
