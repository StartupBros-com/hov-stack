# Sourced by Claude Code before each Bash tool call via CLAUDE_ENV_FILE.
# Claude's shell snapshot installs grep()/find() function shims even when the
# system tools exist. Prefer the real PATH commands; notably, this avoids the
# embedded ugrep bounded-repeat OOM tracked upstream.
unset -f grep find 2>/dev/null || true

# When these two say that an agent is calling, gh (2.105 and later) adds an eight-line tip about
# `gh event listen` to every read of a pull request, and has no setting against it
# (cli/cli#15113). On 2026-12-25 half a day of chats held 750 of them. Delete this once it has.
# Only over the program itself: not when gh is missing, nor over an alias or a function.
case $(command -v gh 2>/dev/null) in
  /*) eval 'gh() { env -u AI_AGENT -u CLAUDECODE gh "$@"; }' ;; # eval: an alias would not parse here
esac

# Go makes every module cache it fills read-only (0555 dirs), and Claude Code's
# session delete is a plain recursive rm that can't empty one: an agent that
# pointed GOMODCACHE into $CLAUDE_JOB_DIR/tmp left that job undeletable
# ("couldn't remove the session's state directory (EACCES ...)", 2026-10-30).
# Keep new caches writable; a GOFLAGS a command sets itself still wins.
case " ${GOFLAGS-} " in
  *" -modcacherw "*) ;;
  *) export GOFLAGS="${GOFLAGS:+$GOFLAGS }-modcacherw" ;;
esac
# design-rails' `decide.mjs --open` tries this opener before its platform launchers
# (harness/deliverable-locations.md); a value already set wins.
export DESIGN_RAILS_OPENER="${DESIGN_RAILS_OPENER:-open-deliverable}"
# The private overlay's env file (restructure plan U16): this machine's own variables, kept
# out of the checkout. Its NAME=value lines are exported to every Bash call; the overlay
# directory is HOV_STACK_OVERLAY, else $XDG_CONFIG_HOME/hov-stack, else ~/.config/hov-stack.
# Only an absolute path counts, as in ./setup: a relative one would name a different file in
# each directory a Bash call runs in.
_hov_stack_env=${XDG_CONFIG_HOME:-}
case $_hov_stack_env in /*) ;; *) _hov_stack_env=$HOME/.config ;; esac
_hov_stack_env=${HOV_STACK_OVERLAY:-$_hov_stack_env/hov-stack}/env
case $_hov_stack_env in
  /*)
    if [ -f "$_hov_stack_env" ]; then
      # shellcheck source=/dev/null
      case $- in
        *a*) . "$_hov_stack_env" ;;
        *) set -a; . "$_hov_stack_env"; set +a ;;
      esac
    fi
    ;;
esac
unset _hov_stack_env

# Per-command memory scope (harness/wsl-memory-bounds.md, "Agent tool commands"). Claude Code's
# native cap (CLAUDE_CODE_TOOL_MEMORY_LIMIT) misses a session that starts outside systemd's tree,
# as every WSL terminal does: in /init.scope, or in /non-systemd where WSL has put those shells
# since 2026-11-20. Its pool would sit at the cgroup root, which a user cannot create, so each
# command runs uncapped. Where the pool does exist it bounds RAM only: on 2026-11-09 the kernel's OOM
# report showed one at its 4 GiB cap with 68 GiB in swap, nearly all one process, while a service on
# the same host stalled 14-21 s.
# This file runs inline in the very shell that then runs the command, so:
#   - in /init.scope or /non-systemd, with CLAUDE_CODE_TOOL_MEMORY_LIMIT set to a size, the shell
#     asks the user manager to move it into its own transient scope with that MemoryMax plus a
#     swap bound;
#   - in the native pool (a cgroup named claude-code-bash), it writes the pool's swap bound;
#   - in any other top-level cgroup that is not a slice, it says once per boot that commands there
#     run uncapped, so the next place WSL puts shells is not missed for days as /non-systemd was.
# The swap bound defaults to the RAM cap; HOV_STACK_TOOL_SWAP_LIMIT overrides it (same size syntax,
# 0/false/no/off/none for no bound). HOV_STACK_TOOL_RESCOPE=off skips the move and that notice.
# It fails open: any missing piece leaves the command where it was, it never prints to stdout,
# and a failed move prints one stderr line. Background processes a command leaves behind stay in
# that command's scope, under its cap. Bash only; other shells skip it.
_hov_tool_size() {
  # Parses $1 into _ht_bytes (the caller's local). 0 = a size, 1 = an off word, 2 = malformed.
  # The grammar matches CLAUDE_CODE_TOOL_MEMORY_LIMIT's; fractions keep up to six decimals.
  local _hs_v=$1 _hs_s='' _hs_e=0 _hs_w='' _hs_f='' _hs_fv='' _hs_scale=1
  _hs_v=${_hs_v#"${_hs_v%%[![:space:]]*}"}
  _hs_v=${_hs_v%"${_hs_v##*[![:space:]]}"}
  case $_hs_v in
    0 | [fF][aA][lL][sS][eE] | [nN][oO] | [oO][fF][fF] | [nN][oO][nN][eE]) return 1 ;;
  esac
  _hs_s=$_hs_v
  case $_hs_s in
    *[bB])
      _hs_s=${_hs_s%?}
      case $_hs_s in *[iI]) _hs_s=${_hs_s%?} ;; esac
      ;;
  esac
  case $_hs_s in
    *[kK]) _hs_e=1 ;;
    *[mM]) _hs_e=2 ;;
    *[gG]) _hs_e=3 ;;
    *[tT]) _hs_e=4 ;;
  esac
  [ "$_hs_e" -eq 0 ] || _hs_s=${_hs_s%?}
  _hs_s=${_hs_s%"${_hs_s##*[![:space:]]}"}
  case $_hs_s in
    '' | *[!0-9.]* | .* | *. | *.*.*) return 2 ;;
  esac
  _hs_w=${_hs_s%%.*}
  case $_hs_s in *.*) _hs_f=${_hs_s#*.} ;; esac
  _hs_w=${_hs_w#"${_hs_w%%[!0]*}"}
  _hs_fv=${_hs_f#"${_hs_f%%[!0]*}"}
  # Shell arithmetic is 64-bit: keep whole * 1024^e and fraction * 1024^e below 2^63.
  [ "${#_hs_w}" -le $((18 - 3 * _hs_e)) ] && [ "${#_hs_f}" -le 6 ] || return 2
  _hs_scale=$((1 << (10 * _hs_e)))
  _ht_bytes=$(( ${_hs_w:-0} * _hs_scale + ${_hs_fv:-0} * _hs_scale / (10 ** ${#_hs_f}) ))
  [ "$_ht_bytes" -ge 1 ] || return 2
  return 0
}
# cgroup v2 rounds non-page-aligned byte limits down. Most configured limits match verbatim.
_hov_tool_limit_matches() {
  local actual page
  { IFS= read -r actual <"$1"; } 2>/dev/null || return 1
  [ "$actual" != "$2" ] || return 0
  case $actual in '' | *[!0-9]*) return 1 ;; esac
  page=$(getconf PAGESIZE) || return 1
  [ "$actual" = "$(( $2 / page * page ))" ]
}
# Read this shell's cgroup, not a child of a command substitution. 1 means still at origin;
# 2 means we must not move the shell again (unknown placement, or unexpected limits).
_hov_tool_placement() {
  local line dir
  { IFS= read -r line <"$_ht_proc" || [ -n "$line" ]; } 2>/dev/null || return 2
  case $line in
    "0::$_ht_cg") return 1 ;;
    0::/*/"$_ht_unit") dir=$_ht_root${line#0::} ;;
    *) return 2 ;;
  esac
  _hov_tool_limit_matches "$dir/memory.max" "$_ht_mem" || return 2
  [ -z "$_ht_swap" ] || _hov_tool_limit_matches "$dir/memory.swap.max" "$_ht_swap" || return 2
  return 0
}
_hov_tool_scope() {
  [ -n "${BASH_VERSION-}" ] || return 0
  local _ht_root=/sys/fs/cgroup _ht_proc=/proc/self/cgroup _ht_busctl=busctl
  local _ht_line='' _ht_cg='' _ht_n=0 _ht_bytes='' _ht_mem='' _ht_swap='' _ht_raw='' _ht_rc=0
  local _ht_dir='' _ht_cur='' _ht_rt='' _ht_pid='' _ht_unit='' _ht_err='' _ht_t0='' _ht_now='' _ht_i=0
  local _ht_mark=''
  if [ "${HOV_STACK_TOOL_SCOPE_TEST_MODE-}" = 1 ]; then
    _ht_root=${HOV_STACK_TOOL_SCOPE_TEST_CGROUP_ROOT-$_ht_root}
    _ht_proc=${HOV_STACK_TOOL_SCOPE_TEST_PROC_CGROUP-$_ht_proc}
    _ht_busctl=${HOV_STACK_TOOL_SCOPE_TEST_BUSCTL-$_ht_busctl}
  fi
  # Pure cgroup v2 only: one 0:: line, and the unified hierarchy mounted at the root.
  [ -r "$_ht_proc" ] && [ -f "$_ht_root/cgroup.controllers" ] || return 0
  while IFS= read -r _ht_line || [ -n "$_ht_line" ]; do
    _ht_n=$((_ht_n + 1))
    _ht_cg=$_ht_line
  done <"$_ht_proc"
  [ "$_ht_n" -eq 1 ] || return 0
  case $_ht_cg in 0::/*) _ht_cg=${_ht_cg#0::} ;; *) return 0 ;; esac

  case $_ht_cg in
    */claude-code-bash)
      _ht_dir=$_ht_root$_ht_cg
      [ -r "$_ht_dir/memory.max" ] && [ -w "$_ht_dir/memory.swap.max" ] || return 0
      IFS= read -r _ht_mem <"$_ht_dir/memory.max" || :
      case $_ht_mem in '' | *[!0-9]*) return 0 ;; esac
      ;;
    /init.scope | /non-systemd)
      case ${HOV_STACK_TOOL_RESCOPE-} in
        0 | [fF][aA][lL][sS][eE] | [nN][oO] | [oO][fF][fF] | [nN][oO][nN][eE]) return 0 ;;
      esac
      _ht_raw=${CLAUDE_CODE_TOOL_MEMORY_LIMIT-}
      case $_ht_raw in *[![:space:]]*) ;; *) return 0 ;; esac
      _hov_tool_size "$_ht_raw"
      _ht_rc=$?
      [ "$_ht_rc" -ne 1 ] || return 0
      if [ "$_ht_rc" -ne 0 ]; then
        echo "hov-stack: CLAUDE_CODE_TOOL_MEMORY_LIMIT is not a size this env file reads; this command runs without a memory scope" >&2
        return 0
      fi
      _ht_mem=$_ht_bytes
      # Nothing above may already bound it.
      if [ -r "$_ht_root$_ht_cg/memory.max" ]; then
        IFS= read -r _ht_cur <"$_ht_root$_ht_cg/memory.max" || :
        [ "$_ht_cur" = max ] || return 0
      fi
      ;;
    / | /*/* | /*.slice) return 0 ;;
    *)
      # A top-level cgroup this file does not know: where WSL might put shells next. Say once per
      # boot (the marker lives in the runtime directory) that a configured cap does not apply.
      case ${HOV_STACK_TOOL_RESCOPE-} in
        0 | [fF][aA][lL][sS][eE] | [nN][oO] | [oO][fF][fF] | [nN][oO][nN][eE]) return 0 ;;
      esac
      _hov_tool_size "${CLAUDE_CODE_TOOL_MEMORY_LIMIT-}" || return 0
      _ht_rt=${XDG_RUNTIME_DIR-}
      case $_ht_rt in /*) ;; *) _ht_rt=/run/user/$UID ;; esac
      _ht_mark=$_ht_rt/hov-stack-uncapped-cgroup${_ht_cg//\//-}
      [ ! -e "$_ht_mark" ] || return 0
      { : >|"$_ht_mark"; } 2>/dev/null || :
      echo "hov-stack: this shell's cgroup $_ht_cg is not one this env file moves into a capped scope, so commands here run without the CLAUDE_CODE_TOOL_MEMORY_LIMIT cap (said once per boot; see harness/wsl-memory-bounds.md, \"Agent tool commands\")" >&2
      return 0
      ;;
  esac

  _ht_swap=$_ht_mem
  _ht_raw=${HOV_STACK_TOOL_SWAP_LIMIT-}
  case $_ht_raw in
    *[![:space:]]*)
      _hov_tool_size "$_ht_raw"
      _ht_rc=$?
      if [ "$_ht_rc" -eq 0 ]; then
        _ht_swap=$_ht_bytes
      elif [ "$_ht_rc" -eq 1 ]; then
        _ht_swap=
      else
        echo "hov-stack: HOV_STACK_TOOL_SWAP_LIMIT is not a size; the swap bound stays at the RAM cap" >&2
      fi
      ;;
  esac

  if [ -n "$_ht_dir" ]; then
    # The pool is shared by every session using it: the last value written wins, and an off
    # word leaves whatever bound is there.
    [ -n "$_ht_swap" ] || return 0
    IFS= read -r _ht_cur <"$_ht_dir/memory.swap.max" || :
    [ "$_ht_cur" = "$_ht_swap" ] || { printf '%s\n' "$_ht_swap" >|"$_ht_dir/memory.swap.max"; } 2>/dev/null || :
    return 0
  fi

  _ht_rt=${XDG_RUNTIME_DIR-}
  case $_ht_rt in /*) ;; *) _ht_rt=/run/user/$UID ;; esac
  local _ht_peer=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/scripts/tool-scope-peer.py _ht_try_peer=1 _ht_wait=0 _ht_peer_err=''
  _ht_pid=${BASHPID:-$$}
  _ht_unit=hov-tool-$_ht_pid-$RANDOM$RANDOM.scope
  # A slice of their own, or `nice` does nothing: in app.slice each scope gets an equal share
  # of the processor whatever the niceness inside it (harness/wsl-memory-bounds.md).
  set -- MemoryMax t "$_ht_mem" TasksMax t 18446744073709551615 \
    CollectMode s inactive-or-failed OOMPolicy s continue \
    Description s "hov-stack capped tool command" Slice s hovtools.slice
  _ht_n=7
  if [ -n "$_ht_swap" ]; then
    set -- "$@" MemorySwapMax t "$_ht_swap"
    _ht_n=8
  fi
  # Split the startup budget: up to 1 s per transport (including connect), then one 250 ms
  # placement check. A late first request and its retry always use the same name and fail mode.
  _ht_err='no session bus socket or busctl'
  if [ -S "$_ht_rt/bus" ] && command -v "$_ht_busctl" >/dev/null 2>&1; then
    _ht_err=$(LC_ALL=C DBUS_SESSION_BUS_ADDRESS="unix:path=$_ht_rt/bus" XDG_RUNTIME_DIR="$_ht_rt" \
      timeout -k 0.1 1 "$_ht_busctl" --user --timeout=1 call org.freedesktop.systemd1 /org/freedesktop/systemd1 \
      org.freedesktop.systemd1.Manager StartTransientUnit 'ssa(sv)a(sa(sv))' "$_ht_unit" fail \
      "$_ht_n" PIDs au 1 "$_ht_pid" "$@" 0 2>&1 >/dev/null)
    _ht_rc=$?
    _ht_wait=1
    _ht_err=${_ht_err%%$'\n'*}
    if [ "$_ht_rc" = 0 ]; then _ht_err='move not confirmed'; else _ht_err="busctl: ${_ht_err:-exit $_ht_rc}"; fi
    # Retry transport loss only, never a refusal from the manager or the bus policy.
    case $_ht_rc:$_ht_err in
      124:* | *': Connection refused' | *': Connection reset by peer' | *': Transport endpoint is not connected' | \
      *': Connection timed out' | *': The name org.freedesktop.systemd1 was not provided by any .service files' | \
      *'Failed to connect to bus: No such file or directory') ;;
      *) _ht_try_peer=0 ;;
    esac
  fi
  if [ "$_ht_try_peer" = 1 ] && [ -S "$_ht_rt/systemd/private" ]; then
    _hov_tool_placement && return 0
    if [ "$?" = 1 ]; then
      case $_ht_peer in /*)
        if [ -r "$_ht_peer" ]; then
          _ht_wait=1
          _ht_err='peer move not confirmed'
          _ht_peer_err=$(timeout -k 0.1 1 /usr/bin/python3 -I "$_ht_peer" "$_ht_rt/systemd/private" \
            "$_ht_unit" "$_ht_pid" "$@" 2>&1 >/dev/null) || _ht_err="peer: ${_ht_peer_err%%$'\n'*} (exit $?)"
        fi ;;
      esac
    fi
  fi
  # Even an error can mean the reply was lost after the move was queued.
  _ht_t0=${EPOCHREALTIME-}
  _ht_t0=${_ht_t0//[.,]/}
  while :; do
    _hov_tool_placement && return 0
    [ "$?" = 1 ] && [ "$_ht_wait" = 1 ] || break
    _ht_i=$((_ht_i + 1))
    [ "$_ht_i" -le 25 ] || break
    if [ -n "$_ht_t0" ]; then
      _ht_now=${EPOCHREALTIME//[.,]/}
      [ $((_ht_now - _ht_t0)) -lt 250000 ] || break
    fi
    sleep 0.01
  done
  echo "hov-stack: memory cap unverified for $_ht_unit (${_ht_err:-placement not confirmed}); continuing without a confirmed cap" >&2
  return 0
}
_hov_tool_scope || :
unset -f _hov_tool_scope _hov_tool_size _hov_tool_limit_matches _hov_tool_placement

# When the host runs short of memory, agent commands go first and the biggest of them goes
# before the rest (harness/wsl-memory-bounds.md, "Which process goes first"). Everything the
# command starts inherits this, a server left running too. A command that must outlast its
# peers can write a lower rank back: 0, or 100 in a session that a user service started.
_hov_oom=
{ read -r _hov_oom </proc/self/oom_score_adj; } 2>/dev/null || :
case $_hov_oom in
  '' | *[!0-9]* | [3-9][0-9][0-9] | 1000) ;;
  *) { echo 300 >|/proc/self/oom_score_adj; } 2>/dev/null || : ;;
esac
unset _hov_oom

# Account stand-ins (harness/multi-account-standins.md): gws, gcloud and aws in a
# tool shell name the other signed-in accounts. HOV_ACCOUNT_STANDINS=off skips them.
if [ -n "${BASH_VERSION-}" ] && [ -n "${CLAUDE_CODE_SESSION_ID-}" ] &&
    [ "${HOV_ACCOUNT_STANDINS-}" != off ]; then
  case ${CLAUDE_CONFIG_DIR:-$HOME/.claude}/bin/accounts in
    *:*) ;;
    /*)
      if [ -x "${CLAUDE_CONFIG_DIR:-$HOME/.claude}/bin/accounts/account-standin" ]; then
        case :${PATH-}: in
          *":${CLAUDE_CONFIG_DIR:-$HOME/.claude}/bin/accounts:"*) ;;
          *) export PATH="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/bin/accounts${PATH:+:$PATH}" ;;
        esac
      fi
      ;;
  esac
fi

# hov-guard's rm stand-in (tools/hov-guard/README.md, "The rm and git stand-ins"). Off unless
# HOV_GUARD_RM=on, which the overlay's env file above can set for every tool shell. On,
# rm in a tool shell and in every script that shell starts refuses a recursive removal
# of the home folder, a Git checkout, a linked worktree or a folder that holds them.
# scripts/install-hov-guard-rm.sh puts the stand-in in the folder named here.
if [ -n "${BASH_VERSION-}" ] && [ -n "${CLAUDE_CODE_SESSION_ID-}" ] &&
    [ "${HOV_GUARD_RM-}" = on ]; then
  _hov_guard_rm=${HOV_GUARD_RM_DIR:-$HOME/.local/lib/hov-guard/bin}
  _hov_guard_rm=${_hov_guard_rm%/}
  case $_hov_guard_rm in
    *:*) ;;
    /*)
      if [ -x "$_hov_guard_rm/rm" ]; then
        # Claude Code puts an rm wrapper of its own in front of this PATH afterwards. It
        # runs the first rm behind the LAST entry that holds it, so one inherited from
        # the session that started this one would send rm straight past the stand-in.
        case :${PATH-}: in
          */.claude/rm-guard/*|*:"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/rm-guard/"*)
            _hov_guard_left=$PATH:
            _hov_guard_path=
            while [ -n "$_hov_guard_left" ]; do
              case ${_hov_guard_left%%:*} in
                */.claude/rm-guard/*|"${CLAUDE_CONFIG_DIR:-$HOME/.claude}/rm-guard/"*) ;;
                *) _hov_guard_path=$_hov_guard_path:${_hov_guard_left%%:*} ;;
              esac
              _hov_guard_left=${_hov_guard_left#*:}
            done
            export PATH="${_hov_guard_path#:}"
            unset _hov_guard_left _hov_guard_path
            ;;
        esac
        # In place means first on PATH: behind the real rm it does nothing. Any later
        # copy of the folder is dropped and the folder goes to the front.
        case ${PATH-} in
          "$_hov_guard_rm"|"$_hov_guard_rm":*) ;;
          *)
            _hov_guard_path=:${PATH-}:
            _hov_guard_path=${_hov_guard_path//":$_hov_guard_rm:"/:}
            _hov_guard_path=${_hov_guard_path#:}
            _hov_guard_path=${_hov_guard_path%:}
            export PATH="$_hov_guard_rm${_hov_guard_path:+:$_hov_guard_path}"
            unset _hov_guard_path
            ;;
        esac
      fi
      ;;
  esac
  unset _hov_guard_rm
fi

# `set -e` in a tool command. Claude Code runs a command as `... && eval '<command>' && pwd ...`,
# and bash ignores errexit everywhere inside such a list, so `set -euo pipefail; false; echo x`
# prints x and reports success (anthropics/claude-code#90611, seen on 2.1.358). This file runs in
# the same shell just before it. When the command asks for errexit, the lines below run the rest
# of that list themselves with the command outside it: a failed step then ends the command with
# its own exit code, and one stderr line names the step. The command's text is unchanged, and
# guards and permission rules read the tool call, never this. A command without `set -e`, or a
# list of another shape, runs exactly as before. HOV_STACK_ERREXIT=off skips it. Delete this once
# the issue is fixed.
# _hov_e_ran stays set, so a command that sources this file is not run a second time.
if [ -n "${BASH_VERSION-}" ] && [ -n "${BASH_EXECUTION_STRING-}" ] &&
    [ -z "${_hov_e_ran-}" ] && [ "${HOV_STACK_ERREXIT-}" != off ]; then
  # Splits Claude Code's line into what runs before the command, the command, and the file that
  # takes the working directory. False when the command does not ask or the line looks different.
  # In the C locale, because `.` does not match a byte that is not valid UTF-8. A regex finds the
  # mark because `${BASH_EXECUTION_STRING#*mark}` took 85 ms on every call. Patterns sit in variables
  # so that sh and zsh can still parse this file.
  _hov_e_split() {
    local LC_ALL=C tail mark='# hov-stack: last line of'
    mark="$mark claude-env\\.sh(.*)\$"
    local sp=$'([ \t]|\\\\\n)+' end="'[^']* && pwd -P >\\| ([^ ';&|]+)\$"
    local opt="\"?(-[A-Za-z]*e|-[A-Za-z]*o${sp}errexit)"
    local asks=$'(^|[;&|(){ \t\n])\\\\?'"(set(${sp}[-+]?[A-Za-z]+)*${sp}${opt}|shopt(${sp}-[a-z]+)+${sp}errexit)"
    [[ $BASH_EXECUTION_STRING =~ $mark ]] || return 1
    tail=${BASH_REMATCH[1]}
    _hov_e_cmd=${tail#*" && eval '"}
    [ "$_hov_e_cmd" != "$tail" ] && [[ $_hov_e_cmd =~ $asks ]] && [[ $_hov_e_cmd =~ $end ]] || return 1
    _hov_e_cwd=${BASH_REMATCH[1]}
    _hov_e_cmd="eval '${_hov_e_cmd% && pwd -P >| *}"
    _hov_e_before=${tail%%" && eval '"*}
  }
  # Runs on ERR: exit code, failed step, and the exit code of each part when it is a pipeline.
  # Quiet under `set -x`, whose trace already shows the step.
  _hov_e_stop() {
    [[ $- != *x* ]] || return 0
    local rc=$1 step=${2%%$'\n'*} part last=0 what='`%.200s` returned %s'
    # The whole command, not a step of it: it ran to its end and returned non-zero.
    [ "$step" != "${_hov_e_cmd%%$'\n'*}" ] || return 0
    shift 2
    for part; do [ "$part" = 0 ] || last=$part; done
    if [ "$#" -gt 1 ] && [ "$last" = "$rc" ] && [[ :$SHELLOPTS: == *:pipefail:* ]]; then
      what='the pipeline ending in `%.200s` returned %s (its parts:'$(printf ' %s' "$@")')'
    fi
    case $- in *e*) printf "set -e stopped this command: $what\n" "$step" "$rc" >&2 ;; esac
  }
  if _hov_e_split; then
    _hov_e_ran=1
    # A command with an ERR trap of its own: end it on our line, or the trap would run again as
    # each eval below returns the command's exit code.
    case $_hov_e_cmd in
      *trap*' ERR'*) _hov_e_cmd="${_hov_e_cmd%\'*}"$'\n''_hov_e_rc=$?; trap - ERR'"'${_hov_e_cmd##*\'}" ;;
    esac
    eval "$_hov_e_before"
    unset _hov_e_rc
    trap '_hov_e_stop "$?" "$BASH_COMMAND" "${PIPESTATUS[@]}"' ERR
    eval "$_hov_e_cmd"
    { _hov_e_rc=${_hov_e_rc-$?}; set +x; } 2>/dev/null
    trap - ERR
    [ "$_hov_e_rc" -ne 0 ] || pwd -P >| "$_hov_e_cwd"
    exit "$_hov_e_rc"
  fi
  unset _hov_e_cmd
  unset -f _hov_e_split _hov_e_stop
fi
# hov-stack: last line of claude-env.sh
