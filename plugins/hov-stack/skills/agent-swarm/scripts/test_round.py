#!/usr/bin/env python3
"""End-to-end tests for round.py.

Every test runs the real command line. The worker is a small script standing in for an
agent: it reads its prompt to learn which worker it is, then follows the steps a plan file
gives that worker, recording candidates with the `record.py` in its own folder as a real
worker is told to.

  python3 -I -m unittest discover -s <this dir> -p test_round.py -v
"""
import json
import os
import shlex
import signal
import subprocess
import sys
import time
import unittest

from test_record import HERE
from test_tries import DIGITS, GATED, TriesCase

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
        said = subprocess.run(argv, capture_output=True, text=True)
        if said.returncode != 0:
            sys.stderr.write(said.stderr)
            sys.exit(9)
        made.append(json.loads(said.stdout)["id"])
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
    elif kind == "say":
        print(step[1])
    elif kind == "args":  # what the launcher handed over after the workspace and the plan
        open(step[1], "w").write("\n".join(sys.argv[3:]))
    elif kind == "exit":
        sys.exit(step[1])
'''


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


if __name__ == "__main__":
    unittest.main()
