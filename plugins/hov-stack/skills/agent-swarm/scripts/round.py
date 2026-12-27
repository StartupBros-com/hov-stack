#!/usr/bin/env python3
"""Run one round of fresh workers on a campaign record, from the shell.

Each worker is a fresh agent session started by a command you pass, so any agent tool can
be a worker. Each gets a folder of its own holding a copy of the record: the brief, the
scorer, the notes, the tries so far, and the kept copies of the best try of every line of
attack. It records candidates there with the record's own `record.py try`. When it stops,
this script submits what it recorded with the round's scorer to the real record through the
same `try`, so the real record's scorer scored every line the real record holds: a worker
cannot write a score into it. A worker that brings nothing in still leaves a line saying so.

  round.py run <root> --round <n> --workers <k> --brief <file> [--brief <file> ...]
      --launcher '<command>' [--timeout <seconds>] [--lines <n>] [--top <n>] [--keep <n>] [--scorer <name>]
      [--tool <name>] [--asked <model>] [--scratch <folder>]
      Open round n, start k workers at once, wait, and bring their tries and notes into
      <root>. In the launcher, {prompt} is replaced by the worker's whole prompt,
      {prompt_file} by a file holding it and {workspace} by the worker's folder; the
      command runs in that folder, without a shell, so name it as PATH finds it or by
      its full path: a command that cannot be found opens no round. Where that shows only
      once a worker starts (./tool in its folder, a script whose first line names a
      program that is not there), the round stays open: put the launcher right and run
      the command again. Examples:
        claude -p {prompt} --output-format json
        codex exec --skip-git-repo-check -C {workspace} -s workspace-write {prompt}
      Name the model in the launcher when the round should run on a particular one.
      Give --brief once and every worker gets the same assignment. Give it several
      times and the briefs are handed out in turn, so each worker can have a line of
      attack of its own.
      --lines <n> hands each worker the best try of only the n best lines of attack,
      for a record with more lines than a worker can use; the script says how many
      lines it left out. --top adds the best tries overall, and --keep is how many of
      a worker's tries are brought in, its best first.
      Run the same command again to finish a round that was stopped: a worker that
      finished is not run again, even if it finished while no run was there to see it, one still running is waited for, and one that was cut
      short, or could not be started, is run again after the tries and notes it had
      recorded are brought in. A worker that ended while its tries could not be
      brought in (the record's lock held by a long sync) is left unfinished, and the
      same command brings them in without running it again.
  round.py status <root> --round <n>
      Print what each worker of round n did.

The launcher starts an agent's own command-line tool. This script never calls a model API.
To let a round outlive the session that started it, start it detached:
  setsid nohup python3 round.py run ... > round.log 2>&1 &
The number the shell prints for that is setsid's, not this script's: `round.py status`
prints the process to signal. Stopping this script stops its workers and what they started,
and the record's scorer when that is scoring a worker's try for this script at that moment.
Started under nohup it ignores a hangup, as nohup asks: stop it with TERM or INT.
A round's files are in <root>/rounds/r<n>/. The workers' folders are scratch (under the
system temp folder unless --scratch names another place) and can be deleted once the round
is done. Each holds a `scratch/` folder that worker's prompt names as its own, where its
code and logs are. One run works on a round at a time: the lock is kept with the record, so a
second run is refused whatever path or temp folder it was given. Exit status: 0 the round is
done, 1 usage error, a worker that failed or could not be started, or another run holding this
round, 130 stopped by a signal.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import errno
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
NOTES_KEEP = 6000  # characters of one worker's notes brought into the record
GRACE = 30  # seconds past its time limit before a worker's own deadline stops it
LOOK_WAIT = 10  # seconds a run waits for a `status` call that is looking at the round's lock

WORKSPACE_NOTE = """

## How to work in this folder

You are worker {worker} of round {round}. This folder is your own copy of the campaign
record; nobody else writes to it.

- `python3 record.py tries .` lists what has been tried so far: the best try of each line
  of attack, then the best overall, each with the file it was kept as. The best of each
  line is in this folder. Start from any of them, or from nothing: the best score so far
  is not always the best place to start, and a line that trails can be the one that
  breaks through.
- Record a candidate with
  `python3 record.py try . <candidate>{scorer_flag} --line <short-name-of-your-approach> [--parent <id>]`.
  It runs the scorer in `frozen/` and prints the score. Pass `--parent` with the id of the
  try you built on. Only candidates recorded this way count, and each is scored again
  when it is brought into the real record, so a number written by hand counts for nothing.
  A candidate that is a folder holds its own files: one with a link that leads outside
  the folder is not brought in.
- Leave `frozen/` and `tries.jsonl` as they are: `record.py try` writes every result.
- Keep every other file you make (code, logs, intermediate output) in
  `{scratch}`
  It was made for you and nobody else uses it. Do not make a folder of your own under the
  system temp folder: other workers are running now and pick the same short names, and
  two workers writing one file ruin each other's work.
- Record a candidate as soon as you have one that scores, then improve it. Work that is
  not recorded when your time runs out is lost.
- Before you stop, append two to six lines to `notes.md`: what you tried, what worked and
  what did not, with numbers. The next round's workers read it.
