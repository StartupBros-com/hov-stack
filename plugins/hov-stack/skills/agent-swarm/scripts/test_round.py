#!/usr/bin/env python3
"""End-to-end tests for round.py.

Every test runs the real command line. The worker is a small script standing in for an
agent: it reads its prompt to learn which worker it is, then follows the steps a plan file
gives that worker, recording candidates with the `record.py` in its own folder as a real
worker is told to.

  python3 -I -m unittest discover -s <this dir> -p test_round.py -v
"""
import fcntl
import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
import unittest

from test_record import CAP, HERE, SCRIPT
from test_tries import DIGITS, FOLDER_SCORER, GATED, TriesCase

ROUND = os.path.join(HERE, "round.py")

WORKER = r'''
import json, os, re, subprocess, sys, time
workspace, plan_path = sys.argv[1], sys.argv[2]
os.chdir(workspace)
me = re.search(r"You are worker (\S+) of round", open("PROMPT.md").read()).group(1)
plan = json.load(open(plan_path))
made = []


def ranked():
    said = subprocess.run([sys.executable, "-I", "record.py", "tries", ".", "--json"], capture_output=True, text=True, check=True)
    return json.loads(said.stdout)["scorers"][0]["ranked"]


for count, step in enumerate(plan.get(me, plan.get("*", []))):
    kind = step[0]
    if kind == "try":
        path = "cand-%d.txt" % count
        open(path, "w").write(step[1])
        argv = [sys.executable, "-I", "record.py", "try", ".", path, "--line", step[2], "--json"]
        parent = step[3] if len(step) > 3 else None
        if parent == "prev":
            argv += ["--parent", made[-1]]
        elif parent == "best":
            argv += ["--parent", ranked()[0]["id"]]
        if len(step) > 4:
            argv += ["--scorer", step[4]]
        said = subprocess.run(argv, capture_output=True, text=True)
        if said.returncode != 0:
            sys.stderr.write(said.stderr)
            sys.exit(9)
        made.append(json.loads(said.stdout)["id"])
    elif kind == "folder":  # a folder candidate: its files, then its links, recorded as a real worker records one
        path = "cand-%d" % count
        for rel, body in step[1].items():
            os.makedirs(os.path.dirname(os.path.join(path, rel)), exist_ok=True)
            open(os.path.join(path, rel), "w").write(body)
        for rel, target in (step[3] if len(step) > 3 else {}).items():
            os.symlink(target, os.path.join(path, rel))
        said = subprocess.run([sys.executable, "-I", "record.py", "try", ".", path, "--line", step[2], "--json"],
                              capture_output=True, text=True)
        if said.returncode != 0:
            sys.stderr.write(said.stderr)
            sys.exit(9)
    elif kind == "note":
        open("notes.md", "a").write(step[1] + "\n")
    elif kind == "rewrite":  # the notes written over, not added to: new text before and after what was there
        was = open("notes.md").read()
        open("notes.md", "w").write(step[1] + was + step[2])
    elif kind == "sleep":
        time.sleep(step[1])
    elif kind == "forge":  # a line the worker wrote itself, and perhaps the file it names
        if len(step) > 2:
            os.makedirs(os.path.dirname(step[1]["file"]), exist_ok=True)
            open(step[1]["file"], "w").write(step[2])
        open("tries.jsonl", "a").write(json.dumps(step[1]) + "\n")
    elif kind == "link":
        if os.path.dirname(step[1]):
            os.makedirs(os.path.dirname(step[1]), exist_ok=True)
        if os.path.lexists(step[1]):
            os.remove(step[1])
        os.symlink(step[2], step[1])
    elif kind == "swap":  # its whole folder becomes a link to another place
        here = os.getcwd()
        os.chdir("/")
        os.rename(here, here + ".moved")
        os.symlink(step[1], here)
    elif kind == "touch":
        open(step[1], "w").write(str(os.getpid()))
    elif kind == "spawn":  # as an agent's shell tool does: a child in a session of its own
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
        open(step[1], "w").write(str(child.pid))
    elif kind == "deaf":  # one that does not end when it is asked to, and says when it no longer hears
        subprocess.Popen([sys.executable, "-c", "import os, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                          "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)", step[1]], start_new_session=True)
    elif kind == "storm":  # many such children, one after another
        with open(step[1], "a") as out:
            until = time.monotonic() + 15  # longer than any stop takes to look
            while time.monotonic() < until:
                out.write("%d\n" % subprocess.Popen(["sleep", "60"], start_new_session=True).pid)
                out.flush()
                time.sleep(0.005)
    elif kind == "say":
        print(step[1])
    elif kind == "args":  # what the launcher handed over after the workspace and the plan
        open(step[1], "w").write("\n".join(sys.argv[3:]))
    elif kind == "exit":
        sys.exit(step[1])
'''


# round.py with the wait for the record's lock cut from 300 seconds to 1, so a test of it takes seconds.
SHORT_WAIT = """import importlib.util, sys
spec = importlib.util.spec_from_file_location("driver", sys.argv[1])
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
driver.record.LOCK_WAIT_SECONDS = 1
sys.exit(driver.main(sys.argv[2:]))
"""


# round.py as a module, for the stand-ins below.
LOADED = """import fcntl, importlib.util, os, signal, sys, time
spec = importlib.util.spec_from_file_location("driver", sys.argv[1])
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
"""

# A sync that takes the record's lock right after the first try is brought in, and keeps it. The wait for
# that lock is cut to 1 second.
LOCK_AFTER_TRY = LOADED + """driver.record.LOCK_WAIT_SECONDS = 1
real, held = driver.record.submit, []


def submit_then_a_sync_starts(root, *args, **kwargs):
    said = real(root, *args, **kwargs)
    if not held:
        handle = open(os.path.join(driver.record.git_dir(root), "campaign-record.lock"), "w")
        fcntl.flock(handle, fcntl.LOCK_EX)
        held.append(handle)
    return said


driver.record.submit = submit_then_a_sync_starts
sys.exit(driver.main(sys.argv[2:]))
"""

# A terminal that is slow to take the last line of a run that was told to stop.
SLOW_STOP = LOADED + """real = driver.say


def slow_to_say_it_stopped(message):
    if message.startswith("stopped by signal"):
        time.sleep(3)
    real(message)


driver.say = slow_to_say_it_stopped
sys.exit(driver.main(sys.argv[2:]))
"""

# A stop signal the kernel hands to a worker's thread, as it may when two arrive together. Python runs the
# handler in the main thread, which is asleep waiting for the workers.
SIGNAL_TO_A_WORKER_THREAD = LOADED + """import threading
real = driver.launch


def launch_and_take_the_signal(*args, **kwargs):
    taker = threading.get_ident()

    def send():
        while not driver.live:
            time.sleep(0.05)
        time.sleep(0.5)
        signal.pthread_kill(taker, signal.SIGTERM)

    threading.Thread(target=send, daemon=True).start()
    return real(*args, **kwargs)


driver.launch = launch_and_take_the_signal
sys.exit(driver.main(sys.argv[2:]))
"""

# What a second stop signal meets when it lands while the first is being handled: the handler called
# again in the same thread, with the first call's lock held. And a terminal that refuses the last line.
STOP_TWICE = LOADED + """if sys.argv[2] == "a second signal":
    with driver.live_lock:
        driver.stop_everything(signal.SIGINT, None)


def refused(message):
    raise RuntimeError("reentrant call inside <_io.BufferedWriter name='<stdout>'>")


driver.say = refused
driver.stop_everything(signal.SIGTERM, None)
"""


# A signal that lands while a worker is being started: after its process is there, before `launch` hears of it.
SIGNAL_WHILE_STARTING = LOADED + """import subprocess
real = subprocess.Popen


class Slow(real):
    def __init__(self, argv, *args, **kwargs):
        super().__init__(argv, *args, **kwargs)
        if "fake_worker" in " ".join(argv):
            with open(os.environ["PIDS"], "a") as out:
                out.write("%d\\n" % self.pid)
            os.kill(os.getpid(), int(os.environ["SIGNAL"]))
            time.sleep(2)


subprocess.Popen = Slow
sys.exit(driver.main(sys.argv[2:]))
"""

# A stop that lands after a worker's process is written down and before it is listed, and has looked at the list
# by the time it is. The run then goes on for 1.5 seconds.
STOP_BEFORE_THE_GO = LOADED + """import threading
real_write, real_hold, looked = driver.write_json, driver.hold_still, threading.Event()


def write(path, body):
    real_write(path, body)
    if path.endswith("started.json") and "pid" in body:
        os.kill(os.getpid(), signal.SIGTERM)
        looked.wait(10)


def hold(pids):
    found = real_hold(pids)
    looked.set()
    time.sleep(1.5)
    return found


driver.write_json, driver.hold_still = write, hold
sys.exit(driver.main(sys.argv[2:]))
"""

# Time passes between the look at what a worker has running and each signal to it.
SLOW_SIGNALS = LOADED + """real = driver.signal_tree


def slow(*args):
    time.sleep(0.5)
    real(*args)


driver.signal_tree = slow
sys.exit(driver.main(sys.argv[2:]))
"""

# A second stop signal that lands when the worker's own group is killed and what it started is not yet.
STOP_AGAIN_WHILE_KILLING = LOADED + """real, sent = driver.signal_tree, []


def again(pid, under, sig):
    if not sent:
        sent.append(pid)
        os.killpg(pid, sig)
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.2)
    real(pid, under, sig)


driver.signal_tree = again
sys.exit(driver.main(sys.argv[2:]))
"""

# A worker's start that never returns, as one in a folder on a share that went away. A stop comes once an
# earlier run's worker is on the list of what to stop, or after 5 seconds.
START_THAT_HANGS = LOADED + """def hang(*args, **kwargs):
    until = time.monotonic() + 5
    while not driver.live and time.monotonic() < until:
        time.sleep(0.05)
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(600)


def later(*args, real=driver.wait_for_earlier):
    time.sleep(1.5)
    return real(*args)


driver.wait_for_earlier = later
driver.subprocess.Popen = hang
sys.exit(driver.main(sys.argv[2:]))
"""

# `round.py status` held up for 3 seconds at the moment it looks at the round's lock.
SLOW_LOOK = LOADED + """real = fcntl.flock


def slow(handle, how):
    said = real(handle, how)
    if how == (fcntl.LOCK_SH | fcntl.LOCK_NB):
        open(os.environ["LOOKING"], "w").close()
        time.sleep(3)
    return said


driver.fcntl.flock = slow
sys.exit(driver.main(sys.argv[2:]))
"""

# round.py with a worker's own deadline cut from 30 seconds past its time limit to 1.
SHORT_GRACE = LOADED + """driver.GRACE = 1
sys.exit(driver.main(sys.argv[2:]))
"""

# record.py with a slow wait for the lock that registers a scorer, so a signal can land in that wait.
SLOW_REGISTER = """import importlib.util, os, sys, time
spec = importlib.util.spec_from_file_location("record", sys.argv[1])
record = importlib.util.module_from_spec(spec)
spec.loader.exec_module(record)
real = record.scorers_lock


class Slow:
    def __enter__(self):
        if not os.path.exists(sys.argv[2]):
            open(sys.argv[2], "w").write("waiting")
            time.sleep(5)
        return real.__enter__()

    def __exit__(self, *left):
        return real.__exit__(*left)


record.scorers_lock = Slow()
sys.exit(record.main(sys.argv[3:]))
"""


def forged(file, score=999999, line="forged", ident="f" * 12):
    return {"id": ident, "kind": "try", "score": score, "valid": True, "scorer": "0" * 12, "better": "higher",
            "file": file, "line": line}


