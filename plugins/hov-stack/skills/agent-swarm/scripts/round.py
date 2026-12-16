#!/usr/bin/env python3
"""Run one round of fresh workers on a campaign record, from the shell.

Each worker is a fresh agent session started by a command you pass, so any agent tool can
be a worker. Each gets a folder of its own holding a copy of the record: the brief, the
scorer, the notes, the tries so far, and the kept copies of the best try of every line of
attack. It records candidates there with the record's own `record.py try`. When it stops,
this script submits what it recorded to the real record through the same `try`, so the real
record's scorer scored every line the real record holds: a worker cannot write a score into
it. A worker that brings nothing in still leaves a line saying so.

  round.py run <root> --round <n> --workers <k> --brief <file> [--brief <file> ...]
      --launcher '<command>' [--timeout <seconds>] [--lines <n>] [--top <n>] [--keep <n>] [--scorer <name>]
      [--tool <name>] [--asked <model>] [--scratch <folder>]
      Open round n, start k workers at once, wait, and bring their tries and notes into
      <root>. In the launcher, {prompt} is replaced by the worker's whole prompt,
      {prompt_file} by a file holding it and {workspace} by the worker's folder; the
      command runs in that folder, without a shell, so name it as PATH finds it or by
      its full path: a command that cannot be found opens no round. Examples:
        claude -p {prompt} --output-format json
        codex exec --skip-git-repo-check -C {workspace} -s workspace-write {prompt}
      Name the model in the launcher when the round should run on a particular one.
      Give --brief once and every worker gets the same assignment. Give it several
      times and the briefs are handed out in turn, so each worker can have a line of
      attack of its own.
      Run the same command again to finish a round that was stopped: a worker that
      finished is not run again, one still running is waited for, and one that was cut
      short is run again after what it had recorded is brought in.
  round.py status <root> --round <n>
      Print what each worker of round n did.

The launcher starts an agent's own command-line tool. This script never calls a model API.
To let a round outlive the session that started it, start it detached:
  setsid nohup python3 round.py run ... > round.log 2>&1 &
The number the shell prints for that is setsid's, not this script's: `round.py status`
prints the process to signal. Stopping this script stops its workers and what they started.
Started under nohup it ignores a hangup, as nohup asks: stop it with TERM or INT.
A round's files are in <root>/rounds/r<n>/. The workers' folders are scratch (under the
system temp folder unless --scratch names another place) and can be deleted once the round
is done. Each holds a `scratch/` folder that worker's prompt names as its own, where its
code and logs are. Exit status: 0 the round is done, 1 usage error, a worker that failed or another
run holding this round, 130 stopped by a signal.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import hashlib
import importlib.util
import json
import os
import re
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
live_lock = threading.Lock()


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


def round_lock(root: str, round_no: int):
    """One run at a time for one round. Returns the held lock, or None when another run holds it."""
    mark = hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    folder = os.path.join(tempfile.gettempdir(), "campaign-rounds", "%s-%s" % (os.path.basename(root), mark))
    os.makedirs(folder, exist_ok=True)
    handle = open(os.path.join(folder, "r%d.lock" % round_no), "a+")  # never emptied by a run that is refused
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write("%d\n" % os.getpid())  # `status` reads it: the process to signal to stop this run
    handle.flush()
    return handle


def round_holder(root: str, round_no: int):
    """The process id of the run holding this round, or None when no run does."""
    mark = hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    path = os.path.join(tempfile.gettempdir(), "campaign-rounds", "%s-%s" % (os.path.basename(root), mark),
                        "r%d.lock" % round_no)
    try:
        handle = open(path, "r+")
    except OSError:
        return None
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


def starting_points(root: str, state: str, scorer: str, lines: int, top: int) -> list:
    """The tries a worker is handed copies of: the best of each line, then the best overall."""
    _name, spec = record.load_scorer(root, scorer)
    mark = record.scorer_id(root, spec)
    groups, _counts = record.ranked_tries(record.read_tries(state, "tries-at-open.jsonl"))
    chosen, seen = [], set()
    for group in groups:
        if group["scorer"] != mark:
            continue  # scored by a scorer that has since changed
        for row in record.best_of_each_line(group["ranked"])[:lines] + group["ranked"][:top]:
            if row["id"] not in seen:
                seen.add(row["id"])
                chosen.append(row)
    return chosen


def build_workspace(root: str, state: str, folder: str, prompt: str, starts: list) -> None:
    """A worker's own copy of the record, as it stood when the round opened."""
    remove_tree(folder)
    os.makedirs(folder)
    shutil.copytree(os.path.join(root, "frozen"), os.path.join(folder, "frozen"), symlinks=True)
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
            shutil.copyfile(source, target)
    with open(os.path.join(folder, "PROMPT.md"), "w", encoding="utf-8") as handle:
        handle.write(prompt)


