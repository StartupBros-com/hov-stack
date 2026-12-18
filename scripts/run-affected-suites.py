#!/usr/bin/env python3
"""Run this repository's CI steps on this host, in front of CI.

Read .github/workflows/ci.yml (or --workflow), in job and step order.
Checkout, setup actions and provisioning commands are skipped. Other actions,
CI-only conditions, non-bash shells and commands that cannot run here are
reported. Single-line bash/python3/node/uv commands run once per run text,
with the step's env and working-directory. Lint commands come from the workflow.

A thread pool of --jobs runs suites under CI's bash -eo pipefail shell, with
umask 022, process groups and a per-suite timeout (default: 1800 seconds).
Interrupts kill children too. Logs live in a unique /tmp directory, removed
after every executed suite passes unless --keep-scratch was given.

Before any suite starts the run refuses (exit 2, no record) when /tmp, $TMPDIR,
$HOME or the repository has less free space than --min-free-mb (default 2048,
or $AFFECTED_SUITES_MIN_FREE_MB; 0 turns it off). Parallel suites that fill the
disk make every later mktemp fail, and a suite that missed the failure once ran
`rm -rf /home`. The floor is checked once, at the start; it is not a watchdog
for a run that fills the disk later.

The default runs trusted suites with the real $HOME and host tools. Suites
writing shared host state (~/.claude, user units, docker, fixed /tmp paths)
can collide; run those with --jobs 1. CI remains the gate on every run.

--disposable runs the normal plan offline in one temporary Linux job, from
committed HEAD only (including its history, never local edits). Direct steps
and shard workers share a writable copy. No host retry or saved result; only
console diagnostics survive. Requires /usr/bin/bwrap and user namespaces.

--protected runs only the supported offline Bash suites. Each gets a private
64 MiB /tmp, empty HOME, read-only copies of declared inputs and no network.
Requires Linux user namespaces and /usr/bin/bwrap. A failed launch or suite is
never retried on the host. Use --protected --read REV for these separate subset
records. This protects against accidents in trusted tests, not hostile code.

A clean committed head with an origin can record its result for --read;
--no-lint and CLAUDE_LOOP_GUARD=1 refuse records. --applies checks for a draft
aggregate in the tree's or base ref's workflow. Records retain unrun steps as
partial evidence. Exit codes: 0 every executed suite passed or --dry-run;
1 a suite failed; 2 bad arguments, workflow, file or git state, or free disk
under the floor; 3 nothing runnable; 4 --read found no record; 130 interrupted.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import BinaryIO

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# Single-line commands supported on a developer host.
RUNNABLE_PREFIXES = ("bash ", "python3 ", "node ", "uv run ")
FORBIDDEN_TOKENS = (
    "sudo ",
    "apt-get",
    "dcg/install.sh",
    "$GITHUB_",
    "${GITHUB_",
    "$RUNNER_",
    "${RUNNER_",
    "${{",
    "::group::",
)
# A bare step carrying one of these provisions the runner; it is CI's own and
# is never listed as "not run locally".
PROVISION_TOKENS = ("sudo ", "apt-get", "dcg/install.sh")
# A CI step that appends NAME=value to $GITHUB_ENV hands NAME to every later
# step of its job. The runner never runs such a step, so a suite that reads
# NAME would run here without it and read red (usage-source-roots.test.py
# raised on a missing CODEX_CLOUD_CCUSAGE_BIN, dotfiles#1598).
ENV_EXPORT_RE = re.compile(r"""["'\s]([A-Z][A-Z0-9_]*)=""")
# The shell GitHub gives a run: step with no shell: key on a Linux runner, so a
# pipeline fails here exactly when it fails there.
CI_SHELL = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c"]

Plan = list[tuple[str, str, Path, dict]]  # label, cmd, cwd, env
Report = list[tuple[str, str]]  # label, reason


class UsageError(Exception):
    """Bad arguments, workflow, file or git state: exit 2."""


class Step:
    def __init__(self, name: str, run: str, wd: str | None, env: dict):
        self.name = name
        self.run = run
        self.wd = wd
        self.env = env

    def runnable_reason(self) -> str | None:
        """None when the step can run here, else why it is reported instead."""
        text = self.run.strip()
        if "\n" in text:
            return "multi-line CI step"
        for tok in FORBIDDEN_TOKENS:
            if tok in text:
                return f"CI step uses {tok.strip()}"
        if not text.startswith(RUNNABLE_PREFIXES):
            return "CI step is not a bash/python3/node/uv command"
        return None

    def is_provisioning(self) -> bool:
        return any(tok in self.run for tok in PROVISION_TOKENS)

    def label(self) -> str:
        return self.name or self.run.strip().splitlines()[0]


def load_workflow(path: Path) -> dict:
    import yaml

    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, RecursionError) as exc:
        raise UsageError(str(exc)) from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), dict):
        raise UsageError("workflow must contain jobs")
    return doc


def workflow_steps(doc: dict):
    """Every step paired with its job's condition, in workflow order."""
    for job in doc["jobs"].values():
        for step in job.get("steps") or []:
            yield step, job.get("if")


def ci_env_exports(doc: dict) -> dict[str, str]:
    """NAME -> the CI step that exports it through $GITHUB_ENV."""
    exports: dict[str, str] = {}
    for job in (doc.get("jobs") or {}).values():
        for st in job.get("steps") or []:
            run = st.get("run")
            if isinstance(run, str) and "GITHUB_ENV" in run:
                for name in ENV_EXPORT_RE.findall(run):
                    exports.setdefault(
                        name, str(st.get("name") or run.strip().splitlines()[0])
                    )
    return exports


def ci_provided(cmd: str, cwd: Path, env: dict, exports: dict[str, str]) -> list[str]:
    """The CI-exported names a suite reads that this host does not set, from
    its command and the files the command names. Decided before anything
    runs, so a real failure is never reported as not run."""
    missing = [n for n in exports if n not in os.environ and n not in env]
    if not missing:
        return []
    texts = [cmd]
    for tok in cmd.split():
        path = cwd / tok
        if path.is_file():
            try:
                texts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    text = "\n".join(texts)
    return sorted(n for n in missing if re.search(rf"\b{re.escape(n)}\b", text))


