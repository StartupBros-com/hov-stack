#!/usr/bin/env bash
# claude-env.sh's per-command memory scope (harness/wsl-memory-bounds.md, "Agent tool commands").
#
# The logic cases drive the prelude through its test seams (HOV_STACK_TOOL_SCOPE_TEST_MODE=1): a
# fake cgroup root, a fake /proc/self/cgroup, and a fake busctl that records its argv and
# "moves" the shell by rewriting the fake proc file. They prove what the prelude decides and
# what it asks systemd for, not that systemd honours it. The live cases do that, and each one
# prints a skip line naming what this host lacks:
#   - re-scope: a real move out of /init.scope or /non-systemd, and a real OOM kill under the
#     cap. It needs an uncapped shell in one of those and a user bus, so it runs from a WSL
#     session's Bash tool only until this prelude is live there (after that the session's shells
#     are already in a scope).
#   - pool: a delegated cgroup named claude-code-bash, entered the way Claude Code's MCP spawn
#     path enters its pool. The swap bound turns a RAM-cap overflow into a kill, and an
#     off-word control survives the same allocation. It needs a user manager that delegates
#     the memory controller.
#
# shellcheck disable=SC2016 # the single-quoted strings are code for the inner shell
set -uo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ENVFILE=$REPO/claude-env.sh
TMP=$(mktemp -d) || exit 1
trap 'rm -rf "$TMP"' EXIT
pass=0 fail=0 skipped=0
ok()  { pass=$((pass + 1)); }
bad() { fail=$((fail + 1)); echo "FAIL: $*" >&2; }
skip() { skipped=$((skipped + 1)); echo "skip: $*"; }
is_eq() { if [ "$1" = "$2" ]; then ok; else bad "$3 (got '$1', want '$2')"; fi; }
has() { case $1 in *"$2"*) ok ;; *) bad "$3 ('$1' lacks '$2')" ;; esac; }
lacks() { case $1 in *"$2"*) bad "$3 ('$1' has '$2')" ;; *) ok ;; esac; }

ROOT=$TMP/root        # the fake /sys/fs/cgroup
PROC=$TMP/proc-cgroup # the fake /proc/self/cgroup
RT=$TMP/rt            # a runtime directory holding a bus socket
ARGV=$TMP/busctl.argv # the fake busctl's arguments, one per line
FENV=$TMP/busctl.env  # the bus environment the fake busctl saw
FAKE=$TMP/bin/busctl
OUT=$TMP/out
ERR=$TMP/err
USER_SVC=/user.slice/user-1000.slice/user@1000.service
POOL=$ROOT$USER_SVC/claude-code-bash
mkdir -p "$TMP/home" "$TMP/bin" "$RT" "$TMP/rt-nobus"
if ! python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).bind(sys.argv[1])' "$RT/bus"; then
  echo "FAIL — claude-env tool scope: cannot create the fake bus socket" >&2
  exit 1
fi

# The fake busctl answers the way the real one does: the job path on stdout, then the move.
cat >"$FAKE" <<'EOF'
#!/bin/bash
printf '%s\n' "$@" >"$FAKE_ARGV"
printf 'DBUS_SESSION_BUS_ADDRESS=%s\nXDG_RUNTIME_DIR=%s\n' "${DBUS_SESSION_BUS_ADDRESS-}" "${XDG_RUNTIME_DIR-}" >"$FAKE_ENV"
moved="0::/user.slice/user-1000.slice/user@1000.service/app.slice/$9"
dir=$HOV_STACK_TOOL_SCOPE_TEST_CGROUP_ROOT${moved#0::}
mkdir -p "$dir"
args=("$@")
for ((i=0; i<${#args[@]}; i++)); do
  case ${args[i]} in
    MemoryMax) printf '%s\n' "${args[i+2]}" >"$dir/memory.max" ;;
    MemorySwapMax) printf '%s\n' "${args[i+2]}" >"$dir/memory.swap.max" ;;
  esac
done
case ${FAKE_MODE-move} in
  wrong-scope) printf '%s-other\n' "$moved" >"$FAKE_PROC" ;;
  empty-read) : >"$FAKE_PROC" ;;
  wrong-ram) echo max >"$dir/memory.max"; printf '%s\n' "$moved" >"$FAKE_PROC" ;;
  wrong-swap) echo max >"$dir/memory.swap.max"; printf '%s\n' "$moved" >"$FAKE_PROC" ;;
  disconnected) echo 'Failed to connect to bus: Connection refused' >&2; exit 1 ;;
  lost-reply) printf '%s\n' "$moved" >"$FAKE_PROC"; echo 'Call failed: Connection timed out' >&2; exit 1 ;;
  move) echo 'o "/org/freedesktop/systemd1/job/42"'; printf '%s\n' "$moved" >"$FAKE_PROC" ;;
  # Swapped in whole: the shell is reading by now, and /proc never shows it an empty file.
  late) { sleep 0.03; printf '%s\n' "$moved" >"$FAKE_PROC.new"; mv -f "$FAKE_PROC.new" "$FAKE_PROC"; } </dev/null >/dev/null 2>&1 & ;;
  stay) echo 'o "/org/freedesktop/systemd1/job/42"' ;;
  fail) echo 'Failed to start transient scope unit: Access denied' >&2; echo 'second line' >&2; exit 1 ;;