def descendants(pid: int) -> list:
    """Every process started under pid, however deep, as (pid, start mark).

    Taken before a worker is stopped. An agent runs its shell tools in sessions of their own,
    so a signal to the worker's process group does not reach them, and once the worker is gone
    they have no parent left to find them by.
    """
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
            return []
        for line in said.stdout.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                parents[int(parts[0])] = int(parts[1])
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


def signal_tree(pid: int, under: list, sig: int) -> None:
    """Signal the worker's process group and each process found under it."""
    try:
        os.killpg(pid, sig)
    except OSError:
        pass
    for child, mark in under:
        if mark is not None and running(child, mark):  # the same process, not a later one with its number
            try:
                os.kill(child, sig)
            except OSError:
                pass


def stop_tree(pid: int) -> None:
    """Stop a worker and everything it started: ask, wait up to ten seconds, then kill."""
    tree = [(pid, process_mark(pid))] + descendants(pid)
    signal_tree(pid, tree, signal.SIGTERM)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and any(running(*item) for item in tree):
        time.sleep(0.2)
    signal_tree(pid, tree, signal.SIGKILL)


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
    begun = time.monotonic()
    with open(os.path.join(logs, "stdout.log"), "wb") as out, open(os.path.join(logs, "stderr.log"), "wb") as err:
        try:
            proc = subprocess.Popen(argv, cwd=folder, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    start_new_session=True)
        except OSError as error:
            return {"exit": None, "timed_out": False, "seconds": 0.0, "failure": "could not start: %s" % error}
        with live_lock:
            live[worker] = proc.pid
        started.update(pid=proc.pid, pid_mark=process_mark(proc.pid), deadline=time.time() + timeout + GRACE + 15)
        write_json(os.path.join(logs, "started.json"), started)
        timed_out = False
        try:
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


def collect(root: str, state: str, folder: str, worker: str, args, ended, who: dict) -> dict:
    """Bring what a worker recorded into the real record, which scores it again.

    ended is how the worker's run ended; None means an earlier, cut-short attempt is being
    salvaged, so only its tries are brought in and the run is not yet accounted for.
    """
    _name, spec = record.load_scorer(root, args.scorer)
    higher = spec["better"] == "higher"
    at_open = [row for row in record.read_tries(state, "tries-at-open.jsonl") if record.by_try_command(row)]
    # A try the record's scorer never answered on (it ran out of time or could not start) is still open:
    # a worker that scores it brings it in. Its unanswered line, which the worker's copy starts with, is not news.
    seen = {row["id"] for row in at_open if not record.never_judged(row)}
    unanswered = {row["id"] for row in at_open} - seen
    theirs = record.read_tries(folder)
    by_id = {row["id"]: row for row in theirs if record.by_try_command(row)}
    new = [row for row in theirs if record.by_try_command(row) and row["id"] not in seen
           and not (row["id"] in unanswered and record.never_judged(row))]
    # The worker's best few by its own scoring. A forged score only picks a candidate; it does not score it.
    claimed = [(record.exact_score(row), order, row) for order, row in enumerate(new)]
    claimed = [item for item in claimed if item[0] is not None]
    # Best first, the earlier of two equals first: the list is in that order and the sort keeps it.
    # Never sort on the negative: negating a decimal rounds it to 28 digits.
    claimed.sort(key=lambda item: item[0], reverse=higher)
    chosen = sorted(claimed[:args.keep], key=lambda item: item[1])  # parents before the tries built on them
    inside = placed(folder, "tries") + os.sep
    imported, errors, best = [], [], None
    for _value, _order, row in chosen:
        source = os.path.realpath(os.path.join(folder, str(row.get("file"))))
        if not source.startswith(inside):
            errors.append("%s: its file is outside the worker's tries folder, so it was left out" % row.get("id"))
            continue
        in_record = {held["id"] for held in record.read_tries(root) if record.by_try_command(held)}
        parent, hops = named_parent(row), 0
        while parent is not None and parent not in in_record and hops < 1000:  # nearest ancestor the record holds
            parent, hops = named_parent(by_id.get(parent) or {}), hops + 1
        try:
            line, _wrote = record.submit(root, source, scorer=args.scorer, line=str(row.get("line") or "main"),
                                         parent=parent if parent in in_record else None, round_no=args.round,
                                         worker=worker, **who)
        except (record.RecordError, OSError) as error:
            errors.append("%s: %s" % (row.get("id"), str(error)[:300]))
            continue
        imported.append(line["id"])
        value = record.exact_score(line)
        if value is not None and (best is None or (value > best[0] if higher else value < best[0])):
            best = (value, line.get("score_text") or line["score"])
    found = {"recorded_by_worker": len(new), "brought_in": imported, "best": best[1] if best else None,
             "errors": errors, "notes_chars": 0}
    if ended is None:
        return found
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
        elif ended["timed_out"]:
            reason = "stopped at the time limit without recording a try"
        elif ended["exit"]:
            reason = "exited %s without recording a try" % ended["exit"]
        else:
            reason = "finished without recording a try"
        record.record_empty(root, reason, round_no=args.round, worker=worker, **who)
        found["empty_reason"] = reason
    notes_before = read_text(os.path.join(state, "notes-at-open.md"))
    notes_path = os.path.join(folder, "notes.md")
    if os.path.lexists(notes_path) and os.path.realpath(notes_path) != placed(folder, "notes.md"):
        found["errors"].append("notes.md leads outside the worker's folder, so it was left out")
        notes_now = notes_before
    else:
        notes_now = read_text(notes_path)
    if notes_now.startswith(notes_before):
        added = notes_now[len(notes_before):].strip()
    else:  # written over, not added to: what the worker added is the lines the notes did not hold at the open
        known = set(notes_before.splitlines())
        fresh = [line for line in notes_now.splitlines() if not line.strip() or line not in known]
        added = re.sub(r"\n{3,}", "\n\n", "\n".join(fresh)).strip()  # blank lines stay, one at a time
    if added:
        heading = "## round %d, worker %s" % (args.round, worker)
        if added.lower().startswith(heading.lower()):  # the worker wrote the same heading itself
            added = added[len(heading):].strip()
        held = record.append_lock(root)
        try:
            with open(os.path.join(root, "notes.md"), "a", encoding="utf-8") as handle:
                handle.write("\n\n%s\n\n%s\n" % (heading, added[:NOTES_KEEP]))
        finally:
            held.close()
        found["notes_chars"] = len(added)
    return found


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
    if prior and still_running(prior):
        say("%s is still running from an earlier run: waiting for it" % worker)
        folder = prior["workspace"]
        ended = wait_for_earlier(worker, prior)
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
        starts = starting_points(root, state, args.scorer, args.lines, args.top)
        build_workspace(root, state, folder, prompt, starts)
        started = {"attempt": attempt, "workspace": folder, "scratch": own, "at": now(),
                   "starts": [row["id"] for row in starts]}
        write_json(os.path.join(logs, "started.json"), started)
        say("%s started (attempt %d) in %s" % (worker, attempt, folder))
        ended = launch(worker, args.launcher, folder, prompt, logs, args.timeout, started)
    who["model"] = answering_model(logs)
    found = collect(root, state, folder, worker, args, ended, who)
    status = {"state": "done", "worker": worker, "attempt": attempt, "workspace": folder, "model": who["model"],
              "finished_at": now()}
    status.update(ended)
    status.update(found)
    write_json(os.path.join(logs, "status.json"), status)
    say("%s done in %ss: recorded %d, brought in %d, best %s%s" % (
        worker, ended["seconds"], found["recorded_by_worker"], len(found["brought_in"]), found["best"],
        ", stopped at the time limit" if ended["timed_out"] else ""))
    return status


