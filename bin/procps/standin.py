#!/usr/bin/python3
"""Local procps selection with call-scoped exclusions and pidfd effects."""

import errno
import gettext
import json
import os
import re
import select
import signal
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOOT = Path("/proc/sys/kernel/random/boot_id")
CARRIERS = {
    b"timeout",
    b"env",
    b"nice",
    b"nohup",
    b"setsid",
    b"stdbuf",
    b"ionice",
    b"time",
    b"xargs",
    b"watch",
}
SHELLS = {b"bash", b"sh", b"dash", b"zsh", b"ksh"}
_ = gettext.translation("procps-ng", fallback=True).gettext


class Passthrough(Exception):
    pass


def option_table():
    return json.loads((HERE / "options.json").read_bytes())


def signo(value):
    if re.fullmatch(r"[0-9]+", value):
        number = int(value)
        if 0 <= number <= signal.SIGRTMAX:
            return number
    elif re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", value):
        number = getattr(signal, "SIG" + value.upper().removeprefix("SIG"), None)
        if isinstance(number, signal.Signals):
            return number
    raise Passthrough("unsupported signal form")


def parse(tool, args):
    """Recognize the shared allowlist. Procps still validates selection and the ERE."""
    table = option_table()
    options = {**table["common"], **table[tool], **table["selectors"]}
    shorts = {short: long for long, short in options.items() if short}
    takes_value = set(table["selectors"]) | {"delimiter"}
    signal_number = signal.SIGTERM
    args = iter(args)
    flags, selectors, operands = set(), [], []
    delimiter = b"\n"
    if tool == "pkill":
        first = next(args, None)
        if first is not None and re.fullmatch(
            r"-(?:[0-9]+|[A-Za-z][A-Za-z0-9]+)", first
        ):
            # procps reads a legacy signal only as the first argument.
            try:
                signal_number = signo(first[1:])
            except Passthrough:
                args = iter([first, *args])
        elif first is not None:
            args = iter([first, *args])
        options["signal"] = ""
        takes_value.add("signal")

    # Normalize only allowlisted options. No abbreviated forms, implicit
    # patterns, conflicting reducers, or unknown combinations are rewritten.
    try:
        for arg in args:
            if arg == "--":
                operands.extend(args)
                break
            if not arg.startswith("-") or arg == "-":
                operands.append(arg)
                if "POSIXLY_CORRECT" in os.environ:
                    operands.extend(args)
                    break
                continue
            if arg.startswith("--"):
                name, eq, value = arg[2:].partition("=")
                if name not in options or (eq and name not in takes_value):
                    raise Passthrough("unsupported option")
                pairs = [
                    (
                        name,
                        (value if eq else next(args)) if name in takes_value else None,
                    )
                ]
            else:
                pairs = []
                for i, flag in enumerate(arg[1:], 2):
                    if flag not in shorts:
                        raise Passthrough("unsupported option")
                    name = shorts[flag]
                    if name in takes_value:
                        pairs.append((name, arg[i:] or next(args)))
                        break
                    pairs.append((name, None))
            for name, value in pairs:
                flags.add(name)
                if name in table["selectors"]:
                    selectors.append(f"--{name}={value}")
                elif name == "delimiter":
                    delimiter = os.fsencode(value)
                elif name == "signal":
                    signal_number = signo(value)
    except StopIteration as exc:
        raise Passthrough("missing option argument") from exc
    if "full" not in flags:
        raise Passthrough()
    if len(operands) != 1 or {"newest", "oldest"} <= flags:
        raise Passthrough("unsupported option combination or missing pattern")
    for choice in ("full", "ignore-case", "exact"):
        if choice in flags:
            selectors.append(f"--{choice}")
    return flags, selectors, operands[0], delimiter, signal_number