def lint_commands(bare: list[Step]) -> list[tuple[str, str, Step]]:
    """(label, command, step) for the bash -n loop and the shellcheck line,
    taken verbatim from the workflow's own run text so the operand lists
    never drift from CI's."""
    out: list[tuple[str, str, Step]] = []
    for st in bare:
        for line in st.run.splitlines():
            s = line.strip()
            if s.startswith("for f in ") and "bash -n" in st.run:
                operands = s[len("for f in ") :].split(";")[0].strip()
                out.append(
                    (
                        "bash -n",
                        f'for f in {operands}; do bash -n "$f" || exit 1; done',
                        st,
                    )
                )
            elif s.startswith("shellcheck -S error"):
                out.append(("shellcheck", s, st))
    return out


# Each entry is also the complete set of checkout files visible to that test.
# Do not discover by running the checkout's shard script on the host.
PROTECTED_INPUTS: dict[str, tuple[str, ...]] = {
    "tests/vastai.test.sh": ("bin/vastai", "bin/vast-ssh", "bin/vastai_wrap.py"),
    "tests/doctor-sites-symlink-dedupe.test.sh": ("scripts/harness-doctor.sh",),
    "tests/marketplace-repin-merge.test.sh": ("scripts/marketplace-repin-merge.sh",),
    "tests/merge-freeze.test.sh": (
        "scripts/merge-freeze.sh",
        "scripts/lib/gh-repo-helpers.sh",
    ),
    "tests/update-skills.test.sh": ("scripts/update-skills.sh",),
    "tests/papers-no-pycache.test.sh": (
        "skills-patches/papers/scripts/paper_search.py",
    ),
    "tests/overlay-env.test.sh": ("lib/overlay.sh", "scripts/update-mcp-servers.sh"),
    "tests/deferral-watchlist.test.sh": (
        "scripts/deferral-watch.sh",
        "harness/deferral-watchlist.tsv",
    ),
    "tests/system-unit-render.test.sh": ("sync.sh", "systemd-system/zram-swap.service"),
    "tests/group-timeout.test.sh": ("scripts/lib/group-timeout.sh",),
    "tests/migration-targets.test.sh": (
        "scripts/migration-targets.sh",
        "scripts/migration-apply.sh",
        "tests/fixtures/migration-targets.json",
        "config/migration-targets.example.json",
        "config/supabase-projects.example.json",
    ),
}
# Authorize suites by exact name, never by what happens to be in tests/.
# Directory inputs include new tracked files (not just yesterday's reads).
GROUPED_INPUTS: dict[str, tuple[str, ...]] = {
    **dict.fromkeys(
        (
            "tests/onfailure-coverage.test.sh",
            "tests/unit-path-coverage.test.sh",
            "tests/units-declared.test.sh",
        ),
        ("sync.sh", "lib/manifest.sh", "systemd/", "systemd-system/"),
    ),
    **dict.fromkeys(
        (
            "tests/doctor-instruction-scope.test.sh",
            "tests/doctor-orphan-hook-retired-stub.test.sh",
            "tests/doctor-papercut-coverage-and-stray-git.test.sh",
            "tests/harness-doctor-attribution.test.sh",
            "tests/harness-doctor-dcg-path.test.sh",
            "tests/harness-doctor-parked-checkout.test.sh",
            "tests/harness-doctor-plan-mode-deny.test.sh",
            "tests/harness-doctor-skill-collision.test.sh",
            "tests/harness-doctor-skill-overrides.test.sh",
            "tests/failed-unit-sweep.test.sh",
        ),
        (
            "scripts/harness-doctor.sh",
            "lib/",
            "scripts/lib/",
            "hooks/lib/",
            "hooks/PostToolUse/",
        ),
    ),
    **dict.fromkeys(
        (
            "tests/floor-assert.test.sh",
            "tests/memory-plan-exclude-parity.test.sh",
            "tests/migration-apply-version-parse.test.sh",
            "tests/needs-human.test.sh",
            "tests/wt-free-space.test.sh",
        ),
        (
            "lib/",
            "scripts/lib/",
            "sync.sh",
            "scripts/dcg-update.sh",
            "scripts/escalation-exceptions.json",
            "scripts/memory-audit.py",
            "scripts/migration-apply.sh",
            "scripts/needs-human.sh",
            "scripts/wt-new.sh",
        ),
    ),
}
BWRAP = "/usr/bin/bwrap"


def check_setup(cancelled: threading.Event | None) -> None:
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("cancelled during protected input setup")


def tracked_listing(
    repo: Path, roots: tuple[str, ...], cancelled: threading.Event | None
) -> bytes:
    # A partial directory can give an all-clear on a broken new service. Ask
    # for untracked names too (including ignored files), but never open them.
    args = [
        "/usr/bin/git",
        "--no-optional-locks",
        "--literal-pathspecs",
        "ls-files",
        "-z",
        "-t",
        "--stage",
        "--others",
        "--exclude=scripts/lib/__pycache__/*.pyc",
        "--error-unmatch",
        "--",
        *roots,
    ]
    check_setup(cancelled)
    with subprocess.Popen(
        args,
        cwd=repo,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        start_new_session=True,
    ) as proc:
        assert proc.stdout is not None
        try:
            deadline = time.monotonic() + 10
            poller = select.poll()
            poller.register(proc.stdout, select.POLLIN)
            listing = bytearray()
            while time.monotonic() < deadline:
                check_setup(cancelled)
                if not poller.poll(100):
                    continue
                chunk = os.read(proc.stdout.fileno(), 16384)
                if not chunk:
                    if proc.wait(timeout=1) != 0:
                        raise OSError(
                            "cannot enumerate protected inputs in the Git index"
                        )
                    return bytes(listing)
                listing.extend(chunk)
                if len(listing) > 128 * 1024:
                    raise OSError("protected input listing exceeds 128 KiB")
            raise OSError("protected input discovery timed out")
        except subprocess.TimeoutExpired as exc:
            raise OSError("protected input discovery timed out") from exc
        finally:
            if proc.poll() is None:
                kill_group(proc)


def protected_inputs(
    repo: Path, suite: str, cancelled: threading.Event | None = None
) -> tuple[str, ...]:
    if suite in PROTECTED_INPUTS:
        return (suite, *PROTECTED_INPUTS[suite])
    roots = (suite, *GROUPED_INPUTS[suite])
    listing = tracked_listing(repo, roots, cancelled)
    files = []
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        meta, _, name = entry.partition(b"\t")
        if not re.fullmatch(rb"H 100(?:644|755) [0-9a-f]+ 0", meta):
            raise OSError(
                "untracked, linked or unresolved protected input; check git status --ignored"
            )
        path = os.fsdecode(name)
        if set(path.split("/")) & {"", ".", "..", ".git"} or not any(
            path.startswith(root) if root.endswith("/") else path == root
            for root in roots
        ):
            raise OSError("unexpected protected input path")
        files.append(path)
    if not files or len(files) > 256:
        raise OSError("expected 1 to 256 files in a protected group")
    return tuple(files)