class RoundCase(TriesCase):
    def setUp(self):
        super().setUp()
        self.env["TMPDIR"] = self.tmp  # the round's lock and scratch stay inside this test's folder
        self.root = self.plain
        self.declare(self.root)
        self.fake = self.write(self.tmp, "fake_worker.py", WORKER)
        self.plan = os.path.join(self.tmp, "plan.json")
        self.brief = self.write(self.tmp, "brief-for-workers.md", "Make the sum as large as you can.\n")
        self.scratch = os.path.join(self.tmp, "scratch")

    def argv(self, plan, workers=1, round_no=1, timeout=30, flags=(), launcher=None):
        self.write(self.tmp, "plan.json", json.dumps(plan))
        launcher = launcher or shlex.join([sys.executable, "-I", self.fake, "{workspace}", self.plan])
        return [sys.executable, "-I", ROUND, "run", self.root, "--round", str(round_no), "--workers", str(workers),
                "--brief", self.brief, "--launcher", launcher, "--timeout", str(timeout), "--scratch", self.scratch,
                "--tool", "fake-agent", "--asked", "m-asked", *flags]

    def round(self, plan, expect=0, **how):
        proc = subprocess.run(self.argv(plan, **how), env=self.env, capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, expect, "stdout:\n%s\nstderr:\n%s" % (proc.stdout, proc.stderr))
        return proc

    def start_round(self, plan, **how):
        return subprocess.Popen(self.argv(plan, **how), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True)

    def wrapped(self, name, body, plan, **how):
        """The run command with round.py loaded through a stand-in."""
        return [sys.executable, "-I", self.write(self.tmp, name, body), ROUND] + self.argv(plan, **how)[3:]

    def wait_for_worker(self, worker="r1w1", seconds=30):
        """Until the worker's process is written down: started.json is there a moment before that too."""
        rel, deadline = "rounds/r1/%s/started.json" % worker, time.monotonic() + seconds
        self.wait_for(os.path.join(self.root, rel), seconds)
        while "pid" not in json.loads(self.read(self.root, rel)):
            self.assertLess(time.monotonic(), deadline, "%s never got a process" % worker)
            time.sleep(0.05)

    def status(self, worker, round_no=1):
        with open(os.path.join(self.root, "rounds", "r%d" % round_no, worker, "status.json")) as handle:
            return json.load(handle)

    def tries(self):
        return [row for row in self.rows(self.root) if row.get("kind") == "try"]

    def wait_for(self, path, seconds=30):
        deadline = time.monotonic() + seconds
        while not os.path.exists(path):
            self.assertLess(time.monotonic(), deadline, "%s never appeared" % path)
            time.sleep(0.05)

    def gone(self, pid, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.1)
        return False


