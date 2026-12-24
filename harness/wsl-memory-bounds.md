# WSL memory bounds

Kernel-enforced ceilings on the two things that were eating the VM on
2026-09-16 (Docker containers and a headless review browser), plus the
lifecycle fix for why one of them grew. Read this when
`vmmemWSL` is fat, `free` looks fine, and "we're only running a few agents".

## What was actually holding the memory

Guest at 15 days uptime, 2 live agent sessions (407 MB combined):

| consumer | RAM | swapped | why |
|---|---|---|---|
| 87 Docker containers | 2.9 GB | 7.0 GB | 24 Supabase stacks whose worktree was gone (up to 2 weeks) |
| headless review browser | 3.6 GB | 3.0 GB | 28 review-conversation tabs never closed |
| zram holding evicted pages | 4.2 GB | — | working as designed; `free` does not show it |

Three sweepers existed and all three ran: `docker-hygiene` WARNed on the 24
orphans and stopped none (`STOP_IDLE=0`, and orphans were a separate
report-only class); `wsl-watchdog` could not fire because its swap-% gate was
computed against a `SwapTotal` inflated to 84 GB by a stale 48 GB scratch
swapfile; `wt-sweep` removed 170 worktrees and has no container awareness.
Sweepers need heuristics; heuristics drift. Bounds do not.

## The bounds (shipped via `SYSTEM_UNITS` in `sync.sh`)

A bound on a job that can stall must degrade it gracefully, and the first
policy tried on the review browser did not: a low `MemoryHigh` with a swap cap
and `OOMPolicy=stop` stalled its renderers in reclaim while host-wide free RAM
looked healthy. The repair that held was `MemoryHigh=infinity` (explicitly no
cgroup throttling), a `MemoryMax` bound on resident memory, a separate
`MemorySwapMax`, and `OOMPolicy=continue`, so that a child killed by the OOM
killer does not take every sibling process down with it. Change a managed
bound through the repository, not only `/etc`: a host-only repair is
overwritten by the next install of the unchanged source, and a byte-identical
copy of the wrong policy passes a copy check, so assert the deployed values.
A bound does not fix a leak (here, tabs that were never closed); it only
limits the damage.