esac
EOF
chmod +x "$FAKE"

# fresh CGROUP: an empty cgroup v2 root with this shell in CGROUP and an unbounded init.scope.
fresh() {
  rm -rf "$ROOT"
  mkdir -p "$ROOT/init.scope"
  : >"$ROOT/cgroup.controllers"
  printf 'max\n' >"$ROOT/init.scope/memory.max"
  printf '0::%s\n' "$1" >"$PROC.init"
}
# pool MEMORY_MAX SWAP_MAX: the shell sits in a native claude-code-bash pool.
pool() {
  fresh "$USER_SVC/claude-code-bash"
  mkdir -p "$POOL"
  printf '%s\n' "$1" >"$POOL/memory.max"
  printf '%s\n' "$2" >"$POOL/memory.swap.max"
}
# src SHELL PRE CMD [NAME=value...]: in a clean SHELL with only HOME, PATH, the runtime
# directory, the test seams and the named assignments, run PRE, source claude-env.sh, then run
# CMD. Every call starts from the cgroup file fresh() or a case wrote to $PROC.init, so a move
# the fake made in one case never leaks into the next. Stdout lands in $OUT, stderr in $ERR,
# the exit status in $RC.
src() {
  local sh=$1 pre=$2 cmd=$3
  shift 3
  rm -f "$ARGV" "$FENV"
  cp "$PROC.init" "$PROC"
  env -i HOME="$TMP/home" PATH=/usr/bin:/bin XDG_RUNTIME_DIR="$RT" \
    HOV_STACK_TOOL_SCOPE_TEST_MODE=1 HOV_STACK_TOOL_SCOPE_TEST_CGROUP_ROOT="$ROOT" \
    HOV_STACK_TOOL_SCOPE_TEST_PROC_CGROUP="$PROC" HOV_STACK_TOOL_SCOPE_TEST_BUSCTL="$FAKE" \
    FAKE_ARGV="$ARGV" FAKE_ENV="$FENV" FAKE_PROC="$PROC" "$@" \
    "$sh" -c '__t_env=$1 __t_cmd=$2; eval "$3"; . "$__t_env"; eval "$__t_cmd"' _ "$ENVFILE" "$cmd" "$pre" \
    >"$OUT" 2>"$ERR"
  RC=$?
}
out() { cat "$OUT"; }
err() { cat "$ERR"; }
called() { if [ -e "$ARGV" ]; then echo yes; else echo no; fi; }
swapmax() { cat "$POOL/memory.swap.max"; }
# The arguments after the unit name, joined with '|'.
props() { tail -n +10 "$ARGV" | paste -sd'|' -; }
LIMIT4G=CLAUDE_CODE_TOOL_MEMORY_LIMIT=4G

is_eq "$(bash -n "$ENVFILE" 2>&1; echo "rc=$?")" "rc=0" "claude-env.sh parses"

# -- /init.scope: the move into a capped scope ---------------------------------------------
fresh /init.scope
src bash : 'echo "$$"' "$LIMIT4G"
pid=$(out)
is_eq "$RC:$(err)" "0:" "re-scope: the command runs and nothing reaches stderr"
is_eq "$(called)" yes "re-scope: an uncapped /init.scope shell with a size limit asks for a scope"
is_eq "$(head -n 8 "$ARGV" | paste -sd'|' -)" \
  "--user|--timeout=1|call|org.freedesktop.systemd1|/org/freedesktop/systemd1|org.freedesktop.systemd1.Manager|StartTransientUnit|ssa(sv)a(sa(sv))" \
  "re-scope: one bounded StartTransientUnit call on the user bus"
unit=$(sed -n 9p "$ARGV")
case $unit in
  "hov-tool-$pid-"*.scope) ok ;;
  *) bad "re-scope: the unit is named for the shell (got '$unit', pid $pid)" ;;
esac
is_eq "$(props)" \
  "fail|8|PIDs|au|1|$pid|MemoryMax|t|4294967296|TasksMax|t|18446744073709551615|CollectMode|s|inactive-or-failed|OOMPolicy|s|continue|Description|s|hov-stack capped tool command|Slice|s|hovtools.slice|MemorySwapMax|t|4294967296|0" \
  "re-scope: the shell's own pid, the cap as MemoryMax, swap bounded at the cap, no task limit, the shell survives an OOM kill"
