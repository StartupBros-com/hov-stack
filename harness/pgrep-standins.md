# Local procps queries in Claude Code

Claude Code puts the Bash or Monitor command in its wrapper's argv. On Linux,
a full-command query can find that wrapper, wait on it, or signal it.
`claude-env.sh` adds `bin/procps` to the tool shell's PATH through the existing
`bin` link. It leaves Claude Code's snapshot `pkill` function installed.
Its `command pgrep` lookup can still return `CLAUDE_PID` for the function's refusal.

## Activation and recovery

Run a harmless Bash command such as `:` once in the session. The shell checks
the installed binaries and helper, records a private receipt under
`${XDG_RUNTIME_DIR:-/run/user/$UID}/hov-procps` (under the Claude config directory
if that runtime directory is unavailable), and exports the wrapper PID and start
ticks. The receipt binds the session ID to the live Claude PID, its start ticks,
and the boot ID. The hook verifies that identity against its process ancestry.
A missing, stale, or corrupt receipt keeps the existing refusal in place.
Claude Code can cache the old `CLAUDE_ENV_FILE` text for the lifetime of its
process. If `:` does not activate an existing session, restart it when convenient.

The launcher validates its own ancestry and receipt on each corrected query.
It excludes its own process, the marked tool shell, and intervening ancestors
carrying the same query. It excludes a fork only when it has identical argv
and descends from the marked shell or the particular excluded ancestor whose
argv it shares. Script-file ancestors, unrelated sessions, and orphaned loops
are still visible. The marker works independently of Claude's cwd-reporting suffix.
Outside Claude tool shells, normal terminal invocations use native behavior.

This is self-match correction, not cross-session isolation. A broad `pkill -f`
pattern can still signal another session's shell merely because that shell's
command mentions the pattern. Use an exact owned PID, a unique target marker,
or an appropriate parent selector for cleanup; unrelated shells are not hidden.

## Corrected and native forms

Correction applies to one full-command pattern (`-f` or `--full`). It supports
combined short options, full long option names, `--`, `-i`, `-x`, `-c`, and
either `-n` or `-o`. The supported process selectors are `-g`, `-G`, `-O`, `-P`,
`-s`, `-t`, `-u`, `-U`, `-r`, `--cgroup`, `--ns`, and `--nslist` when
the installed procps accepts them. `pgrep` supports `-a`, `-l`, and `-d`.
`pkill` and `pidwait` support `-e`. `pkill` supports the default TERM, a
leading `-SIGNAL` or `-NUMBER`, or `--signal` with an ordinary name or number.
Procps performs regex matching and formats `pgrep` records. Signaling and
waiting use Linux pidfds, with identity checks across selection and registration.

Name-only queries, explicit `-A`, `-v`, `-w`, `-F`/`-L`, `pkill -q`/`-H`,
abbreviated long options, special real-time signal names, help and version,
and other unsupported or invalid forms run the fixed native binary with the
original arguments. Missing prerequisites or invalid tool-shell evidence also
use native behavior. For an attempted full-command correction the launcher
warns on stderr when it falls back. Native fallback can match the wrapper and
therefore can include it in a count, wait on it, or signal it. A failure after
output, waiting, or signaling begins cannot retry the native command.

The hook waives its refusal only for recognized corrected invocations under
verified activation. Absolute paths, privilege wrappers, lookup-changing shell
state, login shells, and ambiguous argument expansion keep its earlier behavior.
Ordinary nested Bash/sh can inherit the PATH. `xargs` runs the stand-in when its
lookup inherits that PATH, but a static pattern under `xargs` remains guarded
because input can append arguments. SSH, macOS, dynamic patterns, and the
existing filter exceptions keep their original hook behavior.
`ALLOW_PGREP_SELF_MATCH=1` overrides the refusal for a deliberate call.

## Verification and retirement

`bash tests/pgrep-standins.test.sh` compares stdout, stderr, and exit status against
real Linux procps using disposable children and synthetic Claude ancestry.
It simulates missing procfs/interpreter, stale identities, and partial effect
failures in isolated fixtures. The hook suite tests receipt handling and shell
lookup decisions. A live CLI and host permission checks are separate from these
fixtures.

Remove the stand-ins, bootstrap, and compatibility hook once Claude Code fixes
local Bash and Monitor argv self-matches upstream.
[anthropics/claude-code#93607](https://github.com/anthropics/claude-code/issues/93607)
