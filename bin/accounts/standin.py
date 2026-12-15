"""Account stand-ins for gws, gcloud and aws in agent tool shells.

claude-env.sh puts this directory first on PATH in a Claude Code tool shell, and
the agy adapter's unit PATH does the same in agy's shell on the Gemini route
(harness/multi-account-standins.md). Each of these CLIs can hold several
accounts on one host and answers silently as a default one, so agents take
the default for the only account and report "not found", "no access" or
"needs a login" while another signed-in account holds the answer. The
stand-in runs the real tool and adds what it leaves out: which account
answered, the others signed in here, and a paste-ready command for each.

Stdout and the exit code are the real tool's; every hint goes to stderr, and
a success line stays out of output a program may read (stderr_joins_the_data).
A call that names its account, a host with one account, a version call, a
nested call, or any missing piece runs the real binary untouched.

  gws     --account <email|profile|all>, or GOOGLE_WORKSPACE_CLI_ACCOUNT, picks a
          profile: the config directory gws reads from GOOGLE_WORKSPACE_CLI_CONFIG_DIR
          (~/.config/gws is "default", ~/.config/gws-NAME is "NAME"). `gws auth list`
          lists them. `--account all` runs a read once per account and prints one
          JSON envelope; it refuses writes. Help names every profile first. Upstream
          gws removed its own --account, `auth list` and GOOGLE_WORKSPACE_CLI_ACCOUNT
          in 0.7.0.
  gcloud  a call without --account that fails for want of the right identity, or
          lists anything, names the other credentialed accounts with retries. Help,
          and a successful identity call (config list, config get-value, config get,
          info), names them too.
  aws     a call without a profile that finds no credentials or is refused names
          the configured profiles with --profile retries. Help, and a successful
          configure list or sts get-caller-identity, names them too.

Usage (from the launcher): python3 -IB standin.py <gws|gcloud|aws> [args ...]
"""

import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
NESTED = "HOV_ACCOUNT_STANDIN_ACTIVE"
LOOKUP_TIMEOUT = 20
STDOUT_HEAD = 1 << 20
STDERR_TAIL = 1 << 16


class Usage(Exception):
    """A stand-in usage error: printed, exit 3 for gws (its validation code), 2 otherwise."""


# Whether the real tool has started (and its exit code once known): a hint that breaks after
# that point must never run the command a second time.
RUN = {"started": False, "code": None}


def tell(text):
    """Write hint text to stderr, straight to the descriptor. A reader that has left
    (`2>&1 | head -1`) loses the text but never changes the exit code: through sys.stderr
    the failed write stays buffered, and Python ends with 120 instead of the tool's code."""
    try:
        write_all(2, text.encode("utf-8", "replace"))
    except OSError:
        pass


def say(tool, text):
    tell(f"{tool}: {text}\n")


SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "mksh", "ash", "busybox"})


def proc_stat(pid):
    """(command name, parent pid) from /proc/<pid>/stat."""
    with open(f"/proc/{pid}/stat", "rb") as fh:
        data = fh.read()
    name = data[data.index(b"(") + 1:data.rindex(b")")].decode("utf-8", "replace")
    return name, int(data[data.rindex(b")") + 2:].split()[1])


def holds_as_output(pid, key):
    """Whether process pid has the file `key` (device, inode) as both stdout and stderr."""
    for fd in (1, 2):
        try:
            st = os.stat(f"/proc/{pid}/fd/{fd}")
        except OSError:
            return False
        if (st.st_dev, st.st_ino) != key:
            return False
    return True


def harness_output_file(key):
    """Whether the regular file `key`, this process's stdout and stderr, came from the agent's
    harness rather than from the command line. Claude Code hands its tool shell one output
    file for both streams, which the agent reads as text. `> out.txt 2>&1` makes a file a
    later step may parse. The outermost process in the parent chain that holds the file as
    both streams was started by the harness in the first case (its parent is no shell) and
    by a shell in the second. Without /proc to tell, the file counts as the harness's."""
    if not os.path.exists(f"/proc/{os.getpid()}/stat"):
        return True
    try:
        holder = os.getpid()
        for _ in range(64):
            parent = proc_stat(holder)[1]
            if parent <= 1 or not holds_as_output(parent, key):
                break
            holder = parent
        parent = proc_stat(holder)[1]
        return parent > 1 and proc_stat(parent)[0] not in SHELLS
    except (OSError, ValueError, IndexError):
        return False


def stderr_joins_the_data():
    """Whether a line on stderr would land inside output a program may read: stdout and
    stderr are one pipe or socket (`2>&1 | jq`, `$(... 2>&1)`, a program reading both over
    one socket), or one regular file the command line opened (`> out.txt 2>&1`). The
    harness's own output file (a Claude Code tool shell's) and a terminal (agy's) do not
    count: the agent reads those as text."""
    try:
        out, err = os.fstat(1), os.fstat(2)
    except OSError:
        return False
    key = (out.st_dev, out.st_ino)
    if key != (err.st_dev, err.st_ino):
        return False
    if stat.S_ISFIFO(out.st_mode) or stat.S_ISSOCK(out.st_mode):
        return True
    if stat.S_ISREG(out.st_mode):
        return not harness_output_file(key)
    return False