class OneRound(RoundCase):
    def test_a_round_brings_in_each_workers_tries_scored_by_the_record(self):
        plan = {"r1w%d" % n: [["try", "n 4\n%d\n" % n, "sum"], ["try", "n 4\n%d %d\n" % (n, 10 * n), "sum", "prev"],
                              ["note", "worker %d: adding a second number raised the sum" % n]] for n in (1, 2, 3)}
        out = self.round(plan, workers=3).stdout
        self.assertIn("round 1 done: 3 workers, 0 brought nothing in", out)
        tries = self.tries()
        self.assertEqual(sorted(row["score"] for row in tries), [1, 2, 3, 11, 22, 33])
        self.assertEqual({row["worker"] for row in tries}, {"r1w1", "r1w2", "r1w3"})
        self.assertEqual({(row["round"], row["tool"], row["asked"]) for row in tries}, {(1, "fake-agent", "m-asked")})
        by_id = {row["id"]: row for row in tries}
        for row in tries:  # the second try of each worker names the first as its parent
            if row["score"] > 3:
                self.assertEqual(by_id[row["parent"]]["worker"], row["worker"])
            self.assertTrue(os.path.isfile(os.path.join(self.root, row["file"])))
        notes = self.read(self.root, "notes.md")
        for n in (1, 2, 3):
            self.assertIn("## round 1, worker r1w%d" % n, notes)
            self.assertIn("worker %d: adding a second number raised the sum" % n, notes)
        self.assertEqual(self.status("r1w2")["best"], 22)
        shown = subprocess.run([sys.executable, "-I", ROUND, "status", self.root, "--round", "1"], env=self.env,
                               capture_output=True, text=True, check=True).stdout
        self.assertIn("round 1: 3 workers", shown)
        self.assertIn("r1w3: ", shown)
        self.assertIn("brought in 2, best 33", shown)

    def test_a_scorer_wrong_on_a_known_answer_starts_no_worker(self):
        self.write(self.root, "cases/good.txt", "n 4\n3 4\n")
        self.write(self.root, "cases.jsonl", '{"file": "cases/good.txt", "score": 8}\n')
        proc = self.round({"*": [["try", "n 4\n1\n", "sum"]]}, expect=1)
        self.assertIn("must score 8, and the scorer gave it 7", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "rounds", "r1")))
        self.write(self.root, "cases.jsonl", '{"file": "cases/good.txt", "score": 7}\n')
        self.round({"*": [["try", "n 4\n1\n", "sum"]]})
        self.assertEqual([row["kind"] for row in self.rows(self.root)], ["case", "try"])

    def test_a_known_answer_that_fails_while_a_worker_runs_loses_none_of_its_tries(self):
        started = os.path.join(self.tmp, "started")
        plan = {"*": [["try", "n 4\n1\n", "sum"], ["touch", started], ["sleep", 3]]}
        running = self.start_round(plan)
        self.wait_for(started)
        self.write(self.root, "cases/fooled.txt", "n 4\n5\n")
        self.write(self.root, "cases.jsonl", '{"file": "cases/fooled.txt", "score": null}\n')
        out, _err = running.communicate(timeout=60)
        self.assertIn("must be refused, and the scorer gave it 5", out)
        self.assertEqual(self.tries(), [])
        self.write(self.root, "cases.jsonl", "")
        self.round(plan)
        self.assertEqual([row["score"] for row in self.tries()], [1])

    def test_a_round_stopped_while_it_checks_the_scorer_leaves_no_scorer_running(self):
        self.declare(self.root, "import os, time\nopen('scorer.pid', 'w').write(str(os.getpid()))\ntime.sleep(120)\n")
        self.write(self.root, "cases/good.txt", "n 4\n1\n")
        self.write(self.root, "cases.jsonl", '{"file": "cases/good.txt", "score": 1}\n')
        running = self.start_round({"*": []})
        deadline = time.monotonic() + 30
        pid = ""
        while not pid:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
            if os.path.exists(os.path.join(self.root, "scorer.pid")):
                pid = self.read(self.root, "scorer.pid")
        running.terminate()
        running.communicate(timeout=30)
        self.assertTrue(self.gone(int(pid)), "the scorer outlived the round")

    def test_a_score_a_worker_wrote_itself_counts_for_nothing(self):
        """The record scores what it is handed. A worker's own line only says which candidates to hand over."""
        plan = {"*": [["forge", forged("tries/forged/real.txt"), "n 4\n5\n"]]}
        self.round(plan)
        (row,) = self.tries()
        self.assertEqual((row["score"], row["worker"]), (5, "r1w1"))
        self.assertNotEqual(row["id"], "f" * 12)
        self.assertNotEqual(row["scorer"], "0" * 12)

    def test_a_parent_that_is_not_an_id_is_read_as_no_parent(self):
        """A worker writes its own lines, so the field can hold anything. The round still closes."""
        plan = {"*": [["forge", dict(forged("tries/forged/a.txt", ident="a" * 12), parent=["not", "an", "id"]), "n 4\n5\n"],
                      ["forge", dict(forged("tries/forged/b.txt", ident="b" * 12), parent={"id": "x"}), "n 4\n6\n"],
                      ["forge", dict(forged("tries/forged/c.txt", ident="c" * 12), parent="a" * 12), "n 4\n7\n"]]}
        self.assertIn("round 1 done", self.round(plan).stdout)
        self.assertEqual(sorted((row["score"], row["parent"]) for row in self.tries()), [(5, None), (6, None), (7, None)])
        self.assertEqual(self.status("r1w1")["errors"], [])

    def test_a_workers_best_is_picked_by_every_digit_when_higher_is_better(self):
        self.declare(self.root, source=DIGITS, valid=None, pin=None, better="higher")
        worse, better = "0.70000000000000000000000000000002", "0.70000000000000000000000000000008"
        self.round({"*": [["try", worse, "digits"], ["try", better, "digits"]]}, flags=("--keep", "1"))
        self.assertEqual([row["score_text"] for row in self.tries()], [better])

    def test_a_try_the_record_could_not_score_is_brought_in_once_a_worker_scores_it(self):
        self.declare(self.root, source=GATED, valid=None, pin=None, timeout=1)
        self.assertIn("stopped after 1 seconds", self.tried(self.root, "7\n", name="seven.txt").stdout)
        self.write(self.root, "go", "")
        self.round({"*": [["touch", "go"], ["try", "7\n", "again"]]})
        self.assertEqual([row["score"] for row in self.tries()], [None, 7])
        status = self.status("r1w1")
        self.assertEqual((status["recorded_by_worker"], len(status["brought_in"]), status["best"]), (1, 1, 7))
        found = self.ranked(self.root)
        self.assertEqual(([row["score"] for row in found["scorers"][0]["ranked"]], found["not_valid"]), ([7], 0))

    def test_notes_a_worker_wrote_over_bring_in_its_new_lines_once(self):
        """The brief says append. A worker that rewrites the file still has what it added carried, and nothing twice."""
        old = "".join("old line %03d\n%s" % (number, "\n" if number % 100 == 99 else "") for number in range(700))
        self.write(self.root, "notes.md", old)
        self.round({"*": [["rewrite", "# tidied by the worker\n", "seven beats five by two\n\nso start from seven\n"]]})
        now = self.read(self.root, "notes.md")
        self.assertTrue(now.startswith(old))
        added = now[len(old):]
        self.assertIn("# tidied by the worker", added)
        self.assertIn("seven beats five by two\n\nso start from seven", added)  # a blank line the worker wrote stays
        self.assertNotIn("old line", added)
        self.assertNotIn("\n\n\n", added.strip())

    def test_a_file_outside_the_workers_folder_is_never_brought_in(self):
        secret = self.write(self.tmp, "outside/secret.txt", "n 4\n424242\n")
        plan = {"*": [["forge", forged(os.path.relpath(secret, os.path.join(self.scratch, "r1w1-1")), ident="a" * 12)],
                      ["forge", forged(secret, ident="b" * 12)],
                      ["link", "tries/forged/link.txt", secret],
                      ["forge", forged("tries/forged/link.txt", ident="c" * 12)]]}
        self.round(plan)
        self.assertEqual(self.tries(), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "tries")))
        status = self.status("r1w1")
        self.assertEqual(len(status["errors"]), 3)
        self.assertIn("outside the worker's tries folder", status["errors"][0])
        (empty,) = [row for row in self.rows(self.root) if row.get("kind") == "empty"]
        self.assertEqual(empty["worker"], "r1w1")

    def test_a_folder_candidate_that_links_outside_itself_is_never_brought_in(self):
        """A kept folder holds its links as links, so one that leads out would have the record score a file it never kept."""
        self.declare(self.root, source=FOLDER_SCORER, candidate="folder", valid=None, pin=None)
        secret = self.write(self.tmp, "outside/secret.txt", "424242\n")
        self.write(self.tmp, "outside/more/n.txt", "9\n")
        plan = {"*": [["folder", {"a.txt": "1\n"}, "by-full-path", {"b.txt": secret}],
                      # From the copy a folder is scored on, two levels up is the temp folder: the same file again.
                      ["folder", {"a.txt": "2\n"}, "by-steps-up", {"b.txt": "../../outside/secret.txt"}],
                      ["folder", {"a.txt": "3\n"}, "a-linked-folder", {"more": os.path.dirname(secret) + "/more"}],
                      ["folder", {"a.txt": "4\n", "sub/c.txt": "5\n"}, "stays-inside", {"b.txt": "sub/c.txt"}]]}
        self.round(plan)
        self.assertEqual([(row["line"], row["score"]) for row in self.tries()], [("stays-inside", 14)])
        status = self.status("r1w1")
        self.assertEqual(len(status["errors"]), 3, status["errors"])
        for said in status["errors"]:
            self.assertIn("a link that leads outside it", said)

    def test_a_try_scored_with_another_scorer_is_not_brought_in_under_the_rounds(self):
        """Its score is another scorer's, so it cannot say which of the worker's tries is the best one."""
        spec = self.declare(self.root)
        self.write(self.root, "frozen/scorer.json", json.dumps({"main": spec, "small": dict(spec, better="lower")}))
        plan = {"*": [["try", "n 4\n9\n", "x", None, "small"], ["try", "n 4\n3\n", "x", None, "main"]]}
        self.round(plan, flags=("--scorer", "main", "--keep", "1"))
        self.assertEqual([(row["scorer_name"], row["score"]) for row in self.tries()], [("main", 3)])
        self.assertEqual(self.status("r1w1")["other_scorer"], 1)

    def test_a_worker_that_used_only_another_scorer_leaves_a_line_saying_so(self):
        spec = self.declare(self.root)
        self.write(self.root, "frozen/scorer.json", json.dumps({"main": spec, "small": dict(spec, better="lower")}))
        self.round({"*": [["try", "n 4\n9\n", "x", None, "small"]]}, flags=("--scorer", "main"))
        (empty,) = [row for row in self.rows(self.root) if row.get("kind") == "empty"]
        self.assertIn("another scorer than the round's", empty["reason"])
        self.assertEqual(self.tries(), [])

    def test_a_candidate_the_record_holds_under_another_scorer_is_brought_in_under_the_rounds(self):
        """What the record has seen is a candidate under a scorer, not a candidate."""
        spec = self.declare(self.root)
        self.write(self.root, "frozen/scorer.json", json.dumps({"main": spec, "small": dict(spec, better="lower")}))
        self.tried(self.root, "n 4\n7\n", "--scorer", "small", name="seven.txt")
        self.round({"*": [["try", "n 4\n7\n", "x", None, "main"]]}, flags=("--scorer", "main"))
        self.assertEqual(sorted(row["scorer_name"] for row in self.tries()), ["main", "small"])

    def test_a_tries_folder_that_is_a_link_elsewhere_brings_nothing_in(self):
        """The check is against where this script put the folder, not against wherever the folder now leads."""
        secret = self.write(self.tmp, "outside/secret.txt", "n 4\n424242\n")
        plan = {"*": [["link", "tries", os.path.dirname(secret)],
                      ["forge", forged("tries/secret.txt", ident="d" * 12)]]}
        self.round(plan)
        self.assertEqual(self.tries(), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "tries")))
        status = self.status("r1w1")
        self.assertEqual(len(status["errors"]), 1)
        self.assertIn("outside the worker's tries folder", status["errors"][0])

    def test_a_workers_folder_swapped_for_a_link_brings_nothing_in(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        self.write(elsewhere, "tries/forged/secret.txt", "n 4\n424242\n")
        self.write(elsewhere, "tries.jsonl", json.dumps(forged("tries/forged/secret.txt", ident="e" * 12)) + "\n")
        plan = {"*": [["swap", elsewhere]]}
        self.round(plan)
        self.assertEqual(self.tries(), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "tries")))

    def test_notes_that_are_a_link_elsewhere_bring_nothing_in(self):
        secret = self.write(self.tmp, "outside/private.txt", "a line from a file outside the worker's folder\n")
        plan = {"*": [["try", "n 4\n5\n", "sum"], ["link", "notes.md", secret]]}
        self.round(plan)
        kept = os.path.join(self.root, "notes.md")
        self.assertNotIn("a line from a file outside", self.read(self.root, "notes.md") if os.path.exists(kept) else "")
        status = self.status("r1w1")
        self.assertEqual(status["notes_chars"], 0)
        self.assertEqual(len(status["brought_in"]), 1)
        self.assertIn("notes.md leads outside the worker's folder", status["errors"][0])

    def test_a_worker_with_only_invalid_tries_still_leaves_a_line(self):
        self.round({"*": [["try", "n 4\nbad 1\n", "x"], ["try", "n 9\n50\n", "x"]]})
        self.assertEqual(self.tries(), [])
        (empty,) = [row for row in self.rows(self.root) if row.get("kind") == "empty"]
        self.assertEqual((empty["worker"], empty["round"], empty["reason"]),
                         ("r1w1", 1, "recorded 2 tries, none of them valid"))

    def test_workers_that_record_nothing_each_leave_a_line_saying_why(self):
        touched = os.path.join(self.tmp, "w2.pid")
        plan = {"r1w1": [["exit", 3]], "r1w2": [["touch", touched], ["sleep", 120]], "r1w3": []}
        started = time.monotonic()
        out = self.round(plan, workers=3, timeout=2).stdout
        self.assertLess(time.monotonic() - started, 60)
        self.assertIn("3 brought nothing in", out)
        reasons = {row["worker"]: row["reason"] for row in self.rows(self.root) if row.get("kind") == "empty"}
        self.assertEqual(reasons, {"r1w1": "exited 3 without recording a try",
                                   "r1w2": "stopped at the time limit without recording a try",
                                   "r1w3": "finished without recording a try"})
        self.assertTrue(self.status("r1w2")["timed_out"])
        self.assertTrue(self.gone(int(self.read(self.tmp, "w2.pid"))), "the worker past its time limit is still running")

    def test_the_same_candidate_from_two_workers_is_one_line(self):
        out = self.round({"*": [["try", "n 4\n7 7\n", "same"]]}, workers=4).stdout
        (row,) = self.tries()
        self.assertEqual(row["score"], 14)
        for n in (1, 2, 3, 4):
            self.assertEqual(self.status("r1w%d" % n)["brought_in"], [row["id"]])
        self.assertIn("0 brought nothing in", out)
        self.assertEqual(os.listdir(os.path.join(self.root, "tries/same")), [row["id"] + ".txt"])

    def test_only_a_workers_best_few_are_brought_in(self):
        plan = {"*": [["try", "n 4\n%d\n" % value, "many"] for value in (3, 9, 1, 7, 5)]}
        self.round(plan, flags=("--keep", "2"))
        self.assertEqual(sorted(row["score"] for row in self.tries()), [7, 9])
        self.assertEqual(self.status("r1w1")["recorded_by_worker"], 5)

    def test_the_model_that_answered_is_stamped_when_the_tool_reports_it(self):
        report = json.dumps({"result": "done", "modelUsage": {"m-small": {"outputTokens": 5},
                                                              "m-answered": {"outputTokens": 500}}})
        self.round({"*": [["try", "n 4\n2\n", "x"], ["say", report]]})
        (row,) = self.tries()
        self.assertEqual((row["model"], row["asked"]), ("m-answered", "m-asked"))
        self.assertEqual(self.status("r1w1")["model"], "m-answered")

    def test_a_record_with_no_declared_scorer_starts_no_worker(self):
        os.chmod(os.path.join(self.root, "frozen/scorer.json"), 0o644)
        os.unlink(os.path.join(self.root, "frozen/scorer.json"))
        touched = os.path.join(self.tmp, "ran")
        proc = self.round({"*": [["touch", touched]]}, expect=1)
        self.assertIn("declares no scorer", proc.stderr)
        self.assertFalse(os.path.exists(touched))
        self.assertFalse(os.path.exists(os.path.join(self.root, "rounds")))

    def test_a_launcher_no_worker_could_start_opens_no_round(self):
        """Started anyway, each worker exits 127 at once and the round closes as done with nothing in it."""
        for launcher, said in (("no-such-agent-tool -p {prompt}", "no-such-agent-tool was not found"),
                               ("claude -p 'an unfinished quote", "cannot be read as a command"),
                               ("  ", "--launcher is empty")):
            proc = self.round({"*": []}, expect=1, launcher=launcher)
            self.assertIn(said, proc.stderr)
            self.assertFalse(os.path.exists(os.path.join(self.root, "rounds")), launcher)
        self.assertEqual(self.rows(self.root), [])
        self.round({"*": [["try", "n 4\n3\n", "x"]]})  # the round's number was not spent
        self.assertEqual([row["score"] for row in self.tries()], [3])

    def test_a_worker_that_could_not_be_started_is_tried_again_not_counted_as_done(self):
        """A prompt too long to pass as one argument: no worker ran, so the round must not close on it."""
        self.write(self.tmp, "brief-for-workers.md", "x" * 3_000_000)
        launcher = shlex.join([sys.executable, "-I", self.fake, "{workspace}", self.plan, "{prompt}"])
        plan = {"*": [["try", "n 4\n3\n", "x"]]}
        proc = self.round(plan, expect=1, launcher=launcher)
        self.assertIn("r1w1 failed:", proc.stdout)
        self.assertIn("{prompt_file}", proc.stdout)
        self.assertIn("round 1 not finished", proc.stdout)
        self.assertEqual(self.rows(self.root), [])  # no line says a worker ran and found nothing
        self.round(plan)  # the same round, with a launcher that does not pass the prompt as an argument
        self.assertEqual([row["score"] for row in self.tries()], [3])

    def test_a_command_only_the_workers_folder_could_hold_is_left_to_the_worker(self):
        """With `.` on PATH a worker may find in its own folder what is not found from here: no refusal up front."""
        self.env["PATH"] = self.env.get("PATH", os.defpath) + os.pathsep + "."
        proc = subprocess.run(self.argv({"*": []}, launcher="no-such-agent-tool -p {prompt}"), env=self.env,
                              capture_output=True, text=True, timeout=180)
        self.assertNotIn("was not found", proc.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.root, "rounds", "r1")), proc.stderr)

    def test_a_brief_reaches_the_agent_as_written(self):
        """The launcher's own {workspace} is filled in; the same word inside a brief is the brief's."""
        self.write(self.tmp, "brief-for-workers.md", "Print f'{workspace}/out' and read {prompt_file}.\n")
        handed = os.path.join(self.tmp, "handed.txt")
        launcher = shlex.join([sys.executable, "-I", self.fake, "{workspace}", self.plan, "{prompt}", "in={workspace}"])
        self.round({"*": [["args", handed]]}, launcher=launcher)
        prompt, folder = self.read(self.tmp, "handed.txt").rsplit("\nin=", 1)
        self.assertEqual(folder, self.status("r1w1")["workspace"])
        self.assertEqual(prompt, self.read(folder, "PROMPT.md"))
        self.assertTrue(prompt.startswith("Print f'{workspace}/out' and read {prompt_file}."), prompt[:80])


