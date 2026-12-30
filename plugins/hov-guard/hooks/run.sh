#!/bin/sh
# Hands a hook event to hov-guard's program. The program is not in the plugin: the first
# session after an install or an update downloads the one for this system from the
# plugin's release and checks it against the hash in programs.sha256.
# --after is the hook after a command: it tells what the command took, and never downloads.
# A second word names the agent, for the ones that are not Claude Code or Codex, or the
# PowerShell tool.
if [ "${2-}" = agy ]; then
  # agy lets a command through when its hook fails, so this always answers. It names no data
  # folder; one that is set comes from another agent that agy was started in.
  unset PLUGIN_DATA
  export HOV_GUARD_AGENT=agy CLAUDE_PLUGIN_DATA="${XDG_DATA_HOME:-$HOME/.local/share}/hov-guard"
  if answer=$(sh "$0" "$1"); then
    [ -n "$answer" ] || answer='{}'
    printf '%s\n' "$answer"
  elif [ "$1" = --hook ]; then
    echo '{"decision": "deny", "reason": "hov-guard could not check this command: the check itself failed. Tell the user. To turn the guard off: agy plugin disable hov-guard"}'
  else
    echo '{}'
  fi
  exit 0
fi
if [ "${2-}" = powershell ]; then
  # A failure of this hook does not block, as it does for Bash: on Windows without Git Bash it
  # can never start. Where it does start, a check that breaks or hangs says no itself.
  limit=
  [ ! -x /usr/bin/timeout ] || limit='/usr/bin/timeout 25' # hooks.json gives up after 30
  code=0
  $limit sh "$0" "$1" || code=$?
  case $code in 0 | 2) exit "$code" ;; esac
  echo 'hov-guard could not check this command: the check itself failed. Tell the user. To turn the guard off: claude plugin disable hov-guard' >&2
  exit 2
fi
mode=$1 after=
[ "$mode" != --after ] || mode=--hook after=1
here=${0%/*}
data=${CLAUDE_PLUGIN_DATA:?} exe=
case ${OSTYPE-} in msys | cygwin) exe=.exe ;; esac # Git Bash, on Windows
read -r version <"$here/../VERSION"

# A Mac and a Linux container can share one home folder, so each has a program of its own.
# Asking which processor this is takes a third of the time a check does, so a check only
# asks where this home folder has been used on two.
if [ "$mode" = --hook ]; then
  if [ -n "$exe" ]; then system=windows; elif [ -d /proc/self ]; then system=linux; else system=darwin; fi
  set -- "$data/$version-$system"-*/
  [ $# -ne 1 ] || [ ! -x "$1hov-guard$exe" ] || exec "$1hov-guard$exe" "$mode"
fi
system=$(uname -s) machine=$(uname -m)
case $system in Linux) system=linux ;; Darwin) system=darwin ;; esac
if [ -n "$exe" ]; then
  system=windows machine=amd64 # which Windows runs on an ARM processor too
  data=$(cygpath -m "$data")   # C:/a: a backslash would have to be escaped in what this prints
fi
case $machine in x86_64 | amd64) machine=amd64 ;; aarch64 | arm64) machine=arm64 ;; esac
folder=$data/$version-$system-$machine
program=$folder/hov-guard$exe
[ ! -x "$program" ] || exec "$program" "$mode"

older() { # the program an earlier version of the plugin left here
  for earlier in "$data"/*-"$system-$machine/hov-guard$exe"; do
    [ ! -x "$earlier" ] || program=$earlier
  done
  [ -x "$program" ]
}
if [ -n "$after" ]; then
  older || exit 0
  exec "$program" "$mode"
fi

input=$(cat)
name=hov-guard-$system-$machine
want=$(sed -n "s/^\([0-9a-f]\{64\}\)  $name\$/\1/p" "$here/programs.sha256")
agent=${HOV_GUARD_AGENT-}
[ "$agent" != '' ] || [ "${PLUGIN_DATA-}" != "$CLAUDE_PLUGIN_DATA" ] || agent=codex
# Plugins are kept in a folder with the name of the marketplace they came from.
market=hov from=$(printf '%s' "$here" | tr '\\' /) # Windows hands over C:\Users\...
case $from in */plugins/cache/*/hov-guard/*) from=${from%/hov-guard/*} market=${from##*/} ;; esac
off='To turn the guard off: '
case $agent in
  agy) off=$off'agy plugin disable hov-guard' ;;
  codex) off=$off"codex plugin remove hov-guard@$market" ;;
  omp) off=$off"omp plugin uninstall hov-guard@$market" ;;
  *) off=$off"claude plugin disable hov-guard@$market" ;;