is_eq "$(cat "$FENV")" "DBUS_SESSION_BUS_ADDRESS=unix:path=$RT/bus
XDG_RUNTIME_DIR=$RT" "re-scope: busctl talks to the runtime directory's bus"

src bash : 'echo "$$"' "$LIMIT4G" HOV_STACK_TOOL_SWAP_LIMIT=off
is_eq "$(props)" \
  "fail|7|PIDs|au|1|$(out)|MemoryMax|t|4294967296|TasksMax|t|18446744073709551615|CollectMode|s|inactive-or-failed|OOMPolicy|s|continue|Description|s|hov-stack capped tool command|Slice|s|hovtools.slice|0" \
  "re-scope: an off swap limit drops MemorySwapMax and the property count"
fresh /init.scope
src bash : 'echo "$$"' CLAUDE_CODE_TOOL_MEMORY_LIMIT=1.5G HOV_STACK_TOOL_SWAP_LIMIT=512MiB
has "$(props)" "MemoryMax|t|1610612736|" "re-scope: a fractional cap converts to bytes"
has "$(props)" "MemorySwapMax|t|536870912|" "re-scope: an explicit swap limit wins over the default"

fresh /init.scope
src bash 'set -- a b' 'echo "$#:$*"' "$LIMIT4G"
is_eq "$(called):$(out)" "yes:2:a b" "re-scope: the caller's positional parameters survive"
fresh /init.scope
src bash : 'declare -F _hov_tool_scope _hov_tool_size; compgen -v _ht_; compgen -v _hs_; echo end' "$LIMIT4G"
is_eq "$(out)" end "re-scope: no helper function or variable outlives the env file"
fresh /init.scope
src bash 'set -euo pipefail' 'echo after' "$LIMIT4G"
is_eq "$RC:$(out):$(err)" "0:after:" "re-scope: set -euo pipefail before sourcing still reaches the command"
fresh /init.scope
src bash 'unset XDG_RUNTIME_DIR; set -u' 'echo after' "$LIMIT4G"
is_eq "$RC:$(out)" "0:after" "re-scope: an unset runtime directory under set -u is not an error"
lacks "$(err)" unbound "re-scope: no unbound variable under set -u"
fresh /init.scope
printf '0::/init.scope' >"$PROC.init"
src bash : 'echo after' "$LIMIT4G"
is_eq "$(called)" yes "re-scope: a cgroup line without a trailing newline still counts"

# The move lands a few milliseconds after the reply; the shell waits up to 250 ms for it.
fresh /init.scope
src bash : 'echo after' "$LIMIT4G" FAKE_MODE=late
is_eq "$(out):$(err)" "after:" "re-scope: a move that lands 30 ms late is waited for, silently"
fresh /init.scope
t0=${EPOCHREALTIME/[.,]/}
src bash : 'echo after' "$LIMIT4G" FAKE_MODE=stay
waited=$(((${EPOCHREALTIME/[.,]/} - t0) / 1000))
is_eq "$(out)" after "re-scope: a move that never lands still runs the command"
has "$(err)" "cap unverified" "re-scope: a move that never lands is reported"
if [ "$waited" -ge 200 ] && [ "$waited" -lt 3000 ]; then ok; else bad "re-scope: the wait is bounded near 250 ms (took ${waited} ms)"; fi

fresh /init.scope
src bash : 'echo after' "$LIMIT4G" FAKE_MODE=fail
is_eq "$RC:$(out)" "0:after" "re-scope: a failed busctl call still runs the command"
is_eq "$(wc -l <"$ERR" | tr -d ' ')" 1 "re-scope: a failed busctl call prints one stderr line"
has "$(err)" "busctl: Failed to start transient scope unit: Access denied" "re-scope: the line carries busctl's first error line"
fresh /init.scope
src bash 'set -euo pipefail' 'echo after' "$LIMIT4G" FAKE_MODE=fail
is_eq "$RC:$(out)" "0:after" "re-scope: a failed busctl call under set -e still runs the command"

# Provide a private socket and a tripwire helper: an explicit denial or an already
# verified lost reply must not trigger a second submission. A transport failure must.
mkdir -p "$RT/systemd" "$TMP/home/.claude/scripts"
ln -s "$RT/bus" "$RT/systemd/private"
printf 'import sys\nprint(sys.argv[2], file=open(sys.argv[1] + ".called", "w"))\n' >"$TMP/home/.claude/scripts/tool-scope-peer.py"
fresh /init.scope
src bash : 'echo after' "$LIMIT4G" FAKE_MODE=fail
if [ ! -e "$RT/systemd/private.called" ]; then ok; else bad 'manager denial retried on private socket'; fi
for mode in wrong-scope empty-read wrong-ram wrong-swap; do
  fresh /init.scope
  src bash : 'echo after' "$LIMIT4G" "FAKE_MODE=$mode"
  is_eq "$RC:$(out)" '0:after' "placement $mode: fail open"
  has "$(err)" 'unverified' "placement $mode: never confirm an unverified cap"