def proc_stat(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
        return int(fields[1]), int(fields[19]), fields[0]
    except (OSError, IndexError, ValueError):
        return None


def argv_of(pid):
    try:
        return (
            Path(f"/proc/{pid}/cmdline").read_bytes().removesuffix(b"\0").split(b"\0")
        )
    except OSError:
        return None


def lineage(pid):
    seen = set()
    while pid > 0 and pid not in seen:
        seen.add(pid)
        state = proc_stat(pid)
        if state is None:
            break
        yield pid, state
        pid = state[0]


def base(arg):
    return arg.rsplit(b"/", 1)[-1]


def shell_payload(argv):
    """Return a shell's -c payload and parameters, or nothing for scripts."""
    for i, arg in enumerate(argv[1:-1], 1):
        if re.fullmatch(rb"-[A-Za-z]*c[A-Za-z]*", arg):
            return argv[i + 1], argv[i + 2 :]
        if not arg.startswith(b"-"):
            break
    return None


def query_in_payload(payload, tool, pattern):
    return (
        pattern in payload
        and re.search(rb"(?<![\w.-])" + tool + rb"(?![\w.-])", payload) is not None
    )


def query_carrier(argv, tool, pattern):
    """Only known command carriers. Script-file argv remains visible."""
    if not argv:
        return False
    name = base(argv[0])
    if name in SHELLS:
        shell = shell_payload(argv)
        return bool(
            shell and query_in_payload(b" ".join([shell[0], *shell[1]]), tool, pattern)
        )
    if name in CARRIERS:
        # A command wrapper can retain a nested shell's whole argv even if
        # that shell has already exec'd the stand-in.
        for i, arg in enumerate(argv[1:], 1):
            if base(arg) == tool and pattern in argv[i + 1 :]:
                return True
            if base(arg) in SHELLS and query_carrier(argv[i:], tool, pattern):
                return True
        if name == b"watch":
            return query_in_payload(b" ".join(argv[1:]), tool, pattern)
    return False


def wrapper():
    """Revalidate both the live wrapper and the matching boot/session receipt."""
    marker = os.environ.get("HOV_PROCPS_WRAPPER", "")
    session = os.environ.get("CLAUDE_CODE_SESSION_ID", "")
    claude = os.environ.get("CLAUDE_PID", "")
    if not re.fullmatch(r"[1-9][0-9]*:[0-9]+", marker):
        raise Passthrough("no tool-shell identity")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", session) or not re.fullmatch(
        r"[1-9][0-9]*", claude
    ):
        raise Passthrough("invalid tool-shell session")
    root, start = map(int, marker.split(":"))
    cli = int(claude)
    ancestors = dict(lineage(os.getpid()))
    cli_state = ancestors.get(cli)
    if cli_state is None or cli_state[2] == b"Z":
        raise Passthrough("Claude process is not a live ancestor")
    state = ancestors.get(root)
    if (
        not state
        or state[1] != start
        or state[2] == b"Z"
        or list(ancestors).index(root) >= list(ancestors).index(cli)
    ):
        raise Passthrough("tool-shell identity is stale or outside this process tree")
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    if (
        not runtime.is_absolute()
        or not runtime.is_dir()
        or runtime.stat().st_uid != os.getuid()
    ):
        runtime = config
    directory = runtime / "hov-procps"
    receipt = directory / session
    for path, mode in ((directory, 0o700), (receipt, 0o600)):
        st = path.lstat()
        if st.st_uid != os.getuid() or st.st_mode & 0o777 != mode or path.is_symlink():
            raise Passthrough("activation receipt is not private")
    if not receipt.is_file() or receipt.stat().st_size > 256:
        raise Passthrough("invalid activation receipt")
    boot = BOOT.read_text(encoding="ascii").strip()
    if receipt.read_bytes() != f"v1 {session} {cli} {cli_state[1]} {boot}\n".encode():
        raise Passthrough("activation receipt is stale or invalid")
    root_argv = argv_of(root)
    if not root_argv or (
        root != os.getpid()
        and (
            base(root_argv[0]) != b"bash"
            or shell_payload(root_argv) is None
            or base(os.fsencode(os.readlink(f"/proc/{root}/exe"))) != b"bash"
        )
    ):
        raise Passthrough("marked process is not the tool shell")
    return root, cli, root_argv, ancestors


def excluded_carriers(root, root_argv, ancestors, tool, pattern):
    carriers = {root: (root_argv, ancestors[root][1])}
    tool, pattern = os.fsencode(tool), os.fsencode(pattern)
    for pid in ancestors:
        if pid == root:
            break
        argv = argv_of(pid)
        if argv != root_argv and not query_carrier(argv, tool, pattern):
            continue
        state = proc_stat(pid)
        if state is not None and state[1] == ancestors[pid][1]:
            carriers[pid] = (argv, state[1])
    return carriers


def excluded(pid, root, cli, ancestors, carriers):
    if pid == cli:
        return False  # Claude's snapshot pkill must still see its own CLAUDE_PID.
    if pid == os.getpid() or pid == root:
        return True
    if pid in ancestors:
        return pid in carriers
    # A fork must have the same argv as the particular carrier it descends from.
    # Identical argv in another process tree, including orphans, stays visible.
    argv = argv_of(pid)
    if not argv or not any(argv == args for args, _ in carriers.values()):
        return False
    return any(carriers.get(p) == (argv, state[1]) for p, state in lineage(pid))


def native_selection(options, pattern, display):
    result = subprocess.run(
        ["/usr/bin/pgrep", *options, *display, "--", pattern],
        capture_output=True,
        check=False,
    )
    if result.returncode not in (0, 1) or result.stderr:
        raise Passthrough("native selector rejected the arguments")
    # Procps emits one PID-prefixed record per line, including with -a or -l.
    # Split only on LF, preserving spaces and every other byte in native output.
    rows = []
    for row in result.stdout.removesuffix(b"\n").split(b"\n") if result.stdout else ():
        pid = int(row.partition(b" ")[0])
        rows.append((pid, row))
    return rows