class WhatAWorkerStartsFrom(RoundCase):
    def test_workers_get_the_best_of_every_line_not_only_the_leaders(self):
        """A line that trails can be the one that breaks through, so its best try travels too."""
        for value in (100, 99, 98, 97):
            self.tried(self.root, "n 4\n%d\n" % value, "--line", "leader")
        self.tried(self.root, "n 4\n5\n", "--line", "trailing")
        self.tried(self.root, "n 4\n4\n", "--line", "trailing")
        kept = {row["score"]: row["file"] for row in self.tries()}
        self.round({"*": [["try", "n 4\n1\n", "new"]]}, flags=("--top", "1", "--lines", "12"))
        workspace = self.status("r1w1")["workspace"]
        for score, there in ((100, True), (5, True), (99, False), (98, False), (4, False)):
            self.assertEqual(os.path.exists(os.path.join(workspace, kept[score])), there, "the try that scored %d" % score)
        prompt = self.read(self.root, "rounds/r1/r1w1/prompt.md")
        self.assertIn("Make the sum as large as you can.", prompt)
        self.assertIn("a line that trails can be the one that", prompt)
        self.assertNotIn("--scorer", prompt)
        at_open = self.read(self.root, "rounds/r1/tries-at-open.jsonl")
        self.assertEqual(at_open.count("\n"), 6)
        self.assertTrue(self.read(workspace, "tries.jsonl").startswith(at_open))  # then the worker's own line

    def test_several_briefs_are_handed_out_in_turn(self):
        """One brief for all makes every worker do the same thing; a lead can give each a line of its own."""
        other = self.write(self.tmp, "brief-rows.md", "Try rows of equal circles.\n")
        self.round({"*": []}, workers=3, flags=("--brief", other))
        first_lines = [self.read(self.root, "rounds/r1/r1w%d/prompt.md" % n).splitlines()[0] for n in (1, 2, 3)]
        self.assertEqual(first_lines, ["Make the sum as large as you can.", "Try rows of equal circles.",
                                       "Make the sum as large as you can."])

    def test_each_worker_is_told_a_scratch_folder_that_is_its_own(self):
        """Left to name a temp folder themselves, live workers of two rounds shared one and one file in it."""
        self.round({"*": []}, workers=3)
        named = []
        for n in (1, 2, 3):
            started = json.loads(self.read(self.root, "rounds/r1/r1w%d/started.json" % n))
            prompt = self.read(self.root, "rounds/r1/r1w%d/prompt.md" % n)
            self.assertIn("`%s`" % started["scratch"], prompt)
            self.assertTrue(os.path.isdir(started["scratch"]))
            self.assertEqual(os.path.dirname(started["scratch"]), started["workspace"])
            named.append(started["scratch"])
        self.assertEqual(len(set(named)), 3)

    def test_a_heading_the_worker_wrote_itself_is_not_written_twice(self):
        self.round({"*": [["note", "## Round 1, worker r1w1"], ["note", ""], ["note", "- ten works"]]})
        notes = self.read(self.root, "notes.md")
        self.assertEqual(notes.lower().count("## round 1, worker r1w1"), 1)
        self.assertIn("- ten works", notes)

    def test_a_larger_problems_solution_is_never_a_smaller_ones_start(self):
        """Scores compare only within one declared scorer: a record covering two sizes declares one for each."""
        spec = self.declare(self.root)
        self.write(self.root, "frozen/scorer.json", json.dumps({"n4": spec, "n9": dict(spec, pin={"instance": "n=9"})}))
        self.tried(self.root, "n 4\n7\n", "--scorer", "n4", "--line", "main")
        self.tried(self.root, "n 9\n500\n", "--scorer", "n9", "--line", "main")
        kept = {row["score"]: row["file"] for row in self.tries()}
        self.round({"*": []}, flags=("--scorer", "n4"))
        workspace = self.status("r1w1")["workspace"]
        self.assertTrue(os.path.exists(os.path.join(workspace, kept[7])))
        self.assertFalse(os.path.exists(os.path.join(workspace, kept[500])), "the n=9 solution reached the n=4 worker")

    def test_a_try_for_another_size_than_the_pinned_one_is_never_a_start(self):
        self.tried(self.root, "n 4\n7\n", "--line", "main")
        self.tried(self.root, "n 9\n500\n", "--line", "main")  # the declared scorer is pinned to n=4
        small, large = sorted(self.tries(), key=lambda row: row["score"] is None)
        self.assertEqual((small["score"], large["score"]), (7, None))
        self.assertIn("pinned", large["reason"])
        self.round({"*": []})
        workspace = self.status("r1w1")["workspace"]
        self.assertTrue(os.path.exists(os.path.join(workspace, small["file"])))
        self.assertFalse(os.path.exists(os.path.join(workspace, large["file"])), "the n=9 file reached the worker")

    def test_every_line_of_attack_reaches_a_worker_however_many_there_are(self):
        for n in range(13):
            self.tried(self.root, "n 4\n%d\n" % (n + 1), "--line", "line-%02d" % n)
        self.round({"*": []})
        self.assertEqual(len(json.loads(self.read(self.root, "rounds/r1/r1w1/started.json"))["starts"]), 13)
        out = self.round({"*": []}, round_no=2, flags=("--lines", "2", "--top", "1")).stdout
        self.assertIn("the best try of 2 of the 13 lines of attack", out)  # a cap says what it leaves out
        self.assertEqual(len(json.loads(self.read(self.root, "rounds/r2/r2w1/started.json"))["starts"]), 2)

    def test_a_start_that_is_a_program_is_still_one_in_the_workers_folder(self):
        self.declare(self.root, run=["{candidate}"], read="number", score=None, valid=None, pin=None)
        program = self.cand("#!/bin/sh\necho 7\n", name="prog.sh")
        os.chmod(program, 0o755)
        self.record("try", self.root, program)
        self.round({"*": []})
        (row,) = self.tries()
        self.assertEqual(row["score"], 7)
        self.assertTrue(os.access(os.path.join(self.status("r1w1")["workspace"], row["file"]), os.X_OK))

    def test_a_scorer_file_kept_outside_frozen_reaches_the_worker(self):
        """`files` may name a file anywhere in the record, and a worker's `try` needs every file it names."""
        source = ("import json, sys\n"
                  "print(json.dumps({'score': int(open('data/k.txt').read()) + int(open(sys.argv[1]).read())}))\n")
        self.declare(self.root, source=source, valid=None, pin=None, files=["frozen/score.py", "data/k.txt"])
        self.write(self.root, "data/k.txt", "100\n")
        self.round({"*": [["try", "5\n", "x"]]})
        self.assertEqual([row["score"] for row in self.tries()], [105])

    def test_a_file_frozen_links_to_reaches_the_worker_as_the_same_scorer(self):
        source = ("import json, sys\n"
                  "print(json.dumps({'score': int(open('frozen/weight.txt').read()) * len(open(sys.argv[1]).read())}))\n")
        self.declare(self.root, source=source, valid=None, pin=None)
        self.write(self.root, "data/weight.txt", "2\n")
        os.symlink("../data/weight.txt", os.path.join(self.root, "frozen/weight.txt"))
        self.round({"*": [["try", "abc", "x"]]})
        self.assertEqual([row["score"] for row in self.tries()], [6])
        theirs = self.read(self.status("r1w1")["workspace"], "tries.jsonl").splitlines()
        self.assertEqual([json.loads(line)["scorer"] for line in theirs], [self.tries()[0]["scorer"]])

    def test_a_record_with_two_scorers_tells_the_worker_which_one(self):
        spec = self.declare(self.root)
        self.write(self.root, "frozen/scorer.json", json.dumps({"main": spec, "loose": dict(spec, pin=None)}))
        self.assertIn("name one with --scorer", self.round({"*": []}, expect=1).stderr)
        self.round({"*": [["forge", forged("tries/x/c.txt"), "n 9\n6\n"]]}, flags=("--scorer", "loose"))
        self.assertIn("record.py try . <candidate> --scorer loose --line", self.read(self.root, "rounds/r1/r1w1/prompt.md"))
        (row,) = self.tries()
        self.assertEqual((row["scorer_name"], row["score"]), ("loose", 6))

    def test_a_second_round_sees_the_first_and_names_what_it_built_on(self):
        self.round({"*": [["try", "n 4\n10\n", "first"], ["note", "ten works"]]})
        (first,) = self.tries()
        self.round({"*": [["try", "n 4\n10 5\n", "second", "best"]]}, round_no=2)
        second = [row for row in self.tries() if row["round"] == 2]
        self.assertEqual([(row["score"], row["parent"], row["worker"]) for row in second], [(15, first["id"], "r2w1")])
        self.assertIn("ten works", self.read(self.status("r2w1", 2)["workspace"], "notes.md"))

    def test_a_parent_the_record_does_not_hold_becomes_the_nearest_one_it_does(self):
        self.tried(self.root, "n 4\n1\n", "--line", "seed")
        seed = self.tries()[0]["id"]
        plan = {"*": [["try", "n 4\n1 2\n", "chain", "best"], ["try", "n 4\n1 2 3\n", "chain", "prev"],
                      ["try", "n 4\n1 2 3 4\n", "chain", "prev"]]}
        self.round(plan, flags=("--keep", "1"))
        (brought,) = [row for row in self.tries() if row.get("worker") == "r1w1"]
        self.assertEqual((brought["score"], brought["parent"]), (10, seed))