done
fresh /init.scope
src bash : 'echo after' "$LIMIT4G" FAKE_MODE=lost-reply
is_eq "$RC:$(out):$(err)" '0:after:' 'lost reply: confirm the existing scope, do not report failure'
if [ ! -e "$RT/systemd/private.called" ]; then ok; else bad 'verified move was retried'; fi
fresh /init.scope
src bash : 'echo after' "$LIMIT4G" FAKE_MODE=disconnected
is_eq "$(cat "$RT/systemd/private.called")" "$(sed -n 9p "$ARGV")" 'transport failure: retry exactly the same scope name'
has "$(err)" 'cap unverified' 'a successful peer reply alone is not proof'

# -- /init.scope: every reason not to move -------------------------------------------------
noop() { # noop MESSAGE [NAME=value...]: the shell is left where it is, silently
  local msg=$1
  shift
  src bash : 'echo after' "$@"
  is_eq "$RC:$(called):$(out):$(err)" "0:no:after:" "$msg"
}
fresh /init.scope
noop "no move: CLAUDE_CODE_TOOL_MEMORY_LIMIT unset"
noop "no move: CLAUDE_CODE_TOOL_MEMORY_LIMIT blank" 'CLAUDE_CODE_TOOL_MEMORY_LIMIT=  '
for word in 0 off OFF none false No; do
  noop "no move: CLAUDE_CODE_TOOL_MEMORY_LIMIT=$word" "CLAUDE_CODE_TOOL_MEMORY_LIMIT=$word"
done
for word in off 0 NO false none; do
  noop "no move: HOV_STACK_TOOL_RESCOPE=$word" "$LIMIT4G" "HOV_STACK_TOOL_RESCOPE=$word"
done
src bash : 'echo after' "$LIMIT4G" HOV_STACK_TOOL_RESCOPE=on
is_eq "$(called)" yes "re-scope: HOV_STACK_TOOL_RESCOPE=on is not an off word"
for unavailable in "HOV_STACK_TOOL_SCOPE_TEST_BUSCTL=$TMP/bin/nope" "XDG_RUNTIME_DIR=$TMP/rt-nobus"; do
  src bash : 'echo after' "$LIMIT4G" "$unavailable"
  is_eq "$RC:$(called):$(out)" '0:no:after' 'no usable transport: preserve command behavior'
  has "$(err)" 'cap unverified' 'no usable transport: report an unconfirmed cap'
done
printf '8589934592\n' >"$ROOT/init.scope/memory.max"
noop "no move: init.scope already has a finite memory.max" "$LIMIT4G"
rm "$ROOT/init.scope/memory.max"
src bash : 'echo after' "$LIMIT4G"
is_eq "$(called)" yes "re-scope: an unreadable init.scope memory.max does not block the move"
for cg in /system.slice/cron.service "$USER_SVC/app.slice/foo.scope" /x/claude-code-bash/sub /x/claude-code-bash-2; do
  fresh "$cg"
  noop "no move: a shell in $cg is left alone" "$LIMIT4G"
done
fresh /init.scope
printf '1:name=systemd:/init.scope\n0::/init.scope\n' >"$PROC.init"
noop "no move: a hybrid cgroup hierarchy" "$LIMIT4G"
printf '12:memory:/init.scope\n' >"$PROC.init"
noop "no move: a cgroup v1 line" "$LIMIT4G"
: >"$PROC.init"
noop "no move: an empty cgroup file" "$LIMIT4G"
fresh /init.scope
rm "$ROOT/cgroup.controllers"
noop "no move: no unified hierarchy at the cgroup root" "$LIMIT4G"
fresh /init.scope
src dash : 'echo after' "$LIMIT4G"
is_eq "$RC:$(called):$(out):$(err)" "0:no:after:" "no move: a non-bash shell skips the prelude"

fresh /init.scope
src bash : 'echo after' CLAUDE_CODE_TOOL_MEMORY_LIMIT=lots
is_eq "$(called):$(out)" "no:after" "no move: a malformed CLAUDE_CODE_TOOL_MEMORY_LIMIT"
is_eq "$(wc -l <"$ERR" | tr -d ' ')" 1 "a malformed CLAUDE_CODE_TOOL_MEMORY_LIMIT prints one stderr line"
has "$(err)" "CLAUDE_CODE_TOOL_MEMORY_LIMIT is not a size" "the line names the malformed variable"