`systemd-system/docker-containers.slice` — `MemoryHigh=12G` and
`MemorySwapMax=6G` over every container (same reason: without the swap cap the
bound only caps RAM), no `MemoryMax` (never OOM-kill a database;
`unless-stopped` would just restart it) — a runaway stack is throttled, not
killed. Containers land in the slice via `"cgroup-parent":
"docker-containers.slice"` in `/etc/docker/daemon.json`; systemd parents the
unit under `docker.slice` because of the dash. Existing containers stay in
`system.slice` until recreated — the fleet migrates as stacks restart.
`live-restore: true` (PR #1149) is what makes the `dockerd` restart safe.

The `cgroup-parent` key is set on this host but not yet owned by
`docker-daemon-config.py`, whose state schema is `init`-specific (17 sites,
rollback path included). `reconcile` preserves foreign keys, so the value
survives; a fresh host would not get it. Tracked as a follow-up.

Activation after `./setup --enable-units` places a new drop-in or slice:
`sudo systemctl daemon-reload` — resource-control properties apply to the
running unit on reload, verified by reading `memory.high` under
`/sys/fs/cgroup/system.slice/<unit>/`.

## Batch jobs that read a large corpus (#1394)

On 2026-09-24 the journal's `Consumed ... memory peak` lines ranked the
oneshot units that read `~/.claude/projects`, at peaks from 5.8G to 26.8G.
None had a bound. Each run evicted idle agent processes to swap, and those
pages never faulted back, so swap climbed a little with every run. Snapshots
taken at night show only what is left over. Rank those journal peaks before
blaming whatever is live at the moment, but don't treat the ranking as
complete: systemd 255 logs no `memory peak` for some runs, or an implausible
3.6-9.5M, so a unit can go unranked until its first bounded run reaches the
bound. A oneshot unit's cgroup and its counters are gone once it exits, so
its memory stall can only be sampled while it runs.

Measured in a capped transient scope (`MemorySwapMax=0`), the heavy steps of
those jobs needed only 2.0-4.6G anon; the rest was page cache. So bound them
with `MemoryHigh` set well above the anon figure. None of them gets
`MemoryMax`, because each failure path handles an OOM kill badly: a job that
disables its own timer after three consecutive failures, an alerter that
pages only on `Result=timeout`, and a report that nothing else watches. They
get no swap cap either. With `MemoryHigh` and a swap cap, anon above the line
has nowhere to go, so the kernel keeps throttling the unit: a job with a
per-call timeout stalls into it, and a job with no timeout just runs slower
and slower. Throttling there would still be silent, so have the job (or its
report) read its own cgroup and WARN when it stalled 60s or more on memory
with the bound engaged. The stall (`memory.pressure`) is the signal, not the
peak or the `high` count: both count page cache, and at `MemoryHigh=64M` a
1 GiB cache read and a 300 MB anon overflow both peaked at the bound with
thousands of `high` events but stalled 0.04s and 1.87s.

Leave an anon-heavy job unbounded. One whose working set was roughly
20-34G, bounded at `MemoryHigh=12G` with no swap cap, pushed 22G into swap
until earlyoom (`-m 6,3 -s 6,3`) killed it every night; tightening to 8G was
worse (#1235). A gateway that is 99% anon and already restarts itself at
4 GiB RSS is the same case: `MemoryHigh` would stall every agent's API
traffic, and `MemoryMax` with `OOMPolicy=stop` would take it down. A bound
only helps a job whose excess is cache.

## The lifecycle fix

`docker-hygiene.sh` `STOP_ORPHANS=1` (on in the author's scheduled unit; the shipped unit is plan-only): a stack
with no checkout anywhere and no live process is stopped by label (`supabase
stop --project-id`, accepted from any cwd) through the same identity +
liveness guards as an idle stop, with the checkout map re-scanned at action
time so a checkout that appeared since the plan turns the stop into a hold.
"Anywhere" is enforced with two signals that are not `$SITES`-scoped, because
the plan-time scan and liveness map are: the stack's own bind mounts (a
source under a `supabase/` directory that still exists on disk is the
checkout, wherever it lives — the review of PR #1191 found a `/tmp`
verification checkout still bind-mounted by its studio container) and any
process cwd anywhere that walks up to a `config.toml` declaring the project.
Residual: a db-only stack (no bind mounts) whose checkout is outside `$SITES`
with no process inside it reads as an orphan. The stop itself keeps volumes;
`REAP_VOLUMES=1` (on in the author's scheduled unit since #1627) later removes a
stopped stack's volumes once no checkout under `$SITES` declares its project
and they are past the 24 h grace.
`STOP_IDLE` stays off: a quiet checkout is still someone's checkout.

`STOP_ORPHANS=1` stopped nothing from its enablement on 2026-09-16 until
#1555 (PR #1562, merged and installed 2026-10-05). The unit set no PATH, the
systemd user manager's stock PATH has no `~/.local/bin`, so every `supabase
stop` was exit 127 and the script discarded the CLI's stderr; the first stop
attempts, 25 of them on 2026-09-30, all failed and the alert said only
`Result=exit-code`.
The fix is the house `Environment=PATH=` line in the unit; a `command -v
supabase` preflight before the first docker call whose miss names the binary,
the PATH searched and the remedy, refuses every stop with a per-stack
`held_precondition` row, keeps the exited-container and image reclaim running
(AGGRESSIVE reclaim is the disk-full lever), and fails the run under `STRICT`
with the cause in `observation_error_details`; the CLI's stderr kept in the
FAILED line and the JSON action detail; and a test section that runs the
unit's own environment under `systemd-run --user`. A manual run with the
house PATH on 2026-10-04 stopped 28 of 28 orphan stacks (60 containers) and
took `docker-containers.slice` from 10.7 to 8.1 GiB. The installed unit's
first stop came on 2026-10-05, before its timer had fired again: `systemctl
--user start docker-hygiene.service` against a throwaway db-only stack
(`supabase start` in a scratch directory, then the directory deleted, so no
checkout or mount claims it) classified it `orphaned` and logged `ok:
stopped` with zero action errors.

## The watchdog

`bin/wsl-watchdog.sh` (cron, every 5 min) now gates on
`/proc/pressure/memory` `full avg60` (default 5%) or `MemAvailable` under 5%,
not swap-used %. PSI is the kernel's own stall signal and does not move when a
swap device is added.

## Claude Code's own background-shell reap (opted out, #1442)

"Background command X was stopped because the system is running low on
memory" is not earlyoom, the watchdog, or a command's memory cap: it is Claude
Code's `LocalShellTask` memory-pressure reap (decoded from 2.1.284 on
2026-09-28). It kills the session's running background Bash task when Bun's
PSI trigger fires (`some 150000 2000000` on `/proc/pressure/memory`, so 150 ms
of stall in a 2 s window), `MemAvailable` is under 10% and under 4 GiB, the
session has had no terminal input for 30 minutes, and no turn or delegated
agent is running. The idle clock resets only on human input, never on task
notifications or subagent output, so every `--bg` job older than 30 minutes
qualifies, and the reap lands exactly when the model is waiting on its heavy
step. The notice tells the model not to restart the command, which is why
reaped agents stop with "say resume". Twelve days to 2026-09-28: at least 105
reaps across 36 sessions, while earlyoom, the watchdog and the build scope of
that time killed nothing.

`CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1` in the settings `env` block
turns it off; `reconcile-runtime-env` carries it to the live file, and it
reaches daemon-spawned `bg-spare` sessions. New sessions only: exporting it
inside a Bash call does nothing. The name is checkable without the decode:
`rg -a -c -F CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP "$(dirname "$(readlink -f "$(command -v claude)")")/claude.exe"`
prints 5 on 2.1.284, and the same file carries the notice text "setting it
from a shell command has no effect"; a release where that count is 0 has
renamed or removed the switch. Opting out removes the wrong response, not
the pressure. The bursts that cross the 4 GiB line are single processes
spawned by agent sessions in `init.scope`, invisible to the journal's memory
peaks and the 5-minute watchdog sample. The first one caught, pro-gate's
whole-tree shellcheck, reached 13.6 GB in 53 s (pro-gate#244); pro-gate#245
turned off ShellCheck's dataflow pass for the one 832 KB test file that
needed over 6 GB on its own, and the whole-tree lint now peaks near 2.3 GB
in 23 s (measured 2026-09-28 with ShellCheck 0.11.0). A "pressure but no
unit is fat" question therefore needs a 5-second sampler, not a snapshot: a
loop that every 5 s reads `MemAvailable` from `/proc/meminfo` and, whenever
it is under a threshold (6 GB caught this one), appends the timestamp, the
value and the top processes by RSS (`ps -eo pid,rss,etimes,comm --sort=-rss
| head`) to a log under `/tmp/<dir>/`, left running across the window where
the reap notices occur and read afterwards. Point-in-time `ps`, the journal's
`memory peak` lines and the watchdog's 5-minute sample all miss a process
that lives under a minute, and an `init.scope` process leaves no cgroup
accounting behind.

## Agent tool commands

`CLAUDE_CODE_TOOL_MEMORY_LIMIT=4G` asks Claude Code to run each Bash command
in a `claude-code-bash` cgroup beside its own, with that `memory.max`. It has
two gaps. It bounds RAM only: on 2.1.322, `rg -a -c -F memory.swap` over the
binary counts 0, against 6 for `memory.max` and 2 for `claude-code-bash`. And
it needs a parent the user can write to. A session launched from a WSL
terminal runs outside systemd's tree, in `/init.scope` or, since the
2026-11-20 reboot onto kernel 6.18.58.1, in `/non-systemd`. Its pool would
sit at the cgroup root, which a user cannot create, so every command runs
uncapped with no warning.

The RAM-only gap is the expensive one. At 23:41:12Z on 2026-11-09 the
kernel's OOM report for a pool read `memory: usage 4194304kB, limit
4194304kB` and `swap: usage 71502200kB` with no limit: 68.2 GiB in swap,
66.8 GiB of it one process. The OOM killer fired only after that; until then
the host paged, and the gateway on the same host stalled 14-21 s. A RAM cap
with unbounded swap does not stop a runaway; it moves the runaway into swap.

`claude-env.sh` closes both gaps from inside the command's own shell, since
`CLAUDE_ENV_FILE` is sourced inline before every Bash call (foreground,
`run_in_background` and Monitor scripts alike, observed on 2.1.321). Claude
Code captures the file's text once per process, so a session that was already
running when the file changed keeps the old text until it restarts:

- **In `/init.scope` or `/non-systemd`**, when `CLAUDE_CODE_TOOL_MEMORY_LIMIT`
  is a size and the cgroup has no known RAM cap, the shell asks the user manager
  (`StartTransientUnit`) to move its own PID into `hov-tool-<pid>-<n>.scope` with
  `MemoryMax=` the cap, `MemorySwapMax=` the swap bound, `TasksMax=infinity`,
  `OOMPolicy=continue` and `CollectMode=inactive-or-failed`, then waits up to
  250 ms for the move to land. `systemd-run --scope` would not do: it starts
  a new process, and the command to bound is the rest of this shell. Anything
  the command leaves running in the background stays in that scope, under
  its cap, and the scope is collected when the last process exits. So a
  look through cgroupfs after the call finds nothing; to confirm a call was
  bounded, read the user journal, which records each scope starting and
  stopping (`journalctl --user | rg -F hov-tool`).
  The scopes go in `hovtools.slice`, not the default `app.slice`, so that `nice`
  works between commands. Services in `app.slice` make systemd turn on the
  processor controller there, which gives every scope an equal share whatever the
  niceness inside it. Measured 2026-12-24 on four processors, three rounds: a
  2.7 s command took 7.8 to 10.8 s beside twelve `nice -n 19` loops in
  `app.slice`, and 2.7 s beside the same loops in a slice of their own. Never set
  a `CPUWeight` or `CPUQuota` on a unit in `hovtools.slice`: one such unit turns
  the controller on for all of them. Under load the commands as a group
  and the services in `app.slice` as a group now get equal shares.
- **In a native pool** (the shell's cgroup ends in `/claude-code-bash`), it
  writes the pool's `memory.swap.max` when the value differs. The pool is
  shared by every session using it, so the last value written wins.

The swap bound defaults to the RAM cap, so a command can hold at most twice
its cap before the OOM killer ends it with exit 137.
`HOV_STACK_TOOL_SWAP_LIMIT` takes the same size syntax for a different bound,
or `0`/`false`/`no`/`off`/`none` for none; in a pool an off word leaves the
current bound alone. `HOV_STACK_TOOL_RESCOPE=off` skips the move and the
notice below, and nothing else.

This is a kill bound, unlike the throttling bounds above, and the reasons for
leaving anon-heavy batch jobs unbounded do not carry over: those jobs' failure
paths handle a kill badly, as described above. An agent sees exit 137 on
the call that overran and can rerun it with a larger
`CLAUDE_CODE_TOOL_MEMORY_LIMIT` or `HOV_STACK_TOOL_SWAP_LIMIT=off`.

Nothing queues or refuses builds. A hook, `heavy-job-admission.js`, did from
2026-08-27 (dotfiles#454), after memory lockups, until late December 2026:
one build at a time on the whole host, the rest turned away. The per-command
cap came ten weeks after it, on 2026-11-09 (#524). The four freezes on
2026-11-21 described below came with the hook on and the cap silently not
applying.

What bounds a build now is what bounds any other command. In a moved shell it
has its own RAM cap and swap bound, and several can run at once. In a native
pool it shares the pool's cap with every other command there, so two large
builds in one pool can push each other past it. A shell anywhere else, such as
an ordinary systemd login or a service with no pool, gets no cap from
`claude-env.sh`; the hook used to put a build there in its own capped scope.

Turborepo runs up to 10 tasks at once unless a repo or `TURBO_CONCURRENCY`
sets fewer, and all of them count against that command's cap. Measured
2026-12-23, one run each, on a 71-task type check with a cold cache under
4 GiB of RAM and 4 GiB of swap: 10 at once finished in 94 s with no kill, and
one at a time, which the hook forced, had done 69 when a 270 s limit stopped
it. With swap disabled, 10, 3 and 2 at once were all killed, so the swap
allowance matters.

The normal request uses `busctl --user`. If the session bus is missing or its transport
fails, the shell checks its actual placement before trying the same unit name over
`$XDG_RUNTIME_DIR/systemd/private`. Only that fallback needs `/usr/bin/python3` with
PyGObject/GIO (`python3-gi` on Ubuntu). A manager or bus policy refusal is not retried.
Each transport has a one-second budget; a queued request can still complete after a lost
reply. The shell checks its own cgroup for the named scope and reads back the requested
RAM and swap bounds (kernel values are rounded down to whole pages).

The prelude fails open and never writes to stdout. Without cgroup v2, a configured limit
or a writable native pool, the command runs where it was. On the re-scope path, if neither
transport produces verified limits it warns once on stderr for that command and continues.
It does not restart D-Bus, move the Claude session or impose an aggregate limit.
Bash only; dash and other shells skip it. It covers Bash tool commands
only: Claude Code itself, and MCP servers in an `/init.scope` or
`/non-systemd` session, stay where they are.

The prelude matched `/init.scope` only until 2026-11-22. From the
2026-11-20 reboot onward, every WSL shell started in `/non-systemd`, fell
through, and ran uncapped without a word. The user journal shows 361
`hov-tool` scopes on the boot before and none on any boot after. On 11-21 the
host froze four times for 6 to 8 minutes, and that boot's `/non-systemd`
`memory.swap.peak` read 68.5 GiB, the highest of any cgroup on the host.
A silent fallthrough is the failure to guard against here: a
shell in any other top-level cgroup that is not a slice, with a size limit set,
now gets one `hov-stack:` stderr line per boot saying its commands run uncapped.
A marker named `hov-stack-uncapped-cgroup-<name>` in the runtime directory
keeps the notice to once per boot.

`tests/claude-env-tool-scope.test.sh` checks the logic through a fake
`busctl` and test-only path overrides. Those cases prove the decision and the
D-Bus call, not that systemd honours it. Its live cases run only where the
host allows and otherwise skip, naming what is missing: a real move, a 200 MB
allocation under a 64 MB cap killed with exit 137 while the swap-off control
survives, and a native pool emulated in a `Delegate=yes` user service, where
a command that enters it by writing `0` to its `cgroup.procs` is killed with
`memory.swap.peak` at or under the bound. On the author's WSL host on
2026-11-09 every live case ran and passed, with 0 skipped, and again on
2026-11-22 from a `/non-systemd` shell, where the same live cases fail
against the previous prelude.

### Which process goes first

The caps above bound one command. When all of them together empty the host,
earlyoom picks the victim by `/proc/PID/oom_score`, about
`(1000 + oom_score_adj + memory in thousandths of RAM and swap) * 2/3`. systemd
gives every user service `oom_score_adj` 200, and a terminal session's commands
ran at 0. On this host 200 outweighs about 12 GB, so services of 2 to 150 MB went
before a command holding gigabytes (earlyoom's issue 261 reports the same). On
2026-12-23 at 18:25 it sent 266 kill signals in 132 s, none of them to a process
over 350 MB, and stopped the session index, the mail link and the failure alerts
on the way.

`claude-env.sh` therefore starts every command at 300, and whatever the command
starts inherits it. 300 is the value Chrome gives its own page processes, so size
decides among agent work. At 500 a 3 MB `git` would go before a 300 MB page.
Claude Code itself and its MCP servers keep the rank they started with, 0 in a
terminal session and so behind the services. A nested `claude -p` inherits 300, as
part of the command that started it, and so does any server a command leaves
running, a tmux server included. Background sessions do not: Claude Code's daemon
starts them, and it ran at 0 on 2026-12-24.

A command that must outlast its peers can run `echo 0 >/proc/self/oom_score_adj`
first. In a session that a user service started, 100 is the lowest it may write.

This changes who goes, not how often a shortage happens.

## What this does not fix

`vmmemWSL` on the Windows side keeps its high-water mark
(`autoMemoryReclaim=dropCache` returns only page cache; `gradual` was rejected:
microsoft/WSL#10675 reports multi-minute command hangs with it on systemd
distros, microsoft/WSL#11066 reports it freezing WSL beside Docker Desktop's
Resource Saver, and the candidate fix, microsoft/WSL#13154, was closed unmerged
on 2026-01-29). It shrinks on a WSL restart or by lowering
`memory=` — a policy call, not a bug. Guest PSI at the time was `full
avg60=0.07`: the guest was not thrashing; the pressure was host-side.
