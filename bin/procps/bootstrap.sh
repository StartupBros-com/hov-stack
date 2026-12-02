# Sourced by claude-env.sh in a noninteractive Bash tool shell.
_hov_procps_stat() {
  local line
  IFS= read -r line <"/proc/$1/stat" || return 1
  # stat's comm field can itself contain spaces and closing parentheses.
  read -ra _hov_procps_fields <<<"${line##*) }"
  [[ ${_hov_procps_fields[19]-} =~ ^[0-9]+$ ]]
}

_hov_procps_activate() {
  local cli=${CLAUDE_PID-} session=${CLAUDE_CODE_SESSION_ID-}
  local pid=$BASHPID cli_start shell_start boot config dir runtime receipt expected prior name parent found
  local -a _hov_procps_fields
  unset HOV_PROCPS_WRAPPER
  [[ $cli =~ ^[1-9][0-9]*$ && $session =~ ^[A-Za-z0-9_-]{1,100}$ &&
     -n ${BASH_EXECUTION_STRING-} && $- != *i* && -x /usr/bin/python3 ]] || return 0
  IFS= read -r boot </proc/sys/kernel/random/boot_id || return 0
  _hov_procps_stat "$pid" || return 0
  shell_start=${_hov_procps_fields[19]}
  parent=${_hov_procps_fields[1]}
  while [[ $parent =~ ^[1-9][0-9]*$ && $parent != 1 && $parent != "$cli" ]]; do
    _hov_procps_stat "$parent" || return 0
    parent=${_hov_procps_fields[1]}
  done
  [[ $parent == "$cli" ]] && _hov_procps_stat "$cli" && [[ ${_hov_procps_fields[0]} != Z ]] || return 0
  cli_start=${_hov_procps_fields[19]}

  config=${CLAUDE_CONFIG_DIR:-$HOME/.claude}
  dir=$config/bin/procps
  [[ $dir == /* && $dir != *:* && -x $dir/launcher ]] || return 0
  for name in pgrep pkill pidwait; do
    [[ -x $dir/$name && $dir/$name -ef $dir/launcher && -x /usr/bin/$name ]] || return 0
  done
  if [[ ${PATH-} != "$dir" && ${PATH-} != "$dir":* ]]; then
    export PATH="$dir${PATH:+:$PATH}"
  fi
  # Leave the launcher reachable if a helper disappears so native fallback
  # can explain why correction is unavailable.
  [[ -r $dir/standin.py && -r $dir/options.json ]] || return 0
  # type -P checks the binaries used by the snapshot's 'command pgrep' and
  # 'command pkill'. Keep the snapshot's pkill function and its refusal.
  found=$(builtin type -P pgrep pkill pidwait) || return 0
  [[ $found == "$dir/pgrep"$'\n'"$dir/pkill"$'\n'"$dir/pidwait" ]] || return 0
  for name in pgrep pkill pidwait; do
    [[ ${BASH_CMDS[$name]:-$dir/$name} == "$dir/$name" ]] || return 0
  done
  [[ -z ${BASH_ALIASES[pgrep]-} && -z ${BASH_ALIASES[pkill]-} && -z ${BASH_ALIASES[pidwait]-} ]] || return 0
  if builtin declare -F pgrep >/dev/null || builtin declare -F pidwait >/dev/null; then
    return 0
  fi

  runtime=${XDG_RUNTIME_DIR:-/run/user/$UID}
  [[ $runtime == /* && -d $runtime && -O $runtime ]] || runtime=$config
  runtime=$runtime/hov-procps
  receipt=$runtime/$session
  expected="v1 $session $cli $cli_start $boot"
  if [[ -d $runtime && -O $runtime && ! -L $runtime && -f $receipt && -O $receipt && ! -L $receipt ]] &&
      ! IFS= read -r -d '' -n 257 prior <"$receipt" && [[ $prior == "$expected"$'\n' ]]; then
    :
  else
    /usr/bin/python3 -IB "$dir/standin.py" --check || return 0
    (
      umask 077
      if [[ ! -d $runtime ]]; then
        /usr/bin/mkdir -- "$runtime" || [[ -d $runtime ]] || exit 1
      fi
      [[ -O $runtime && ! -L $runtime && $(/usr/bin/stat -c %a -- "$runtime") == 700 ]] || exit 1
      local pending
      pending=$(/usr/bin/mktemp -- "$runtime/.receipt.XXXXXXXX") || exit 1
      trap '/usr/bin/unlink -- "$pending"' EXIT
      printf '%s\n' "$expected" >"$pending" &&
        /usr/bin/mv -fT -- "$pending" "$receipt" || exit 1
      trap - EXIT
    ) || return 0
  fi
  export HOV_PROCPS_WRAPPER="$pid:$shell_start"
}
_hov_procps_activate 2>/dev/null || :
unset -f _hov_procps_activate _hov_procps_stat