# -- /non-systemd: where WSL has put terminal shells since 2026-11-20 -----------------------
# fresh_ns: the shell in an unbounded /non-systemd, as on a WSL kernel 6.18 boot.
fresh_ns() {
  fresh /non-systemd
  mkdir -p "$ROOT/non-systemd"
  printf 'max\n' >"$ROOT/non-systemd/memory.max"
}
fresh_ns
src bash : 'echo "$$"' "$LIMIT4G"
is_eq "$RC:$(err)" "0:" "non-systemd: the command runs and nothing reaches stderr"
is_eq "$(props)" \
  "fail|8|PIDs|au|1|$(out)|MemoryMax|t|4294967296|TasksMax|t|18446744073709551615|CollectMode|s|inactive-or-failed|OOMPolicy|s|continue|Description|s|hov-stack capped tool command|Slice|s|hovtools.slice|MemorySwapMax|t|4294967296|0" \
  "non-systemd: the same capped scope as /init.scope"
printf '8589934592\n' >"$ROOT/non-systemd/memory.max"
noop "no move: /non-systemd already has a finite memory.max" "$LIMIT4G"
fresh_ns
noop "no move: /non-systemd with HOV_STACK_TOOL_RESCOPE=off" "$LIMIT4G" HOV_STACK_TOOL_RESCOPE=off
noop "no move: /non-systemd without a limit"

# -- any other top-level cgroup: a configured cap that cannot apply is said once per boot -----
rm -f "$RT"/hov-stack-uncapped-cgroup*
fresh /wsl-shells
src bash : 'echo after' "$LIMIT4G"
is_eq "$RC:$(called):$(out)" "0:no:after" "unknown top-level cgroup: no move, the command runs"
is_eq "$(wc -l <"$ERR" | tr -d ' ')" 1 "unknown top-level cgroup: one stderr line"
has "$(err)" "cgroup /wsl-shells is not one this env file moves" "unknown top-level cgroup: the line names the cgroup"
src bash : 'echo after' "$LIMIT4G"
is_eq "$RC:$(out):$(err)" "0:after:" "unknown top-level cgroup: said once per boot, not on every command"
rm -f "$RT"/hov-stack-uncapped-cgroup*
src bash 'set -euo pipefail -o noclobber' 'echo after' "$LIMIT4G"
is_eq "$RC:$(out)" "0:after" "unknown top-level cgroup: set -euo pipefail and noclobber still reach the command"
has "$(err)" "without the CLAUDE_CODE_TOOL_MEMORY_LIMIT cap" "unknown top-level cgroup: the notice survives noclobber"
rm -f "$RT"/hov-stack-uncapped-cgroup*
noop "unknown top-level cgroup: silent without a limit"
noop "unknown top-level cgroup: silent with an off limit" CLAUDE_CODE_TOOL_MEMORY_LIMIT=off
noop "unknown top-level cgroup: silent with a malformed limit" CLAUDE_CODE_TOOL_MEMORY_LIMIT=lots
noop "unknown top-level cgroup: silent with HOV_STACK_TOOL_RESCOPE=off" "$LIMIT4G" HOV_STACK_TOOL_RESCOPE=off
for cg in / /docker.slice /user.slice; do
  fresh "$cg"
  noop "silent: a shell in $cg is left alone" "$LIMIT4G"
done
rm -f "$RT"/hov-stack-uncapped-cgroup*

# -- the native claude-code-bash pool: its swap bound ---------------------------------------
pool 4294967296 max
src bash : 'echo after'
is_eq "$(swapmax):$(out):$(err)" "4294967296:after:" "pool: the swap bound defaults to the pool's RAM cap, silently"
pool 4294967296 4294967296
touch -d @946684800 "$POOL/memory.swap.max"
src bash : 'echo after'
is_eq "$(stat -c %Y "$POOL/memory.swap.max")" 946684800 "pool: an unchanged bound is not rewritten"
pool 4294967296 max
src bash : 'echo after' HOV_STACK_TOOL_SWAP_LIMIT=1G
is_eq "$(swapmax)" 1073741824 "pool: HOV_STACK_TOOL_SWAP_LIMIT sets the bound"
pool 4294967296 777
src bash : 'echo after' HOV_STACK_TOOL_SWAP_LIMIT=off
is_eq "$(swapmax):$(err)" "777:" "pool: an off word leaves the existing bound"
pool 4294967296 max
src bash : 'echo after' HOV_STACK_TOOL_SWAP_LIMIT=lots
is_eq "$(swapmax)" 4294967296 "pool: a malformed swap limit keeps the default"
has "$(err)" "HOV_STACK_TOOL_SWAP_LIMIT is not a size" "pool: a malformed swap limit is reported"
pool max 777
src bash : 'echo after'
is_eq "$(swapmax):$(err)" "777:" "pool: an uncapped pool is left alone"
pool 4294967296 max
src bash 'set -o noclobber' 'echo after'
is_eq "$(swapmax):$(out)" "4294967296:after" "pool: noclobber does not stop the write"
pool 4294967296 max
src bash 'set -euo pipefail' 'echo after' HOV_STACK_TOOL_RESCOPE=off CLAUDE_CODE_TOOL_MEMORY_LIMIT=off
is_eq "$(swapmax):$(out)" "4294967296:after" "pool: the bound does not depend on the move switches, and set -e still reaches the command"
if [ "$(id -u)" -ne 0 ]; then
  pool 4294967296 777
  chmod 444 "$POOL/memory.swap.max"
  src bash : 'echo after'
  is_eq "$(swapmax):$(out):$(err)" "777:after:" "pool: a read-only swap bound is left alone, silently"