# These two scripts announce completion without reporting assertion counts.
COMPLETION_LINES = {
    "tests/system-unit-render.test.sh": "ok — system unit templates: render for this account, unrender on push",
    "tests/migration-targets.test.sh": (
        "ok — migration targets: default + 4 mappings + 12 exact legacy identities + "
        "unknown rejection + missing/malformed map fails closed + overlay then XDG resolution + example parses"
    ),
}


def positive_summary(log: Path, suite: str) -> bool:
    # Check the final nonempty line: a helper's earlier success is not enough.
    last = b""
    with log.open("rb") as lines:
        for line in lines:
            if re.match(rb"\s*(?:skip(?:ped)?|fail(?:ed)?)\b", line, re.IGNORECASE):
                return False
            if line.strip():
                last = line.strip()
    if suite in COMPLETION_LINES:
        return last == COMPLETION_LINES[suite].encode()
    if suite == "tests/group-timeout.test.sh":
        # The three timer-failure checks depend on setsid; 67 are unconditional.
        counts = re.fullmatch(rb"([1-9][0-9]*)/\1 passed", last)
        return bool(counts and len(counts[1]) <= 9 and int(counts[1]) >= 67)
    if suite == "tests/update-skills.test.sh":
        # Three checks per rejected argument, plus two for an actual invocation.
        counts = re.fullmatch(
            "ok — update-skills: ".encode() + rb"([1-9][0-9]*)/\1 assertions passed",
            last,
        )
        return bool(counts and len(counts[1]) <= 9 and int(counts[1]) >= 11)
    if suite == "tests/papers-no-pycache.test.sh":
        counts = re.fullmatch(
            r"ok — papers no-pycache: ([1-9][0-9]*)/\1 assertions passed \(floor ([1-9][0-9]*)\)".encode(),
            last,
        )
        return bool(
            counts
            and max(map(len, counts.groups())) <= 9
            and int(counts[1]) >= int(counts[2]) >= 7
        )
    # Reject a positive count belonging to a helper instead of the suite.
    name = Path(suite).name.removesuffix(".test.sh")
    title = last.partition(b": ")[0].decode(errors="replace").removeprefix("ok — ")
    aliases = {
        "vastai": "vastai.test.sh",
        "needs-human": "needs-human.sh",
        "memory-plan-exclude-parity": "memory plan/push exclude parity",
        "doctor-papercut-coverage-and-stray-git": "doctor papercut coverage + stray .git",
    }
    if title.lower().replace(" ", "-") != aliases.get(name, name).replace(" ", "-"):
        return False
    # This suite reports policy exemptions, not skipped assertions.
    if suite == "tests/unit-path-coverage.test.sh" and last.startswith(
        b"unit-path-coverage: "
    ):
        last = last.partition(b"; skipped: ")[0]
    return bool(
        re.search(rb": ([1-9][0-9]*)(?:/\1 assertions passed| passed, 0 failed)$", last)
    )


def protected_plan(
    plan: Plan, repo: Path, not_run: Report, selected: list[str]
) -> Plan:
    # Sharding depends on the size of *every* discovered suite. Only replace a
    # complete set; a lone shard does not authorize all of our test commands.
    shards = {f"bash tests/run-claude-tests.sh --shard {i}/3" for i in (1, 2, 3)}
    eligible = {cmd for _, cmd, _, _ in plan}
    whole = shards <= eligible
    direct = {f"bash {path}": path for path in (*PROTECTED_INPUTS, *GROUPED_INPUTS)}
    for label, cmd, _, _ in plan:
        if cmd in direct:
            continue
        reason = "outside the protected profile"
        if whole and cmd in shards:
            reason = (
                "full shard not run; only the listed protected suites run individually"
            )
        not_run.append((label, reason))

    excluded = set()
    skips = "tests/claude-tests.skips"
    try:
        skip_fd = open_input(repo, skips)
    except FileNotFoundError:
        skip_fd = None
    if skip_fd is not None:
        with os.fdopen(skip_fd, encoding="utf-8") as entries:
            for line in entries:
                if not line.strip() or line.startswith("#"):
                    continue
                fields = line.rstrip("\n").split("\t")
                if (
                    len(fields) < 3
                    or fields[0] not in ("skip", "xfail")
                    or not fields[1]
                ):
                    raise UsageError(f"invalid suite exclusion in {skips}")
                excluded.add(fields[1])

    suites: Plan = []
    for cmd, path in direct.items():
        if not whole and cmd not in eligible:
            continue
        if cmd not in selected:
            selected.append(cmd)
        if path in excluded:
            not_run.append((cmd, "listed in tests/claude-tests.skips"))
        else:
            suites.append((cmd, cmd, repo, {}))
    return suites


def open_input(repo: Path, path: str) -> int:
    """Pin a regular input without following a symlink at any level."""
    flags = os.O_RDONLY | os.O_NOFOLLOW
    with ExitStack() as dirs:
        parent = os.open(repo, flags | os.O_DIRECTORY)
        dirs.callback(os.close, parent)
        *parts, name = Path(path).parts
        for part in parts:
            parent = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            dirs.callback(os.close, parent)
        fd = os.open(name, flags | os.O_NONBLOCK, dir_fd=parent)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError(f"not a regular input: {path}")
        return fd


# Bound simultaneous descriptor setup, not parallel suite execution. Each
# grouped launch can briefly hold 256 input FDs in the parent.
_input_slots = threading.BoundedSemaphore(2)


def offline_view(*, nested: bool = False) -> list[str]:
    if sys.platform != "linux":
        raise OSError("offline execution requires Linux and bubblewrap")
    # Whole jobs can themselves test --protected. Leaf suites never need this.
    args = [
        BWRAP,
        "--unshare-all",
        "--unshare-user",
        *([] if nested else ["--disable-userns"]),
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/usr",
        "/usr",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--dir",
        "/home",
        "--dir",
        "/repo",
        "--symlink",
        str(Path("/usr/bin/awk").resolve()),
        "/etc/alternatives/awk",
    ]
    for name in ("bin", "lib", "lib64"):
        args.extend(["--symlink", f"usr/{name}", f"/{name}"])
    return args


