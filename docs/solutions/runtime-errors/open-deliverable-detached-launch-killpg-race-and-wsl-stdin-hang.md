---
title: "Detached browser launches from short-lived tool shells lose a killpg race and hang WSL /init on PTY stdin"
date: "2026-12-14"
category: runtime-errors
module: open-deliverable
problem_type: runtime_error
component: development_workflow
severity: high
symptoms:
  - "`open-deliverable <file>` exits 0 and prints `launched: file://wsl.localhost/... via wsl brave.exe`, yet no browser tab opens"
  - "Direct `cmd.exe /c ...` from an agent PTY hangs indefinitely in `poll_schedule_timeout` with fd 0/1/2 attached to `/dev/pts/*`"
  - "Sessions started from systemd, tmux, or daemonized agent runners inherit an unset or stale `WSL_INTEROP` socket path"
  - "An unexecutable or missing `DELIVERABLE_BROWSER` still prints `launched:` and exits 0"
root_cause: async_timing
resolution_type: code_fix
related_components:
  - bin/open-deliverable
  - tests/open-deliverable.test.sh
  - docs/solutions/integration-issues/open-html-deliverables-with-a-real-launcher-not-open-xdg-open.md
tags:
  - wsl2
  - open-deliverable
  - setsid
  - killpg
  - race-condition
  - pty
  - wsl-interop
  - detached-launch
---

# Detached browser launches from short-lived tool shells lose a killpg race and hang WSL /init on PTY stdin

## Problem

`bin/open-deliverable` launched browsers using a backgrounded subshell:

```bash
launch() { ( cd "$LAUNCH_CWD" 2>/dev/null || cd /; setsid nohup "$@" >/dev/null 2>&1 & ); }
```

When invoked from a short-lived agent tool shell (such as a PTY command runner that exits within milliseconds and tears down its process group with `killpg`), `open-deliverable` printed `launched: ... via wsl brave.exe` and exited `0`, while the browser never opened on screen.

## Investigation

1. **Red herring — missing `WSL_INTEROP`:** Initial inspection showed `WSL_INTEROP` was unset in the agent shell, and `cmd.exe /c echo OK` succeeded when `WSL_INTEROP=/run/WSL/<pid>_interop` was supplied with `timeout`. Further isolation showed `env -u WSL_INTEROP timeout 3 cmd.exe /c echo OK` *also* succeeded, whereas `cmd.exe /c echo OK` directly on the PTY hung forever (`wchan: poll_schedule_timeout` with fd 0 on `/dev/pts/*`). Stdin redirection (`</dev/null`) eliminated the hang; unset/stale `WSL_INTEROP` remained a separate failure mode in long-lived tmux/systemd sessions when pointing at a dead session's socket.
2. **Isolating the silent death:** Running `(cd /mnt/c && setsid nohup cmd.exe /c echo X > /tmp/out 2>&1 &)` followed by `sleep 2` succeeded, whereas returning immediately (matching `open-deliverable`) produced no file at all.
3. **Quantifying the race under immediate `killpg(SIGKILL)`:**
   - Old `setsid nohup "$@" >/dev/null 2>&1 &`: failed `2/20` trials even on a fast `/bin/sh` stub (and failed reliably on slower WSL `/init` handoffs).
   - `setsid -f -- "$@" </dev/null >/dev/null 2>&1`: improved to `99/100`, still showing a `1/100` micro-race because `util-linux`'s `setsid -f` exits its parent immediately after `fork()` without waiting for the child to complete `setsid()`.
   - `python3` `subprocess.Popen(..., start_new_session=True, close_fds=True)`: **`100/100` survived** immediate `killpg(SIGKILL)`.

## Root Cause

Three distinct defects stacked together:

1. **Background `&` / `setsid` teardown race:** Returning from the shell before the child calls `setsid()` leaves the child inside the caller's process group. When the tool runner tears down that process group upon command exit, the child is killed before `/init` hands the launch to Windows.
2. **Inherited PTY stdin:** Neither `launch()` nor the `cmd.exe /c start` fallback passed `</dev/null`, allowing WSL `/init` to block on the caller's PTY.
3. **Unverified exec + stale `WSL_INTEROP`:** Backgrounding with `&` discarded `execve()` failures (printing `launched:` even for missing binaries), and `open-deliverable` did not replace a stale or unset `WSL_INTEROP` socket with a live `/run/WSL/<pid>_interop` socket.

## Working Solution

Implemented in `hov-stack#1365` (closes `hov-stack#1364`):

1. **Kernel-synchronized detached launch via Python's `O_CLOEXEC` errpipe:**
   `subprocess.Popen(..., start_new_session=True, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, close_fds=True)` blocks the parent on an internal `O_CLOEXEC` error pipe until the child has *both* entered its new session (`setsid()`) *and* succeeded in `execve()`. Because `os.execve()` does not automatically fall back to `/bin/sh` on `ENOEXEC` (unlike POSIX `execvp()` used by `setsid`), catch `errno.ENOEXEC` and re-exec via `["/bin/sh", shutil.which(argv[0]) or argv[0], *argv[1:]]`. Exit non-zero on any other `OSError` so `open-deliverable` calls `not_shown` (exit `3`) instead of printing `launched:`. Fall back to `setsid -f -- "$@" </dev/null >/dev/null 2>&1` only if `python3` is unavailable.
2. **Always detach stdin on WSL interop:** Pass `</dev/null` in both `launch()` and the `cmd.exe /c start "" "$win" </dev/null >/dev/null 2>&1` fallback.
3. **Resolve live `WSL_INTEROP` socket:** Add `resolve_wsl_interop()` to inspect `${WSL_INTEROP_SOCKET_DIR:-/run/WSL}/*_interop` against `${WSL_INTEROP_PROC_DIR:-/proc}/<pid>` whenever `WSL_INTEROP` is unset or points at a dead session, picking the newest live socket (preserving live caller sockets and unsetting dead ones when no live socket exists).

## Prevention

- Never detach a long-lived or cross-boundary child from a short-lived tool script with `setsid ... &` alone; always synchronize past `setsid()` + `exec` (e.g., `subprocess.Popen(..., start_new_session=True)`).
- Always redirect stdin from `/dev/null` when invoking WSL Windows binaries (`/init`, `cmd.exe`, `.exe`) from non-interactive scripts.
- Regression tests in `tests/open-deliverable.test.sh` (Cases 30–32) enforce:
  - `30/30` survival (`25` shebang + `5` shebang-less `ENOEXEC` scripts) under immediate `os.killpg(proc.pid, signal.SIGKILL)` after `open-deliverable` exits.
  - All 4 `WSL_INTEROP` socket resolution paths (unset, stale, live preserved, stale with no live fallback) using hermetic fake sockets and fake `/proc`.
  - Missing/unexecutable `DELIVERABLE_BROWSER` exiting `3` (`not shown`) without printing `launched:`.

## Cross-References

- Issue: `StartupBros-com/hov-stack#1364`
- Fix PR: `StartupBros-com/hov-stack#1365`
- Prior deliverable launcher context: `docs/solutions/integration-issues/open-html-deliverables-with-a-real-launcher-not-open-xdg-open.md`