esac

say() { # event, message: to the person and to the agent
  [ "$agent" != agy ] || exit 0 # it shows nobody what these two hooks say
  printf '{"systemMessage": "%s", "hookSpecificOutput": {"hookEventName": "%s", "additionalContext": "%s"}}\n' "$2" "$1" "$2"
  exit 0
}
unchecked() { say SessionStart "hov-guard is not checking commands: $1"; }

if [ -z "$want" ]; then
  [ "$mode" = --hook ] || unchecked "it has no program for $system on $machine. $off"
  exit 0
fi

fetch() { # seconds it may take
  from=${HOV_GUARD_DOWNLOADS:-https://github.com/StartupBros-com/hov-stack/releases/download/hov-guard--v$version}/$name.gz
  mkdir -p "$folder" && new=$(mktemp "$folder/new.XXXXXX") || return 1
  if command -v curl >/dev/null; then
    curl -fsSL --connect-timeout 5 --max-time "$1" "$from"
  else
    timeout "$1" wget -q -O - "$from"
  fi 2>/dev/null | gzip -dc >"$new" 2>/dev/null
  got=$( (sha256sum "$new" || shasum -a 256 "$new") 2>/dev/null)
  # Another session can be first, and Windows lets nobody write over a program that runs.
  if [ "${got%% *}" = "$want" ] && chmod 755 "$new"; then
    ln "$new" "$program" 2>/dev/null || [ -x "$program" ] || mv -f "$new" "$program"
  fi
  rm -f "$new"
  [ -x "$program" ]
}
deletes() { # what the agent typed looks like a delete; its description of the command is not read
  typed=${input#*'"tool_input"'}
  printf '%s' "${typed#*'"CommandLine"'}" | sed -E 's/"description": *"(\\.|[^"\\])*"//g' |
    grep -Eiq '(^|[^a-z0-9_]|\\[nrt])(rm|dd|mkfs[a-z0-9.]*|[sc]?fdisk|sgdisk|parted|blkdiscard|deletion|pg_dropcluster|no-backup|shred|wipefs|truncate|rmtree|rmsync|[lpv][gv]remove|(delete|destroy|drop|purge|prune|remove|reset|clean|terminate|uninstall|flush)[a-z]*|down|rb|push|checkout|restore|(terraform|tofu|pulumi)[^;&|]* (apply|up)|repo edit|(rmdir|rd|del|erase) [^;&|]*/[sq]|(rmdir|rd|del|erase|ri) ([^;&|]* )?-r[a-z]*|(clear|format|initialize)-(disk|volume)|diskpart)([^a-z0-9_]|$)|>[^;&|]*(\.ssh/|/dev/([shv]d|xvd|nvme|disk|mapper))'
}

if [ "$mode" != --hook ]; then
  fetch 45 || older || unchecked "its program could not be downloaded from GitHub and saved in $data. The next session tries again. Until then, commands that look like a delete are refused. $off"
elif older; then
  : # the next session tries the download again
elif deletes; then
  fetch 20 || {
    why="hov-guard could not check this command, which looks like a delete: its program is not here yet, and it could not be downloaded from GitHub and saved in $data. Tell the user. $off"
    [ "$agent" != agy ] || { printf '{"decision": "deny", "reason": "%s"}\n' "$why"; exit 0; }
    echo "$why" >&2
    exit 2
  }
  answer=$(printf '%s' "$input" | "$program" "$mode") || exit
  [ -z "$answer" ] || { printf '%s\n' "$answer"; exit 0; }
  on='hov-guard is on from this command, for what is typed here.'
  [ -n "$agent" ] || on="$on What a script calls is checked from the next new session."
  say PreToolUse "$on"
else
  exit 0
fi
printf '%s' "$input" | "$program" "$mode"