def start_protected(
    repo: Path, cmd: str, log: BinaryIO, cancelled: threading.Event | None = None
) -> subprocess.Popen[bytes]:
    suite = cmd.removeprefix("bash ")
    args = offline_view()
    with _input_slots, ExitStack() as inputs:
        paths = protected_inputs(repo, suite, cancelled)
        fds = []
        for path in paths:
            check_setup(cancelled)
            fd = open_input(repo, path)
            inputs.callback(os.close, fd)
            info = os.fstat(fd)
            if suite in GROUPED_INPUTS and info.st_nlink != 1:
                raise OSError("protected group input is hard-linked or unlinked")
            fds.append(fd)
            # --file copies before exec. A read-only bind still follows host
            # writes to that inode while the test runs.
            mode = "0555" if info.st_mode & 0o111 else "0444"
            args.extend(["--perms", mode, "--file", str(fd), f"/repo/{path}"])
        args.extend(
            [
                "--perms",
                "0700",
                "--size",
                "67108864",
                "--tmpfs",
                "/tmp",
                "--dir",
                "/tmp/home",
                "--remount-ro",
                "/",
                "--chdir",
                "/repo",
                "--",
                *CI_SHELL,
                cmd,
            ]
        )
        check_setup(cancelled)
        return subprocess.Popen(
            args,
            cwd="/",
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            pass_fds=fds,
            start_new_session=True,
            env={
                "PATH": "/usr/bin:/bin",
                "LC_ALL": "C",
                "HOME": "/tmp/home",
                "TMPDIR": "/tmp",
            },
        )


# Every suite process still running, so an interrupt can kill their process
# groups: a suite started in its own session never sees the terminal's Ctrl-C.
_live: set[subprocess.Popen] = set()
_live_lock = threading.Lock()


def kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


def kill_live() -> int:
    with _live_lock:
        procs = list(_live)
    for proc in procs:
        kill_group(proc)
    return len(procs)


def job_step(cmd: str, deadline: float) -> int:
    """Supervise just one step inside the job, including orphaned shard workers."""
    import ctypes

    # timeout(1) and setsid create new process groups. Adopt their orphans in
    # this single-threaded process, never in the pool shared with other steps.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot supervise disposable step")
    children = Path("/proc/thread-self/children")
    children.read_text()  # Require child enumeration before starting the suite.
    # A suite can wait for a process group to disappear before exiting. Reap
    # orphans as they exit, not only after the suite finishes. Block SIGCHLD
    # before spawning so no exit is lost between waitpid and sigtimedwait.
    exited = {signal.SIGCHLD}
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, exited)
    try:
        shell = os.posix_spawnp(
            CI_SHELL[0],
            CI_SHELL + [cmd],
            os.environ,
            setsigmask=previous,
            setsigdef=(signal.SIGPIPE, signal.SIGXFSZ),
        )
        while True:
            pid, status = os.waitpid(-1, os.WNOHANG)
            if pid == shell:
                return os.waitstatus_to_exitcode(status)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print("run-affected-suites: step timed out", file=sys.stderr)
                return 124
            if pid == 0:
                signal.sigtimedwait(exited, remaining)
    finally:
        # Reap each generation before looking for newly adopted children.
        # No other thread reaps them, so an observed PID cannot be reused.
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid == 0:
                for child in children.read_text().split():
                    os.kill(int(child), signal.SIGKILL)
                os.waitpid(-1, 0)


def run_one(
    label: str,
    cmd: str,
    cwd: Path,
    env: dict,
    log_path: Path,
    timeout: int,
    *,
    protected: bool = False,
    inside_job: bool = False,
    cancelled: threading.Event | None = None,
) -> tuple[str, int, float]:
    """Run one suite under CI's shell in its own process group so a timeout
    or an interrupt kills the suite's children too, not only the bash that
    started them."""
    start = time.monotonic()
    with open(log_path, "wb") as fh:
        try:
            if protected:
                proc = start_protected(cwd, cmd, fh, cancelled)
            else:
                argv = CI_SHELL + [cmd]
                if inside_job:
                    argv = [
                        sys.executable,
                        "-IB",
                        "-c",
                        "import runpy, sys; sys.exit(runpy.run_path('/input/runner.py')['job_step'](sys.argv[1], float(sys.argv[2])))",
                        cmd,
                        str(start + timeout),
                    ]
                proc = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            fh.write(f"run-affected-suites: could not start: {exc}\n".encode())
            return label, 126, time.monotonic() - start
        with _live_lock:
            _live.add(proc)
            # The signal may have landed between Popen and registration.
            if cancelled is not None and cancelled.is_set():
                kill_group(proc)
        try:
            try:
                # The step enforces its original deadline. Give its supervisor
                # a bounded interval to reap children before reusing the job.
                rc = proc.wait(timeout=timeout + 2 if inside_job else timeout)
            except subprocess.TimeoutExpired:
                if inside_job:
                    print(
                        "affected-suites: step cleanup stalled; abandoning disposable job",
                        file=sys.stderr,
                        flush=True,
                    )
                    os._exit(124)  # End the outer PID namespace, not just one group.
                kill_group(proc)
                proc.wait()
                fh.write(
                    f"\nrun-affected-suites: timed out after {timeout}s; process group killed\n".encode()
                )
                rc = 124
        finally:
            with _live_lock:
                _live.discard(proc)
        if protected and rc == 0:
            fh.flush()
            if not positive_summary(log_path, cmd.removeprefix("bash ")):
                fh.write(
                    b"\nrun-affected-suites: missing positive assertion summary or completion, or explicit skip/failure\n"
                )
                rc = 1
    return label, rc, time.monotonic() - start


def tail(path: Path, lines: int = 60) -> str:
    try:
        data = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(data[-lines:])


def remove_scratch(scratch: Path, created: os.stat_result) -> None:
    """Remove only the /tmp directory this run created, never a replacement."""
    if scratch.parent != Path("/tmp") or not scratch.name.startswith(
        "run-affected-suites."
    ):
        return
    try:
        current = scratch.lstat()
        if scratch.resolve().parent != Path("/tmp") or (
            current.st_dev,
            current.st_ino,
        ) != (created.st_dev, created.st_ino):
            return
        shutil.rmtree(scratch)
    except OSError as exc:
        print(
            f"affected-suites: could not remove scratch {scratch}: {exc}",
            file=sys.stderr,
        )


