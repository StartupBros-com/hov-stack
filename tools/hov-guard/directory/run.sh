#!/bin/sh
# Hands a hook event to hov-guard's program. The plugin carries one packed program for each
# system, in programs/. The first event after an install or an update unpacks the one for this
# system into the plugin's data folder, and later events start it from there. Nothing is
# downloaded.
# --refuse is the hook before a command: the program refuses it or says nothing. It never
# approves or changes one. --after is the hook after a command: it tells what the command took.
mode=$1 after=
[ "$mode" != --after ] || mode=--refuse after=1
here=${0%/*}
data=${CLAUDE_PLUGIN_DATA:?} exe=
case ${OSTYPE-} in msys | cygwin) exe=.exe ;; esac # Git Bash, on Windows
read -r version <"$here/../VERSION"

# A Mac and a Linux container can share one home folder, so each has a program of its own.
# Asking which processor this is takes a third of the time a check does, so a check only
# asks where this home folder has been used on two.
if [ "$mode" = --refuse ]; then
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
packed=$here/../programs/hov-guard-$system-$machine.gz

unpack() { # gzip checks what it unpacked, and the program is there whole or not at all
  mkdir -p "$folder" && new=$(mktemp "$folder/new.XXXXXX") || return 1
  # Another session can be first, and Windows lets nobody write over a program that runs.
  gzip -dc "$packed" >"$new" && chmod 755 "$new" &&
    { ln "$new" "$program" || [ -x "$program" ] || mv -f "$new" "$program"; }
  rm -f "$new"
  [ -x "$program" ]
}

if [ ! -x "$program" ]; then
  if [ ! -f "$packed" ]; then
    [ "$mode" = --refuse ] || echo '{"systemMessage": "hov-guard is not checking commands: it has no program for this system. To turn it off: claude plugin disable hov-guard"}'
    exit 0
  fi
  if ! unpack 2>/dev/null; then
    [ -z "$after" ] || exit 0
    if [ "$mode" = --refuse ]; then
      echo "hov-guard could not check this command: its program could not be unpacked into $data. Is the disk full, or the folder read-only? Tell the user. To turn the guard off: claude plugin disable hov-guard" >&2
      exit 2
    fi
    echo '{"systemMessage": "hov-guard refuses every command: its program could not be unpacked into its data folder. Is the disk full, or the folder read-only? To turn the guard off: claude plugin disable hov-guard"}'
    exit 0
  fi
fi
exec "$program" "$mode"