def home(env):
    return env.get("HOME") or str(Path.home())


def find_real(tool, env):
    """The first `tool` on PATH outside this directory, as PATH spells it."""
    here = os.path.realpath(HERE)
    for entry in env.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        try:
            if os.path.realpath(entry) == here:
                continue
        except OSError:
            continue
        path = os.path.join(entry, tool)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            if os.path.dirname(os.path.realpath(path)) == here:
                continue
            return path
    return None


def child_env(env, **extra):
    out = dict(env)
    out[NESTED] = "1"
    for key, value in extra.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = value
    return out


def run_real(real, args, env):
    """Replace this process with the real tool (no hints)."""
    os.execve(real, [real, *args], env)


def stamp(paths):
    """Change marker for the files an identity cache depends on (stat only, never read)."""
    out = []
    for p in paths:
        try:
            s = os.stat(p)
            out.append([str(p), s.st_mtime_ns, s.st_size])
        except OSError:
            out.append([str(p), None, None])
    return out


def cache_file(env, name):
    base = env.get("XDG_CACHE_HOME") or os.path.join(home(env), ".cache")
    return Path(base, "hov-stack", "accounts", f"{name}.json")


def cache_load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def cache_save(path, data):
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_name(f".{path.name}.{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def lookup(argv, env):
    """Run an identity listing; its stdout, or None when it fails or hangs."""
    try:
        done = subprocess.run(
            argv,
            env=child_env(env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=LOOKUP_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", "replace")


def leading_words(args):
    """The command words: arguments before the first option."""
    words = []
    for a in args:
        if a.startswith("-"):
            break
        words.append(a)
    return words


def command_words(args, value_flags):
    """The non-option arguments before `--`, wherever the options sit, so `aws --region x
    sts ...` reads as `sts ...`. The value of an option in value_flags written as its own
    argument (`--format json`) is skipped; any other option is taken to have none."""
    words, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a == "--":
            break
        if a.startswith("-"):
            skip = "=" not in a and a in value_flags
            continue
        words.append(a)
    return words


def before_separator(args):
    """The arguments the tool reads itself: what follows `--` belongs to another command
    (`gcloud compute ssh vm -- df -h`)."""
    return args[:args.index("--")] if "--" in args else args


def wants_help(args):
    own = before_separator(args)
    return own[:1] == ["help"] or any(a in ("--help", "-h") for a in own)


def wants_version(args):
    return any(a in ("--version", "-V") for a in before_separator(args))


def with_flag(args, flag):
    """args with `flag` added before a `--`, or at the end."""
    if "--" in args:
        i = args.index("--")
        return [*args[:i], flag, *args[i:]]
    return [*args, flag]


def command_line(tool, args):
    return shlex.join([tool, *args])


def quiet_stdout():
    """Point fd 1 at /dev/null once its reader has left, so later writes and the flush at
    exit succeed and the exit code stays the tool's."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    os.close(devnull)


def write_all(fd, data):
    view = memoryview(data)
    while view:
        try:
            n = os.write(fd, view)
        except BrokenPipeError:
            return False
        view = view[n:]
    return True


def could_drop(pattern, partial):
    """Whether an unfinished stderr line may still turn out to match pattern."""
    probe = pattern.pattern.split(b"\\", 1)[0]
    return partial.startswith(probe) or probe.startswith(partial)


def run_teed(real, args, env, keep_stdout=False, drop_line=None, keep_stderr=True):
    """Run the real tool, passing its output through as it arrives.

    Returns (exit code, stdout head or None, stdout complete?, stderr tail). Stdout is
    inherited unless keep_stdout, in which case it is copied through byte for byte and
    its first STDOUT_HEAD bytes are kept. Stderr is copied through; a whole line
    matching drop_line is left out (gws's keyring notice, on every call). Without
    keep_stderr the tool writes stderr itself, and the tail comes back empty.
    """
    RUN["started"] = True
    proc = subprocess.Popen(
        [real, *args],
        env=env,
        stdout=subprocess.PIPE if keep_stdout else None,
        stderr=subprocess.PIPE if keep_stderr else None,
    )
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda signum, _frame: proc.send_signal(signum))
    head = bytearray()
    overflow = [False]
    tail = bytearray()

    def pump_out():
        while True:
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                break
            room = STDOUT_HEAD - len(head)
            if room > 0:
                head.extend(chunk[:room])
            if len(chunk) > max(room, 0):
                overflow[0] = True
            if not write_all(1, chunk):
                # The reader is gone (`| head -n1`). Close this end too, so the tool's
                # next write fails as it would with no stand-in between, instead of the
                # tool running on into a pipe nobody reads.
                overflow[0] = True
                proc.stdout.close()
                quiet_stdout()
                break

    def pump_err():
        pending = b""
        while True:
            chunk = os.read(proc.stderr.fileno(), 65536)
            if not chunk:
                break
            if drop_line is None:
                out = chunk
            else:
                pending += chunk
                lines = pending.split(b"\n")
                pending = lines.pop()
                kept = [ln for ln in lines if not drop_line.fullmatch(ln)]
                out = b"".join(ln + b"\n" for ln in kept)
                # A prompt without a newline still shows while the tool waits; only
                # what could still become a dropped line is held back.
                if pending and not could_drop(drop_line, pending):
                    out += pending
                    pending = b""
            if out:
                write_all(2, out)
                tail.extend(out)
                del tail[:-STDERR_TAIL]
        if pending and not drop_line.fullmatch(pending):
            write_all(2, pending)
            tail.extend(pending)
            del tail[:-STDERR_TAIL]

    threads = [threading.Thread(target=pump_err)] if keep_stderr else []
    if keep_stdout:
        threads.append(threading.Thread(target=pump_out))
    for t in threads:
        t.start()
    while True:
        try:
            code = proc.wait()
            break
        except KeyboardInterrupt:  # the child got the same SIGINT from the terminal group
            continue
    for t in threads:
        t.join()
    if code < 0:
        code = 128 - code
    RUN["code"] = code
    text = bytes(tail).decode("utf-8", "replace")
    out = bytes(head).decode("utf-8", "replace") if keep_stdout else None
    return code, out, not overflow[0], text



GWS_KEYRING = re.compile(rb"Using keyring backend: \S+")
GWS_READ_HELPERS = {"+triage", "+read", "+agenda", "+meeting-prep", "+standup-report", "+weekly-digest"}
GWS_READ_METHODS = {"list", "get", "export", "search", "query", "batchGet"}
GWS_CREDENTIAL_ENV = ("GOOGLE_WORKSPACE_CLI_TOKEN", "GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE")


class Profile:
    def __init__(self, name, directory, user=None, scopes=None):
        self.name, self.dir, self.user, self.scopes = name, directory, user, scopes

    @property
    def label(self):
        return self.user or f"an unknown account (profile {self.name})"

    @property
    def pick(self):
        """What to pass to --account: the profile name, never the address. A command that
        carries an account's address can trip a privacy guard on the shell; one refused
        `users messages get --account <address>` in the A/B run (harness doc)."""
        return self.name

    @property
    def tagged(self):
        return f"{self.label} (--account {self.name})"


def gws_config_root(env):
    """Where gws keeps its default profile. gws checks ~/.config/gws first whatever
    XDG_CONFIG_HOME says (seen on 0.22.5: an alternate XDG_CONFIG_HOME still read
    ~/.config/gws/credentials.enc), and falls back to an absolute XDG_CONFIG_HOME."""
    home_root = Path(home(env), ".config")
    if (home_root / "gws").is_dir():
        return home_root
    xdg = env.get("XDG_CONFIG_HOME")
    if xdg and xdg.startswith("/") and (Path(xdg) / "gws").is_dir():
        return Path(xdg)
    return home_root


def gws_profile_env(env, directory, nested=True):
    """The environment for a call as one profile. GOOGLE_WORKSPACE_CLI_TOKEN and
    GOOGLE_WORKSPACE_CLI_CREDENTIALS_FILE outrank the config dir in gws, so they go too,
    or the call would run as whatever account they hold."""
    drop = {"GOOGLE_WORKSPACE_CLI_ACCOUNT": None, **dict.fromkeys(GWS_CREDENTIAL_ENV)}
    if nested:
        return child_env(env, GOOGLE_WORKSPACE_CLI_CONFIG_DIR=directory, **drop)
    out = {k: v for k, v in env.items() if k not in drop}
    out["GOOGLE_WORKSPACE_CLI_CONFIG_DIR"] = directory
    return out


def gws_profiles(real, env):
    """Every saved gws login under the config root, default first, with its account."""
    root = gws_config_root(env)
    found = []
    for d in [root / "gws", *sorted(root.glob("gws-*"))]:
        if d.is_dir() and any((d / f).is_file() for f in ("credentials.enc", "credentials.json")):
            found.append(Profile("default" if d.name == "gws" else d.name[4:], str(d)))
    if not found:
        return found
    path = cache_file(env, "gws")
    cache = cache_load(path)
    stale = []
    for p in found:
        mark = stamp([Path(p.dir, "credentials.enc"), Path(p.dir, "credentials.json")])
        row = cache.get(p.dir)
        if isinstance(row, dict) and row.get("stamp") == mark and row.get("user"):
            p.user, p.scopes = row["user"], row.get("scopes")
        else:
            stale.append((p, mark))

    def status(p):
        text = lookup([real, "auth", "status"], gws_profile_env(env, p.dir, nested=False))
        try:
            data = json.loads(text) if text else {}
        except ValueError:
            data = {}
        if isinstance(data, dict) and isinstance(data.get("user"), str):
            p.user, p.scopes = data["user"], data.get("scope_count")

    threads = [threading.Thread(target=status, args=(p,)) for p, _ in stale]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if stale:
        for p, mark in stale:
            if p.user:
                cache[p.dir] = {"stamp": mark, "user": p.user, "scopes": p.scopes}
        cache_save(path, cache)
    return found


def edit_distance_one(a, b):
    if a == b:
        return False
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def gws_take_account(args):
    """(--account value or None, the args without it, a respelling notice or None)."""
    out, value, seen, notice = [], None, 0, None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            out.extend(args[i:])
            break
        name, eq, inline = a.partition("=")
        if name.startswith("--a") and edit_distance_one(name, "--account"):
            notice = f"read {name} as --account"
            name = "--account"
        if name == "--profile":
            raise Usage(
                "gws has no --profile; pick an account with --account <profile, email or all>"
            )
        if name == "--account":
            if eq:
                value = inline
                i += 1
            elif i + 1 < len(args):
                value = args[i + 1]
                i += 2
            else:
                raise Usage("--account needs a value: an email, a profile name, or all")
            seen += 1
            continue
        out.append(a)
        i += 1
    if seen > 1:
        raise Usage("--account is given more than once")
    return value, out, notice


def gws_resolve(value, profiles):
    v = value.strip()
    if v.lower() in ("all", "*"):
        return "all"
    low = v.lower()
    for p in profiles:
        if p.name == v or (p.user and p.user.lower() == low):
            return p
        if v.startswith("/") and os.path.realpath(v) == os.path.realpath(p.dir):
            return p
        if v == os.path.basename(p.dir):
            return p
    local = [p for p in profiles if p.user and p.user.split("@")[0].lower() == low]
    if len(local) == 1:
        return local[0]
    return None


def gws_roster(profiles):
    return ", ".join(p.tagged for p in profiles)


def gws_help_line(real, env):
    """The accounts line on a help call, printed before the help itself so `| head` keeps it.
    gws's own help names none of this: upstream removed --account and `auth list` in 0.7.0."""
    profiles = gws_profiles(real, env)
    if len(profiles) < 2 or not any(p.name == "default" for p in profiles):
        return
    say("gws", f"{len(profiles)} accounts are signed in here: {gws_roster(profiles)}. The plain command runs as "
               f"the default profile. Pick one per call with --account <profile>, every account at once with "
               f"--account all (reads), list them with gws auth list; these come from this host's gws stand-in, "
               f"so the help below does not show them.")


def gws_error(message, lines=()):
    """A gws-shaped validation error: JSON on stdout, text on stderr, exit 3."""
    sys.stdout.write(
        json.dumps({"error": {"code": 400, "message": message, "reason": "validationError"}}, indent=2) + "\n"
    )
    sys.stdout.flush()
    say("gws", f"error: {message}")
    for line in lines:
        tell(f"  {line}\n")
    return 3


def gws_is_listing(args):
    words = leading_words(args)
    if not words:
        return False
    last = words[-1]
    if last.startswith("+"):
        return last in GWS_READ_HELPERS
    return last in ("list", "search", "query") or bool(re.match(r"(list|search)[A-Z]", last))


def gws_is_read(args):
    words = leading_words(args)
    if words[:2] == ["auth", "status"]:
        return True
    if not words or words[0] == "auth":
        return False
    last = words[-1]
    if last.startswith("+"):
        return last in GWS_READ_HELPERS
    return last in GWS_READ_METHODS or bool(re.match(r"(get|list|search)[A-Z]", last))


def gws_looks_empty(args, code, out, complete):
    if code != 0 or out is None or not gws_is_listing(args):
        return False
    s = out.strip()
    if not s:
        return True  # a helper says "No messages found ..." on stderr and prints nothing
    if not complete:
        return False
    try:
        data = json.loads(s)
    except ValueError:
        return False
    if data in ([], {}):
        return True
    if isinstance(data, dict):
        if data.get("resultSizeEstimate") == 0:
            return True
        lists = [v for v in data.values() if isinstance(v, list)]
        return bool(lists) and not any(lists)
    return False


def gws_parse(text):
    s = text.strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except ValueError:
        pass
    try:
        return [json.loads(line) for line in s.splitlines() if line.strip()]
    except ValueError:
        return {"text": text}


def gws_format(args):
    """The --format value given before `--`, or None for gws's JSON default."""
    for i, a in enumerate(args):
        if a == "--":
            break
        if a == "--format":
            return args[i + 1] if i + 1 < len(args) else None
        if a.startswith("--format="):
            return a.split("=", 1)[1]
    return None


def gws_fan_out(real, args, env, profiles):
    """Run one read on every profile, in profile order: one JSON envelope by default, or
    each account's own output under a `== account` line when --format asks for text."""
    if not gws_is_read(args):
        what = " ".join(leading_words(args)) or "this command"
        lines = [f"run it on one account: {command_line('gws', ['--account', p.pick, *args])}" for p in profiles]
        return gws_error(
            f"--account all runs reads only (list, get, export, search, +triage, +read, +agenda ...), "
            f"and '{what}' is not one",
            lines,
        )
    if any(a in ("--output", "--upload") or a.startswith(("--output=", "--upload=")) for a in args):
        return gws_error("--account all cannot share one --output or --upload file; run each account on its own")
    results = [None] * len(profiles)
    RUN["started"] = True

    def one(i, p):
        try:
            done = subprocess.run(
                [real, *args],
                env=gws_profile_env(env, p.dir),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
            )
            results[i] = (done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))
        except OSError as exc:
            results[i] = (127, "", str(exc))

    threads = [threading.Thread(target=one, args=(i, p)) for i, p in enumerate(profiles)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    rows, matched, empty, failed, first_bad = [], [], [], [], 0
    for p, (code, out, err) in zip(profiles, results):
        note = "\n".join(ln for ln in err.splitlines() if ln.strip() and not GWS_KEYRING.fullmatch(ln.encode()))
        row = {"account": p.label, "profile": p.name, "exit_code": code}
        if code != 0:
            failed.append(p.label)
            first_bad = first_bad or code
            row["result"] = gws_parse(out)
            row["error"] = note[-2000:]
        else:
            is_empty = gws_looks_empty(args, 0, out, True)
            row["empty"] = is_empty
            row["result"] = gws_parse(out)
            if note:
                row["note"] = note[-2000:]
            (empty if is_empty else matched).append(p.label)
        rows.append(row)
    fmt = gws_format(args)
    try:
        if fmt and fmt != "json":
            for p, row, (code, out, _err) in zip(profiles, rows, results):
                state = f"failed (exit {code})" if code != 0 else "nothing found" if row["empty"] else "results"
                sys.stdout.write(f"== {p.label} (--account {p.name}): {state}\n")
                if out:
                    sys.stdout.write(out if out.endswith("\n") else out + "\n")
                if code != 0 and row.get("error"):
                    tell(f"gws [{p.name}]: {row['error']}\n")
        else:
            envelope = {"accounts": rows, "searched": len(profiles), "with_results": matched, "empty": empty,
                        "failed": failed}
            sys.stdout.write(json.dumps(envelope, indent=2) + "\n")
        sys.stdout.flush()
    except BrokenPipeError:  # the reader left (`| head -c 10`): its exit code is still first_bad
        quiet_stdout()
    parts = [f"ran on {len(profiles)} accounts"]
    if matched:
        parts.append("results in " + ", ".join(matched))
    if empty:
        parts.append("nothing in " + ", ".join(empty))
    if failed:
        parts.append("failed in " + ", ".join(failed))
    if failed or not stderr_joins_the_data():
        say("gws", "; ".join(parts))
    return first_bad


def gws_after(args, chosen, others, code, out, complete, err):
    """The hint after a run that found nothing or failed, naming the accounts not tried."""
    if not others:
        return
    if gws_looks_empty(args, code, out, complete):
        say(
            "gws",
            f"nothing found as {chosen.label}; {len(others)} other account"
            f"{'s were' if len(others) != 1 else ' was'} not searched ({', '.join(p.tagged for p in others)}). "
            f"Search all: {command_line('gws', ['--account', 'all', *args])}",
        )
    elif code in (1, 2):
        say("gws", f"that failed as {chosen.label}; the same call as another account:")
        for p in others:
            tell(f"  {command_line('gws', ['--account', p.pick, *args])}\n")


def gws(real, args, env):
    if env.get(NESTED):
        run_real(real, args, env)
    try:
        value, rest, notice = gws_take_account(args)
    except Usage as exc:
        return gws_error(str(exc), [f"signed in here: {gws_roster(gws_profiles(real, env)) or 'nothing'}",
                                    "list them: gws auth list"])
    words = leading_words(rest)
    if value is None and env.get("GOOGLE_WORKSPACE_CLI_ACCOUNT"):
        value = env["GOOGLE_WORKSPACE_CLI_ACCOUNT"]
    pinned_dir = env.get("GOOGLE_WORKSPACE_CLI_CONFIG_DIR")
    if value is None and (pinned_dir or any(env.get(k) for k in GWS_CREDENTIAL_ENV)):
        run_real(real, rest, env)
    if value is None and (wants_version(rest) or words[:1] == ["schema"]):
        run_real(real, rest, env)
    if value is None and (not rest or wants_help(rest)):
        gws_help_line(real, env)
        run_real(real, rest, env)
    if not rest:
        run_real(real, rest, env)

    profiles = gws_profiles(real, env)
    if notice:
        say("gws", notice)

    if words[:2] == ["auth", "list"]:
        default = next((p for p in profiles if p.name == "default"), None)
        sys.stdout.write(json.dumps({
            "accounts": [
                {"account": p.user, "profile": p.name, "config_dir": p.dir, "default": p is default, "scope_count": p.scopes}
                for p in profiles
            ],
            "select": "gws --account <account, profile or all> <command>",
            "select_env": "GOOGLE_WORKSPACE_CLI_CONFIG_DIR=<config_dir>",
            "config_root": str(gws_config_root(env)),
        }, indent=2) + "\n")
        if not profiles:
            say("gws", f"no saved logins under {gws_config_root(env)}; sign one in with: gws auth login")
        return 0
    if words[:2] == ["auth", "default"]:
        return gws_error(
            "gws keeps no default account to switch; the plain command always uses the default profile",
            [f"pick per call: gws --account <profile> {' '.join(words[2:]) or '<command>'}",
             f"signed in here: {gws_roster(profiles) or 'nothing'}"],
        )

    if value is not None:
        chosen = gws_resolve(value, profiles)
        if chosen is None:
            example = command_line("gws", ["--account", profiles[0].pick, *rest]) if profiles else "gws auth login"
            lines = [f"signed in here: {gws_roster(profiles) or 'nothing (sign in: gws auth login)'}",
                     f"pick one: {example}",
                     "list them: gws auth list"]
            if words[:2] == ["auth", "login"]:
                lines.append("a new account gets its own profile: GOOGLE_WORKSPACE_CLI_CONFIG_DIR="
                             f"{gws_config_root(env)}/gws-<name> gws auth login")
            return gws_error(f"no gws account here matches '{value}'", lines)
        overridden = [k for k in GWS_CREDENTIAL_ENV if env.get(k)]
        if overridden:
            say("gws", f"--account {value} leaves out {' and '.join(overridden)} from the environment for this "
                       f"call, since gws would otherwise run as the account it holds")
        if chosen == "all":
            if not profiles:
                return gws_error("--account all found no saved logins", ["sign in: gws auth login"])
            return gws_fan_out(real, rest, env, profiles)
        env2 = gws_profile_env(env, chosen.dir)
        if words[:1] == ["auth"] or wants_help(rest) or wants_version(rest):
            run_real(real, rest, env2)
        others = [p for p in profiles if p is not chosen]
        code, out, complete, err = run_teed(real, rest, env2, keep_stdout=True, drop_line=GWS_KEYRING)
        gws_after(rest, chosen, others, code, out, complete, err)
        return code

    default = next((p for p in profiles if p.name == "default"), None)
    if default is None or len(profiles) < 2:
        run_real(real, rest, env)
    others = [p for p in profiles if p is not default]
    names = ", ".join(p.tagged for p in others)
    if words[:1] == ["auth"]:
        action = " ".join(words[:2])
        say("gws", f"{action} acts on the default profile ({default.label}); "
                   f"for another account: gws --account <profile> {action} (also signed in here: {names})")
        run_real(real, rest, env)
    if not stderr_joins_the_data():
        say("gws", f"as {default.label} (the default profile), 1 of {len(profiles)} accounts signed in here; "
                   f"also {names}. Pick one with --account <profile>, all at once with --account all (reads), "
                   f"list them with gws auth list.")
    code, out, complete, err = run_teed(real, rest, child_env(env), keep_stdout=True, drop_line=GWS_KEYRING)
    gws_after(rest, default, others, code, out, complete, err)
    return code

GCLOUD_PINS = ("--account", "--configuration", "--impersonate-service-account", "--access-token-file")
GCLOUD_VALUE_FLAGS = {"--project", "--format", "--verbosity", "--region", "--zone", "--location",
                      "--billing-project", "--flags-file", "--flatten", "--filter", "--limit",
                      "--page-size", "--sort-by", "--trace-token"}
GCLOUD_PIN_ENV = (
    "CLOUDSDK_CORE_ACCOUNT",
    "CLOUDSDK_ACTIVE_CONFIG_NAME",
    "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE",
    "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT",
)
GCLOUD_SILENT = {"help", "version", "info", "components", "topic", "config", "init", "feedback",
                 "survey", "cheat-sheet", "auth"}
# Calls an agent makes to learn who it is before it starts: they answer as the active
# account without saying any other is signed in, so they name the others after a success.
GCLOUD_ORIENTATION = (["config", "list"], ["config", "get-value"], ["config", "get"], ["info"])
# Commands that hand the terminal to ssh or a tunnel. A backgrounded ssh (`-- -f`) keeps
# the output pipes open after gcloud exits, so teeing them would hold the call open.
GCLOUD_SESSION = {"ssh", "scp", "start-iap-tunnel", "connect-to-serial-port"}
# The auth commands that answer as an account, and so can fail as the wrong one.
GCLOUD_AUTH_HINTED = {"application-default", "print-access-token", "print-identity-token"}
GCLOUD_DENIED = re.compile(
    r"Reauthentication failed|cannot prompt during non-interactive|problem refreshing your current auth tokens"
    r"|invalid_grant|PERMISSION_DENIED|does not have (?:required )?permission|Permission denied"
    r"|\b403\b|or it may not exist|Request had invalid authentication credentials"
    r"|You do not currently have an active account",
    re.IGNORECASE,
)
GCLOUD_REAUTH = re.compile(
    r"Reauthentication failed|cannot prompt during non-interactive|problem refreshing your current auth tokens|invalid_grant",
    re.IGNORECASE,
)
GCLOUD_EMPTY = re.compile(r"^Listed 0 items\.", re.MULTILINE)
GCLOUD_ADC = re.compile(r"default credentials were not found|Could not automatically determine credentials", re.IGNORECASE)
SERVICE_ACCOUNT = re.compile(r"\.iam\.gserviceaccount\.com$|^[^@]+@developer\.gserviceaccount\.com$")


def gcloud_pinned(args, env):
    for a in args:
        if a == "--":
            break
        if a.split("=", 1)[0] in GCLOUD_PINS:
            return True
    return any(env.get(k) for k in GCLOUD_PIN_ENV)


def gcloud_accounts(real, env):
    """(credentialed accounts in gcloud's order, the active one), from a cached `gcloud auth list`."""
    root = Path(env.get("CLOUDSDK_CONFIG") or os.path.join(home(env), ".config", "gcloud"))
    try:
        active_config = (root / "active_config").read_text(encoding="utf-8").strip() or "default"
    except OSError:
        active_config = "default"
    mark = stamp([root / "credentials.db", root / "active_config", root / "configurations" / f"config_{active_config}"])
    path = cache_file(env, "gcloud")
    cache = cache_load(path)
    key = str(root)
    row = cache.get(key)
    if isinstance(row, dict) and row.get("stamp") == mark and isinstance(row.get("accounts"), list):
        return row["accounts"], row.get("active")
    text = lookup([real, "auth", "list", "--format=json"], env)
    try:
        data = json.loads(text) if text else None
    except ValueError:
        data = None
    if not isinstance(data, list):
        return [], None
    accounts = [d.get("account") for d in data if isinstance(d, dict) and isinstance(d.get("account"), str)]
    active = next((d.get("account") for d in data if isinstance(d, dict) and d.get("status") == "ACTIVE"), None)
    cache[key] = {"stamp": mark, "accounts": accounts, "active": active}
    cache_save(path, cache)
    return accounts, active


def gcloud_roster(accounts, active):
    others = [a for a in accounts if a != active]
    who = (f"{active} is active (calls without --account run as it)" if active
           else "none is active (calls without --account have no identity)")
    return (f"{len(accounts)} accounts are signed in to gcloud here; {who}; "
            f"{'the others are' if active else 'they are'} {', '.join(others)}. "
            f"One call as another: add --account=<account> (gcloud auth list names them).")


def gcloud(real, args, env):
    if env.get(NESTED) or gcloud_pinned(args, env) or wants_version(args):
        run_real(real, args, env)
    if wants_help(args):
        accounts, active = gcloud_accounts(real, env)
        if len(accounts) >= 2:
            say("gcloud", gcloud_roster(accounts, active))
        run_real(real, args, env)
    words = command_words(args, GCLOUD_VALUE_FLAGS)
    adc = words[:2] == ["auth", "application-default"]
    hinted_auth = words[:1] == ["auth"] and words[1:2] and words[1] in GCLOUD_AUTH_HINTED
    orientation = any(words[:len(w)] == w for w in GCLOUD_ORIENTATION)
    if (not words or (words[0] in GCLOUD_SILENT and not hinted_auth and not orientation)
            or GCLOUD_SESSION.intersection(words)):
        run_real(real, args, env)
    if orientation and stderr_joins_the_data():
        run_real(real, args, env)
    accounts, active = gcloud_accounts(real, env)
    if len(accounts) < 2:
        run_real(real, args, env)
    others = [a for a in accounts if a != active]
    if orientation:
        code = run_teed(real, args, child_env(env), keep_stderr=False)[0]
        if code == 0:
            say("gcloud", gcloud_roster(accounts, active))
        return code
    code, _, _, err = run_teed(real, args, child_env(env))
    as_whom = f"{active}, the active account" if active else "no active account"
    if adc and code != 0 and GCLOUD_ADC.search(err):
        say("gcloud", f"Application Default Credentials are not set, but {len(accounts)} accounts are "
                      f"signed in to gcloud. A token from one of them:")
        for a in sorted(accounts, key=lambda a: not SERVICE_ACCOUNT.search(a)):
            tell(f"  gcloud auth print-access-token --account={a}\n")
    elif code != 0 and GCLOUD_DENIED.search(err):
        if GCLOUD_REAUTH.search(err):
            others.sort(key=lambda a: not SERVICE_ACCOUNT.search(a))
        say("gcloud", f"that ran as {as_whom}, and {len(others)} other account"
                      f"{'s are' if len(others) != 1 else ' is'} signed in here. Retry as one of them:")
        for a in others:
            note = "   (service account: no interactive reauthentication)" if SERVICE_ACCOUNT.search(a) else ""
            tell(f"  {command_line('gcloud', with_flag(args, '--account=' + a))}{note}\n")
        tell("  (--account changes this one call; gcloud auth list names every account)\n")
    elif code == 0 and words and words[-1] == "list" and (GCLOUD_EMPTY.search(err) or not stderr_joins_the_data()):
        found = "nothing " if GCLOUD_EMPTY.search(err) else ""
        say("gcloud", f"listed {found}as {as_whom}; {len(others)} other signed-in account"
                      f"{'s' if len(others) != 1 else ''} may list different items: {', '.join(others)}. "
                      f"Another: {command_line('gcloud', with_flag(args, '--account=' + others[0]))}")
    return code


AWS_PIN_ENV = ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_SESSION_TOKEN",
               "AWS_CONTAINER_CREDENTIALS_FULL_URI", "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
               "AWS_WEB_IDENTITY_TOKEN_FILE")
AWS_SILENT = {"help", "configure", "login", "logout", "sso"}
AWS_VALUE_FLAGS = {"--region", "--output", "--endpoint-url", "--query", "--color", "--ca-bundle",
                   "--cli-read-timeout", "--cli-connect-timeout", "--cli-binary-format"}
AWS_DENIED = re.compile(
    r"NoCredentials|Unable to locate credentials|AccessDenied|UnauthorizedOperation|ExpiredToken"
    r"|InvalidClientTokenId|SignatureDoesNotMatch|UnrecognizedClientException|security token included in the request is invalid",
)


def aws_profiles(real, env):
    files = [Path(env.get("AWS_CONFIG_FILE") or os.path.join(home(env), ".aws", "config")),
             Path(env.get("AWS_SHARED_CREDENTIALS_FILE") or os.path.join(home(env), ".aws", "credentials"))]
    mark = stamp(files)
    path = cache_file(env, "aws")
    cache = cache_load(path)
    key = "|".join(str(f) for f in files)
    row = cache.get(key)
    if isinstance(row, dict) and row.get("stamp") == mark and isinstance(row.get("profiles"), list):
        return row["profiles"]
    text = lookup([real, "configure", "list-profiles"], env)
    if text is None:
        return []
    profiles = [line.strip() for line in text.splitlines() if line.strip()]
    cache[key] = {"stamp": mark, "profiles": profiles}
    cache_save(path, cache)
    return profiles


def aws_trailing_help(args):
    """aws reads a last bare `help` as help (`aws s3 help`, `aws s3 ls help`). After an option
    (`--name help`) it is that option's value."""
    return len(args) >= 1 and args[-1] == "help" and (len(args) < 2 or not args[-2].startswith("-"))


def aws_roster(profiles):
    return (f"{len(profiles)} named profile{'s are' if len(profiles) != 1 else ' is'} configured here: "
            f"{', '.join(profiles)}. Without --profile, aws uses its default credential chain; pick one "
            f"per call with --profile <name> (aws configure list-profiles names them).")


def aws(real, args, env):
    if (env.get(NESTED) or wants_version(args)
            or any(a == "--profile" or a.startswith("--profile=") for a in args)):
        run_real(real, args, env)
    if any(env.get(k) for k in AWS_PIN_ENV):
        run_real(real, args, env)
    words = command_words(args, AWS_VALUE_FLAGS)
    if wants_help(args) or aws_trailing_help(args):
        profiles = [p for p in aws_profiles(real, env) if p != "default"]
        if profiles:
            say("aws", aws_roster(profiles))
        run_real(real, args, env)
    configure_list = words[:2] == ["configure", "list"]
    orientation = configure_list or words[:2] == ["sts", "get-caller-identity"]
    if not words or (words[0] in AWS_SILENT and not configure_list):
        run_real(real, args, env)
    if configure_list and stderr_joins_the_data():
        run_real(real, args, env)
    profiles = [p for p in aws_profiles(real, env) if p != "default"]
    if not profiles:
        run_real(real, args, env)
    if configure_list:
        code = run_teed(real, args, child_env(env), keep_stderr=False)[0]
        if code == 0:
            say("aws", "that answered through the default credential chain. " + aws_roster(profiles))
        return code
    code, _, _, err = run_teed(real, args, child_env(env))
    if orientation and code == 0:
        if not stderr_joins_the_data():
            say("aws", "that answered through the default credential chain. " + aws_roster(profiles))
        return code
    if code != 0 and AWS_DENIED.search(err):
        say("aws", f"no profile was given, and {len(profiles)} profile"
                   f"{'s are' if len(profiles) != 1 else ' is'} configured here: {', '.join(profiles)}. "
                   f"Retry with one before signing in again:")
        for p in profiles:
            tell(f"  {command_line('aws', with_flag(args, '--profile=' + p))}\n")
        tell("  (aws configure list-profiles names them; --profile or AWS_PROFILE picks one per call)\n")
    return code


ADAPTERS = {"gws": gws, "gcloud": gcloud, "aws": aws}


def main(argv):
    if not argv or argv[0] not in ADAPTERS:
        tell("usage: standin.py <gws|gcloud|aws> [args ...]\n")
        return 2
    tool, args = argv[0], argv[1:]
    env = dict(os.environ)
    real = find_real(tool, env)
    if real is None:
        say(tool, f"command not found: no {tool} on PATH outside {HERE}")
        return 127
    try:
        return ADAPTERS[tool](real, args, env)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - fail open: a broken hint never costs the agent its command
        if RUN["started"]:
            say(tool, f"account hint failed after the command ran ({type(exc).__name__}: {exc})")
            return RUN["code"] if RUN["code"] is not None else 1
        say(tool, f"account hints unavailable ({type(exc).__name__}: {exc}); running {real} unchanged")
        run_real(real, args, env)
        return 127


def finish(code):
    """The tool's exit code, even when the reader left before Python flushed what the stand-in
    wrote to stdout itself (`gws auth list | head -1`): a failed flush at interpreter exit
    turns any code into 120. What could not be written goes to /dev/null instead."""
    if sys.stdout is None:  # stdout was closed (`>&-`): nothing is buffered
        return code
    try:
        sys.stdout.flush()
    except (OSError, ValueError):
        try:
            quiet_stdout()
        except OSError:
            pass
    return code


if __name__ == "__main__":
    sys.exit(finish(main(sys.argv[1:])))