"""


def load_record():
    spec = importlib.util.spec_from_file_location("campaign_record", os.path.join(HERE, "record.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


record = load_record()
live = {}  # worker -> the process group it runs in, for the signal handler
# Held by the stop handler too, and a second signal enters that handler again in the thread that holds it.
live_lock = threading.RLock()
stopping = False  # set by the stop handler before it kills anything
killing = False  # set by it once it has begun to: no later signal may cut that short
asked = {}  # process -> start mark, for all that a time limit has asked to end: some may have no parent left


def say(message: str) -> None:
    print("round: " + message, flush=True)


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_json(path: str, value) -> None:
    """Whole or not at all: a killed driver never leaves half a state file."""
    scratch = "%s.part-%d-%d" % (path, os.getpid(), threading.get_ident())
    with open(scratch, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=1, default=float)
    os.replace(scratch, path)


def read_json(path: str):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def remove_tree(path: str) -> None:
    """Delete a folder even when a read-only scorer copy sits in it."""
    if not os.path.lexists(path):
        return
    for base, dirs, _files in os.walk(path):
        for name in [""] + dirs:
            full = os.path.join(base, name)
            if not os.path.islink(full):
                os.chmod(full, stat.S_IMODE(os.stat(full).st_mode) | 0o700)
    shutil.rmtree(path)


def process_mark(pid):
    """What tells this process from a later one given the same number: when it started. None when it is gone."""
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as handle:
            return handle.read().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        pass
    if os.path.isdir("/proc/self"):
        return None
    try:  # no /proc on this system
        said = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return said.stdout.strip() or None


def scratch_home(root: str) -> str:
    """Where a record's workers get their folders unless --scratch names a place.

    Named after the record's path as it was typed, as earlier versions named it: a round begun
    by one of them finds its workers' folders again. The round's lock is not kept here.
    """
    mark = hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return os.path.join(tempfile.gettempdir(), "campaign-rounds", "%s-%s" % (os.path.basename(root), mark))


def round_lock_paths(root: str, round_no: int) -> list:
    """Where one round's lock is kept: with the record, so that every run of the round meets it.

    Two runs need not share a temp folder, and a path typed through a link is another path:
    a lock placed by either let a second run in. A git record keeps the lock in its git
    folder, where its own lock is. A plain folder keeps it in its rounds folder, which a round
    writes to anyway. A plain folder can be made a git record while a round runs in it, so a
    git record is held to the plain folder's lock as well when one is there.
    """
    real = os.path.realpath(root)
    plain = os.path.join(real, "rounds", ".r%d.lock" % round_no)
    if record.is_record_top(real):
        return [os.path.join(record.git_dir(real), "campaign-round-r%d.lock" % round_no), plain]
    return [plain]


def take_for_a_run(handle) -> bool:
    """Lock one of a round's lock files for this run. False when another run holds it.

    `status` holds the file shared for the moment it looks, and that refuses a run too. A shared lock is
    granted beside another shared one and never beside a run's, so asking for one tells the two apart:
    another run is refused at once and a look is waited out, up to LOOK_WAIT.
    """
    deadline = time.monotonic() + LOOK_WAIT
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            pass
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return False
        fcntl.flock(handle, fcntl.LOCK_UN)
        if time.monotonic() > deadline:
            raise record.RecordError("a `round.py status` call has been looking at this round for %d seconds, and no "
                                     "run can take the round until it ends. No worker was started." % LOOK_WAIT)
        time.sleep(0.05)


def round_lock(root: str, round_no: int):
    """One run at a time for one round. Returns the held locks, or None when another run holds the round."""
    own, *others = round_lock_paths(root, round_no)
    os.makedirs(os.path.dirname(own), exist_ok=True)
    held = []
    for path in [own] + [other for other in others if os.path.exists(other)]:
        handle = open(path, "a+")  # never emptied by a run that is refused
        if not take_for_a_run(handle):
            handle.close()
            for earlier in held:
                earlier.close()
            return None
        held.append(handle)
    for handle in held:
        handle.seek(0)
        handle.truncate()
        handle.write("%d\n" % os.getpid())  # `status` reads it: the process to signal to stop this run
        handle.flush()
    return held


def round_holder(root: str, round_no: int):
    """The process id of the run holding this round, or None when no run does."""
    try:
        paths = round_lock_paths(root, round_no)
    except OSError:
        return None  # git is not to be found, so nothing here says where a git record's lock is
    for path in paths:
        try:
            handle = open(path, "r+")
        except OSError:
            continue
        with handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                said = handle.read().strip()
                return int(said) if said.isdigit() else 0
    return None


def open_round(root: str, args) -> str:
    """Make the round's folder, or find the one a stopped run left. Returns its path."""
    state = os.path.join(root, "rounds", "r%d" % args.round)
    plan = read_json(os.path.join(state, "round.json"))
    if plan:
        if plan.get("workers") != args.workers:
            raise record.RecordError("round %d was opened with %s workers, not %d. A round's size is fixed once it "
                                     "is open: finish it as it is, or open another round."
                                     % (args.round, plan.get("workers"), args.workers))
        return state
    os.makedirs(state, exist_ok=True)
    # What every worker of this round sees, however late it starts: the record as the round opened.
    for name, kept_as in ((record.TRY_LOG, "tries-at-open.jsonl"), ("notes.md", "notes-at-open.md")):
        with open(os.path.join(state, kept_as), "w", encoding="utf-8") as handle:
            handle.write(read_text(os.path.join(root, name)))
    write_json(os.path.join(state, "round.json"), {
        "round": args.round, "workers": args.workers, "launcher": args.launcher, "timeout": args.timeout,
        "scorer": args.scorer, "tool": args.tool, "asked": args.asked, "opened_at": now()})
    return state


def starting_points(root: str, state: str, scorer: str, lines, top: int):
    """The tries a worker is handed copies of, and how many lines of attack the record holds.

    The best of each line, then the best overall. lines caps the first at that many of the
    best lines; None hands over every line.
    """
    _name, spec = record.load_scorer(root, scorer)
    mark = record.scorer_id(root, spec)
    groups, _counts = record.ranked_tries(record.read_tries(state, "tries-at-open.jsonl"))
    chosen, seen, held = [], set(), 0
    for group in groups:
        if group["scorer"] != mark:
            continue  # scored by a scorer that has since changed
        # A line written by hand can name any file, and only a kept copy is a worker's to have.
        ranked = [row for row in group["ranked"] if record.KEPT_COPY.match(row["file"])]
        of_each_line = record.best_of_each_line(ranked)
        held += len(of_each_line)
        for row in of_each_line[:lines] + ranked[:top]:
            if row["id"] not in seen:
                seen.add(row["id"])
                chosen.append(row)
    return chosen, held


def scorer_file_for_worker(root: str, folder: str, rel: str) -> None:
    """Give a worker's folder one of the scorer's files as a file of its own, at the path the record has it.

    The copy of frozen/ keeps links as links, and a link that led out of frozen/ leads nowhere
    from the copy. A file the declaration names may be kept anywhere in the record. Without
    either, the worker's own `try` refuses every candidate.
    """
    clean = os.path.normpath(rel)
    source = os.path.realpath(os.path.join(root, clean))
    if os.path.isabs(clean) or clean.split(os.sep)[0] == os.pardir or not os.path.isfile(source):
        return  # the worker's `try` says what is wrong with it, as the record's own does
    home = os.path.realpath(os.path.dirname(os.path.join(folder, clean)))
    if not (home + os.sep).startswith(os.path.realpath(folder) + os.sep):
        return  # a linked folder that leads out of the worker's own
    target = os.path.join(home, os.path.basename(clean))
    if os.path.islink(target):
        os.unlink(target)
    elif os.path.lexists(target):
        return
    os.makedirs(home, exist_ok=True)
    shutil.copy2(source, target)