def prepare(tool, args):
    flags, options, pattern, delimiter, sig = parse(tool, args)
    root, cli, root_argv, ancestors = wrapper()
    identities = {}
    if tool != "pgrep" or flags & {"oldest", "newest"}:
        # Capture identities before selection so a PID reused between selection
        # and pidfd_open cannot turn into another process's target.
        with os.scandir("/proc") as entries:
            for entry in entries:
                if entry.name.isdecimal():
                    pid = int(entry.name)
                    state = proc_stat(pid)
                    if state is not None:
                        identities[pid] = state[1]
    display = []
    if tool == "pgrep":
        if "list-full" in flags:
            display = ["--list-full"]
        elif "list-name" in flags:
            display = ["--list-name"]
    elif "echo" in flags:
        display = ["--list-name"]
    selected = native_selection(options, pattern, display)
    carriers = (
        excluded_carriers(root, root_argv, ancestors, tool, pattern) if selected else {}
    )
    rows = [
        row for row in selected if not excluded(row[0], root, cli, ancestors, carriers)
    ]
    if rows and flags & {"oldest", "newest"} and tool == "pgrep":
        # Read-only reducers can include processes born after the snapshot.
        # Keep the preselection identities intact for signaling and waiting.
        for pid, _ in rows:
            if pid not in identities:
                state = proc_stat(pid)
                if state is not None:
                    identities[pid] = state[1]
        rows = [row for row in rows if row[0] in identities]
    if rows and flags & {"oldest", "newest"}:
        if "newest" in flags:
            rows = [max(rows, key=lambda row: (identities.get(row[0], -1), row[0]))]
        else:
            rows = [
                min(
                    rows, key=lambda row: (identities.get(row[0], float("inf")), row[0])
                )
            ]
    return flags, delimiter, sig, rows, identities, cli


def emit(data):
    sys.stdout.buffer.write(data)


def effect_error(message, pid, error):
    print(f"{_(message) % pid}: {error.strerror}", file=sys.stderr)


def report_row(message, pid, row):
    # Use procps' own list-name bytes and locale message for effect output.
    text = _(message).replace("%lu", "%d")
    emit(os.fsencode(text % (os.fsdecode(row.partition(b" ")[2]), pid)) + b"\n")


def effects(tool, flags, sig, rows, identities):
    ok = False
    poller = select.poll() if tool == "pidwait" else None
    fds = set()
    try:
        # Procps prints pidwait's count before registration diagnostics/echo.
        if poller is not None and "count" in flags:
            emit(f"{len(rows)}\n".encode())
        # Register every selected identity before waiting on any of them.
        for pid, row in rows:
            fd = None
            try:
                if pid not in identities:
                    raise ProcessLookupError(errno.ESRCH, os.strerror(errno.ESRCH))
                fd = os.pidfd_open(pid)
                state = proc_stat(pid)
                if state is None or state[1] != identities[pid]:
                    raise ProcessLookupError(errno.ESRCH, os.strerror(errno.ESRCH))
                if poller is None:
                    signal.pidfd_send_signal(fd, sig)
                    ok = True
                    if "echo" in flags:
                        report_row("%s killed (pid %lu)", pid, row)
                else:
                    poller.register(fd, select.POLLIN)
                    fds.add(fd)
                    fd = None
                    if "echo" in flags:
                        report_row("waiting for %s (pid %lu)", pid, row)
            except OSError as error:
                message = (
                    "killing pid %ld failed"
                    if poller is None
                    else "opening pid %ld failed"
                )
                effect_error(message, pid, error)
            finally:
                if fd is not None:
                    os.close(fd)
        if poller is None and "count" in flags:
            emit(f"{len(rows)}\n".encode())
        if poller is not None:
            while fds:
                for fd, events in poller.poll():
                    if events & (select.POLLIN | select.POLLHUP):
                        ok = True
                    else:
                        print("pidwait: pidfd poll failed", file=sys.stderr)
                    poller.unregister(fd)
                    fds.remove(fd)
                    os.close(fd)
        return 0 if ok else 1
    finally:
        for fd in fds:
            os.close(fd)


def main(real, args):
    tool = Path(real).name
    # Explicit -A keeps native semantics. Parse/passthrough never follows an effect.
    try:
        if tool != "pgrep" and (
            not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal")
        ):
            raise Passthrough("Python lacks pidfd support")
        flags, delimiter, sig, rows, identities, cli = prepare(tool, args)
    except (Passthrough, OSError, ValueError) as error:
        if isinstance(error, Passthrough):
            detail = str(error)
        else:
            detail = "could not read activation or native selection"
        if detail:
            print(
                f"{tool}: self-match correction unavailable ({detail}); running native procps",
                file=sys.stderr,
            )
        os.execv(real, [real, *args])

    if tool == "pgrep":
        if "count" in flags:
            emit(f"{len(rows)}\n".encode())
        elif rows:
            emit(delimiter.join(row for _, row in rows) + b"\n")
        return 0 if rows else 1
    if tool == "pkill" and any(pid == cli for pid, _ in rows):
        print(f"pkill: refusing to signal Claude Code (PID {cli})", file=sys.stderr)
        return 1
    return effects(tool, flags, sig, rows, identities)


def check():
    option_table()
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return 1
    try:
        fd = os.pidfd_open(os.getpid())
        try:
            signal.pidfd_send_signal(fd, 0)
        finally:
            os.close(fd)
    except OSError:
        return 1
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        sys.exit(check())
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except OSError as error:
        print(f"{Path(sys.argv[1]).name}: {error}", file=sys.stderr)
        sys.exit(3)