else
  skip "pool: the read-only case needs a non-root user"
fi

# Which process goes first when the host runs short of memory.
# rank START SHELL PRE: the rank a command and its child get when the shell started at START.
rank() {
  fresh /docker.slice
  src "$2" "echo $1 >/proc/self/oom_score_adj; $3" 'read -r r </proc/self/oom_score_adj; echo "$r $(cat /proc/self/oom_score_adj)"'
  echo "$RC:$(out):$(err)"
}
if [ ! -w /proc/self/oom_score_adj ]; then
  skip "rank: no /proc/self/oom_score_adj here"
elif ! (echo 0 >/proc/self/oom_score_adj) 2>/dev/null; then
  skip "rank: this shell may not lower its rank to 0, so a fresh session cannot be imitated"
else
  is_eq "$(rank 0 bash :)" "0:300 300:" "rank: a command and what it starts go before services, silently"
  is_eq "$(rank 200 bash :)" "0:300 300:" "rank: a session started by a user service is raised too"
  is_eq "$(rank 300 bash :)" "0:300 300:" "rank: a nested session keeps 300"
  is_eq "$(rank 700 bash :)" "0:700 700:" "rank: a higher rank is never lowered"
  is_eq "$(rank 1000 bash :)" "0:1000 1000:" "rank: the top rank is never lowered"
  is_eq "$(rank 0 bash 'set -euo pipefail; set -o noclobber')" "0:300 300:" "rank: strict shells and noclobber do not stop it"
  is_eq "$(rank 0 sh :)" "0:300 300:" "rank: it does not need bash"
  src bash : 'echo 0 >/proc/self/oom_score_adj; cat /proc/self/oom_score_adj'
  is_eq "$(out):$(err)" "0:" "rank: a command can put its own rank back"
fi