def build_workspace(root: str, state: str, folder: str, prompt: str, starts: list, spec: dict) -> None:
    """A worker's own copy of the record, as it stood when the round opened."""
    remove_tree(folder)
    os.makedirs(folder)
    shutil.copytree(os.path.join(root, "frozen"), os.path.join(folder, "frozen"), symlinks=True)
    for rel in record.scorer_files(root) if spec.get("files") is None else spec["files"]:
        scorer_file_for_worker(root, folder, str(rel))
    shutil.copyfile(os.path.join(HERE, "record.py"), os.path.join(folder, "record.py"))
    for name in ("BOARD.md", "brief.md"):
        if os.path.isfile(os.path.join(root, name)):
            shutil.copyfile(os.path.join(root, name), os.path.join(folder, name))
    shutil.copyfile(os.path.join(state, "tries-at-open.jsonl"), os.path.join(folder, record.TRY_LOG))
    shutil.copyfile(os.path.join(state, "notes-at-open.md"), os.path.join(folder, "notes.md"))
    os.makedirs(os.path.join(folder, "scratch"))  # the worker's own: named in its prompt
    for row in starts:
        source, target = os.path.join(root, row["file"]), os.path.join(folder, row["file"])
        if os.path.lexists(target) or not os.path.exists(source):
            continue  # a kept copy over the size limit lives on the machine that made it
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isdir(source):
            shutil.copytree(source, target, symlinks=True)
        else:
            shutil.copy2(source, target)  # with its mode: a candidate that is a program stays one
    with open(os.path.join(folder, "PROMPT.md"), "w", encoding="utf-8") as handle:
        handle.write(prompt)


def process_parents() -> dict:
    """Every process on this machine and the one that started it."""
    parents = {}
    if os.path.isdir("/proc/self"):
        for name in os.listdir("/proc"):
            if name.isdigit():
                try:
                    with open("/proc/%s/stat" % name, encoding="utf-8", errors="replace") as handle:
                        parents[int(name)] = int(handle.read().rsplit(")", 1)[1].split()[1])
                except (OSError, IndexError, ValueError):
                    continue
    else:
        try:
            said = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return parents
        for line in said.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                parents[int(parts[0])] = int(parts[1])
    return parents


def descendants(pid: int, parents: dict | None = None) -> list:
    """Every process started under pid, however deep, as (pid, start mark).

    Taken before a worker is stopped. An agent runs its shell tools in sessions of their own,
    so a signal to the worker's process group does not reach them, and once the worker is gone
    they have no parent left to find them by.
    """
    parents = process_parents() if parents is None else parents
    children = {}
    for child, parent in parents.items():
        children.setdefault(parent, []).append(child)
    found, queue = [], [pid]
    while queue:
        for child in children.get(queue.pop(), []):
            found.append((child, process_mark(child)))
            queue.append(child)
    return found


def running(pid: int, mark) -> bool:
    """Still the same process, and not one that has ended and only waits to be collected."""
    try:
        with open("/proc/%d/stat" % pid, encoding="utf-8", errors="replace") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        return fields[0] != "Z" and fields[19] == mark
    except (OSError, IndexError):
        pass
    if os.path.isdir("/proc/self"):
        return False
    return mark is not None and process_mark(pid) == mark  # no /proc on this system


def hold_still(pids: list) -> dict:
    """What runs under each of these workers, as `descendants` gives it, with every process of it halted.

    A worker that is killed while it starts something leaves that behind: a look at its processes a moment
    earlier did not show it. A halted process starts nothing, so the looks end when one finds nothing new.
    What a process started just before it ended by itself is not found: nothing says whose it was.
    """
    held = {pid: {} for pid in pids}
    for _look in range(50):  # each look halts what it finds; the end is for a process this user cannot halt
        parents, fresh = process_parents(), False
        for pid in pids:
            for child, mark in [(pid, process_mark(pid))] + descendants(pid, parents):
                if mark is not None and held[pid].get(child) != mark and running(child, mark):
                    held[pid][child], fresh = mark, True
                    try:
                        os.kill(child, signal.SIGSTOP)
                    except OSError:
                        pass
        if not fresh:
            break
    return {pid: list(under.items()) for pid, under in held.items()}


def signal_tree(pid: int, under: list, sig: int) -> None:
    """Signal the worker's process group and each process found under it.

    Coreutils `timeout` puts what it runs in a process group of its own, so a worker started under it is
    not in the group of pid. Each group that a process found under pid leads, within pid's session, is
    signalled too: what the worker started and left behind is in it.
    """
    try:
        os.killpg(pid, sig)
    except OSError:
        pass
    for child, mark in under:
        if mark is not None and running(child, mark):  # the same process, not a later one with its number
            try:
                if os.getpgid(child) == child and os.getsid(child) == pid:
                    os.killpg(child, sig)
            except OSError:
                pass
            try:
                os.kill(child, sig)
            except OSError:
                pass


def stop_tree(pid: int) -> None:
    """Stop a worker and everything it started: ask, wait up to ten seconds, then kill.

    It is halted while it is asked, so what it was just starting is asked too.
    """
    tree = hold_still([pid])[pid]
    with live_lock:  # a stop takes this lock before it looks, so nothing it has halted is set going again here
        asked.update(tree)
        if not stopping:
            signal_tree(pid, tree, signal.SIGTERM)
            signal_tree(pid, tree, signal.SIGCONT)
    stand_still_when_stopping()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and any(running(*item) for item in tree):
        time.sleep(0.2)
    since = hold_still([child for child, mark in tree if running(child, mark)])  # with what those left have started
    signal_tree(pid, tree + [item for under in since.values() for item in under], signal.SIGKILL)