# dotfiles#1598: a draft's evidence is this run's result, recorded against the
# commit it tested. One JSON record per commit plus the suites' combined log,
# outside the owner's fenced state root so a fix session can record and the
# owner can read. Readers ask --applies before taking a draft path and --read
# for the record at a head.
RECORD_SCHEMA = 1
RECORD_KEEP_DAYS = 14
READ_ABSENT_EXIT = 4  # 3 stays the nothing-runnable exit
DRAFT_CONTEXT = "Harness suites (draft)"


def record_root(protected: bool = False) -> Path:
    # Draft readers accept even partial results. Never replace that evidence
    # with a successful run of the smaller protected set (or vice versa).
    name = "protected-suites" if protected else "local-suites"
    return Path.home() / ".claude" / ".loop-state" / name


def origin_slug(repo: Path) -> str | None:
    """owner--repo from the origin remote, lowercased like pr-owner's keys."""
    try:
        url = subprocess.check_output(
            ["git", "remote", "get-url", "origin"],
            cwd=repo,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    m = re.search(r"[:/]([^/:]+)/([^/]+?)(?:\.git)?/?$", url)
    if not m:
        return None
    return f"{m.group(1)}--{m.group(2)}".lower()


def resolve_commit(repo: Path, rev: str) -> str | None:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
                cwd=repo,
                text=True,
                stderr=subprocess.DEVNULL,
            ).strip()
            or None
        )
    except (OSError, subprocess.CalledProcessError):
        return None


class Recorder:
    """Record a clean committed head when the full local plan was requested."""

    def __init__(self, repo: Path, args: argparse.Namespace):
        self.repo = repo
        self.args = args
        self.sha: str | None = None
        self.dir: Path | None = None
        self.why_not: str | None = None
        # The record stands in for CI's suites at this commit, and CI runs the
        # bash -n and shellcheck steps; a run without them proves less.
        if args.no_lint:
            self.why_not = "--no-lint skips the lint steps CI runs at this commit"
            return
        # The suites that drive pr-owner and the pro-gate loop refuse under the
        # loop-authority fence by design, so a fenced fix session would record
        # them red. pr-owner.sh refuses the fence, so the owner runs unfenced and
        # records the head itself when no record exists.
        if os.environ.get("CLAUDE_LOOP_GUARD") == "1":
            self.why_not = "CLAUDE_LOOP_GUARD=1: suites that refuse under the loop-authority fence would read red; the PR owner records this commit unfenced"
            return
        slug = origin_slug(repo)
        if not slug:
            self.why_not = "no GitHub origin remote to key the record by"
            return
        self.sha = resolve_commit(repo, "HEAD")
        if not self.sha:
            self.why_not = "HEAD does not resolve to a commit"
            return
        try:
            # Read-only probes must not take index.lock: a probe killed mid-write leaves a
            # zero-byte lock that dcg will not let an agent remove (dotfiles#1590).
            dirty = subprocess.check_output(
                ["git", "--no-optional-locks", "status", "--porcelain"],
                cwd=repo,
                text=True,
            )
        except (OSError, subprocess.CalledProcessError):
            dirty = "?"
        if dirty.strip():
            self.why_not = "the working tree has uncommitted or untracked changes, so this run did not test HEAD alone"
            return
        self.dir = record_root(args.protected) / slug

    def write(
        self,
        selected: list[str],
        results: list[tuple[str, int, float]],
        not_run: Report,
        log_names: dict[str, Path] | None = None,
    ) -> None:
        if self.why_not or self.dir is None or self.sha is None:
            print(f"local result not recorded: {self.why_not}")
            return
        if resolve_commit(self.repo, "HEAD") != self.sha:
            print("local result not recorded: HEAD moved during the run")
            return
        failed = sorted(label for label, rc, _ in results if rc != 0)
        outcome = "fail" if failed else ("partial" if not_run else "pass")
        record = {
            "schema": RECORD_SCHEMA,
            "repo": self.dir.name,
            "sha": self.sha,
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "host": socket.gethostname(),
            "base_ref": self.args.base_ref,
            "selected": selected,
            "ran": [
                {"suite": label, "exit": rc, "seconds": round(secs, 1)}
                for label, rc, secs in results
            ],
            "failed": failed,
            "not_run": [{"suite": key, "reason": why} for key, why in not_run],
            "outcome": outcome,
        }
        if self.args.protected:
            record["completion_policy"] = "suite-footer"
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        log_path = self.dir / f"{self.sha}.log"
        record["log"] = str(log_path)
        parts: list[str] = []
        for label, rc, secs in results:
            body = ""
            if log_names and label in log_names:
                try:
                    body = log_names[label].read_text(
                        encoding="utf-8", errors="replace"
                    )
                except OSError:
                    body = "(log unreadable)\n"
            parts.append(f"=== {label} (exit {rc}, {secs:.1f}s) ===\n{body}")
        atomic_write(log_path, "".join(parts))
        out = self.dir / f"{self.sha}.json"
        atomic_write(out, json.dumps(record, indent=2) + "\n")
        prune_records(self.dir, keep=(out, log_path))
        print(f"local result recorded: {outcome} at {out}")


