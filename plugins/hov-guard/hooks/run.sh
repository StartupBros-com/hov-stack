#!/bin/sh
# Hands a hook event to hov-guard's program. The program is not in the plugin: the first
# session after an install or an update downloads the one for this system from the
# plugin's release and checks it against the hash in programs.sha256.
# --after is the hook after a command: it tells what the command took, and never downloads.
mode=$1 after=
[ "$mode" != --after ] || mode=--hook after=1
here=${0%/*}
data=${CLAUDE_PLUGIN_DATA:?}
read -r version <"$here/../VERSION"

# A Mac and a Linux container can share one home folder, so each has a program of its own.
# Asking which processor this is takes a third of the time a check does, so a check only
# asks where this home folder has been used on two.
if [ "$mode" = --hook ]; then
  if [ -d /proc/self ]; then system=linux; else system=darwin; fi
  set -- "$data/$version-$system"-*/
  [ $# -ne 1 ] || [ ! -x "$1hov-guard" ] || exec "$1hov-guard" "$mode"
fi
system=$(uname -s) machine=$(uname -m)
case $system in Linux) system=linux ;; Darwin) system=darwin ;; esac
case $machine in x86_64 | amd64) machine=amd64 ;; aarch64 | arm64) machine=arm64 ;; esac
folder=$data/$version-$system-$machine
program=$folder/hov-guard
[ ! -x "$program" ] || exec "$program" "$mode"

older() { # the program an earlier version of the plugin left here
  for earlier in "$data"/*-"$system-$machine"/hov-guard; do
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
off='To turn the guard off: claude plugin disable hov-guard@hov'

say() { # event, message: to the person and to the agent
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
  if [ "${got%% *}" = "$want" ] && chmod 755 "$new" && mv -f "$new" "$program"; then return 0; fi
  rm -f "$new"
  return 1
}
deletes() { # what the agent typed looks like a delete; its description of the command is not read
  printf '%s' "${input#*'"tool_input"'}" | sed -E 's/"description": *"(\\.|[^"\\])*"//g' |
    grep -Eiq '(^|[^a-z0-9_]|\\[nrt])(rm|dd|mkfs[a-z0-9.]*|[sc]?fdisk|sgdisk|parted|blkdiscard|deletion|shred|wipefs|truncate|rmtree|rmsync|[lpv][gv]remove|(delete|destroy|drop|purge|prune|remove|reset|clean|terminate|uninstall|flush)[a-z]*|down|rb|push|checkout|restore|(terraform|tofu|pulumi)[^;&|]* (apply|up)|repo edit)([^a-z0-9_]|$)|>[^;&|]*(\.ssh/|/dev/([shv]d|xvd|nvme|disk|mapper))'
}

if [ "$mode" != --hook ]; then
  fetch 45 || older || unchecked "its program could not be downloaded from GitHub and saved in $data. The next session tries again. Until then, commands that look like a delete are refused. $off"
elif older; then
  : # the next session tries the download again
elif deletes; then
  fetch 20 || {
    echo "hov-guard could not check this command, which looks like a delete: its program is not here yet, and it could not be downloaded from GitHub and saved in $data. Tell the user. $off" >&2
    exit 2
  }
  answer=$(printf '%s' "$input" | "$program" "$mode") || exit
  [ -z "$answer" ] || { printf '%s\n' "$answer"; exit 0; }
  say PreToolUse 'hov-guard is on from this command, for what is typed here. What a script calls is checked from the next new session.'
else
  exit 0
fi
printf '%s' "$input" | "$program" "$mode"