# Runs in the worker's own session, around the worker. It starts the worker once the run that made it sends
# one byte, and that run first writes down which process this is. A run that ends before then, stopped or
# killed, closes the pipe and no worker starts: the next run would not know of it and would start a second.
# When the worker exits it writes down how, so a worker that finishes while no run of this script is there
# to see it is not taken for one cut short. It is its own file, never ended.json, which only the run that
# watched the worker writes. A stop kills the whole process group, this wrapper with it, so a worker the
# stop killed leaves nothing here.
WRAPPER = (
    "import json, os, signal, subprocess, sys, time\n"
    "path, attempt, argv = sys.argv[1], int(sys.argv[2]), sys.argv[3:]\n"
    "go = os.read(0, 1)\n"
    "begun = time.monotonic()\n"
    "try:\n"
    "    if not go:\n"
    "        raise FileNotFoundError('the run that was starting this worker ended first')\n"
    "    code = subprocess.call(argv, stdin=subprocess.DEVNULL)\n"
    "except OSError as error:  # the statuses `timeout` and `env` end with when they cannot run a command\n"
    "    print('round.py:', error, file=sys.stderr)\n"
    "    code = 127 if isinstance(error, FileNotFoundError) else 126\n"
    "body = json.dumps({'attempt': attempt, 'exit': code, 'seconds': round(time.monotonic() - begun, 1)})\n"
    "with open(path + '.tmp', 'w') as handle:\n"
    "    handle.write(body)\n"
    "os.replace(path + '.tmp', path)\n"
    "if code < 0:  # a worker a signal ended ends this the same way, so the exit read is the one a bare launch gives\n"
    "    try:\n"
    "        signal.signal(-code, signal.SIG_DFL)\n"
    "    except (OSError, ValueError):\n"
    "        pass\n"
    "    os.kill(os.getpid(), -code)\n"
    "sys.exit(code if code >= 0 else 128 - code)\n")


def not_started(logs: str, started: dict, why: str):
    """The error for a worker whose agent never ran. `status` reads the reason in started.json."""
    started["refused"] = why
    write_json(os.path.join(logs, "started.json"), started)
    return record.RecordError("the worker could not be started: %s. The round is still open: put the launcher right "
                              "and run the command again." % why)


# What the programs between this script and the agent say when they cannot run it: `timeout`, the `env` of a
# script's first line, and WRAPPER.
CANNOT_RUN = re.compile(r"(?:\S*/)?(?:timeout|env): |round\.py: ")


def never_ran(state: str, logs: str, folder: str, ended: dict) -> str:
    """Why the launcher's command could not be run, or nothing when an agent may have had its turn.

    An exit status of 126 or 127 alone does not say so: a shell exits with the status of its last command, so
    an agent can end that way after an hour's work, and starting it again would do that work twice. The words
    must be those of a program that runs others, and nothing else may have been printed, recorded or noted.
    A script that works in silence and ends with a `timeout` or an `env` that fails still reads as never run.
    """
    said = [line for line in read_text(os.path.join(logs, "stderr.log")).splitlines() if line.strip()]
    if (ended["exit"] not in (126, 127) or not said or not all(CANNOT_RUN.match(line) for line in said)
            or read_text(os.path.join(logs, "stdout.log"))):
        return ""
    for name, as_opened in ((record.TRY_LOG, "tries-at-open.jsonl"), ("notes.md", "notes-at-open.md")):
        if read_text(os.path.join(folder, name)) != read_text(os.path.join(state, as_opened)):
            return ""
    return said[0][:300]


def launch(worker: str, launcher: str, folder: str, prompt: str, logs: str, timeout: float, started: dict) -> dict:
    """Start the worker's agent and wait for it. Returns how it ended."""
    swap = {"{prompt}": prompt, "{prompt_file}": os.path.join(folder, "PROMPT.md"), "{workspace}": folder}
    # One pass over the launcher's own words: a brief that itself says {workspace} reaches the agent as written.
    marks = re.compile("|".join(re.escape(mark) for mark in swap))
    argv = [marks.sub(lambda found: swap[found.group(0)], part) for part in shlex.split(launcher)]
    # A worker runs in a session of its own, so it outlives this script if this script is killed
    # outright. Where coreutils `timeout` exists it gives the worker a deadline of its own.
    if shutil.which("timeout"):
        argv = ["timeout", "--kill-after=10", str(int(timeout) + GRACE)] + argv
    argv = [sys.executable, "-I", "-c", WRAPPER, os.path.join(logs, "exited.json"), str(started["attempt"])] + argv
    begun = time.monotonic()
    with open(os.path.join(logs, "stdout.log"), "wb") as out, open(os.path.join(logs, "stderr.log"), "wb") as err:
        try:
            proc = subprocess.Popen(argv, cwd=folder, stdin=subprocess.PIPE, stdout=out, stderr=err, bufsize=0,
                                    start_new_session=True)
        except OSError as error:
            # No worker ran, so the round is not done with this one: the same command tries it again.
            hint = ""
            if error.errno == errno.E2BIG:
                hint = (". The prompt is too long to pass as one argument: name {prompt_file} in the launcher "
                        "where {prompt} is, and have the agent read that file")
            raise not_started(logs, started, "%s%s" % (error, hint))
        timed_out = False
        with proc:  # however this block is left, the pipe is closed, so a worker not yet told to start never does
            started.update(pid=proc.pid, pid_mark=process_mark(proc.pid), deadline=time.time() + timeout + GRACE + 15)
            write_json(os.path.join(logs, "started.json"), started)
            with live_lock:
                live[worker] = proc.pid
            try:
                stand_still_when_stopping()  # a stop from here on finds the worker on the list
                proc.stdin.write(b"g")
                proc.stdin.close()
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                stop_tree(proc.pid)
                proc.wait()
            finally:
                with live_lock:
                    live.pop(worker, None)
    return {"exit": proc.returncode, "timed_out": timed_out, "seconds": round(time.monotonic() - begun, 1),
            "failure": None}


def exited_unseen(logs: str, attempt, timeout: float) -> dict | None:
    """How an attempt ended when no run was there to see it, from the wrapper's own note; else None."""
    said = read_json(os.path.join(logs, "exited.json"))
    if not isinstance(said, dict) or said.get("attempt") != attempt or isinstance(said.get("exit"), bool):
        return None
    code, seconds = said.get("exit"), said.get("seconds")
    if not isinstance(code, int) or not isinstance(seconds, (int, float)):
        return None
    # The worker's own deadline (the time limit and the grace after it) ends it with 124, or with a kill when
    # it would not stop. Ending that way after the time limit is the time limit, as a run that watched says.
    timed_out = code in (124, 137, -signal.SIGKILL) and seconds >= timeout
    return {"exit": code, "timed_out": timed_out, "seconds": seconds, "failure": None, "unseen": True}


def still_running(prior) -> bool:
    if not isinstance(prior, dict):
        return False
    pid, mark = prior.get("pid"), prior.get("pid_mark")
    return isinstance(pid, int) and mark is not None and process_mark(pid) == mark