def atomic_write(path: Path, data: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def prune_records(directory: Path, keep: tuple[Path, ...]) -> None:
    cutoff = time.time() - RECORD_KEEP_DAYS * 86400
    for entry in directory.iterdir():
        if entry in keep or entry.suffix not in (".json", ".log"):
            continue
        try:
            if entry.stat().st_mtime < cutoff:
                entry.unlink()
        except OSError:
            pass


def read_record(repo: Path, rev: str, protected: bool = False) -> int:
    sha = resolve_commit(repo, rev)
    if not sha:
        print(
            f"affected-suites: {rev} does not resolve to a commit in {repo}",
            file=sys.stderr,
        )
        return 2
    slug = origin_slug(repo)
    if not slug:
        print(f"affected-suites: {repo} has no GitHub origin remote", file=sys.stderr)
        return 2
    path = record_root(protected) / slug / f"{sha}.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return READ_ABSENT_EXIT
    except (OSError, ValueError) as exc:
        print(f"affected-suites: unreadable record {path}: {exc}", file=sys.stderr)
        return 2
    if protected and (
        not isinstance(record, dict)
        or record.get("completion_policy") != "suite-footer"
    ):
        print(
            "affected-suites: historical protected record; suite completion was not verified",
            file=sys.stderr,
        )
    print(json.dumps(record))
    return 0


def gate_applies(repo: Path, base_ref: str = "origin/main") -> bool:
    """Find the draft aggregate in the tree or the base workflow."""
    import yaml

    rel = ".github/workflows/ci.yml"
    docs = []
    # Either side can carry the gate when the other is absent or unreadable.
    with suppress(OSError, UsageError, ValueError, yaml.YAMLError):
        docs.append(load_workflow(repo / rel))
    with suppress(
        OSError,
        subprocess.CalledProcessError,
        ValueError,
        RecursionError,
        yaml.YAMLError,
    ):
        base = subprocess.run(
            ["git", "show", f"{base_ref}:{rel}"],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        docs.append(yaml.safe_load(base.stdout) or {})
    return any(
        DRAFT_CONTEXT in str((job or {}).get("name") or "")
        for doc in docs
        for job in ((doc.get("jobs") if isinstance(doc, dict) else None) or {}).values()
    )


MIN_FREE_MB_ENV = "AFFECTED_SUITES_MIN_FREE_MB"
DEFAULT_MIN_FREE_MB = 2048


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--repo",
        default=str(REPO_ROOT),
        help="repository root (default: this checkout)",
    )
    parser.add_argument(
        "--workflow",
        default=None,
        help="ci.yml (default: <repo>/.github/workflows/ci.yml)",
    )
    parser.add_argument(
        "--base-ref", default="origin/main", help="base workflow ref for --applies"
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=max(1, (os.cpu_count() or 2) - 2),
        help="parallel suites",
    )
    # pr-owner.test.sh takes 1224.7s under a full 26-worker run (418s alone).
    parser.add_argument(
        "--timeout",
        type=int,
        default=1800,
        help="seconds per suite (default: %(default)s)",
    )
    parser.add_argument(
        "--disposable",
        action="store_true",
        help="run the normal plan offline from committed HEAD in one temporary job; no records",
    )
    parser.add_argument(
        "--protected",
        action="store_true",
        help="only run supported offline suites with private scratch; separate --read records",
    )
    parser.add_argument(
        "--keep-scratch",
        action="store_true",
        help="keep /tmp suite logs even when every executed suite passes",
    )
    parser.add_argument(
        "--no-lint", action="store_true", help="skip bash -n and shellcheck"
    )
    # A string default goes through type=int, so a bad env value is exit 2.
    parser.add_argument(
        "--min-free-mb",
        type=int,
        default=os.environ.get(MIN_FREE_MB_ENV, str(DEFAULT_MIN_FREE_MB)),
        help=f"refuse to start when /tmp, $TMPDIR, $HOME or the repo has less free space, in MB "
        f"(default {DEFAULT_MIN_FREE_MB}, or ${MIN_FREE_MB_ENV}; 0 turns the check off)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print the plan, run nothing"
    )
    parser.add_argument(
        "--read",
        metavar="REV",
        help="print the recorded local result for REV (a SHA or HEAD) as JSON; exit 4 when none exists",
    )
    parser.add_argument(
        "--applies",
        metavar="REPO",
        help="exit 0 when REPO carries the draft gate (a draft-named aggregate in REPO's workflow or --base-ref's), else 1",
    )
    return parser.parse_args(argv)


def build_plan(
    doc: dict, repo: Path, lint: bool, *, protected: bool = False
) -> tuple[Plan, Report, list[str]]:
    """Classify every workflow step; preserve labels in workflow order."""
    plan: Plan = []
    not_run: Report = []
    selected: list[str] = []
    planned_commands: set[str] = set()
    for raw, job_condition in workflow_steps(doc):
        action = raw.get("uses")
        if action and re.match(r"actions/(?:checkout@|setup-[^@]+@)", action):
            continue
        run = raw.get("run")
        if not action and not isinstance(run, str):
            continue
        st = Step(
            str(raw.get("name") or ""),
            run or "",
            raw.get("working-directory"),
            dict(raw.get("env") or {}),
        )
        label = (st.name or action) if action else run.strip().splitlines()[0]
        lints = lint_commands([st]) if not action else []
        if not action and st.is_provisioning() and not lints:
            continue
        why = None
        if action:
            why = f"`uses: {action}` runs only in CI"
        elif "shell" in raw and raw["shell"] != "bash":
            why = f"shell {raw['shell']} runs only in CI"
        else:
            for condition in (job_condition, raw.get("if")):
                if condition is None:
                    continue
                cond = str(condition).strip()
                if cond.startswith("${{") and cond.endswith("}}"):
                    cond = cond[3:-2].strip()
                if cond not in ("!cancelled()", "always()", "success()"):
                    why = f"runs only when {condition}, which CI evaluates"
                    break
        if not why and lints:
            if lint:
                for lint_label, cmd, _ in lints:
                    selected.append(lint_label)
                    tool = "shellcheck" if lint_label == "shellcheck" else "bash"
                    if shutil.which(tool) is None:
                        not_run.append(
                            (
                                lint_label,
                                f"{tool} is not installed on this host; CI provisions it",
                            )
                        )
                    else:
                        plan.append((lint_label, cmd, repo, {}))
            continue
        why = why or st.runnable_reason()
        cwd = repo / (st.wd or ".")
        if protected and not why and (st.env or cwd != repo):
            why = "protected suites require the repo root and no step environment"
        if not why and run.strip() in planned_commands:
            continue
        selected.append(label)
        if why:
            not_run.append((label, why))
        else:
            planned_commands.add(run.strip())
            plan.append((label, run.strip(), cwd, st.env))
    if protected:
        plan = protected_plan(plan, repo, not_run, selected)
    return plan, not_run, selected


def screen_plan(
    plan: Plan, not_run: Report, exports: dict[str, str] | None = None
) -> tuple[Plan, Report]:
    """Step env and working-directory come from the workflow too; an Actions
    expression there cannot be evaluated here, and a missing directory would
    abort the pool, so both are screened before anything runs, as is a
    suite that reads env an earlier CI step exports (ci_env_exports)."""
    screened: Plan = []
    for label, cmd, cwd, env in plan:
        bad = [k for k, v in env.items() if "${{" in str(v)]
        needs = ci_provided(cmd, cwd, env, exports or {}) if cwd.is_dir() else []
        if bad:
            not_run.append(
                (label, f"step env {', '.join(bad)} uses an Actions expression")
            )
        elif not cwd.is_dir():
            not_run.append((label, f"working-directory {cwd} does not exist"))
        elif needs:
            by = ", ".join(sorted({repr((exports or {})[n]) for n in needs}))
            not_run.append(
                (
                    label,
                    f"needs {', '.join(needs)}, which CI step {by} exports; not set here",
                )
            )
        else:
            screened.append((label, cmd, cwd, env))
    return screened, not_run


def _on_term(signum, frame) -> None:
    raise KeyboardInterrupt


def execute(
    plan: Plan,
    jobs: int,
    timeout: int,
    scratch: Path,
    *,
    protected: bool = False,
    inside_job: bool = False,
) -> tuple[list[tuple[str, int, float]], dict[str, Path], bool]:
    """Run the plan; (results, log paths, interrupted). On Ctrl-C or SIGTERM
    the queued suites are cancelled, the running ones' process groups killed,
    and the results so far returned with interrupted=True."""
    results: list[tuple[str, int, float]] = []
    # CI creates files under umask 022. A group-writable default (0002 here)
    # reds every suite that refuses a group-writable parent directory
    # (docker-daemon-config.py), so the suites run under CI's umask.
    os.umask(0o022)
    base_env = {} if protected else dict(os.environ)
    log_names: dict[str, Path] = {}
    for i, (label, _, _, _) in enumerate(plan):
        log_names[label] = scratch / (
            f"{i:03d}-" + re.sub(r"[^A-Za-z0-9._-]+", "_", label)[:80] + ".log"
        )
    interrupted = False
    cancelled = threading.Event()
    signal.signal(signal.SIGTERM, _on_term)

    def launch(items: Plan, workers: int) -> None:
        nonlocal interrupted
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = []
            try:
                for label, cmd, cwd, env in items:
                    merged = dict(base_env)
                    merged.update({k: str(v) for k, v in env.items()})
                    futures.append(
                        pool.submit(
                            run_one,
                            label,
                            cmd,
                            cwd,
                            merged,
                            log_names[label],
                            timeout,
                            protected=protected,
                            inside_job=inside_job,
                            cancelled=cancelled,
                        )
                    )
                for fut in concurrent.futures.as_completed(futures):
                    label, rc, secs = fut.result()
                    results.append((label, rc, secs))
                    print(
                        f"  {'pass' if rc == 0 else 'FAIL'}  {secs:6.1f}s  {label}",
                        flush=True,
                    )
            except KeyboardInterrupt:
                interrupted = True
                cancelled.set()
                queued = sum(1 for f in futures if f.cancel())
                killed = kill_live()
                print(
                    f"\ninterrupted: {killed} running suite(s) killed, {queued} queued suite(s) not started",
                    flush=True,
                )
                # The killed suites' workers return now; the pool's exit
                # waits for them, briefly.

    # The whole-tree shellcheck is the one memory-heavy step (a tree-wide run
    # has been measured past 13 GB); it runs alone, after the pool drains.
    heavy = [p for p in plan if p[0] == "shellcheck"]
    pooled = [p for p in plan if p[0] != "shellcheck"]
    launch(pooled, jobs)
    if not interrupted:
        launch(heavy, 1)
    return results, log_names, interrupted


def short_on_disk(repo: Path, min_free_mb: int) -> str | None:
    """Why the run must not start, or None: the first filesystem the suites
    write to (/tmp, $TMPDIR, $HOME, the repository) with less than
    min_free_mb free. A path that cannot be measured is skipped."""
    if min_free_mb <= 0:
        return None
    seen: set[int] = set()
    for name, path in (
        ("/tmp", "/tmp"),
        ("$TMPDIR", os.environ.get("TMPDIR")),
        ("$HOME", os.environ.get("HOME")),
        ("the repository", str(repo)),
    ):
        if not path:
            continue
        try:
            dev = os.stat(path).st_dev
            if dev in seen:
                continue
            seen.add(dev)
            free_mb = shutil.disk_usage(path).free // (1024 * 1024)
        except OSError:
            continue
        if free_mb < min_free_mb:
            return f"{name} ({path}) has {free_mb} MB free, under the {min_free_mb} MB floor"
    return None


def disposable_job(repo: Path, args: argparse.Namespace) -> int:
    """Stream HEAD into the job. No host checkout, object store or writable bind."""
    if (
        args.protected
        or args.keep_scratch
        or any(v is not None for v in (args.read, args.applies, args.workflow))
    ):
        raise UsageError(
            "--disposable uses the committed workflow, with no --protected, --workflow, --keep-scratch, --read or --applies"
        )
    # The snapshot streams through a pipe. Apply the disk floor inside the
    # job to the filesystems that actually take the writes, before launch.
    cmd = offline_view(nested=True)
    cmd += ["--symlink", "usr/sbin", "/sbin"]
    for name in ("cc", "editor", "sh"):
        link = Path("/etc/alternatives") / name
        if link.is_symlink() and link.resolve().is_relative_to("/usr"):
            cmd += ["--symlink", str(link.resolve()), str(link)]
    for name in ("uv", "gitleaks", "ast-grep", "yq"):
        tool = shutil.which(name)
        if tool and Path(tool).is_file():
            cmd += ["--ro-bind", str(Path(tool).resolve()), f"/opt/bin/{name}"]
    # These are ceilings, not reservations. Leave space above the runner's own
    # 2 GiB floor for nested runner tests and checkout materialization.
    for path, mib in (
        ("/tmp", 4096),
        ("/job-home", 3072),
        ("/repo", 4096),
        ("/input", 512),
    ):
        cmd += ["--size", str(mib * 1024 * 1024), "--tmpfs", path]
    cmd += [
        "--chmod",
        "0700",
        "/job-home",
        "--file",
        "0",
        "/input/HEAD.bundle",
        "--ro-bind",
        str(Path(__file__).resolve()),
        "/input/runner.py",
        "--remount-ro",
        "/input",
        "--remount-ro",
        "/",
        "--chdir",
        "/repo",
        "--",
        "/usr/bin/python3",
        "-IB",
        "-c",
        "import runpy, sys; sys.exit(runpy.run_path('/input/runner.py')['main'](inside_job=True))",
        "--repo",
        "/repo",
        "--jobs",
        str(args.jobs),
        "--timeout",
        str(args.timeout),
        "--min-free-mb",
        str(args.min_free_mb),
    ]
    if args.dry_run:
        cmd.append("--dry-run")
    if args.no_lint:
        cmd.append("--no-lint")
    env = {
        "PATH": "/opt/bin:/usr/bin:/bin",
        "HOME": "/job-home",
        "USER": "worker",
        "TMPDIR": "/tmp",
        "LC_ALL": "C.UTF-8",
        "UV_OFFLINE": "1",
        "OMP_THREAD_LIMIT": str(max(1, args.jobs)),
    }
    # Git must not inherit another checkout, filters or remote credentials.
    source_env = {
        "PATH": "/usr/bin:/bin",
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_LAZY_FETCH": "1",
    }
    signal.signal(signal.SIGTERM, _on_term)
    with (
        ExitStack() as inputs,
        subprocess.Popen(
            [
                "/usr/bin/git",
                "--no-replace-objects",
                "--git-dir=.git",
                "bundle",
                "create",
                "-q",
                "-",
                "HEAD",
            ],
            cwd=repo,
            env=source_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        ) as source,
    ):
        # Account lookups (including Node's os.userInfo) need a name, not the
        # host account database. Supply just this worker via anonymous files.
        fds = []
        for name, text in {
            "passwd": f"worker:x:{os.getuid()}:{os.getgid()}:worker:/job-home:/bin/bash\n",
            "group": f"worker:x:{os.getgid()}:\n",
            "hosts": "127.0.0.1 localhost\n::1 localhost\n",
        }.items():
            fd = os.memfd_create(name)
            inputs.callback(os.close, fd)
            os.write(fd, text.encode())
            os.lseek(fd, 0, os.SEEK_SET)
            fds.append(fd)
            cmd[1:1] = ["--file", str(fd), f"/etc/{name}"]
        assert source.stdout is not None
        with source.stdout:
            rc = subprocess.run(
                cmd, cwd="/", env=env, stdin=source.stdout, pass_fds=fds, check=False
            ).returncode
        if source.wait():
            raise UsageError("could not transfer committed HEAD to disposable job")
        return rc


def main(argv: list[str] | None = None, *, inside_job: bool = False) -> int:
    args = parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        if args.disposable:
            return disposable_job(repo, args)
        if inside_job:
            # Fetch a single bundled ref, not host refs, config, hooks or remotes.
            subprocess.run(
                ["git", "init", "-q", "--template=", "-b", "job"], check=True
            )
            fetched = subprocess.run(
                ["git", "fetch", "-q", "/input/HEAD.bundle", "HEAD"], check=False
            )
            if fetched.returncode:
                raise UsageError(
                    "cannot import committed HEAD; use a complete history, not a shallow clone"
                )
            subprocess.run(
                ["git", "checkout", "-q", "--detach", "FETCH_HEAD"], check=True
            )
            print(
                f"disposable job: workflow and suites from HEAD {resolve_commit(repo, 'HEAD')} only; "
                "uncommitted test-tree changes excluded; invoking runner; logs disappear on exit",
                flush=True,
            )
    except (OSError, UsageError, subprocess.CalledProcessError) as exc:
        print(f"affected-suites: disposable job setup failed: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    if args.applies:
        return 0 if gate_applies(Path(args.applies).resolve(), args.base_ref) else 1
    if args.read:
        return read_record(repo, args.read, args.protected)
    recorder = None if args.dry_run or inside_job else Recorder(repo, args)
    workflow_path = (
        Path(args.workflow) if args.workflow else repo / ".github/workflows/ci.yml"
    )
    try:
        doc = load_workflow(workflow_path)
        plan, not_run, selected = build_plan(
            doc, repo, lint=not args.no_lint, protected=args.protected
        )
        if args.protected:
            print("protected subset: private scratch per suite; no host fallback")
        else:
            plan, not_run = screen_plan(plan, not_run, ci_env_exports(doc))
        order = {label: i for i, label in enumerate(selected)}
        not_run.sort(key=lambda item: order[item[0]])
    except (
        UsageError,
        OSError,
        ImportError,
        ValueError,
        TypeError,
        AttributeError,
        LookupError,
    ) as exc:
        print(f"affected-suites: cannot read workflow: {exc}", file=sys.stderr)
        return 2
    workflow_label = (
        workflow_path.relative_to(repo)
        if workflow_path.is_relative_to(repo)
        else workflow_path
    )
    print(
        f"workflow: {workflow_label}; {len(plan)} runnable here; {len(not_run)} not run locally (CI remains the gate)"
    )
    if not plan:
        print("affected-suites: nothing runnable on this host (CI remains the gate)")
        for key, why in not_run:
            print(f"not run locally: {key} ({why})")
        if recorder:
            recorder.write(selected, [], not_run)
        return 0 if args.dry_run else 3

    if args.dry_run:
        for label, cmd, cwd, env in plan:
            print(
                f"would run: {label}: {cmd}"
                + (
                    f" (cwd {cwd.relative_to(repo) if cwd != repo else '.'})"
                    if cwd != repo
                    else ""
                )
            )
        for key, why in not_run:
            print(f"not run locally: {key} ({why})")
        return 0

    # No record: a refusal is not a result, and a partial record reads as a pass.
    low = short_on_disk(repo, args.min_free_mb)
    if low:
        print(
            f"affected-suites: refusing to start: {low}. Parallel suites can fill it, and every "
            f"mktemp after that fails. Free space, or lower the floor with "
            f"--min-free-mb N or {MIN_FREE_MB_ENV}=N (0 turns it off).",
            file=sys.stderr,
        )
        return 2
    scratch = Path(tempfile.mkdtemp(prefix="run-affected-suites.", dir="/tmp"))
    created = scratch.stat()
    print(
        f"running {len(plan)} suite(s) with {args.jobs} worker(s); logs under {scratch}",
        flush=True,
    )
    results, log_names, interrupted = execute(
        plan,
        args.jobs,
        args.timeout,
        scratch,
        protected=args.protected,
        inside_job=inside_job,
    )

    failed = sorted((label, rc) for label, rc, _ in results if rc != 0)
    for label, rc in failed:
        log_path = log_names[label]
        print(f"\n--- FAIL {label} (exit {rc}); last lines of {log_path}:")
        print(tail(log_path))
    if interrupted:
        print(
            f"affected-suites: interrupted after {len(results)} of {len(plan)} suite(s); nothing is proven; logs under {scratch}"
        )
        return 130
    for key, why in not_run:
        print(f"not run locally: {key} ({why})")
    total = sum(s for _, _, s in results)
    print(
        f"affected-suites: {len(results) - len(failed)} pass / {len(failed)} fail / {len(not_run)} not run locally; "
        f"{total:.0f}s of suite time (CI remains the gate)"
    )
    cleanup = not failed and len(results) == len(plan) and not args.keep_scratch
    try:
        if recorder:
            recorder.write(selected, results, not_run, log_names)
    except BaseException:
        # An interrupted or failed record leaves the scratch logs as the only
        # evidence of the run, so they stay for the reader to inspect.
        cleanup = False
        raise
    finally:
        # The recorder must copy the suite logs before a green run removes them.
        if cleanup:
            remove_scratch(scratch, created)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