# -- size grammar: what HOV_STACK_TOOL_SWAP_LIMIT accepts ------------------------------------
# Each row is value|the swap bound the pool ends with, plus ":warn" for a malformed value, which
# is reported and keeps the default (the 4 GiB RAM cap). An off word writes no bound.
while IFS='|' read -r v want; do
  v=${v//\\t/$'\t'}
  pool 4294967296 max
  src bash : : "HOV_STACK_TOOL_SWAP_LIMIT=$v"
  got="$(swapmax):"
  [ -s "$ERR" ] && got="${got}warn"
  is_eq "$got" "$want" "size grammar: '$v'"
done <<'EOF'
|4294967296:
|4294967296:
4G|4294967296:
4g|4294967296:
4GB|4294967296:
4gib|4294967296:
4GiB|4294967296:
4 G|4294967296:
4 GB|4294967296:
 2g|2147483648:
\t1G\t|1073741824:
512M|536870912:
512MiB|536870912:
1.5G|1610612736:
1.05G|1127428915:
1.08G|1159641169:
2.009M|2106589:
0.09k|92:
0.5k|512:
1k|1024:
1K|1024:
1024|1024:
1|1:
4b|4:
4ib|4:
4 kib|4096:
08G|8589934592:
1.000001T|1099512727287:
999999T|1099510528264372224:
0|max:
off|max:
OFF|max:
None|max:
false|max:
No|max:
00|4294967296:warn
0.0001|4294967296:warn
lots|4294967296:warn
4X|4294967296:warn
-1|4294967296:warn
4.G|4294967296:warn
.5G|4294967296:warn
1..2G|4294967296:warn
4i|4294967296:warn
4gi|4294967296:warn
4bb|4294967296:warn
4 k ib|4294967296:warn
b|4294967296:warn
1e3|4294967296:warn
0x10|4294967296:warn
EOF
# Two documented limits of shell arithmetic: more than six decimals, and a value past 2^63
# bytes. Both warn and keep the default.
for v in 1.1234567G 99999999T; do
  pool 4294967296 max
  src bash : : "HOV_STACK_TOOL_SWAP_LIMIT=$v"
  is_eq "$(swapmax)" 4294967296 "documented limit: '$v' keeps the default"
  has "$(err)" "not a size" "documented limit: '$v' is reported"
done

# -- live: a real move out of /init.scope ---------------------------------------------------
LIVE_RT=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
case $LIVE_RT in /*) ;; *) LIVE_RT=/run/user/$(id -u) ;; esac
live_cg=$(bash -c 'read -r l </proc/self/cgroup; printf %s "$l"')
swap_free_kb=$(awk '$1 == "SwapFree:" { print $2 }' /proc/meminfo)
# live_env CMD [NAME=value...]: CMD in a clean bash that sourced the real claude-env.sh.
live_env() {
  local cmd=$1
  shift
  env -i HOME="$TMP/home" PATH=/usr/bin:/bin XDG_RUNTIME_DIR="$LIVE_RT" "$@" \
    timeout 120 bash -c '. "$1"; eval "$2"' _ "$ENVFILE" "$cmd"
}
ALLOC='python3 -c "b = bytearray(b\"\\x01\") * (200 << 20)"'
if [ "$live_cg" != 0::/init.scope ] && [ "$live_cg" != 0::/non-systemd ]; then
  skip "live re-scope: this shell is in ${live_cg#0::}, not /init.scope or /non-systemd"
elif [ "$(cat "/sys/fs/cgroup${live_cg#0::}/memory.max" 2>/dev/null)" != max ]; then
  skip "live re-scope: ${live_cg#0::} already has a memory cap"
elif [ ! -S "$LIVE_RT/bus" ] || ! command -v busctl >/dev/null 2>&1; then
  skip "live re-scope: no user bus or no busctl"
else
  report='read -r cg </proc/self/cgroup; d=/sys/fs/cgroup${cg#0::}; printf "%s %s %s %s\n" "${cg##*/}" "$(cat "$d/memory.max")" "$(cat "$d/memory.swap.max")" "$(cat "$d/pids.max")"'
  got=$(live_env "$report" CLAUDE_CODE_TOOL_MEMORY_LIMIT=64M 2>"$ERR")
  case $got in
    "hov-tool-"*".scope 67108864 67108864 max") ok ;;
    *) bad "live re-scope: the shell moved into a 64M scope with swap bounded at 64M (got '$got')" ;;
  esac
  is_eq "$(err)" "" "live re-scope: silent"
  # With the processor controller on here, every scope gets an equal share and `nice` is ignored.
  got=$(live_env 'read -r cg </proc/self/cgroup; cg=${cg#0::}; cg=${cg%/*}; echo "${cg##*/}: $(cat "/sys/fs/cgroup$cg/cgroup.subtree_control")"' \
    CLAUDE_CODE_TOOL_MEMORY_LIMIT=64M 2>/dev/null)
  case $got in
    *cpu*) bad "live re-scope: nice works between commands (got '$got')" ;;
    "hovtools.slice: "*memory*) ok ;;
    *) bad "live re-scope: the scope is in hovtools.slice (got '$got')" ;;
  esac
  got=$(live_env "$ALLOC; echo \"rc=\$?\"; read -r cg </proc/self/cgroup; grep -F oom_kill \"/sys/fs/cgroup\${cg#0::}/memory.events\"" \
    CLAUDE_CODE_TOOL_MEMORY_LIMIT=64M 2>/dev/null)
  has "$got" "rc=137" "live re-scope: 200M under a 64M cap and 64M of swap is killed"
  case $got in
    *"oom_kill 0"* | "") bad "live re-scope: the kill is the scope's own OOM kill (got '$got')" ;;
    *oom_kill*) ok ;;
  esac
  if [ "${swap_free_kb:-0}" -ge 1048576 ]; then
    got=$(live_env "$ALLOC; echo \"rc=\$?\"" CLAUDE_CODE_TOOL_MEMORY_LIMIT=64M HOV_STACK_TOOL_SWAP_LIMIT=off 2>/dev/null)
    is_eq "$got" "rc=0" "live re-scope control: with no swap bound the same allocation swaps and survives"
  else
    skip "live re-scope control: under 1 GiB of free swap"
  fi
fi