def wait_for_earlier(worker: str, prior: dict) -> dict:
    """A worker an earlier run started is still going: let it finish its own time, then stop it."""
    begun = time.monotonic()
    deadline = float(prior.get("deadline") or 0)
    with live_lock:
        live[worker] = prior["pid"]
    timed_out = False
    try:
        while still_running(prior):
            if time.time() > deadline:
                timed_out = True
                stop_tree(prior["pid"])
                break
            time.sleep(1)
    finally:
        with live_lock:
            live.pop(worker, None)
    return {"exit": None, "timed_out": timed_out, "seconds": round(time.monotonic() - begun, 1), "failure": None,
            "adopted": True}


def placed(folder: str, name: str) -> str:
    """Where this script put one entry of a worker's folder.

    A worker can replace a file, its tries folder or its whole folder with a link to another
    place. What a path resolves to is compared with this, never with wherever the folder now leads.
    """
    return os.path.join(os.path.realpath(os.path.dirname(folder)), os.path.basename(folder), name)


def answering_model(logs: str):
    """The model the tool says answered, when its output says so (Claude Code's JSON output does)."""
    said = read_json(os.path.join(logs, "stdout.log"))
    usage = said.get("modelUsage") if isinstance(said, dict) else None
    if not isinstance(usage, dict) or not usage:
        return None

    def weight(name):
        entry = usage[name] if isinstance(usage[name], dict) else {}
        count = entry.get("outputTokens")
        return count if isinstance(count, (int, float)) else 0

    return max(usage, key=weight)


def named_parent(row: dict):
    """The id a worker's line names as its parent, or None. The worker wrote the line, so it can hold anything."""
    parent = row.get("parent")
    return parent if isinstance(parent, str) else None


def link_out_of(folder: str):
    """The first link in a folder that leads outside it, by its path under the folder. None when every link stays in."""
    for base, dirs, files in os.walk(folder):
        for name in sorted(dirs + files):
            full = os.path.join(base, name)
            if os.path.islink(full) and not record.link_stays_inside(folder, full):
                return os.path.relpath(full, folder)
    return None


def bring_notes(root: str, state: str, folder: str, worker: str, round_no: int, errors: list) -> int:
    """Append what a worker added to its notes to the record's. Returns how many characters the worker added.

    Called again for the same folder it writes nothing more and returns the same count: an attempt
    that was cut short is brought in by every later run until the worker has started again.
    """
    notes_before = read_text(os.path.join(state, "notes-at-open.md"))
    notes_path = os.path.join(folder, "notes.md")
    if os.path.lexists(notes_path) and os.path.realpath(notes_path) != placed(folder, "notes.md"):
        errors.append("notes.md leads outside the worker's folder, so it was left out")
        notes_now = notes_before
    else:
        notes_now = read_text(notes_path)
    if notes_now.startswith(notes_before):
        added = notes_now[len(notes_before):].strip()
    else:  # written over, not added to: what the worker added is the lines the notes did not hold at the open
        known = set(notes_before.splitlines())
        fresh = [line for line in notes_now.splitlines() if not line.strip() or line not in known]
        added = re.sub(r"\n{3,}", "\n\n", "\n".join(fresh)).strip()  # blank lines stay, one at a time
    if not added:
        return 0
    heading = "## round %d, worker %s" % (round_no, worker)
    if added.lower().startswith(heading.lower()):  # the worker wrote the same heading itself
        added = added[len(heading):].strip()
    block = "%s\n\n%s\n" % (heading, added[:NOTES_KEEP])
    held = record.append_lock(root)
    try:
        # Already there only as a whole block: a shorter note is found inside a longer one that begins alike.
        notes, at, there = read_text(os.path.join(root, "notes.md")), -1, False
        while not there:
            at = notes.find(block, at + 1)
            if at < 0:
                break
            after = at + len(block)
            there = (at == 0 or notes[at - 1] == "\n") and (after == len(notes) or notes[after] == "\n")
        if not there:
            with open(os.path.join(root, "notes.md"), "a", encoding="utf-8") as handle:
                handle.write("\n\n" + block)
    finally:
        held.close()
    return len(added)


