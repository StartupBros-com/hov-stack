#!/bin/sh
# Hands a hook event to hov-guard's program. The program is not in the plugin: the first
# session after an install or an update downloads the one for this system from the
# plugin's release and checks it against the hash in programs.sha256.
mode=$1
here=${0%/*}
read -r version <"$here/../VERSION"
folder=${CLAUDE_PLUGIN_DATA:?}/$version
program=$folder/hov-guard
[ ! -x "$program" ] || exec "$program" "$mode"

input=$(cat)
off='To turn the guard off: claude plugin disable hov-guard@hov'

system=$(uname -s) machine=$(uname -m)
case $system in Linux) system=linux ;; Darwin) system=darwin ;; esac
case $machine in x86_64 | amd64) machine=amd64 ;; aarch64 | arm64) machine=arm64 ;; esac
name=hov-guard-$system-$machine
want=$(sed -n "s/^\([0-9a-f]\{64\}\)  $name\$/\1/p" "$here/programs.sha256")

say() { # to the person and to the agent, at the start of a session
  said="hov-guard is not checking commands: $1"
  printf '{"systemMessage": "%s", "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "%s"}}\n' "$said" "$said"
  exit 0
}

if [ -z "$want" ]; then
  [ "$mode" = --hook ] || say "it has no program for $system on $machine. $off"
  exit 0
fi

fetch() { # seconds it may take
  from=${HOV_GUARD_DOWNLOADS:-https://github.com/StartupBros-com/hov-stack/releases/download/hov-guard--v$version}/$name.gz
  mkdir -p "$folder" && new=$(mktemp "$folder/new.XXXXXX") || return 1
  if command -v curl >/dev/null; then
    curl -fsSL --connect-timeout 5 --max-time "$1" "$from"
  else
    wget -q -T "$1" -t 1 -O - "$from"
  fi 2>/dev/null | gzip -dc >"$new" 2>/dev/null
  got=$( (sha256sum "$new" || shasum -a 256 "$new") 2>/dev/null)
  if [ "${got%% *}" = "$want" ] && chmod 755 "$new" && mv -f "$new" "$program"; then return 0; fi
  rm -f "$new"
  return 1
}

if [ "$mode" != --hook ]; then
  fetch 45 || say "its program could not be downloaded from GitHub. The next session tries again. Until then, commands that look like a delete are refused. $off"
elif printf '%s' "${input#*'"tool_input"'}" | grep -Eiq '(^|[^a-z0-9_]|\\[nrt])(rm|dd|mkfs[a-z0-9.]*|shred|wipefs|truncate|rmtree|rmsync|(delete|destroy|drop|purge|prune|remove|reset|clean|terminate|uninstall|flush)[a-z]*|down|rb|push|checkout|restore)([^a-z0-9_]|$)'; then
  fetch 20 || {
    echo "hov-guard could not check this command, which looks like a delete: its program is not here yet, and it could not be downloaded from GitHub. Tell the user. $off" >&2
    exit 2
  }
else
  exit 0
fi
printf '%s' "$input" | "$program" "$mode"