def guarded(root: str, state: str, scratch: str, worker: str, args, brief: str, scorer_flag: str) -> dict:
    """One worker's trouble is that worker's: the round still closes and says what went wrong."""
    try:
        return run_worker(root, state, scratch, worker, args, brief, scorer_flag)
    except Exception as error:  # noqa: BLE001 - reported per worker; the same command retries it
        say("%s failed: %s: %s" % (worker, type(error).__name__, error))
        return {"state": "failed", "worker": worker, "error": "%s: %s" % (type(error).__name__, error)}


def stop_everything(signum, _frame):
    with live_lock:
        groups = list(live.values())
    for pid in groups:
        signal_tree(pid, descendants(pid), signal.SIGKILL)
    say("stopped by signal %d; run the same command again to finish the round" % signum)
    os._exit(130)


def check_launcher(launcher: str) -> None:
    """Refuse a launcher no worker could start, before the round opens.

    Started anyway, every worker ends at once with exit 127, each leaves a line saying it
    recorded nothing, and the round closes as done: its number is spent on a typing mistake.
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
    args.scorer, _spec = record.load_scorer(root, args.scorer)  # refuses here, before any worker starts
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
    state = open_round(root, args)
    mark = hashlib.sha256(root.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    scratch = os.path.abspath(args.scratch) if args.scratch else os.path.join(
        tempfile.gettempdir(), "campaign-rounds", "%s-%s" % (os.path.basename(root), mark), "r%d" % args.round)
    os.makedirs(scratch, exist_ok=True)
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        if signum == signal.SIGHUP and signal.getsignal(signum) == signal.SIG_IGN:
            continue  # started under nohup: a hangup stays ignored, as whoever started the round asked
        signal.signal(signum, stop_everything)
    # Worker i gets brief i, going round the list again when there are more workers than briefs.
    workers = [("r%dw%d" % (args.round, index + 1), briefs[index % len(briefs)]) for index in range(args.workers)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        statuses = list(pool.map(lambda job: guarded(root, state, scratch, job[0], args, job[1], scorer_flag),
                                 workers))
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
    held.close()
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
    p_run.add_argument("--lines", type=int, default=12, help="lines of attack whose best try each worker is given")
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
    sys.exit(main())