def collect(root: str, state: str, folder: str, worker: str, args, ended, who: dict) -> dict:
    """Bring what a worker recorded into the real record, which scores it again.

    ended is how the worker's run ended; None means an earlier, cut-short attempt is being
    salvaged: its tries and notes are brought in and the run is not yet accounted for.
    """
    name, spec = record.load_scorer(root, args.scorer)
    higher = spec["better"] == "higher"
    try:
        mark = record.scorer_id(root, spec)
    except record.RecordError:
        mark = None  # a scorer file has gone: each try below is refused by the record, which says why
    other_scorers = set()  # declared names that score differently: two names declared alike are one scorer
    for other in set(read_json(os.path.join(root, record.SCORER_FILE)) or {}) - {name}:
        try:
            same = mark is not None and record.scorer_id(root, record.load_scorer(root, other)[1]) == mark
        except record.RecordError:
            same = False
        if not same:
            other_scorers.add(other)

    def as_written(row):
        return json.dumps(row, sort_keys=True)

    # The record as the round opened. A worker's copy starts with these lines, so they are not the worker's.
    at_open = [row for row in record.read_tries(state, "tries-at-open.jsonl") if record.by_try_command(row)]
    started_with = {as_written(row) for row in at_open}
    # What the record already holds is a candidate under a scorer, so only the round's scorer counts here.
    # A try it never answered on (it ran out of time or could not start) is still open: a worker that
    # scores it brings it in.
    under_this = [row for row in at_open if row["scorer"] == mark]
    seen = {row["id"] for row in under_this if not record.never_judged(row)}
    unanswered = {row["id"] for row in under_this} - seen
    theirs = [row for row in record.read_tries(folder) if record.by_try_command(row)]
    by_id = {row["id"]: row for row in theirs}
    own = [row for row in theirs if as_written(row) not in started_with]
    # A try scored with another of the record's scorers is left out. Its score says nothing about which of
    # the worker's tries is best here, and the candidate was not made for the scorer the round would file
    # it under. The worker wrote its lines, so the name can hold anything: only a declared name counts.

    def scored_elsewhere(row):
        return isinstance(row.get("scorer_name"), str) and row["scorer_name"] in other_scorers

    elsewhere = {(row["id"], row["scorer_name"]) for row in own if scored_elsewhere(row)}
    new = [row for row in own if not scored_elsewhere(row) and row["id"] not in seen
           and not (row["id"] in unanswered and record.never_judged(row))]
    # The worker's best few by its own scoring. A forged score only picks a candidate; it does not score it.
    claimed = [(record.exact_score(row), order, row) for order, row in enumerate(new)]
    claimed = [item for item in claimed if item[0] is not None]
    # Best first, the earlier of two equals first: the list is in that order and the sort keeps it.
    # Never sort on the negative: negating a decimal rounds it to 28 digits.
    claimed.sort(key=lambda item: item[0], reverse=higher)
    chosen = sorted(claimed[:args.keep], key=lambda item: item[1])  # parents before the tries built on them
    inside = placed(folder, "tries") + os.sep
    imported, errors, best, hold = [], [], None, None
    # A folder candidate is brought in from a copy kept beside the worker's folder. A stop ends the run
    # without tidying up, so a copy an earlier run left there is cleared before another is made.
    beside, ours = os.path.dirname(os.path.abspath(folder)), "bring-in-%s-" % worker
    try:
        for stale in os.listdir(beside):
            if stale.startswith(ours):
                shutil.rmtree(os.path.join(beside, stale), ignore_errors=True)
        for count, (_value, _order, row) in enumerate(chosen):
            source = os.path.realpath(os.path.join(folder, str(row.get("file"))))
            if not source.startswith(inside):
                errors.append("%s: its file is outside the worker's tries folder, so it was left out" % row.get("id"))
                continue
            in_record = {held["id"] for held in record.read_tries(root) if record.by_try_command(held)}
            parent, hops = named_parent(row), 0
            while parent is not None and parent not in in_record and hops < 1000:  # nearest ancestor the record holds
                parent, hops = named_parent(by_id.get(parent) or {}), hops + 1
            try:
                if os.path.isdir(source):
                    # Looked at in a copy of this script's own, so what is checked is what is submitted.
                    # The record keeps a folder's links as links: one that leads out of the folder would
                    # have the record's scorer read a file the worker never handed in and the record never kept.
                    hold = hold or tempfile.mkdtemp(prefix=ours, dir=beside)
                    copy = os.path.join(hold, "%d" % count, os.path.basename(source))
                    shutil.copytree(source, copy, symlinks=True)
                    leak = link_out_of(copy)
                    if leak is not None:
                        errors.append("%s: it holds a link that leads outside it (%s), so it was left out"
                                      % (row.get("id"), leak))
                        continue
                    source = copy
                line, _wrote = record.submit(root, source, scorer=args.scorer, line=str(row.get("line") or "main"),
                                             parent=parent if parent in in_record else None, round_no=args.round,
                                             worker=worker, **who)
            except (record.LockHeld, record.CaseError):
                raise  # nothing is wrong with the try: the worker is left unfinished and the same command brings it in
            except (record.RecordError, OSError) as error:
                errors.append("%s: %s" % (row.get("id"), str(error)[:300]))
                continue
            imported.append(line["id"])
            value = record.exact_score(line)
            if value is not None and (best is None or (value > best[0] if higher else value < best[0])):
                best = (value, line.get("score_text") or line["score"])
    finally:
        if hold:
            shutil.rmtree(hold, ignore_errors=True)
    found = {"recorded_by_worker": len(new), "brought_in": imported, "best": best[1] if best else None,
             "errors": errors, "other_scorer": len(elsewhere), "notes_chars": 0}
    if ended is not None:
        # What an attempt that was cut short had recorded is brought in before the worker starts again,
        # in this run of the round or an earlier one. The record holds it: the worker did not come back empty.
        found["salvaged"] = [row["id"] for row in record.read_tries(root)
                             if record.by_try_command(row) and row.get("round") == args.round
                             and row.get("worker") == worker and row["id"] not in imported]
        if not imported and not found["salvaged"]:
            if ended["failure"]:
                reason = ended["failure"]
            elif new:
                reason = "recorded %d tries, none of them valid" % len(new)
            elif elsewhere:
                reason = ("recorded %d tries with another scorer than the round's (%s), so none was brought in"
                          % (len(elsewhere), name))
            elif ended["timed_out"]:
                reason = "stopped at the time limit without recording a try"
            elif ended["exit"]:
                reason = "exited %s without recording a try" % ended["exit"]
            else:
                reason = "finished without recording a try"
            said = [row for row in record.read_tries(root) if row.get("kind") == "empty"
                    and row.get("round") == args.round and row.get("worker") == worker]
            if not said:  # a run that got this far and no further has already written the line
                record.record_empty(root, reason, round_no=args.round, worker=worker, **who)
            found["empty_reason"] = said[0].get("reason") if said else reason
    found["notes_chars"] = bring_notes(root, state, folder, worker, args.round, found["errors"])
    return found


def stand_still_when_stopping() -> None:
    """A stop kills every worker, says so and ends the run. A worker's end in between is the stop's doing.

    Nothing is written about that end and nothing of the worker's is brought in: the next run
    finds a worker that was cut short, and runs it again.
    """
    while stopping:
        time.sleep(60)