# -- live: the native pool's swap bound -----------------------------------------------------
cat >"$TMP/pool-run.sh" <<'EOF'
#!/bin/bash
# Inside a Delegate=yes service: build a claude-code-bash pool as Claude Code does, enter it as
# its MCP spawn path does, and source the env file there.
envfile=$1 swap=$2
read -r cg </proc/self/cgroup
d=/sys/fs/cgroup${cg#0::}
mkdir "$d/leader" && echo $$ >"$d/leader/cgroup.procs" || exit 3
echo +memory >"$d/cgroup.subtree_control" || exit 3
mkdir "$d/claude-code-bash" && echo 67108864 >"$d/claude-code-bash/memory.max" || exit 3
exec /bin/sh -c '{ echo 0 > "$0"/cgroup.procs; } 2>/dev/null; exec "$@"' "$d/claude-code-bash" \
  env -i HOME=/nonexistent PATH=/usr/bin:/bin HOV_STACK_TOOL_SWAP_LIMIT="$swap" bash -c '
    . "$1"
    read -r cg </proc/self/cgroup
    d=/sys/fs/cgroup${cg#0::}
    printf "%s swap.max=%s\n" "${cg##*/}" "$(cat "$d/memory.swap.max")"
    python3 -c "b = bytearray(b\"\\x01\") * (200 << 20)"
    printf "rc=%s\n" "$?"
    printf "swap.peak=%s\n" "$(cat "$d/memory.swap.peak" 2>/dev/null || echo none)"
  ' _ "$envfile"
EOF
user_run() {
  XDG_RUNTIME_DIR="$LIVE_RT" DBUS_SESSION_BUS_ADDRESS="unix:path=$LIVE_RT/bus" \
    timeout 120 systemd-run --user --pipe --wait --quiet -p Delegate=yes "$@"
}
deleg=
if command -v systemd-run >/dev/null 2>&1 && [ -S "$LIVE_RT/bus" ]; then
  deleg=$(user_run /bin/bash -c 'read -r cg </proc/self/cgroup; cat "/sys/fs/cgroup${cg#0::}/cgroup.controllers"' 2>/dev/null </dev/null)
fi
case " $deleg " in
  *" memory "*)
    got=$(user_run /bin/bash "$TMP/pool-run.sh" "$ENVFILE" "" 2>&1 </dev/null)
    has "$got" "claude-code-bash swap.max=67108864" "live pool: the env file bounds the pool's swap at its RAM cap"
    has "$got" "rc=137" "live pool: 200M in a 64M pool with that bound is killed"
    peak=$(printf '%s\n' "$got" | sed -n 's/^swap\.peak=//p')
    case $peak in
      '' | none) skip "live pool: memory.swap.peak is not available" ;;
      *) if [ "$peak" -le 67108864 ]; then ok; else bad "live pool: swap stayed under the bound (peak $peak)"; fi ;;
    esac
    if [ "${swap_free_kb:-0}" -ge 1048576 ]; then
      got=$(user_run /bin/bash "$TMP/pool-run.sh" "$ENVFILE" off 2>&1 </dev/null)
      has "$got" "claude-code-bash swap.max=max" "live pool control: an off word leaves the pool's swap unbounded"
      has "$got" "rc=0" "live pool control: the same allocation swaps and survives"
    else
      skip "live pool control: under 1 GiB of free swap"
    fi
    ;;
  *) skip "live pool: no user manager that delegates the memory controller" ;;
esac

bash "$REPO/tests/claude-env-peer-scope-live.sh" || bad 'live manager peer fallback'

# gh does not see an agent (its tip about `gh event listen`), and keeps its arguments and status.
printf '#!/bin/bash\necho "${AI_AGENT-}${CLAUDECODE-}|$#|$2"; exit 7\n' >"$TMP/bin/gh" && chmod +x "$TMP/bin/gh"
said=$(HOV_STACK_TOOL_RESCOPE=off AI_AGENT=a CLAUDECODE=1 PATH="$TMP/bin:$PATH" HOME="$TMP/home" bash -c '. "$1"; gh pr "a b"; echo "$?|$CLAUDECODE"' _ "$ENVFILE" 2>&1)
is_eq "$said" $'|2|a b\n7|1' "gh runs without the agent's marks, and only gh"
said=$(HOV_STACK_TOOL_RESCOPE=off PATH="$TMP/bin:$PATH" HOME="$TMP/home" bash -O expand_aliases -c 'alias gh="echo mine"
. "$1"
eval "gh x"; unalias gh; rm "$2"; PATH=${2%/gh}; . "$1"; command -v gh || echo none' _ "$ENVFILE" "$TMP/bin/gh" 2>&1)
is_eq "$said" $'mine x\nnone' "an alias of gh is left alone, and a missing gh stays missing"

if [ "$fail" -eq 0 ]; then
  echo "ok — claude-env tool scope: $pass/$((pass + fail)) assertions passed, $skipped skipped"
else
  echo "FAIL — claude-env tool scope: $fail of $((pass + fail)) assertions failed, $skipped skipped" >&2
  exit 1
fi