class StoppedRounds(RoundCase):
    def test_a_stopped_round_finishes_on_the_same_command(self):
        touched = os.path.join(self.tmp, "w2.pid")
        plan = {"r1w1": [["try", "n 4\n1\n", "a"]],
                "r1w2": [["try", "n 4\n2\n", "b"], ["touch", touched], ["sleep", 120]]}
        driver = self.start_round(plan, workers=2)
        self.wait_for(touched)
        self.wait_for(os.path.join(self.root, "rounds/r1/r1w1/status.json"))
        driver.send_signal(signal.SIGTERM)
        out, _err = driver.communicate(timeout=30)
        self.assertEqual(driver.returncode, 130)
        self.assertIn("run the same command again", out)
        self.assertTrue(self.gone(int(self.read(self.tmp, "w2.pid"))), "the stopped round left its worker running")
        self.assertEqual([row["score"] for row in self.tries()], [1])  # the cut-short worker is not in yet

        plan["r1w1"] = [["try", "n 4\n500\n", "a"]]  # would show if the finished worker were run again
        plan["r1w2"] = [["try", "n 4\n3\n", "b"]]
        out = self.round(plan, workers=2).stdout
        self.assertIn("r1w1 finished in an earlier run: not run again", out)
        self.assertIn("r1w2 was cut short earlier: brought in 1 tries it had recorded", out)
        self.assertEqual(sorted(row["score"] for row in self.tries()), [1, 2, 3])
        status = self.status("r1w2")
        self.assertEqual((status["attempt"], len(status["salvaged"])), (2, 1))
        self.assertEqual(self.status("r1w1")["attempt"], 1)
        self.assertEqual([row for row in self.rows(self.root) if row.get("kind") == "empty"], [])

    def test_a_cut_short_worker_whose_tries_were_saved_did_not_come_back_empty(self):
        touched = os.path.join(self.tmp, "w1.pid")
        driver = self.start_round({"*": [["try", "n 4\n2\n", "b"], ["touch", touched], ["sleep", 120]]})
        self.wait_for(touched)
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        out = self.round({"*": [["say", "nothing new this time"]]}).stdout
        self.assertIn("r1w1 was cut short earlier: brought in 1 tries it had recorded", out)
        self.assertIn("round 1 done: 1 workers, 0 brought nothing in", out)
        self.assertEqual([row["score"] for row in self.tries()], [2])
        self.assertEqual([row for row in self.rows(self.root) if row.get("kind") == "empty"], [])

    def test_a_worker_cut_short_twice_is_not_empty_while_the_record_holds_its_try(self):
        """Each run of the round salvages only the attempt before it: the record is what remembers the first."""
        for attempt, steps in enumerate(([["try", "n 4\n2\n", "b"]], []), 1):
            touched = os.path.join(self.tmp, "attempt%d.pid" % attempt)
            driver = self.start_round({"*": steps + [["touch", touched], ["sleep", 120]]})
            self.wait_for(touched)
            driver.send_signal(signal.SIGTERM)
            driver.communicate(timeout=30)
        out = self.round({"*": [["say", "nothing new this time"]]}).stdout
        self.assertIn("round 1 done: 1 workers, 0 brought nothing in", out)
        status = self.status("r1w1")
        self.assertEqual((status["attempt"], len(status["salvaged"]), status["brought_in"]), (3, 1, []))
        self.assertEqual([row["score"] for row in self.tries()], [2])
        self.assertEqual([row for row in self.rows(self.root) if row.get("kind") == "empty"], [])

    def test_what_a_worker_started_in_another_session_stops_with_it(self):
        """A real agent's shell tools run in sessions of their own: the worker's process group misses them."""
        child = os.path.join(self.tmp, "child.pid")
        self.round({"*": [["spawn", child], ["sleep", 120]]}, timeout=2)
        self.assertTrue(self.status("r1w1")["timed_out"])
        self.assertTrue(self.gone(int(self.read(self.tmp, "child.pid"))), "the worker's child outlived the time limit")
        proc = self.start_round({"*": [["spawn", child + "2"], ["sleep", 120]]}, round_no=2, timeout=60)
        self.wait_for(child + "2")
        said = subprocess.run([sys.executable, "-I", ROUND, "status", self.root, "--round", "2"], env=self.env,
                              capture_output=True, text=True).stdout
        self.assertIn("process %d." % proc.pid, said)  # the one to signal, by name
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 130)
        self.assertTrue(self.gone(int(self.read(self.tmp, "child.pid2"))), "the worker's child outlived a stopped run")
        after = subprocess.run([sys.executable, "-I", ROUND, "status", self.root, "--round", "2"], env=self.env,
                               capture_output=True, text=True).stdout
        self.assertNotIn("a run is working on this round", after)

    def test_a_worker_still_running_is_waited_for_not_started_twice(self):
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 4], ["try", "n 4\n8\n", "slow"]]}
        driver = self.start_round(plan)
        self.wait_for(touched)
        driver.kill()  # killed outright: no handler runs, and the worker carries on in its own session
        driver.communicate(timeout=30)
        os.unlink(touched)
        out = self.round(plan).stdout
        self.assertIn("r1w1 is still running from an earlier run: waiting for it", out)
        self.assertFalse(os.path.exists(touched), "a second copy of the worker was started")
        self.assertEqual([row["score"] for row in self.tries()], [8])
        status = self.status("r1w1")
        self.assertEqual((status["attempt"], status.get("adopted")), (1, True))
        self.assertEqual(os.listdir(self.scratch), ["r1w1-1"])

    def test_a_worker_that_finished_while_no_run_was_watching_is_not_run_again(self):
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 2], ["try", "n 4\n8\n", "slow"], ["note", "what the worker learned"]]}
        driver = self.start_round(plan)
        self.wait_for(touched)
        worker = int(self.read(self.tmp, "w1.pid"))
        driver.kill()  # killed outright: the worker is in a session of its own and carries on
        driver.communicate(timeout=30)
        self.assertTrue(self.gone(worker))  # it finished by itself, its try and its notes written
        os.unlink(touched)
        self.round(plan)
        self.assertEqual([row["score"] for row in self.tries()], [8])
        self.assertFalse(os.path.exists(touched), "the worker was started a second time")
        self.assertEqual(self.status("r1w1")["attempt"], 1)

    def test_a_worker_that_failed_while_no_run_was_watching_is_not_run_again_and_says_how_it_ended(self):
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 2], ["exit", 3]]}
        driver = self.start_round(plan)
        self.wait_for(touched)
        worker = int(self.read(self.tmp, "w1.pid"))
        driver.kill()
        driver.communicate(timeout=30)
        self.assertTrue(self.gone(worker))
        os.unlink(touched)
        self.round(plan)
        self.assertFalse(os.path.exists(touched), "the worker was started a second time")
        self.assertEqual((self.status("r1w1")["attempt"], self.status("r1w1")["exit"]), (1, 3))

    def short_grace_argv(self, plan, **how):
        return [sys.executable, "-I", self.write(self.tmp, "short_grace.py", SHORT_GRACE), ROUND] + self.argv(plan, **how)[3:]

    def test_a_worker_that_hit_its_own_deadline_while_no_run_was_watching_is_said_to_have_timed_out(self):
        argv = self.short_grace_argv({}, timeout=2, launcher="sleep 300")
        driver = subprocess.Popen(argv, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        logs = os.path.join(self.root, "rounds", "r1", "r1w1")
        self.wait_for_worker()
        driver.kill()
        driver.communicate(timeout=30)
        self.wait_for(os.path.join(logs, "exited.json"), 30)
        subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=120, check=True)
        status = self.status("r1w1")
        self.assertEqual((status["attempt"], status["exit"], status["timed_out"]), (1, 124, True))

    def test_a_worker_killed_by_a_signal_reads_the_same_whether_or_not_a_run_watched_it(self):
        self.round({}, launcher="sh -c 'kill -9 $$'")
        self.assertEqual(self.status("r1w1")["exit"], -9)
        said = json.loads(self.read(self.root, "rounds/r1/r1w1/exited.json"))
        self.assertEqual(said["exit"], -9)

    def test_a_stopped_round_leaves_nothing_a_worker_started_and_left_behind(self):
        orphan = os.path.join(self.tmp, "orphan.pid")
        self.addCleanup(lambda: os.path.exists(orphan) and alive(int(self.read(self.tmp, "orphan.pid")))
                        and os.kill(int(self.read(self.tmp, "orphan.pid")), signal.SIGKILL))
        launcher = "sh -c '(sleep 300 & echo $! > %s); sleep 300'" % orphan
        driver = self.start_round({}, timeout=120, launcher=launcher)
        self.wait_for(orphan)
        time.sleep(0.5)
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        self.assertTrue(self.gone(int(self.read(self.tmp, "orphan.pid")), 5), "a process the worker left behind is still running")

    def test_a_second_stop_while_the_scorers_are_being_stopped_does_not_wait_on_itself(self):
        code = ("import importlib.util, sys\n"
                "spec = importlib.util.spec_from_file_location('record', sys.argv[1])\n"
                "record = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(record)\n"
                "with record.scorers_lock:\n"
                "    record.stop_scorers()\n")
        try:
            done = subprocess.run([sys.executable, "-I", "-c", code, SCRIPT], capture_output=True, text=True, timeout=10)
        except subprocess.TimeoutExpired:
            self.fail("stop_scorers waited for a lock its own thread holds")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_a_worker_a_stopped_run_killed_is_still_run_again(self):
        touched = os.path.join(self.tmp, "w1.pid")
        driver = self.start_round({"*": [["touch", touched], ["sleep", 120]]})
        self.wait_for(touched)
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        self.assertTrue(self.gone(int(self.read(self.tmp, "w1.pid"))))
        os.unlink(touched)
        self.round({"*": [["touch", touched], ["try", "n 4\n6\n", "again"]]})
        self.assertTrue(os.path.exists(touched), "a worker that did not finish was not restarted")
        self.assertEqual(self.status("r1w1")["attempt"], 2)

    def test_a_cut_short_workers_notes_reach_the_record_once(self):
        touched = os.path.join(self.tmp, "w1.pid")
        driver = self.start_round({"*": [["try", "n 4\n2\n", "b"], ["note", "FIRST: one number sums to little"],
                                         ["touch", touched], ["sleep", 120]]})
        self.wait_for(touched)
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        # The next run is stopped after it has brought the first attempt in and before the worker starts again.
        prompt = os.path.join(self.root, "rounds/r1/r1w1/prompt.md")
        os.unlink(prompt)
        os.makedirs(prompt)
        self.assertIn("r1w1 failed:", self.round({"*": []}, expect=1).stdout)
        os.rmdir(prompt)
        self.round({"*": [["note", "SECOND: nothing new"]]})
        notes = self.read(self.root, "notes.md")
        self.assertEqual((notes.count("FIRST: one number sums to little"), notes.count("SECOND: nothing new")), (1, 1))
        self.assertEqual([row["score"] for row in self.tries()], [2])

    def test_a_second_run_is_refused_whatever_path_or_temp_folder_it_was_given(self):
        """The round is the record's, so the lock is in the record: not under a temp folder two runs may not share."""
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 6], ["try", "n 4\n8\n", "x"]]}
        first = self.start_round(plan)
        self.wait_for(touched)
        linked, other_temp = os.path.join(self.tmp, "another-way-in"), os.path.join(self.tmp, "another-temp")
        os.symlink(self.root, linked)
        os.makedirs(other_temp)
        argv = self.argv(plan)
        by_link = [linked if part == self.root else part for part in argv]
        for command, env in ((by_link, self.env), (argv, dict(self.env, TMPDIR=other_temp))):
            second = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
            self.assertIn("another run of round.py holds round 1", second.stderr)
        shown = subprocess.run([sys.executable, "-I", ROUND, "status", linked, "--round", "1"],
                               env=dict(self.env, TMPDIR=other_temp), capture_output=True, text=True, check=True).stdout
        self.assertIn("a run is working on this round now: process %d." % first.pid, shown)
        first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(len(self.tries()), 1)

    def test_what_a_worker_scored_waits_when_the_records_lock_is_held_past_its_wait(self):
        """A sync on a slow link holds the record's lock for minutes. The try is brought in later, not dropped."""
        self.root = self.a  # a git record: its lock is the one a sync holds
        self.seed(self.a)
        self.declare(self.a)
        self.record("open", self.a, "--repo", self.repo)
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["try", "n 4\n7\n", "a"], ["note", "seven is the sum"]]}
        impatient = [sys.executable, "-I", self.write(self.tmp, "short_wait.py", SHORT_WAIT), ROUND] + self.argv(plan)[3:]
        git_folder = self.sh("git", "-C", self.a, "rev-parse", "--absolute-git-dir").stdout.strip()
        with open(os.path.join(git_folder, "campaign-record.lock"), "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            proc = subprocess.run(impatient, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("r1w1 failed:", proc.stdout)
        self.assertIn("another sync has held", proc.stdout)
        self.assertEqual(self.rows(self.root), [])  # no line says the worker came back with nothing
        shown = subprocess.run([sys.executable, "-I", ROUND, "status", self.root, "--round", "1"], env=self.env,
                               capture_output=True, text=True, timeout=60)
        self.assertIn("r1w1: ended, and what it recorded is not brought in yet", shown.stdout)
        os.unlink(touched)
        self.assertIn("not run again", self.round(plan).stdout)
        self.assertFalse(os.path.exists(touched), "the worker was started a second time")
        self.assertEqual([row["score"] for row in self.tries()], [7])
        self.assertIn("seven is the sum", self.read(self.root, "notes.md"))
        self.assertEqual(self.status("r1w1")["attempt"], 1)

    def test_a_worker_whose_result_could_not_be_written_down_is_not_run_again(self):
        """It ended; only this script's own bookkeeping failed. The same command finishes the bookkeeping."""
        touched = os.path.join(self.tmp, "w1.pid")
        in_the_way = os.path.join(self.root, "rounds/r1/r1w1/status.json")
        os.makedirs(in_the_way)
        plan = {"*": [["touch", touched], ["note", "nothing scored above zero"]]}
        self.assertIn("r1w1 failed:", self.round(plan, expect=1).stdout)
        os.rmdir(in_the_way)
        os.unlink(touched)
        self.assertIn("not run again", self.round(plan).stdout)
        self.assertFalse(os.path.exists(touched), "the worker was started a second time")
        self.assertEqual([row["kind"] for row in self.rows(self.root)], ["empty"])
        self.assertEqual(self.read(self.root, "notes.md").count("nothing scored above zero"), 1)

    def test_a_git_record_keeps_a_rounds_lock_in_its_git_folder(self):
        """Beside the tries it would be one more file for the next sync to push; the record's own lock is there too."""
        self.root = self.a
        self.seed(self.a)
        self.declare(self.a)
        self.record("open", self.a, "--repo", self.repo)
        self.round({"*": [["try", "n 4\n3\n", "x"]]})
        self.assertEqual([row["score"] for row in self.tries()], [3])
        git_folder = self.sh("git", "-C", self.a, "rev-parse", "--absolute-git-dir").stdout.strip()
        self.assertTrue(os.path.exists(os.path.join(git_folder, "campaign-round-r1.lock")))
        self.assertEqual([name for name in os.listdir(self.a) if "lock" in name], [])

    def test_two_runs_of_one_round_at_once_are_refused(self):
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 3], ["try", "n 4\n8\n", "x"]]}
        first = self.start_round(plan)
        self.wait_for(touched)
        second = self.round(plan, expect=1)
        self.assertIn("another run of round.py holds round 1", second.stderr)
        first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0)
        self.assertEqual(len(self.tries()), 1)

    def test_one_workers_trouble_does_not_stop_the_round(self):
        blocked = os.path.join(self.root, "rounds/r1/r1w2/started.json")
        os.makedirs(blocked)  # this worker's state file cannot be written
        plan = {"*": [["try", "n 4\n6\n", "x"]], "r1w1": [["try", "n 4\n1\n", "x"]], "r1w2": [["try", "n 4\n2\n", "x"]]}
        out = self.round(plan, workers=3, expect=1).stdout
        self.assertIn("r1w2 failed:", out)
        self.assertIn("round 1 not finished", out)
        self.assertEqual(sorted(row["score"] for row in self.tries()), [1, 6])
        os.rmdir(blocked)
        out = self.round(plan, workers=3).stdout
        self.assertIn("round 1 done", out)
        self.assertEqual(sorted(row["score"] for row in self.tries()), [1, 2, 6])

    def test_a_rounds_size_is_fixed_once_it_is_open(self):
        self.round({"*": [["try", "n 4\n1\n", "x"]]}, workers=2)
        proc = self.round({"*": []}, workers=3, expect=1)
        self.assertIn("was opened with 2 workers, not 3", proc.stderr)

    def test_a_round_started_under_nohup_ignores_a_hangup(self):
        """nohup asks that a hangup be ignored. A handler of our own for it would stop the round all the same."""
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 2], ["try", "n 4\n8\n", "x"]]}
        driver = subprocess.Popen(["nohup", *self.argv(plan)], env=self.env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.wait_for(touched)
        driver.send_signal(signal.SIGHUP)
        out, _err = driver.communicate(timeout=60)
        self.assertEqual(driver.returncode, 0, out)
        self.assertIn("round 1 done", out)
        self.assertEqual([row["score"] for row in self.tries()], [8])

    def left_of_a_storm(self):
        """The processes a worker's storm started that are still there."""
        started = [int(pid) for pid in self.read(self.tmp, "started").split()]
        self.assertGreater(len(started), 5)
        time.sleep(1)
        left = [pid for pid in started if not self.gone(pid, seconds=0.05)]
        for pid in left:
            os.kill(pid, signal.SIGKILL)
        return left

    def test_a_stop_reaches_what_a_worker_starts_while_it_is_being_stopped(self):
        plan = {"*": [["storm", os.path.join(self.tmp, "started")], ["sleep", 60]]}
        driver = subprocess.Popen(self.wrapped("slow_signals.py", SLOW_SIGNALS, plan), env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.wait_for(os.path.join(self.tmp, "started"))
        time.sleep(0.2)
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        self.assertEqual(self.left_of_a_storm(), [], "the stop left what the worker had just started")

    def test_a_time_limit_reaches_what_a_worker_starts_while_it_is_being_stopped(self):
        plan = {"*": [["storm", os.path.join(self.tmp, "started")], ["sleep", 60]]}
        subprocess.run(self.wrapped("slow_signals.py", SLOW_SIGNALS, plan, timeout=1), env=self.env,
                       capture_output=True, text=True, timeout=60, check=True)
        self.assertEqual(self.left_of_a_storm(), [], "the time limit left what the worker had just started")
        self.assertTrue(self.status("r1w1")["timed_out"])

    def test_a_second_stop_leaves_nothing_the_first_had_halted(self):
        path = os.path.join(self.tmp, "child")
        driver = subprocess.Popen(self.wrapped("again.py", STOP_AGAIN_WHILE_KILLING, {"*": [["spawn", path], ["sleep", 60]]}),
                                  env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.wait_for(path)
        time.sleep(0.2)
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        self.assertEqual(driver.returncode, 130)
        child = int(self.read(self.tmp, "child"))
        if not self.gone(child, seconds=3):
            os.kill(child, signal.SIGKILL)
            self.fail("a process of the worker's was left halted")

    def test_a_stop_reaches_what_a_time_limit_is_still_waiting_for(self):
        path, agent = os.path.join(self.tmp, "deaf"), os.path.join(self.tmp, "agent")
        driver = self.start_round({"*": [["touch", agent], ["deaf", path], ["sleep", 60]]}, timeout=4)
        self.wait_for(path)
        self.assertTrue(self.gone(int(self.read(self.tmp, "agent"))), "the time limit did not end the agent")
        driver.send_signal(signal.SIGTERM)  # its child has no parent now, and ten seconds to end by itself
        driver.communicate(timeout=30)
        self.assertEqual(driver.returncode, 130)
        child = int(self.read(self.tmp, "deaf"))
        if not self.gone(child, seconds=3):
            os.kill(child, signal.SIGKILL)
            self.fail("the stop left a program the time limit had asked to end")

    def test_a_stop_ends_a_run_whose_output_nobody_reads(self):
        path = os.path.join(self.tmp, "child")
        out, into = os.pipe()
        self.addCleanup(os.close, out)
        with open(into, "wb", buffering=0) as pipe:
            plan = {"r1w1": [["spawn", path], ["sleep", 60]], "r1w2": [["sleep", 2]]}
            driver = subprocess.Popen(self.argv(plan, workers=2), env=self.env, stdout=pipe, stderr=subprocess.DEVNULL)
            self.addCleanup(driver.wait)
            self.addCleanup(driver.kill)
            self.wait_for(path)
            os.set_blocking(into, False)
            for block in (4096, 1):
                while pipe.write(b"x" * block):  # None once it is full
                    pass
            os.set_blocking(into, True)
        self.wait_for(os.path.join(self.root, "rounds/r1/r1w2/status.json"))
        time.sleep(0.5)  # its thread is now stuck saying that it is done
        driver.send_signal(signal.SIGTERM)
        self.assertEqual(driver.wait(timeout=10), 130)
        self.assertTrue(self.gone(int(self.read(self.tmp, "child"))))

    def test_no_agent_starts_once_a_stop_has_looked_at_what_runs(self):
        ran = os.path.join(self.tmp, "an agent ran")
        proc = subprocess.run(self.wrapped("before_the_go.py", STOP_BEFORE_THE_GO, {"*": [["touch", ran], ["sleep", 3]]}),
                              env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 130, proc.stdout + proc.stderr)
        self.assertFalse(os.path.exists(ran), "an agent was started")

    def test_a_run_that_ends_while_a_worker_is_being_started_leaves_no_worker(self):
        """Told to stop or killed outright: the next run would start a second worker on the same assignment."""
        pids, ran = os.path.join(self.tmp, "pids"), os.path.join(self.tmp, "an agent ran")
        script = self.write(self.tmp, "signal_while_starting.py", SIGNAL_WHILE_STARTING)
        argv = [sys.executable, "-I", script, ROUND] + self.argv({"*": [["touch", ran], ["sleep", 60]]}, workers=2)[3:]
        for signum, said in ((signal.SIGTERM, 130), (signal.SIGKILL, -signal.SIGKILL)):
            proc = subprocess.run(argv, env=dict(self.env, PIDS=pids, SIGNAL=str(int(signum))), capture_output=True,
                                  text=True, timeout=60)
            left = [int(pid) for pid in self.read(self.tmp, "pids").split() if not self.gone(int(pid), seconds=3)]
            for pid in left:
                os.killpg(pid, signal.SIGKILL)
            self.assertEqual(left, [], "%s left a worker running" % signum)
            self.assertFalse(os.path.exists(ran), "%s: an agent was started" % signum)
            self.assertEqual(proc.returncode, said, proc.stdout + proc.stderr)
        self.round({"*": [["try", "n 4\n3\n", "a"]]}, workers=2)  # the same command still finishes the round

    def test_a_start_that_hangs_does_not_keep_a_stop_from_an_earlier_runs_worker(self):
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"r1w1": [["touch", touched], ["sleep", 120]], "r1w2": [["touch", touched + "2"], ["sleep", 120]]}
        first = self.start_round(plan, workers=2, timeout=120)
        self.wait_for(touched)
        self.wait_for(touched + "2")
        first.kill()
        first.communicate(timeout=30)
        started = [json.loads(self.read(self.root, "rounds/r1/r1w%d/started.json" % n))["pid"] for n in (1, 2)]
        os.killpg(started[1], signal.SIGKILL)
        os.killpg(os.getpgid(int(self.read(self.tmp, "w1.pid2"))), signal.SIGKILL)
        self.assertTrue(self.gone(started[1]))
        script = self.write(self.tmp, "start_that_hangs.py", START_THAT_HANGS)
        argv = [sys.executable, "-I", script, ROUND] + self.argv(plan, workers=2, timeout=120)[3:]
        proc = subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=60)
        stopped = self.gone(int(self.read(self.tmp, "w1.pid")), seconds=3)
        if not stopped:
            os.killpg(started[0], signal.SIGKILL)
            os.killpg(os.getpgid(int(self.read(self.tmp, "w1.pid"))), signal.SIGKILL)
        self.assertTrue(stopped, "the stop left the earlier run's worker running")
        self.assertEqual(proc.returncode, 130, proc.stdout + proc.stderr)

    def test_a_round_started_detached_finishes_after_its_starter_has_gone(self):
        plan = {"*": [["sleep", 1], ["try", "n 4\n4\n", "x"]]}
        command = "setsid nohup %s > %s 2>&1 &" % (shlex.join(self.argv(plan)), shlex.quote(os.path.join(self.tmp, "round.log")))
        subprocess.run(["sh", "-c", command], env=self.env, check=True, timeout=10)  # returns at once; the shell is gone
        self.wait_for(os.path.join(self.root, "rounds/r1/r1w1/status.json"), seconds=60)
        deadline = time.monotonic() + 30
        while "round 1 done" not in self.read(self.tmp, "round.log"):
            self.assertLess(time.monotonic(), deadline, self.read(self.tmp, "round.log"))
            time.sleep(0.1)
        self.assertEqual([row["score"] for row in self.tries()], [4])


# A scorer that waits for as long as a file exists, with a child of its own in its process group. It writes
# both process ids where the test can read them, and prints a score once the file is gone.
SLOW_SCORER = (
    "import json, os, subprocess, sys, time\n"
    "if %(only)s:\n"
    "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
    "    open(%(begun)r + '.tmp', 'w').write('%%d %%d' %% (os.getpid(), child.pid))\n"
    "    os.rename(%(begun)r + '.tmp', %(begun)r)\n"
    "    while os.path.exists(%(slow)r):\n"
    "        time.sleep(0.1)\n"
    "print(json.dumps({'score': 1, 'valid': True}))\n")


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class ScorerLeftRunning(RoundCase):
    """A try or a round that is stopped leaves no scorer running, nor anything the scorer started."""

    def slow_scorer(self, only_in_the_record=False):
        self.slow, self.begun = os.path.join(self.tmp, "slow"), os.path.join(self.tmp, "begun")
        self.write(self.tmp, "slow", "")
        self.pids = []
        self.addCleanup(self.clean_up)
        where = "os.getcwd() == %r" % os.path.realpath(self.root) if only_in_the_record else "True"
        self.declare(self.root, source=SLOW_SCORER % {"begun": self.begun, "slow": self.slow, "only": where},
                     pin=None, timeout=100)

    def clean_up(self):
        if os.path.exists(self.slow):
            os.unlink(self.slow)
        for pid in self.pids:
            if alive(pid):
                os.kill(pid, signal.SIGKILL)

    def started_pids(self):
        self.wait_for(self.begun)
        self.pids = [int(part) for part in self.read(self.tmp, "begun").split()]
        return self.pids

    def assert_gone(self, what):
        for pid in self.pids:
            self.assertTrue(self.gone(pid, 5), "%s: process %d is still running" % (what, pid))

    def stopped_try(self, signum):
        self.slow_scorer()
        proc = subprocess.Popen([sys.executable, "-I", SCRIPT, "try", self.root, self.cand("n 4\n3\n")],
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.started_pids()
        proc.send_signal(signum)
        proc.communicate(timeout=30)
        self.assert_gone("the scorer and its child outlived a stopped try")
        self.assertEqual(self.rows(self.root), [])  # a try that was stopped is not written down as a failed one

    def test_a_try_interrupted_leaves_no_scorer(self):
        self.stopped_try(signal.SIGINT)

    def test_a_try_terminated_leaves_no_scorer(self):
        self.stopped_try(signal.SIGTERM)

    def test_a_try_hung_up_leaves_no_scorer(self):
        self.stopped_try(signal.SIGHUP)

    def test_a_folder_try_stopped_leaves_no_copy_behind(self):
        self.slow_scorer()
        self.declare(self.root, source=SLOW_SCORER % {"begun": self.begun, "slow": self.slow, "only": "True"},
                     pin=None, timeout=100, candidate="folder")
        folder = os.path.join(self.tmp, "cands/folder")
        self.write(folder, "a.txt", "1\n")
        proc = subprocess.Popen([sys.executable, "-I", SCRIPT, "try", self.root, folder], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.started_pids()
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=30)
        self.assert_gone("the scorer outlived a stopped folder try")
        self.assertEqual([name for name in os.listdir(self.tmp) if name.startswith("record-score-")], [])

    def test_a_try_stopped_while_it_registers_its_scorer_leaves_no_scorer(self):
        self.slow_scorer()
        gate = os.path.join(self.tmp, "gate")
        proc = subprocess.Popen([sys.executable, "-I", self.write(self.tmp, "slow_register.py", SLOW_REGISTER), SCRIPT, gate,
                                 "try", self.root, self.cand("n 4\n3\n")],
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.wait_for(gate)
        self.started_pids()
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=30)
        self.assert_gone("the scorer outlived a try stopped while it was being registered")

    def test_a_round_stopped_while_a_worker_scores_its_own_try_leaves_no_scorer(self):
        self.slow_scorer()
        driver = self.start_round({"*": [["try", "n 4\n3\n", "x"]]}, timeout=120)
        self.started_pids()
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        self.assert_gone("the scorer a worker's own try started outlived a stopped round")

    def test_a_round_stopped_while_the_record_scores_leaves_no_scorer(self):
        # The worker's own try must not wait: the scorer only waits when it runs from the record's folder.
        self.slow_scorer(only_in_the_record=True)
        driver = self.start_round({"*": [["try", "n 4\n3\n", "x"]]}, timeout=120)
        self.started_pids()
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        self.assertEqual(driver.returncode, 130)
        self.assert_gone("the record's scorer and its child outlived a stopped round")
        self.assertEqual(self.tries(), [])  # the stop is not written down as the candidate's result
        self.assertEqual([row for row in self.rows(self.root) if row.get("kind") == "empty"], [])


class AfterTheWorkerEnds(RoundCase):
    """Between a worker's end and the round's last line about it: a held lock, a stop, a second stop."""

    def git_record(self):
        self.root = self.a  # a git record: its lock is the one a sync holds
        self.seed(self.a)
        self.declare(self.a)
        self.record("open", self.a, "--repo", self.repo)

    def test_the_rest_waits_when_the_lock_is_taken_after_a_workers_first_try_is_in(self):
        self.git_record()
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["try", "n 4\n7\n", "a"], ["try", "n 4\n9\n", "b"], ["note", "seven is the sum"]]}
        proc = subprocess.run(self.wrapped("lock_after_try.py", LOCK_AFTER_TRY, plan), env=self.env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("r1w1 failed:", proc.stdout)
        self.assertEqual(len(self.tries()), 1, proc.stdout)  # one try was in before the sync took the lock
        os.unlink(touched)
        self.assertIn("not run again", self.round(plan).stdout)
        self.assertFalse(os.path.exists(touched), "the worker was started a second time")
        self.assertEqual(sorted(row["score"] for row in self.tries()), [7, 9])
        self.assertEqual(self.read(self.root, "notes.md").count("seven is the sum"), 1)
        self.assertEqual([row for row in self.rows(self.root) if row.get("kind") == "empty"], [])
        self.assertEqual(self.status("r1w1")["attempt"], 1)

    def test_only_the_notes_wait_when_the_lock_is_taken_after_a_workers_last_try(self):
        self.git_record()
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["try", "n 4\n7\n", "a"], ["note", "seven is the sum"]]}
        proc = subprocess.run(self.wrapped("lock_after_try.py", LOCK_AFTER_TRY, plan), env=self.env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual([row["score"] for row in self.tries()], [7])
        self.assertNotIn("seven is the sum", self.read(self.root, "notes.md"))
        os.unlink(touched)
        self.assertIn("not run again", self.round(plan).stdout)
        self.assertFalse(os.path.exists(touched), "the worker was started a second time")
        self.assertEqual([row["score"] for row in self.tries()], [7])
        self.assertEqual(self.read(self.root, "notes.md").count("seven is the sum"), 1)
        self.assertEqual([row for row in self.rows(self.root) if row.get("kind") == "empty"], [])

    def test_a_worker_stopped_with_the_run_was_cut_short_however_slowly_the_run_ends(self):
        """The stop kills the worker, says so and exits. The worker's end in between is not an end of its own."""
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["try", "n 4\n2\n", "b"], ["touch", touched], ["sleep", 120]]}
        driver = subprocess.Popen(self.wrapped("slow_stop.py", SLOW_STOP, plan), env=self.env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
        self.wait_for(touched)
        driver.send_signal(signal.SIGTERM)
        out, err = driver.communicate(timeout=30)
        self.assertEqual(driver.returncode, 130, out + err)
        os.unlink(touched)
        self.round({"*": [["touch", touched]]})
        self.assertTrue(os.path.exists(touched), "a worker stopped with the run was counted as finished")
        self.assertEqual(self.status("r1w1")["attempt"], 2)
        self.assertEqual([row["score"] for row in self.tries()], [2])

    def test_a_stop_signal_that_a_workers_thread_takes_still_stops_the_run(self):
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 60]]}
        driver = subprocess.Popen(self.wrapped("thread_signal.py", SIGNAL_TO_A_WORKER_THREAD, plan), env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            out, err = driver.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            driver.kill()
            driver.communicate()
            self.fail("the run went on after a stop signal: its handler waited for the worker to end")
        self.assertEqual(driver.returncode, 130, out + err)
        self.assertIn("stopped by signal 15", out)

    def test_a_second_stop_signal_while_the_first_is_handled_still_ends_the_run(self):
        script = self.write(self.tmp, "stop_twice.py", STOP_TWICE)
        for how in ("a second signal", "a terminal that refuses the line"):
            try:
                proc = subprocess.run([sys.executable, "-I", script, ROUND, how], env=self.env, capture_output=True,
                                      text=True, timeout=20)
            except subprocess.TimeoutExpired:
                self.fail("the run hung when it was told to stop (%s)" % how)
            self.assertEqual(proc.returncode, 130, "%s: %s%s" % (how, proc.stdout, proc.stderr))

    def test_the_drivers_copy_of_a_folder_candidate_is_kept_with_the_worker_folders_and_cleared_by_the_next_run(self):
        """A folder candidate is brought in from a copy of the driver's own. A stop skips every clean-up, so the
        copy is kept where the next run looks for it. The record's own scoring copy is not covered here."""
        slow, begun = os.path.join(self.tmp, "slow"), os.path.join(self.tmp, "begun")
        waits = ("import json, os, sys, time\nif os.getcwd() == %r and os.path.exists(%r):\n    open(%r, 'w').close()\n"
                 "while os.getcwd() == %r and os.path.exists(%r):\n    time.sleep(0.1)" % (self.root, slow, begun,
                                                                                         self.root, slow))
        self.declare(self.root, source=FOLDER_SCORER.replace("import json, os, sys", waits), candidate="folder",
                     valid=None, pin=None, timeout=100)
        plan = {"*": [["folder", {"a.txt": "1\n"}, "x"]]}
        self.write(self.tmp, "slow", "")
        driver = self.start_round(plan, timeout=120)
        self.wait_for(begun)  # the record's own scoring of the candidate has begun: the bring-in is under way
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        os.unlink(slow)
        self.assertEqual([name for name in os.listdir(self.tmp) if "bring-in" in name], [])
        self.round(plan)
        self.assertEqual([name for name in os.listdir(self.scratch) if "bring-in" in name], [])
        self.assertEqual([row["score"] for row in self.tries()], [1])


class WhereARoundKeepsItsThings(RoundCase):
    def test_a_plain_record_that_becomes_a_git_checkout_keeps_its_rounds_lock(self):
        touched = os.path.join(self.tmp, "w1.pid")
        plan = {"*": [["touch", touched], ["sleep", 40]]}
        first = self.start_round(plan, timeout=120)
        try:
            self.wait_for(touched)
            self.sh("git", "init", "-q", "-b", "main", self.root)
            self.assertIn("another run of round.py holds round 1", self.round(plan, timeout=120, expect=1).stderr)
        finally:
            first.send_signal(signal.SIGTERM)
            first.communicate(timeout=30)

    def test_a_status_call_does_not_keep_a_run_off_the_round(self):
        plan = {"*": [["try", "n 4\n1\n", "a"]]}
        self.round(plan)  # the round's lock file is there from now on
        looking = os.path.join(self.tmp, "looking")
        script = self.write(self.tmp, "slow_look.py", SLOW_LOOK)
        status = subprocess.Popen([sys.executable, "-I", script, ROUND, "status", self.root, "--round", "1"],
                                  env=dict(self.env, LOOKING=looking), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True)
        self.wait_for(looking)
        self.round(plan)
        out, err = status.communicate(timeout=30)
        self.assertEqual(status.returncode, 0, out + err)

    def test_a_status_call_that_never_lets_go_is_not_called_another_run(self):
        self.round({"*": [["say", "nothing"]]})
        script = self.write(self.tmp, "short_look.py", LOADED + "driver.LOOK_WAIT = 1\nsys.exit(driver.main(sys.argv[2:]))\n")
        with open(os.path.join(self.root, "rounds/.r1.lock")) as looking:
            fcntl.flock(looking, fcntl.LOCK_SH)
            proc = subprocess.run([sys.executable, "-I", script, ROUND] + self.argv({})[3:], env=self.env,
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("status", proc.stderr)
        self.assertNotIn("another run", proc.stderr)

    def test_the_locks_of_a_plain_folder_stay_out_of_the_record_it_becomes(self):
        under = os.path.join(self.root, "line-a")  # a folder inside it that had tries of its own
        self.declare(under)
        for folder in (self.root, under):
            self.tried(folder, "n 4\n5\n", "--line", "a")
            self.assertTrue(os.path.exists(os.path.join(folder, ".campaign-record.lock")))
        self.round({"*": [["try", "n 4\n3\n", "a"]]})
        self.assertTrue(os.path.exists(os.path.join(self.root, "rounds/.r1.lock")))
        self.record("open", self.root)
        self.record("sync", self.root)
        recorded = self.sh("git", "-C", self.root, "ls-files").stdout.split()
        self.assertEqual([name for name in recorded if name.endswith(".lock")], [])
        self.assertIn("rounds/r1/round.json", recorded)
        self.assertIn("line-a/tries.jsonl", recorded)

    def test_a_lock_an_older_version_recorded_does_not_keep_another_machine_from_syncing(self):
        self.open_a()
        self.join_b()
        lock = "line-a/.campaign-record.lock"
        self.write(self.a, lock, "")
        self.sh("git", "-C", self.a, "add", "-f", lock)
        self.sh("git", "-C", self.a, "-c", "user.name=a", "-c", "user.email=a@example.invalid", "commit", "-qm", "lock")
        candidates = ("tries/a/work/.campaign-record.lock", "line-a/tries/a/work/.campaign-record.lock")
        for path in candidates:
            self.write(self.a, path, "a candidate's own file\n")
        self.write(self.a, "line-a/data.txt", "theirs\n")
        self.record("sync", self.a)
        self.write(self.b, lock, "")
        self.write(self.b, "line-b/notes.md", "from the other machine\n")
        data = self.write(self.b, "line-a/data.txt", "d" * (CAP + 1))  # too large to be recorded, so it clashes
        self.assertIn("no file was touched", self.record("sync", self.b, expect=2).stderr)
        self.assertTrue(os.path.exists(os.path.join(self.b, lock)), "a sync that was refused removed a file")
        os.unlink(data)
        inode = os.stat(os.path.join(self.b, lock)).st_ino
        self.record("sync", self.b)
        self.assertEqual(os.stat(os.path.join(self.b, lock)).st_ino, inode, "a lock that may be in use was replaced")
        for path in candidates:
            self.assertEqual(self.read(self.b, path), "a candidate's own file\n")
        self.record("sync", self.a)
        self.assertEqual(self.read(self.a, "line-b/notes.md"), "from the other machine\n")

    def test_status_answers_for_a_git_record_where_git_is_not_to_be_found(self):
        self.round({"*": [["try", "n 4\n3\n", "a"]]})
        self.sh("git", "init", "-q", "-b", "main", self.root)
        proc = subprocess.run([sys.executable, "-I", ROUND, "status", self.root, "--round", "1"],
                              env=dict(self.env, PATH="/nonexistent"), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("r1w1", proc.stdout)

    def test_a_plain_record_whose_top_folder_cannot_be_written_still_takes_a_round(self):
        """An earlier version wrote nothing new at the top of a record that had already run a round."""
        if os.getuid() == 0:
            self.skipTest("root writes where it likes")
        self.round({"*": [["try", "n 4\n3\n", "x"]]})
        os.chmod(self.root, 0o555)
        self.addCleanup(os.chmod, self.root, 0o755)
        self.round({"*": [["try", "n 4\n5\n", "x"]]}, round_no=2)
        self.assertEqual(sorted(row["score"] for row in self.tries()), [3, 5])

    def test_the_default_scratch_folder_is_named_after_the_record_as_it_was_typed(self):
        """A round begun through a link finds its workers' folders where an earlier version put them."""
        linked = os.path.join(self.tmp, "by-a-link")
        os.symlink(self.root, linked)
        argv = self.argv({"*": [["say", "nothing"]]})
        argv[argv.index(self.root)] = linked
        del argv[argv.index("--scratch"):argv.index("--scratch") + 2]
        out = subprocess.run(argv, env=self.env, capture_output=True, text=True, timeout=120, check=True).stdout
        mark = hashlib.sha256(linked.encode()).hexdigest()[:8]
        self.assertIn("r1w1 started (attempt 1) in %s" % os.path.join(
            self.tmp, "campaign-rounds", "by-a-link-%s" % mark, "r1", "r1w1-1"), out)


class WhatARunIsTold(RoundCase):
    def test_a_launcher_that_cannot_be_run_leaves_the_round_open(self):
        """None of these can be told before the round opens: the command is named from the worker's folder, or
        it is there and its own first line names something that is not."""
        opened = "rounds/r1/round.json"
        for name, first in (("crlf", "#!/bin/sh\r"), ("gone", "#!/nonexistent/python"), ("env", "#!/usr/bin/env nosuch")):
            os.chmod(self.write(self.root, "frozen/" + name, first + "\necho it ran\n"), 0o755)
        here = os.path.join(self.root, "frozen")
        for launcher in ("./nosuch {prompt_file}", "{workspace}/nosuch", "frozen/score.py", "./frozen", "frozen/crlf",
                         "frozen/gone", "frozen/env", here + "/crlf", here + "/gone", here + "/env", "env nosuch"):
            proc = self.round({}, launcher=launcher, expect=1)
            self.assertIn("could not be started", proc.stdout, launcher)
            self.assertNotIn("closed_at", self.read(self.root, opened), "%s: the round closed, no worker ran" % launcher)
            self.assertEqual(self.rows(self.root), [], launcher)
        shown = subprocess.run([sys.executable, "-I", ROUND, "status", self.root, "--round", "1"], env=self.env,
                               capture_output=True, text=True, check=True).stdout
        self.assertIn("r1w1: could not be started", shown)
        self.round({"*": [["try", "n 4\n3\n", "x"]]})  # the same round, with a launcher that runs
        self.assertIn("closed_at", self.read(self.root, opened))
        self.assertEqual([row["score"] for row in self.tries()], [3])

    def test_a_launcher_that_cannot_be_run_leaves_the_round_open_where_there_is_no_timeout_command(self):
        tools = os.path.join(self.tmp, "tools")
        os.makedirs(tools)
        os.symlink(shutil.which("git"), os.path.join(tools, "git"))
        self.env["PATH"] = tools
        for launcher in ("./nosuch", "frozen/score.py"):
            proc = self.round({}, launcher=launcher, expect=1)
            self.assertIn("could not be started", proc.stdout, launcher)
            self.assertNotIn("closed_at", self.read(self.root, "rounds/r1/round.json"), launcher)

    def test_a_launcher_that_cannot_be_run_is_tried_again_though_no_run_saw_it_fail(self):
        plan = {"*": [["try", "n 4\n3\n", "x"]]}
        self.round({}, launcher="./nosuch", expect=1)
        logs = os.path.join(self.root, "rounds/r1/r1w1")
        started = json.loads(self.read(logs, "started.json"))
        started.pop("refused", None)  # as a run that was killed before it saw the worker end left it
        self.write(logs, "started.json", json.dumps(started))
        self.assertIn('"exit": 127', self.read(logs, "exited.json"))
        self.round(plan)
        self.assertEqual([row["score"] for row in self.tries()], [3])

    def test_an_agent_that_ran_and_exits_127_has_had_its_run(self):
        """A shell exits with the status of its last command, so an agent can end this way by itself."""
        for number, step in enumerate((["say", "I looked at it"], ["note", "ten did not work"],
                                       ["try", "n 4\n3\n", "x"]), 1):
            self.round({"*": [step, ["exit", 127]]}, round_no=number)
            self.assertEqual(self.status("r%dw1" % number, round_no=number)["exit"], 127, step)
        self.assertEqual([row["score"] for row in self.tries()], [3])
        worked = os.path.join(self.tmp, "worked")  # and work that shows nowhere the round looks is not done twice
        for number, last in enumerate(("nosuch", "exit 127", "exit 126",
                                       "echo working >&2; env nosuch"), 4):
            launcher = shlex.join(["sh", "-c", "echo x >> %s; %s" % (shlex.quote(worked), last)])
            self.round({}, launcher=launcher, round_no=number)
            self.assertIn(self.status("r%dw1" % number, round_no=number)["exit"], (126, 127), last)
            self.assertEqual(self.read(self.tmp, "worked").count("x"), number - 3, last)

    def test_a_launcher_that_cannot_be_run_is_tried_again_by_a_run_that_waited_for_it(self):
        slow = self.write(self.root, "frozen/slow", "#!/bin/sh\nsleep 2\nexec env nosuch\n")
        os.chmod(slow, 0o755)
        first = self.start_round({}, launcher="./frozen/slow")
        self.wait_for_worker()
        time.sleep(0.3)
        first.kill()
        first.communicate(timeout=30)
        out = self.round({"*": [["try", "n 4\n3\n", "x"]]}).stdout
        self.assertIn("waiting for it", out)
        self.assertEqual([row["score"] for row in self.tries()], [3])

    def test_a_launcher_found_only_from_the_workers_folder_runs(self):
        tool = self.write(self.root, "frozen/tool", "#!/bin/sh\necho it ran\n")
        os.chmod(tool, 0o755)
        self.env["PATH"] = "frozen" + os.pathsep + self.env["PATH"]  # a PATH entry that leads from where it is read
        for number, launcher in enumerate(("./frozen/tool", "{workspace}/frozen/tool", "tool"), 1):
            self.round({}, launcher=launcher, round_no=number)
            self.assertEqual(self.read(self.root, "rounds/r%d/r%dw1/stdout.log" % (number, number)), "it ran\n", launcher)

    def test_a_line_that_is_not_a_whole_try_does_not_stop_the_round(self):
        """A merged log can hold a damaged or hand-written line that says it is a try."""
        self.tried(self.root, "n 4\n5\n", "--line", "a")
        (row,) = self.rows(self.root)
        no_file = {key: value for key, value in row.items() if key != "file"}
        odd_ones = (dict(row, line=["a", "b"]), dict(row, line=[]), no_file, dict(row, file=["x"]))
        for number, odd in enumerate(odd_ones, 1):
            odd.update(id="%012d" % number, score=100 + number)
            with open(os.path.join(self.root, "tries.jsonl"), "a", encoding="utf-8") as log:
                log.write(json.dumps(odd) + "\n")
            self.round({"*": [["try", "n 4\n%d\n" % (10 + number), "sum", "best"]]}, round_no=number)
            brought = self.status("r%dw1" % number, round_no=number)
            self.assertEqual((brought["best"], brought["errors"]), (10 + number, []))
        self.assertEqual(self.tries()[-1]["parent"], self.tries()[-3]["id"])  # built on a real try, not an odd line

    def test_a_worker_is_handed_kept_copies_and_no_other_file(self):
        self.tried(self.root, "n 4\n5\n", "--line", "a")
        (row,) = self.rows(self.root)
        self.write(self.tmp, "beside.txt", "n 4\n9\n")
        self.write(self.root, "inside.txt", "n 4\n9\n")
        with open(os.path.join(self.root, "tries.jsonl"), "a", encoding="utf-8") as log:
            log.writelines(json.dumps(dict(row, id="%012d" % number, score=9, file=path)) + "\n"
                           for number, path in enumerate(("../beside.txt", "tries/a/../../inside.txt")))
        self.round({"*": [["say", "nothing"]]}, flags=("--lines", "0", "--top", "1"))  # room for the best try only
        folder = self.status("r1w1")["workspace"]
        self.assertTrue(os.path.exists(os.path.join(folder, row["file"])), "such a line took the place of a try")
        self.assertFalse(os.path.exists(os.path.join(self.scratch, "beside.txt")), "copied outside the worker's folder")
        self.assertFalse(os.path.exists(os.path.join(folder, "inside.txt")))

    def test_a_scorer_file_that_has_gone_fails_each_worker_and_the_round_says_so(self):
        """The run counts the record's lines of attack before its workers start. A scorer it cannot read is still
        each worker's trouble, reported as theirs, and the same command tries them again."""
        self.declare(self.root, files=["frozen/score.py", "data/k.txt"])
        out = self.round({"*": [["try", "n 4\n3\n", "x"]]}, workers=2, expect=1).stdout
        self.assertIn("r1w1 failed:", out)
        self.assertIn("r1w2 failed:", out)
        self.assertIn("round 1 not finished", out)

    def test_a_negative_number_of_lines_is_refused_before_the_round_opens(self):
        proc = self.round({"*": [["say", "nothing"]]}, flags=["--lines", "-1"], expect=1)
        self.assertIn("--lines", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "rounds")))

    def test_a_negative_number_of_tries_to_hand_over_or_bring_in_is_refused_before_the_round_opens(self):
        for flag in ("--top", "--keep"):
            proc = self.round({"*": [["say", "nothing"]]}, flags=[flag, "-1"], expect=1)
            self.assertIn(flag, proc.stderr)
            self.assertFalse(os.path.exists(os.path.join(self.root, "rounds")), flag)

    def test_a_later_note_that_begins_as_an_earlier_one_did_is_kept(self):
        touched = os.path.join(self.tmp, "w1.pid")
        driver = self.start_round({"*": [["note", "ok\nmore"], ["touch", touched], ["sleep", 120]]})
        self.wait_for(touched)
        driver.send_signal(signal.SIGTERM)
        driver.communicate(timeout=30)
        self.round({"*": [["note", "ok"]]})
        notes = self.read(self.root, "notes.md")
        self.assertEqual(notes.count("## round 1, worker r1w1"), 2, notes)
        self.assertTrue(notes.endswith("## round 1, worker r1w1\n\nok\n"), notes)

    def test_a_try_under_another_name_for_the_rounds_scorer_is_brought_in(self):
        """Two names declared alike are one scorer to the record, so a try under either ranks with the round's."""
        declared = os.path.join(self.root, "frozen/scorer.json")
        both = json.loads(self.read(self.root, "frozen/scorer.json"))
        both["copy"] = dict(both["main"])
        os.chmod(declared, 0o644)
        self.write(self.root, "frozen/scorer.json", json.dumps(both))
        out = self.round({"*": [["try", "n 4\n5\n", "x", None, "copy"]]}, flags=["--scorer", "main"]).stdout
        self.assertEqual([row["score"] for row in self.tries()], [5])
        self.assertNotIn("another scorer", out)


if __name__ == "__main__":
    unittest.main()