def run_worker(root: str, state: str, scratch: str, worker: str, args, brief: str, scorer_flag: str) -> dict:
    logs = os.path.join(state, worker)
    os.makedirs(logs, exist_ok=True)
    done = read_json(os.path.join(logs, "status.json"))
    if done and done.get("state") == "done":
        say("%s finished in an earlier run: not run again" % worker)
        return done
    who = {"tool": args.tool, "model": None, "asked": args.asked}
    prior = read_json(os.path.join(logs, "started.json")) or {}
    attempt, salvaged, ended = prior.get("attempt") or 0, [], None
    # How an attempt ended is written down before its tries are brought in. Bringing them in can fail
    # (the record's lock held by a long sync, a full disk) and the worker has still had its run.
    ended_path = os.path.join(logs, "ended.json")
    before = read_json(ended_path) or {}
    waited = None
    if prior and still_running(prior):
        say("%s is still running from an earlier run: waiting for it" % worker)
        waited = wait_for_earlier(worker, prior)
        stand_still_when_stopping()
    unseen = exited_unseen(logs, attempt, args.timeout) if prior and os.path.isdir(str(prior.get("workspace"))) else None
    if unseen and never_ran(state, logs, prior["workspace"], unseen):
        waited = unseen = None  # no agent ran in that attempt, so this worker still has its run to come
    if waited:
        folder, ended = prior["workspace"], waited
        write_json(ended_path, {"attempt": attempt, "ended": ended})
    elif (prior and before.get("attempt") == attempt and isinstance(before.get("ended"), dict)
          and os.path.isdir(str(prior.get("workspace")))):
        say("%s had ended before an earlier run could bring in what it recorded: not run again" % worker)
        folder, ended = prior["workspace"], before["ended"]
    elif unseen:
        say("%s finished while no run was watching it: not run again" % worker)
        folder, ended = prior["workspace"], unseen
        write_json(ended_path, {"attempt": attempt, "ended": ended})
    else:
        if prior and os.path.isdir(str(prior.get("workspace"))):
            # Cut short with a run of this script, or with the machine. What it scored is not thrown away.
            salvaged = collect(root, state, prior["workspace"], worker, args, None, who)["brought_in"]
            if salvaged:
                say("%s was cut short earlier: brought in %d tries it had recorded" % (worker, len(salvaged)))
        attempt += 1
        folder = os.path.join(scratch, "%s-%d" % (worker, attempt))
        own = os.path.join(folder, "scratch")  # workers left to name a temp folder themselves shared one
        prompt = brief.rstrip() + WORKSPACE_NOTE.format(worker=worker, round=args.round, scorer_flag=scorer_flag,
                                                        scratch=own)
        with open(os.path.join(logs, "prompt.md"), "w", encoding="utf-8") as handle:
            handle.write(prompt)
        starts, _lines_held = starting_points(root, state, args.scorer, args.lines, args.top)
        build_workspace(root, state, folder, prompt, starts, record.load_scorer(root, args.scorer)[1])
        started = {"attempt": attempt, "workspace": folder, "scratch": own, "at": now(),
                   "starts": [row["id"] for row in starts]}
        write_json(os.path.join(logs, "started.json"), started)
        say("%s started (attempt %d) in %s" % (worker, attempt, folder))
        ended = launch(worker, args.launcher, folder, prompt, logs, args.timeout, started)
        stand_still_when_stopping()
        why = never_ran(state, logs, folder, ended)
        if why:
            raise not_started(logs, started, why)
        write_json(ended_path, {"attempt": attempt, "ended": ended})
    who["model"] = answering_model(logs)
    found = collect(root, state, folder, worker, args, ended, who)
    status = {"state": "done", "worker": worker, "attempt": attempt, "workspace": folder, "model": who["model"],
              "finished_at": now()}
    status.update(ended)
    status.update(found)
    write_json(os.path.join(logs, "status.json"), status)
    say("%s done in %ss: recorded %d, brought in %d, best %s%s%s" % (
        worker, ended["seconds"], found["recorded_by_worker"], len(found["brought_in"]), found["best"],
        ", stopped at the time limit" if ended["timed_out"] else "",
        ", %d more it scored with another scorer were left out" % found["other_scorer"] if found["other_scorer"] else ""))
    return status


def guarded(root: str, state: str, scratch: str, worker: str, args, brief: str, scorer_flag: str) -> dict:
    """One worker's trouble is that worker's: the round still closes and says what went wrong."""
    try:
        return run_worker(root, state, scratch, worker, args, brief, scorer_flag)
    except Exception as error:  # noqa: BLE001 - reported per worker; the same command retries it
        say("%s failed: %s: %s" % (worker, type(error).__name__, error))
        return {"state": "failed", "worker": worker, "error": "%s: %s" % (type(error).__name__, error)}


def stop_everything(signum, _frame):
    """Kill every worker and end the run. A second signal lands here again, while the first is still at work."""
    global stopping, killing
    stopping = True
    if killing:
        return  # the first goes on: cut short here, it would leave for good what it has halted and not yet killed
    try:
        record.stop_scorers()  # a scorer the record is running for a worker's try is not in a worker's group
        with live_lock:
            groups = list(live.values()) + [pid for pid, mark in asked.items() if running(pid, mark)]
        killing = True
        for pid, under in hold_still(groups).items():
            signal_tree(pid, under, signal.SIGKILL)
        # Not `say`, and only when there is room: a worker's thread can be stuck in it, on output nobody reads.
        if select.select([], [1], [], 1)[1]:
            os.write(1, b"round: stopped by signal %d; run the same command again to finish the round\n" % signum)
    finally:
        os._exit(130)  # whatever went wrong above (a terminal that refuses the line), the run ends here


def check_launcher(launcher: str) -> None:
    """Refuse a launcher no worker could start, before the round opens.

    Started anyway, no worker runs, and the round is left open with its number of workers
    fixed by a typing mistake.
    """
    nothing = "No round was opened and no worker was started."
    try:
        command = shlex.split(launcher)
    except ValueError as error:
        raise record.RecordError("--launcher cannot be read as a command (%s). %s" % (error, nothing))
    if not command:
        raise record.RecordError("--launcher is empty. %s" % nothing)
    first = command[0]
    if "{" in first or (os.sep in first and not os.path.isabs(first)):
        return  # named from the worker's folder, which does not exist yet
    if shutil.which(first) is None:
        # A worker looks its command up from its own folder: a PATH entry that is not a full
        # path may find there what is not found from here, so that case is left to the worker.
        if any(not os.path.isabs(entry) for entry in os.environ.get("PATH", os.defpath).split(os.pathsep)):
            return
        raise record.RecordError("the launcher's command %s was not found, or cannot be run. %s" % (first, nothing))


