#!/usr/bin/env bash
# Live private-manager fallback: no session bus, memory pressure or deliberate kills.
set -euo pipefail
skip() { printf 'skip: live peer scope: %s\n' "$*"; exit 0; }
fail() { printf 'FAIL: live peer scope: %s\n' "$*" >&2; exit 1; }
[[ -r /proc/self/cgroup ]] || skip 'no proc cgroups'
read -r start </proc/self/cgroup
case $start in 0::/non-systemd | 0::/init.scope) ;; *) skip "requires an unscoped shell; started in $start" ;; esac
cg=/sys/fs/cgroup${start#0::}
[[ -r $cg/memory.max && -r $cg/memory.swap.max ]] || skip 'no cgroup v2 memory and swap controls'
[[ $(<"$cg/memory.max") == max ]] || skip '/non-systemd already capped'
peer=/run/user/$UID/systemd/private
[[ -S $peer ]] || skip "no user manager socket at $peer"
/usr/bin/python3 -I -c 'from gi.repository import Gio' || skip 'no system Python GIO binding'
repo=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d /tmp/hov-peer.XXXXXXXX) || exit 1
trap 'rm -rf -- "${tmp:?}"' EXIT
mkdir -p "$tmp/home/.claude" "$tmp/overlay" "$tmp/rt/systemd"
ln -s "$repo/scripts" "$tmp/home/.claude/scripts"
ln -s "$peer" "$tmp/rt/systemd/private"
rc=0
env -i HOME="$tmp/home" PATH=/usr/bin:/bin HOV_STACK_OVERLAY="$tmp/overlay" \
  XDG_RUNTIME_DIR="$tmp/rt" CLAUDE_CODE_TOOL_MEMORY_LIMIT=128M HOV_STACK_TOOL_SWAP_LIMIT=32M \
  /bin/bash -s -- "$repo/claude-env.sh" "$tmp" >"$tmp/out" 2>"$tmp/err" <<'PAYLOAD' || rc=$?
set -eu
. "$1"
snapshot() {
  local group dir
  read -r group </proc/self/cgroup
  dir=/sys/fs/cgroup${group#0::}
  printf '%s %s %s %s\n' "$BASHPID" "$group" "$(<"$dir/memory.max")" "$(<"$dir/memory.swap.max")"
}
snapshot >"$2/parent"
(snapshot >"$2/child")
printf 'payload\n'
exit 37
PAYLOAD
[[ ! -s $tmp/err ]] || fail "stderr: $(<"$tmp/err")"
[[ $rc == 37 ]] || fail "payload exited $rc, expected 37"
printf 'payload\n' | cmp - "$tmp/out" || fail 'unexpected payload stdout'
read -r pid group ram swap <"$tmp/parent"
read -r child child_group child_ram child_swap <"$tmp/child"
[[ $group == 0::/*/hov-tool-"$pid"-*.scope && $ram:$swap == 134217728:33554432 &&
   $child != "$pid" && $child_group == "$group" && $child_ram:$child_swap == "$ram:$swap" ]] ||
  fail "expected hov-tool-$pid-*.scope, RAM=134217728 swap=33554432; parent: $(<"$tmp/parent"); child: $(<"$tmp/child")"
printf 'ok: live peer scope: %s and child %s in %s, RAM=%s swap=%s\n' "$pid" "$child" "$group" "$ram" "$swap"