def cmd_run(args) -> int:
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        raise record.RecordError("%s is not a folder" % root)
    if args.workers < 1 or args.timeout <= 0:
        raise record.RecordError("--workers must be at least 1 and --timeout above 0")
    if args.lines is not None and args.lines < 0:
        raise record.RecordError("--lines must be 0 or more. No round was opened and no worker was started.")
    for flag, count in (("--top", args.top), ("--keep", args.keep)):
        if count < 0:  # a negative count would drop tries from the wrong end of the list
            raise record.RecordError("%s must be 0 or more. No round was opened and no worker was started." % flag)
    args.scorer, spec = record.load_scorer(root, args.scorer)  # refuses here, before any worker starts
    several = len(read_json(os.path.join(root, record.SCORER_FILE)) or {}) > 1
    scorer_flag = " --scorer %s" % args.scorer if several else ""
    briefs = []
    for path in args.brief:
        with open(path, encoding="utf-8") as handle:
            briefs.append(handle.read())
    check_launcher(args.launcher)
    held = round_lock(root, args.round)
    if held is None:
        raise record.RecordError("another run of round.py holds round %d of %s. Wait for it, or stop it first."
                                 % (args.round, root))
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        if signum == signal.SIGHUP and signal.getsignal(signum) == signal.SIG_IGN:
            continue  # started under nohup: a hangup stays ignored, as whoever started the round asked
        signal.signal(signum, stop_everything)
    record.check_cases(root, args.scorer, spec)  # a scorer that is wrong on a known answer costs no worker
    state = open_round(root, args)
    scratch = os.path.abspath(args.scratch) if args.scratch else os.path.join(scratch_home(root), "r%d" % args.round)
    os.makedirs(scratch, exist_ok=True)
    try:
        _starts, lines_held = starting_points(root, state, args.scorer, args.lines, args.top)
    except (record.RecordError, OSError):
        lines_held = 0  # a scorer file has gone, say: each worker meets it, fails with the reason and can be retried
    if args.lines is not None and lines_held > args.lines:
        say("--lines %d: each worker is handed the best try of %d of the %d lines of attack; the rest are in "
            "its list of tries without their files" % (args.lines, args.lines, lines_held))
    # Worker i gets brief i, going round the list again when there are more workers than briefs.
    workers = [("r%dw%d" % (args.round, index + 1), briefs[index % len(briefs)]) for index in range(args.workers)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = [pool.submit(guarded, root, state, scratch, worker, args, brief, scorer_flag)
                for worker, brief in workers]
        # Python runs a signal's handler in this thread, the next time it is awake. The kernel may hand a
        # stop signal to a worker's thread instead (it does when two arrive together), and a wait with no
        # end would then sleep through it until a worker finished. So this thread wakes to look.
        while concurrent.futures.wait(jobs, timeout=0.5).not_done:
            pass
        statuses = [job.result() for job in jobs]
    failed = [status["worker"] for status in statuses if status.get("state") != "done"]
    if not failed:
        plan = read_json(os.path.join(state, "round.json")) or {}
        if not plan.get("closed_at"):  # a finished round run again keeps the time it closed
            plan["closed_at"] = now()
            write_json(os.path.join(state, "round.json"), plan)
    empty = sum(1 for status in statuses if status.get("state") == "done"
                and not status.get("brought_in") and not status.get("salvaged"))
    say("round %d %s: %d workers, %d brought nothing in%s" % (
        args.round, "done" if not failed else "not finished", len(statuses), empty,
        "; failed: %s (run the same command again to retry them)" % ", ".join(failed) if failed else ""))
    for handle in held:
        handle.close()
    return 0 if not failed else 1


def cmd_status(args) -> int:
    state = os.path.join(os.path.abspath(args.root), "rounds", "r%d" % args.round)
    plan = read_json(os.path.join(state, "round.json"))
    if not plan:
        raise record.RecordError("round %d has not been opened in %s" % (args.round, args.root))
    print("round %d: %s workers, opened %s, %s" % (args.round, plan.get("workers"), plan.get("opened_at"),
                                                   "closed %s" % plan["closed_at"] if plan.get("closed_at") else "not finished"))
    holder = round_holder(os.path.abspath(args.root), args.round)
    if holder is not None:
        print("  a run is working on this round now: process %s. `kill %s` stops it and its workers; the same "
              "run command finishes the round later." % (holder or "unknown", holder or "<its process id>"))
    for index in range(plan.get("workers") or 0):
        worker = "r%dw%d" % (args.round, index + 1)
        status = read_json(os.path.join(state, worker, "status.json"))
        if not status:
            started = read_json(os.path.join(state, worker, "started.json"))
            ended = read_json(os.path.join(state, worker, "ended.json")) or {}
            if started and not still_running(started) and ended.get("attempt") == started.get("attempt"):
                print("  %s: ended, and what it recorded is not brought in yet: the same run command does that" % worker)
                continue
            if started and started.get("refused"):
                print("  %s: could not be started (%s)" % (worker, started["refused"]))
                continue
            print("  %s: %s" % (worker, ("running" if still_running(started) else "started, not finished")
                                if started else "not started"))
            continue
        print("  %s: %ss, exit %s%s, recorded %s, brought in %d, best %s, model %s%s" % (
            worker, status.get("seconds"), status.get("exit"), " (time limit)" if status.get("timed_out") else "",
            status.get("recorded_by_worker"), len(status.get("brought_in") or []), status.get("best"),
            status.get("model") or "not reported",
            ", attempt %s" % status["attempt"] if (status.get("attempt") or 1) > 1 else "")
            + (", %d more brought in from an attempt that was cut short" % len(status["salvaged"])
               if status.get("salvaged") else ""))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="round.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="run one round of workers, or finish one that was stopped")
    p_run.add_argument("root")
    p_run.add_argument("--round", type=int, required=True)
    p_run.add_argument("--workers", type=int, required=True)
    p_run.add_argument("--brief", required=True, action="append",
                       help="file holding what a worker is asked to do; give it once for every worker, or once per "
                            "assignment to hand them out in turn")
    p_run.add_argument("--launcher", required=True, help="command that starts one worker; see the top of this file")
    p_run.add_argument("--timeout", type=float, default=900, help="seconds a worker may run (default 900)")
    p_run.add_argument("--lines", type=int, default=None,
                       help="hand each worker the best try of only this many lines of attack, the best lines first "
                            "(default: every line)")
    p_run.add_argument("--top", type=int, default=3, help="best tries overall each worker is also given")
    p_run.add_argument("--keep", type=int, default=5, help="tries brought in from each worker, its best first")
    p_run.add_argument("--scorer", help="which declared scorer the round uses, when the record declares several")
    p_run.add_argument("--tool", help="name of the agent tool the launcher starts, stamped on each try")
    p_run.add_argument("--asked", help="the model the launcher asks for, stamped on each try")
    p_run.add_argument("--scratch", help="where the workers' folders go")
    p_run.set_defaults(func=cmd_run)
    p_status = sub.add_parser("status", help="what each worker of a round did")
    p_status.add_argument("root")
    p_status.add_argument("--round", type=int, required=True)
    p_status.set_defaults(func=cmd_status)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except record.RecordError as error:
        print("round: " + str(error), file=sys.stderr)
        return error.status
    except OSError as error:
        print("round: %s" % error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    if sys.stdout is not None:  # None when it was closed before the start
        sys.stdout.reconfigure(errors="backslashreplace")  # the log can hold text this terminal cannot be sent
    sys.exit(main())
