#!/usr/bin/env python3
"""End-to-end tests for `record.py try` and `record.py tries`.

Tests use the CLI or pause submit at a publication boundary, with real scorer processes. Most use a plain
folder (a worker's own copy of a record need not be a git checkout); the ones about two
machines use two checkouts of one campaign on a local bare remote, as test_record.py does.

  python3 -I -m unittest discover -s <this dir> -p test_tries.py -v
"""
import errno
import hashlib
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock

from test_record import SCRIPT, RecordCase, load_module

# The candidate is text: "n <k>" then words. The score is the sum of the integers after the
# first line, and the instance is n=<k>. A word can make the scorer misbehave on purpose.
SCORER = r'''
import json, sys, time
lines = open(sys.argv[1]).read().split("\n")
words = " ".join(lines[1:]).split()
if "nap" in words:
    time.sleep(0.6)
if "slow" in words:
    time.sleep(4)
if "hang" in words:
    time.sleep(120)
if "crash" in words:
    print("boom", file=sys.stderr)
    sys.exit(3)
if "silent" in words:
    sys.exit(0)
total = sum(int(w) for w in words if w.lstrip("-").isdigit())
bad = "bad" in words
print("scoring", sys.argv[1])
print(json.dumps({"valid": not bad, "score": None if bad else total, "instance": lines[0].replace(" ", "=")}))
sys.exit(1 if bad else 0)
'''

FOLDER_SCORER = r'''
import json, os, sys
total = 0
for base, _dirs, files in os.walk(sys.argv[1]):
    for name in files:
        total += int(open(os.path.join(base, name)).read().strip())
print(json.dumps({"score": total}))
'''


# Scores the number in the candidate once a file named go stands in the record's folder; hangs until then.
GATED = r'''
import json, os, sys, time
if not os.path.exists("go"):
    time.sleep(120)
print(json.dumps({"score": int(open(sys.argv[1]).read())}))
'''

# Prints the candidate's text as its score, every digit of it.
DIGITS = "import json, sys\nprint(json.dumps({'score': open(sys.argv[1]).read().strip()}))\n"


# Starts a process in a session of its own, which outlives the scorer and keeps its output open.
LEAVES_A_CHILD = r'''
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
open("child.pid", "w").write(str(child.pid))
near = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])  # in the scorer's process group
open("near.pid", "w").write(str(near.pid))
if "hang" in open(sys.argv[1]).read():
    time.sleep(120)
print('{"score": 3}')
'''

# Sums the numbers in a folder candidate and, as a build does, writes a file of its own into it.
WRITES_INTO_CANDIDATE = r'''
import json, os, sys
total = sum(int(open(os.path.join(sys.argv[1], name)).read()) for name in os.listdir(sys.argv[1]))
open(os.path.join(sys.argv[1], "built.log"), "w").write("0\n")
print(json.dumps({"score": total}))
'''


class TriesCase(RecordCase):
    def setUp(self):
        super().setUp()
        self.plain = os.path.join(self.tmp, "plain")
        os.makedirs(self.plain)
        self.count = 0

    def declare(self, root, source=SCORER, **changes):
        """Give root a scorer and its declaration. Returns the declaration."""
        spec = {"run": [sys.executable, "-I", "frozen/score.py", "{candidate}"], "read": "json", "score": "score",
                "valid": "valid", "better": "higher", "pin": {"instance": "n=4"}, "timeout": 30}
        spec.update(changes)
        spec = {key: value for key, value in spec.items() if value is not None}
        for rel in ("frozen/score.py", "frozen/scorer.json"):
            full = os.path.join(root, rel)
            if os.path.exists(full):
                os.chmod(full, 0o644)
        self.write(root, "frozen/score.py", source)
        self.write(root, "frozen/scorer.json", json.dumps({"main": spec}))
        return spec

    def cand(self, body, name=None):
        self.count += 1
        return self.write(self.tmp, "cands/%s" % (name or "c%d.txt" % self.count), body)

    def rows(self, root):
        try:
            body = self.read(root, "tries.jsonl")
        except FileNotFoundError:
            return []
        return [json.loads(line) for line in body.splitlines() if line.strip()]

    def tried(self, root, body, *flags, expect=0, name=None):
        return self.record("try", root, self.cand(body, name), *flags, expect=expect)

    def ranked(self, root, *flags):
        return json.loads(self.record("tries", root, "--json", *flags).stdout)

    def start(self, root, body, *flags):
        return subprocess.Popen([sys.executable, "-I", SCRIPT, "try", root, self.cand(body), *flags], env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class OneTry(TriesCase):
    def test_try_scores_stamps_and_keeps_the_candidate(self):
        self.declare(self.plain)
        out = self.tried(self.plain, "n 4\n3 4 5\n", "--line", "greedy", "--round", "2", "--worker", "w1",
                         "--tool", "claude-code", "--model", "m-answered", "--asked", "m-asked").stdout
        (row,) = self.rows(self.plain)
        self.assertIn("score 12", out)
        self.assertEqual((row["kind"], row["score"], row["valid"], row["better"]), ("try", 12, True, "higher"))
        self.assertEqual((row["line"], row["round"], row["worker"], row["tool"], row["model"], row["asked"]),
                         ("greedy", 2, "w1", "claude-code", "m-answered", "m-asked"))
        self.assertIsNone(row["parent"])
        self.assertEqual(row["out"], {"valid": True, "score": 12, "instance": "n=4"})
        self.assertEqual(row["file"], "tries/greedy/%s.txt" % row["id"])
        self.assertEqual(self.read(self.plain, row["file"]), "n 4\n3 4 5\n")
        for key in ("scorer", "host", "at", "scorer_seconds"):
            self.assertTrue(row[key] or row[key] == 0, key)

    def test_the_same_candidate_is_recorded_once(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1 2\n")
        again = self.tried(self.plain, "n 4\n1 2\n", "--line", "other-line").stdout
        self.assertIn("was already recorded", again)
        self.assertIn("score 3", again)
        self.assertEqual(len(self.rows(self.plain)), 1)
        self.assertFalse(os.path.exists(os.path.join(self.plain, "tries/other-line")))

    def test_an_unknown_parent_is_refused_and_nothing_is_written(self):
        self.declare(self.plain)
        proc = self.tried(self.plain, "n 4\n1 2\n", "--parent", "0123456789ab", expect=1)
        self.assertIn("is not a try", proc.stderr)
        self.assertEqual(self.rows(self.plain), [])
        self.assertFalse(os.path.exists(os.path.join(self.plain, "tries")))

    def test_a_known_parent_is_recorded(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1 2\n")
        first = self.rows(self.plain)[0]["id"]
        self.tried(self.plain, "n 4\n1 2 3\n", "--parent", first)
        self.assertEqual(self.rows(self.plain)[1]["parent"], first)

    def test_a_failing_scorer_leaves_no_score_never_a_zero(self):
        self.declare(self.plain)
        out = self.tried(self.plain, "n 4\ncrash 9\n").stdout
        self.assertIn("not valid", out)
        self.tried(self.plain, "n 4\nsilent 9\n")
        crashed, silent = self.rows(self.plain)
        self.assertEqual((crashed["score"], crashed["valid"], crashed["scorer_exit"]), (None, False, 3))
        self.assertIn("exited 3", crashed["reason"])
        self.assertIn("boom", crashed["reason"])
        self.assertEqual((silent["score"], silent["valid"]), (None, False))
        self.assertIn("printed no score", silent["reason"])
        self.assertEqual(self.ranked(self.plain)["scorers"], [])
        self.assertEqual(self.ranked(self.plain)["not_valid"], 2)

    def test_a_candidate_the_scorer_rejects_has_no_score(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\nbad 50\n")
        (row,) = self.rows(self.plain)
        self.assertEqual((row["score"], row["valid"]), (None, False))
        self.assertIn("not valid", row["reason"])

    def test_a_scorer_out_of_time_is_stopped_and_leaves_no_score(self):
        self.declare(self.plain, timeout=1)
        started = time.monotonic()
        self.tried(self.plain, "n 4\nhang 9\n")
        self.assertLess(time.monotonic() - started, 30)
        (row,) = self.rows(self.plain)
        self.assertEqual((row["score"], row["valid"]), (None, False))
        self.assertIn("stopped after 1 seconds", row["reason"])

    def test_a_try_whose_scorer_ran_out_of_time_is_scored_again(self):
        """Running out of time says how one run went on one machine, not what the candidate is worth."""
        self.declare(self.plain, source=GATED, valid=None, pin=None, timeout=1)
        for _ in range(2):
            self.assertIn("stopped after 1 seconds", self.tried(self.plain, "7\n", name="seven.txt").stdout)
        self.assertEqual([row["score"] for row in self.rows(self.plain)], [None, None])
        self.assertEqual(self.ranked(self.plain)["not_valid"], 1)  # two runs of one try
        self.write(self.plain, "go", "")
        said = self.tried(self.plain, "7\n", name="seven.txt").stdout
        self.assertIn(": score 7", said)
        self.assertNotIn("was already recorded", said)
        found = self.ranked(self.plain)
        self.assertEqual(([row["score"] for row in found["scorers"][0]["ranked"]], found["not_valid"]), ([7], 0))
        self.assertIn("was already recorded: score 7", self.tried(self.plain, "7\n", name="seven.txt").stdout)
        self.assertEqual(len(self.rows(self.plain)), 3)

    def test_a_try_whose_scorer_could_not_start_is_scored_again(self):
        tool = os.path.join(self.tmp, "installed-later")
        self.declare(self.plain, run=[tool, "{candidate}"], read="number", score=None, valid=None, pin=None)
        self.assertIn("could not be started", self.tried(self.plain, "x\n", name="x.txt").stdout)
        self.write(self.tmp, "installed-later", "#!/bin/sh\necho 5\n")
        os.chmod(tool, 0o755)
        self.assertIn(": score 5", self.tried(self.plain, "x\n", name="x.txt").stdout)
        self.assertEqual([row["score"] for row in self.rows(self.plain)], [None, 5])

    def test_a_candidate_that_is_a_program_is_kept_as_one(self):
        """The kept copy is what gets scored, so it has to run when what was handed in runs."""
        self.declare(self.plain, run=["{candidate}"], read="number", score=None, valid=None, pin=None)
        program = self.cand("#!/bin/sh\necho 7\n", name="prog.sh")
        self.assertIn("could not be started", self.record("try", self.plain, program).stdout)  # handed in as plain text
        os.chmod(program, 0o755)
        self.assertIn(": score 7", self.record("try", self.plain, program).stdout)  # the copy kept before is mended
        self.assertEqual([row["score"] for row in self.rows(self.plain)], [None, 7])
        other = self.cand("#!/bin/sh\necho 8\n", name="other.sh")
        os.chmod(other, 0o755)
        self.assertIn(": score 8", self.record("try", self.plain, other).stdout)

    def test_a_verdict_of_the_scorer_is_final(self):
        """Not valid, a failing exit and no score printed are the scorer's answer: the same candidate gets the same one."""
        self.declare(self.plain)
        for body in ("n 4\nbad\n", "n 4\ncrash\n", "n 4\nsilent\n", "n 9\n3\n"):
            self.tried(self.plain, body)
            self.assertIn("was already recorded: not valid", self.tried(self.plain, body).stdout)
        self.assertEqual(len(self.rows(self.plain)), 4)

    def test_ok_exit_and_files_written_as_null_mean_the_default(self):
        """The declaration's check lets a null through as not given, so a try must read it the same way."""
        spec = self.declare(self.plain)
        self.write(self.plain, "frozen/scorer.json", json.dumps({"main": dict(spec, ok_exit=None, files=None)}))
        self.assertIn(": score 6", self.tried(self.plain, "n 4\n6\n").stdout)
        self.assertIn("the scorer exited 3", self.tried(self.plain, "n 4\ncrash\n").stdout)

    def test_a_process_the_scorer_leaves_behind_holds_nothing_up(self):
        """What a scorer starts in a session of its own outlives it and keeps the scorer's output open."""
        self.declare(self.plain, source=LEAVES_A_CHILD, valid=None, pin=None, timeout=5)
        for body, wanted in (("3\n", ": score 3"), ("hang\n", "stopped after 5 seconds")):
            started = time.monotonic()
            said = self.tried(self.plain, body).stdout
            took = time.monotonic() - started
            self.addCleanup(self.stop, int(self.read(self.plain, "child.pid")))
            self.assertIn(wanted, said)
            self.assertLess(took, 30, "the try waited for a process the scorer left behind")
            self.assertTrue(self.stopped(int(self.read(self.plain, "near.pid"))),
                            "the try left running what the scorer started in its own process group")

    @staticmethod
    def stop(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    @staticmethod
    def stopped(pid, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                return True
            time.sleep(0.1)
        return False

    def test_a_score_for_another_instance_is_recorded_and_never_ranked(self):
        """A size score rises with the instance, so a worker must not be able to win by changing it."""
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1 2 3\n")
        self.tried(self.plain, "n 9\n100 200 300\n")
        honest, inflated = self.rows(self.plain)
        self.assertEqual((inflated["score"], inflated["valid"]), (None, False))
        self.assertIn("pinned to 'n=4'", inflated["reason"])
        self.assertEqual(inflated["out"]["score"], 600)  # what the scorer printed stays readable
        (group,) = self.ranked(self.plain)["scorers"]
        self.assertEqual([row["id"] for row in group["ranked"]], [honest["id"]])

    def test_a_pin_on_a_list_or_an_object_matches_what_the_scorer_printed(self):
        """A scorer's decimals are read exactly; a pin is compared with them wherever they sit in the output."""
        source = "print('{\"score\": 5, \"shape\": [0.1, 2.5], \"box\": {\"w\": 0.3, \"n\": 2}}')\n"
        self.declare(self.plain, source=source, valid=None, pin={"shape": [0.1, 2.5], "box": {"w": 0.3, "n": 2}})
        self.assertIn(": score 5", self.tried(self.plain, "x").stdout)
        self.declare(self.plain, source=source, valid=None, pin={"shape": [0.1, 2.6]})
        self.assertIn("shape is pinned to [0.1, 2.6] and the scorer reported [0.1, 2.5]",
                      self.tried(self.plain, "y").stdout)

    def test_no_declared_scorer_refuses_and_says_how_to_declare_one(self):
        proc = self.tried(self.plain, "n 4\n1\n", expect=1)
        self.assertIn("declares no scorer", proc.stderr)
        self.assertIn('"run"', proc.stderr)
        self.assertEqual(os.listdir(self.plain), [])

    def test_two_declared_scorers_need_a_name(self):
        spec = self.declare(self.plain)
        self.write(self.plain, "frozen/scorer.json", json.dumps({"main": spec, "strict": dict(spec, pin=None)}))
        proc = self.tried(self.plain, "n 4\n1\n", expect=1)
        self.assertIn("name one with --scorer", proc.stderr)
        self.assertEqual(self.rows(self.plain), [])
        self.tried(self.plain, "n 4\n1\n", "--scorer", "main")
        self.assertEqual(self.rows(self.plain)[0]["scorer_name"], "main")

    def test_a_declaration_without_a_direction_is_refused(self):
        self.declare(self.plain, better=None)
        proc = self.tried(self.plain, "n 4\n1\n", expect=1)
        self.assertIn('better must be "higher" or "lower"', proc.stderr)
        self.assertEqual(self.rows(self.plain), [])

    def test_a_changed_scorer_is_another_scorer(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1 2\n")
        self.declare(self.plain, source=SCORER + "\n# stricter now\n")
        self.tried(self.plain, "n 4\n1 2\n")
        old, new = self.rows(self.plain)
        self.assertEqual(old["id"], new["id"])
        self.assertNotEqual(old["scorer"], new["scorer"])
        self.assertEqual(len(self.ranked(self.plain)["scorers"]), 2)

    def test_what_a_run_leaves_in_frozen_does_not_make_another_scorer(self):
        """A scorer of two modules writes frozen/__pycache__ on its first run; every try is still one scorer's."""
        self.declare(self.plain, source="import json, sys\nfrom check import total\n"
                                        "print(json.dumps({'score': total(sys.argv[1])}))\n",
                     run=[sys.executable, "frozen/score.py", "{candidate}"], valid=None, pin=None)
        module = "def total(path):\n    return len(open(path).read())\n"
        self.write(self.plain, "frozen/check.py", module)
        self.tried(self.plain, "a")
        # What Python and a file manager leave there, written by hand as well: this Python may be set to write none.
        self.write(self.plain, "frozen/__pycache__/check.cpython-399.pyc", "bytes that differ on every machine")
        self.write(self.plain, "frozen/.DS_Store", "x")
        self.tried(self.plain, "ab")
        self.tried(self.plain, "abc")
        self.assertEqual(len({row["scorer"] for row in self.rows(self.plain)}), 1)
        (group,) = self.ranked(self.plain)["scorers"]
        self.assertEqual([row["score"] for row in group["ranked"]], [3, 2, 1])
        self.write(self.plain, "frozen/check.py", module + "# changed\n")  # a scorer file still counts
        self.tried(self.plain, "abcd")
        self.assertEqual(len({row["scorer"] for row in self.rows(self.plain)}), 2)

    def test_a_file_frozen_links_to_is_part_of_the_scorer(self):
        """A scorer that reads its data through a link in frozen/ is another scorer once the data changes."""
        source = ("import json, sys\n"
                  "print(json.dumps({'score': int(open('frozen/weight.txt').read()) * len(open(sys.argv[1]).read())}))\n")
        self.declare(self.plain, source=source, valid=None, pin=None)
        self.write(self.plain, "data/weight.txt", "2\n")
        os.symlink("../data/weight.txt", os.path.join(self.plain, "frozen/weight.txt"))
        self.tried(self.plain, "abc", name="abc.txt")
        self.write(self.plain, "data/weight.txt", "3\n")
        self.tried(self.plain, "abc", name="abc.txt")
        old, new = self.rows(self.plain)
        self.assertEqual((old["score"], new["score"]), (6, 9))
        self.assertNotEqual(old["scorer"], new["scorer"])
        # A link to a folder, or to nothing, is not followed: it leaves the scorer the one it was.
        os.symlink("../data", os.path.join(self.plain, "frozen/all-the-data"))
        os.symlink("gone.txt", os.path.join(self.plain, "frozen/left-behind"))
        self.tried(self.plain, "abcd", name="abcd.txt")
        self.assertEqual(self.rows(self.plain)[2]["scorer"], new["scorer"])

    def test_a_record_with_no_links_keeps_the_scorer_id_it_had(self):
        """Every try is filed under this id, so how it is built from the declaration and the files stays as it was."""
        spec = self.declare(self.plain)
        self.write(self.plain, "frozen/lib/extra.py", "X = 1\n")
        self.tried(self.plain, "n 4\n1\n")
        digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode())
        for rel in ("frozen/lib/extra.py", "frozen/score.py"):
            body = hashlib.sha256(self.read(self.plain, rel).encode()).hexdigest()
            digest.update(("\0%s\0%s" % (rel, body)).encode())
        self.assertEqual(self.rows(self.plain)[0]["scorer"], digest.hexdigest()[:12])

    def test_a_try_left_under_an_older_scorer_id_ranks_again_once_tried_again(self):
        """The way forward for a line recorded under an id that counted frozen/__pycache__: try its kept copy again."""
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1 2\n")
        (first,) = self.rows(self.plain)
        older = dict(first, scorer="0" * len(first["scorer"]))
        self.write(self.plain, "tries.jsonl", json.dumps(older) + "\n")
        self.record("try", self.plain, os.path.join(self.plain, first["file"]))  # the kept copy itself
        left, again = self.rows(self.plain)
        self.assertEqual((left["scorer"], again["scorer"]), (older["scorer"], first["scorer"]))
        self.assertEqual((again["id"], again["score"]), (first["id"], 3))
        now = [group for group in self.ranked(self.plain)["scorers"] if group["scorer"] == first["scorer"]]
        self.assertEqual([row["score"] for row in now[0]["ranked"]], [3])

    def test_a_changed_kept_copy_is_refused(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1 2\n")
        kept = os.path.join(self.plain, self.rows(self.plain)[0]["file"])
        self.write(self.plain, self.rows(self.plain)[0]["file"], "n 4\n900\n")
        self.declare(self.plain, source=SCORER + "\n# changed, so the candidate is scored again\n")
        proc = self.tried(self.plain, "n 4\n1 2\n", expect=1)
        self.assertIn("no longer holds the candidate", proc.stderr)
        self.assertEqual(len(self.rows(self.plain)), 1)
        self.assertTrue(os.path.exists(kept))

    def test_a_run_with_no_candidate_is_recorded(self):
        self.record("try", self.plain, "--none", "--worker", "w3", "--round", "2", "--note", "timed out after 480 s")
        (row,) = self.rows(self.plain)
        self.assertEqual((row["kind"], row["worker"], row["round"], row["reason"]),
                         ("empty", "w3", 2, "timed out after 480 s"))
        self.assertEqual(self.ranked(self.plain)["empty"], 1)

    def test_a_line_is_never_joined_to_an_unfinished_one(self):
        self.declare(self.plain)
        self.write(self.plain, "tries.jsonl", '{"round": 1, "note": "a worker appended this by hand"}')
        self.tried(self.plain, "n 4\n1 2\n")
        self.assertEqual([row.get("kind") for row in self.rows(self.plain)], [None, "try"])

    def test_a_kept_copy_without_its_execute_bit_is_mended_when_the_program_is_tried_again(self):
        """An earlier version kept a program without the bit. The try is already recorded; its copy is mended all the same."""
        self.declare(self.plain)
        program = self.cand("n 4\n3\n")
        os.chmod(program, 0o755)
        kept = os.path.join(self.plain, json.loads(self.record("try", self.plain, program, "--json").stdout)["file"])
        os.chmod(kept, 0o644)
        self.assertIn("was already recorded", self.record("try", self.plain, program).stdout)
        self.assertTrue(os.stat(kept).st_mode & 0o100, "the kept copy is still not a program")

    def test_a_kept_copy_that_is_a_link_leaves_the_file_it_leads_to_as_it_was(self):
        """A record can come from elsewhere with a link where a kept copy goes. Nothing outside the record is made a program."""
        self.declare(self.plain)
        program = self.cand("n 4\n3\n")
        kept = os.path.join(self.plain, json.loads(self.record("try", self.plain, program, "--json").stdout)["file"])
        outside = self.write(self.tmp, "elsewhere.txt", open(program).read())
        os.chmod(outside, 0o644)
        os.unlink(kept)
        os.symlink(outside, kept)
        os.unlink(os.path.join(self.plain, "tries.jsonl"))  # the record no longer says the candidate was tried
        os.chmod(program, 0o755)
        self.record("try", self.plain, program)
        self.assertEqual(stat.S_IMODE(os.stat(outside).st_mode), 0o644, "a file outside the record was made a program")


# Prints a line per number as it goes, then its verdict over several lines, as a scorer of many cases does.
PROGRESS_THEN_VERDICT = r"""
import json, sys
numbers = [int(word) for word in open(sys.argv[1]).read().split() if word.lstrip("-").isdigit()]
for number in numbers:
    print(json.dumps({"valid": True, "score": number}))
print(json.dumps({"valid": min(numbers) >= 0, "score": sum(numbers), "each": [{"n": n} for n in numbers]}, indent=2))
if "chatty" in open(sys.argv[1]).read():
    print("done in 3 s")
"""


class ReadingTheVerdict(TriesCase):
    """What the record takes from a scorer's output is the verdict the scorer ended on."""

    def test_progress_lines_before_a_verdict_over_several_lines_are_not_the_score(self):
        self.declare(self.plain, PROGRESS_THEN_VERDICT, pin=None)
        self.tried(self.plain, "3 5\n")
        self.tried(self.plain, "1 5\n")
        self.tried(self.plain, "3 6 chatty\n")
        self.assertEqual([row["score"] for row in self.rows(self.plain)], [8, 6, 9])

    def test_an_invalid_verdict_is_not_hidden_by_a_valid_progress_line(self):
        self.declare(self.plain, PROGRESS_THEN_VERDICT, pin=None)
        self.tried(self.plain, "-2 5\n")
        row = self.rows(self.plain)[0]
        self.assertEqual((row["valid"], row["score"]), (False, None))

    def test_a_verdict_that_cannot_be_read_is_no_score_and_not_the_progress_line_before_it(self):
        self.declare(self.plain, "print('{\"valid\": true, \"score\": 3}')\nprint('{\\n  \"valid\": true,\\n  \"score\": ')\n",
                     pin=None)
        self.tried(self.plain, "x\n")
        self.assertIsNone(self.rows(self.plain)[0]["score"])

    def test_what_counts_as_the_verdict(self):
        read = load_module().last_json_object
        progress = '{"score": 1}\n'
        for printed, score in (('{"score": 7}', 7), ('log\n  {"score": 7}', 7), (progress + '  {"score": 7}', 7),
                               (progress + '{\n "a": [\n  {"score": 3}\n ],\n "score": 7\n}\nbye', 7),
                               (progress + '{\n "a": [\n  {"score": 3}\n ],\n "score": ', None),
                               (progress + "{'score': 7}", None), (progress + '{"score": 7} or so', None),
                               ("{'score': 1}\n" + '{"score": 7}', 7), ("no object", None), ("", None),
                               ('working 50%\r{"score": 7}', 7)):
            with self.subTest(printed=printed):
                self.assertEqual((read(printed) or {}).get("score"), score)

    def test_only_the_json_value_true_says_a_candidate_is_valid(self):
        for said in ("'false'", "'true'", "1", "[0]"):
            with self.subTest(said=said):
                self.declare(self.plain, "import json\nprint(json.dumps({'valid': %s, 'score': 8}))\n" % said, pin=None)
                self.tried(self.plain, "%s\n" % said)
                row = self.rows(self.plain)[-1]
                self.assertEqual((row["valid"], row["score"]), (False, None))
                self.assertIn("not the JSON value true", row["reason"])


class KnownAnswers(TriesCase):
    """cases.jsonl names answers the scorer must get right before the record takes a score from it."""

    GOOD, BAD = "n 4\n3 4\n", "n 4\n3 bad\n"

    def known(self, root, *cases):
        """Write each case's candidate and cases.jsonl. A case is (name, body, expected score or None, extra)."""
        lines = []
        for name, body, score, *extra in cases:
            if body is not None:
                self.write(root, "cases/" + name, body)
            lines.append(json.dumps({"file": "cases/" + name, "score": score, **(extra[0] if extra else {})}))
        self.write(root, "cases.jsonl", "".join(line + "\n" for line in lines))

    def kinds(self, root):
        return [row["kind"] for row in self.rows(root)]

    def refused(self, root, *words):
        """A try is refused with these words, and leaves neither a line nor a kept copy."""
        before = self.rows(root)
        out = self.tried(root, "n 4\n%d\n" % (100 + self.count), expect=1)
        for word in words + ("Nothing was scored",):
            self.assertIn(word, out.stderr)
        self.assertEqual([row for row in self.rows(root) if row["kind"] == "try"],
                         [row for row in before if row["kind"] == "try"])
        return out

    def test_a_scorer_that_gets_them_right_is_checked_once_and_scores(self):
        self.declare(self.plain)
        self.known(self.plain, ("good.txt", self.GOOD, 7), ("bad.txt", self.BAD, None, {"why": "holds a bad word"}))
        self.tried(self.plain, "n 4\n1\n")
        self.tried(self.plain, "n 4\n2\n")
        self.assertEqual(self.kinds(self.plain), ["case", "case", "try", "try"])
        shown = self.record("tries", self.plain).stdout
        self.assertIn("right on 2 known answers", shown)
        self.assertNotIn("not ranked", shown)

    def test_a_scorer_that_accepts_everything_is_refused(self):
        self.declare(self.plain, "print('{\"valid\": true, \"score\": 7, \"instance\": \"n=4\"}')\n")
        self.known(self.plain, ("good.txt", self.GOOD, 7), ("bad.txt", self.BAD, None))
        self.refused(self.plain, "cases/bad.txt", "must be refused", "gave it 7")
        self.assertFalse(os.path.exists(os.path.join(self.plain, "tries")))

    def test_a_scorer_that_refuses_everything_is_refused(self):
        self.declare(self.plain, "print('{\"valid\": false}')\n")
        self.known(self.plain, ("good.txt", self.GOOD, 7), ("bad.txt", self.BAD, None))
        self.refused(self.plain, "cases/good.txt", "must score 7", "not valid")

    def test_a_scorer_that_is_off_by_one_is_refused(self):
        self.declare(self.plain)
        self.known(self.plain, ("good.txt", self.GOOD, 8))
        self.refused(self.plain, "must score 8", "gave it 7")

    def test_a_score_with_decimals_matches_but_a_large_whole_number_must_be_exact(self):
        self.declare(self.plain, DIGITS, valid=None, pin=None)
        self.known(self.plain, ("third.txt", "0.30000000000000004", 0.3))
        self.tried(self.plain, "1.5\n")
        self.known(self.plain, ("large.txt", "9007199254740", 9007199254741))
        self.refused(self.plain, "must score 9007199254741")

    def test_running_out_of_time_is_not_a_refusal(self):
        self.declare(self.plain, timeout=1)
        self.known(self.plain, ("hang.txt", "n 4\nhang\n", None))
        self.refused(self.plain, "cases/hang.txt", "stopped after 1 seconds")

    def test_the_help_shows_a_line_of_the_file(self):
        shown = subprocess.run([sys.executable, SCRIPT, "--help"], capture_output=True, text=True).stdout
        self.assertIn('{"file": "cases/good.txt", "score": 164}', shown)

    def test_an_empty_folder_as_a_case_is_named(self):
        self.declare(self.plain, "print(7)\n", valid=None, pin=None, score=None, candidate="folder")
        os.makedirs(os.path.join(self.plain, "cases/empty"))
        self.write(self.plain, "cases.jsonl", '{"file": "cases/empty", "score": 7}\n')
        entry = os.path.join(self.tmp, "entry")
        self.write(entry, "main.py", "1\n")
        out = self.record("try", self.plain, entry, expect=1)
        self.assertIn("cases.jsonl names cases/empty, which cannot be used", out.stderr)

    def test_writers_that_check_at_once_leave_one_line_for_each_case(self):
        self.declare(self.plain)
        self.known(self.plain, ("good.txt", self.GOOD, 7), ("bad.txt", self.BAD, None))
        for proc in [self.start(self.plain, "n 4\n%d nap\n" % n) for n in range(6)]:
            _out, err = proc.communicate(timeout=60)
            self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(sorted(self.kinds(self.plain)), ["case"] * 2 + ["try"] * 6)

    def test_a_scorer_that_was_killed_did_not_refuse(self):
        self.declare(self.plain, "import json, os, sys\nif 'big' in open(sys.argv[1]).read():\n    os.kill(os.getpid(), 9)\n"
                                 "print(json.dumps({'score': 7}))\n", valid=None, pin=None)
        self.known(self.plain, ("big.txt", "big\n", None))
        self.refused(self.plain, "cases/big.txt", "got no answer")

    def test_two_lines_that_disagree_are_named(self):
        self.declare(self.plain)
        self.known(self.plain, ("good.txt", self.GOOD, 7), ("good.txt", self.GOOD, 7), ("good.txt", self.GOOD, 9))
        self.refused(self.plain, "line 3", "line 1", "delete the wrong one")

    def test_a_copy_of_this_script_from_before_there_were_cases_is_renewed_once_there_are(self):
        self.declare(self.plain)
        with open(SCRIPT, encoding="utf-8") as handle:
            now = handle.read()
        old = now.replace("cases.jsonl", "gone.jsonl")
        self.write(self.plain, "record.py", old)
        self.tried(self.plain, "n 4\n1\n")
        self.assertEqual(self.read(self.plain, "record.py"), old)
        self.known(self.plain, ("good.txt", self.GOOD, 7))
        self.tried(self.plain, "n 4\n2\n")
        self.assertEqual(self.read(self.plain, "record.py"), now)
        self.write(self.plain, "record.py", "# the campaign's own\n")
        self.tried(self.plain, "n 4\n3\n")
        self.assertEqual(self.read(self.plain, "record.py"), "# the campaign's own\n")

    def test_a_record_opened_before_there_were_cases_still_shares_them(self):
        self.open_a()
        self.declare(self.a)
        self.write(self.a, ".gitignore", "*.jsonl\n!/tries.jsonl")
        self.write(self.a, ".gitattributes", "/tries.jsonl merge=union\n")
        self.record("sync", self.a, "-m", "as it was")
        self.assertNotIn("cases", self.read(self.a, ".gitignore") + self.read(self.a, ".gitattributes"))
        self.known(self.a, ("good.txt", self.GOOD, 7))
        for _again in range(2):
            self.record("sync", self.a, "-m", "a case")
        self.assertEqual(self.read(self.a, ".gitignore"), "*.jsonl\n!/tries.jsonl\n!/cases.jsonl\n")
        self.assertEqual(self.read(self.a, ".gitattributes"), "/tries.jsonl merge=union\n/cases.jsonl merge=union\n")
        tracked = subprocess.run(["git", "-C", self.a, "ls-files", "cases.jsonl"], capture_output=True, text=True)
        self.assertEqual(tracked.stdout, "cases.jsonl\n")

    def test_a_case_added_later_is_checked_and_leaves_the_scorer_the_same_one(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1\n")
        self.known(self.plain, ("good.txt", self.GOOD, 7))
        self.tried(self.plain, "n 4\n2\n")
        self.assertEqual(self.kinds(self.plain), ["try", "case", "try"])
        self.assertEqual(len({row["scorer"] for row in self.rows(self.plain)}), 1)
        self.known(self.plain, ("good.txt", self.GOOD, 7), ("fooled.txt", "n 4\n5\n", None))
        self.refused(self.plain, "cases/fooled.txt")
        self.assertIn("NOT shown right on 1 of its 2 known answers", self.record("tries", self.plain).stdout)

    def test_a_changed_scorer_or_another_machine_is_checked_again(self):
        self.declare(self.plain)
        self.known(self.plain, ("good.txt", self.GOOD, 7))
        self.tried(self.plain, "n 4\n1\n")
        self.declare(self.plain, SCORER + "\n")
        self.tried(self.plain, "n 4\n1\n")
        self.assertEqual(self.kinds(self.plain), ["case", "try", "case", "try"])
        rows = self.rows(self.plain)
        self.write(self.plain, "tries.jsonl", "".join(json.dumps({**row, "host": "elsewhere"}) + "\n" for row in rows))
        self.tried(self.plain, "n 4\n2\n")
        self.assertEqual(self.kinds(self.plain)[4:], ["case", "try"])

    def test_a_case_is_for_every_scorer_unless_it_names_one(self):
        spec = self.declare(self.plain)
        os.chmod(os.path.join(self.plain, "frozen/scorer.json"), 0o644)
        self.write(self.plain, "frozen/scorer.json", json.dumps({"a": spec, "b": {**spec, "better": "lower"}}))
        self.known(self.plain, ("good.txt", self.GOOD, 7), ("only-b.txt", "n 4\n5\n", 6, {"scorer": "b"}))
        self.tried(self.plain, "n 4\n1\n", "--scorer", "a")
        out = self.tried(self.plain, "n 4\n1\n", "--scorer", "b", expect=1)
        self.assertIn("cases/only-b.txt", out.stderr)

    def test_a_case_that_could_never_run_is_an_error_and_not_skipped(self):
        self.declare(self.plain)
        self.write(self.plain, "cases/good.txt", self.GOOD)
        for line, word in (("{not json", "line 2"), ('{"file": "cases/good.txt"}', "score"), ('["x"]', "line 2"),
                           ('{"file": "cases/good.txt", "score": "high"}', "score"),
                           ('{"file": "cases/good.txt", "score": true}', "score"),
                           ('{"file": "cases/gone.txt", "score": 7}', "cases/gone.txt"),
                           ('{"file": "../outside.txt", "score": 7}', "outside.txt"),
                           ('{"file": "cases", "score": 7}', "takes a file"),
                           ('{"file": "cases/good.txt", "score": 7, "scorer": "mian"}', "mian")):
            with self.subTest(line=line):
                self.write(self.plain, "cases.jsonl", '{"file": "cases/good.txt", "score": 7}\n' + line + "\n")
                self.refused(self.plain, word)
        self.known(self.plain, ("good.txt", self.GOOD, 7))
        self.tried(self.plain, "n 4\n1\n")
        os.unlink(os.path.join(self.plain, "cases/good.txt"))
        self.assertIn("cannot be used", self.record("tries", self.plain).stdout)

    def test_a_folder_case_is_scored_on_a_copy(self):
        self.declare(self.plain, WRITES_INTO_CANDIDATE, valid=None, pin=None, candidate="folder")
        self.write(self.plain, "cases/two/a", "1\n")
        self.write(self.plain, "cases/two/b", "2\n")
        self.write(self.plain, "cases.jsonl", '{"file": "cases/two", "score": 3}\n')
        self.write(self.tmp, "made/a", "5\n")
        self.record("try", self.plain, os.path.join(self.tmp, "made"))
        self.assertEqual(sorted(os.listdir(os.path.join(self.plain, "cases/two"))), ["a", "b"])
        self.assertEqual(self.kinds(self.plain), ["case", "try"])

    def test_a_record_without_cases_works_as_before_and_says_so_where_its_scores_are_read(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n1\n")
        self.assertEqual(self.kinds(self.plain), ["try"])
        self.assertIn("never checked on a known answer", self.record("tries", self.plain).stdout)

    def test_sync_names_the_scorers_in_use_that_no_known_answer_checks(self):
        self.open_a()
        root = self.a
        self.declare(root)
        self.assertNotIn("cases.jsonl", self.record("sync", root, "-m", "scorer").stdout)
        self.tried(root, "n 4\n1\n")
        self.assertIn("cases.jsonl", self.record("sync", root, "-m", "a try").stdout)
        self.known(root, ("good.txt", self.GOOD, 7))
        self.assertIn("must be refused", self.record("sync", root, "-m", "one kind").stdout)
        self.known(root, ("good.txt", self.GOOD, 7), ("bad.txt", self.BAD, None))
        self.assertNotIn("must be refused", self.record("sync", root, "-m", "both kinds").stdout)
        self.write(root, "cases.jsonl", "{broken\n")
        self.assertIn("cases.jsonl", self.record("sync", root, "-m", "broken").stdout)


class OtherScorers(TriesCase):
    def test_a_scorer_that_prints_a_bare_number(self):
        self.declare(self.plain, source="import sys\nprint('checking')\nprint(len(open(sys.argv[1]).read()))\n",
                     read="number", score=None, valid=None, pin=None, better="lower")
        self.tried(self.plain, "abcde")
        self.tried(self.plain, "abc")
        (group,) = self.ranked(self.plain)["scorers"]
        self.assertEqual([row["score"] for row in group["ranked"]], [3, 5])  # lower is better

    def test_a_scorer_whose_number_sits_in_text(self):
        self.declare(self.plain, source="import sys\nprint('ratio = 0.25 (warm-up)')\nprint('final ratio = 1.75, 6/6')\n",
                     read="regex", score=r"ratio = ([0-9.]+)", valid=None, pin=None)
        self.tried(self.plain, "anything")
        self.assertEqual(self.rows(self.plain)[0]["score"], 1.75)

    def test_a_long_decimal_keeps_every_digit_and_ranks_by_them(self):
        """A float holds about 17 digits; some boards are decided past that."""
        self.declare(self.plain, source="import json, sys\nprint(json.dumps({'score': open(sys.argv[1]).read().strip()}))\n",
                     valid=None, pin=None, better="lower")
        worse, better = "0.12345678901234567000000000000009", "0.12345678901234567000000000000001"
        self.tried(self.plain, worse)
        self.tried(self.plain, better)
        rows = self.rows(self.plain)
        self.assertEqual([row["score_text"] for row in rows], [worse, better])
        self.assertEqual(rows[0]["score"], rows[1]["score"])  # as floats they are the same number
        (group,) = self.ranked(self.plain)["scorers"]
        self.assertEqual([row["score_text"] for row in group["ranked"]], [better, worse])

    def test_long_decimals_rank_by_every_digit_when_higher_is_better(self):
        """The negative of a decimal is rounded to 28 digits, so best first cannot be a sort on the negative."""
        self.declare(self.plain, source=DIGITS, valid=None, pin=None, better="higher")
        worse, better = "0.70000000000000000000000000000002", "0.70000000000000000000000000000008"
        self.tried(self.plain, worse)
        self.tried(self.plain, better)
        self.tried(self.plain, worse + "0")  # the same number as the first: among equals, the one recorded first
        (group,) = self.ranked(self.plain)["scorers"]
        self.assertEqual([row["score_text"] for row in group["ranked"]], [better, worse, worse + "0"])

    def test_a_scorer_that_writes_into_a_folder_candidate_leaves_the_kept_copy_as_submitted(self):
        """A scorer that builds or imports inside its candidate writes files there, and the kept copy is named by content."""
        self.env["TMPDIR"] = self.tmp
        spec = self.declare(self.plain, source=WRITES_INTO_CANDIDATE, candidate="folder", valid=None, pin=None)
        self.write(self.plain, "frozen/scorer.json", json.dumps({"one": spec, "two": dict(spec, better="lower")}))
        folder = os.path.join(self.tmp, "cand")
        self.write(folder, "a.txt", "4\n")
        for scorer in ("one", "two"):  # the second run met the first one's leavings and was refused
            self.assertIn(": score 4", self.record("try", self.plain, folder, "--scorer", scorer).stdout)
        one, two = self.rows(self.plain)
        self.assertEqual((one["id"], one["file"]), (two["id"], two["file"]))
        self.assertEqual(os.listdir(os.path.join(self.plain, one["file"])), ["a.txt"])
        self.assertEqual([name for name in os.listdir(self.tmp) if name.startswith("record-score-")], [])

    def test_a_folder_candidate_is_named_by_its_content_not_by_how_it_was_made(self):
        self.declare(self.plain, source=FOLDER_SCORER, candidate="folder", valid=None, pin=None)
        one, two = os.path.join(self.tmp, "one"), os.path.join(self.tmp, "two")
        for folder, order in ((one, ("a.txt", "sub/b.txt")), (two, ("sub/b.txt", "a.txt"))):
            for rel in order:
                self.write(folder, rel, "4\n" if rel == "a.txt" else "6\n")
        self.record("try", self.plain, one)
        self.assertIn("was already recorded", self.record("try", self.plain, two).stdout)
        (row,) = self.rows(self.plain)
        self.assertEqual(row["score"], 10)
        self.assertEqual(self.read(self.plain, row["file"] + "/sub/b.txt"), "6\n")
        self.write(two, "sub/b.txt", "7\n")
        self.record("try", self.plain, two)
        self.assertEqual([row["score"] for row in self.rows(self.plain)], [10, 11])
        self.assertIn("takes a folder", self.record("try", self.plain, self.cand("4"), expect=1).stderr)


class Ranking(TriesCase):
    def test_tries_ranks_best_first_and_counts_what_it_leaves_out(self):
        self.declare(self.plain)
        self.write(self.plain, "tries.jsonl", "\n".join([
            '{"round": 3, "line": "by-hand", "best_score": 999}',
            '{"score": 12345}',
            'not json at all',
            '{"kind": "try", "score": 777}',  # says try, but carries no id or scorer: not this command's line
        ]) + "\n")
        for body, line in (("n 4\n5\n", "a"), ("n 4\n9\n", "b"), ("n 4\n7\n", "a"), ("n 4\nbad\n", "b"), ("n 4\n9 0\n", "c")):
            self.tried(self.plain, body, "--line", line)
        self.record("try", self.plain, "--none", "--note", "nothing")
        found = self.ranked(self.plain)
        (group,) = found["scorers"]
        self.assertEqual([(row["score"], row["line"]) for row in group["ranked"]], [(9, "b"), (9, "c"), (7, "a"), (5, "a")])
        self.assertEqual((found["not_valid"], found["empty"], found["other_lines"]), (1, 1, 3))
        only_a = self.ranked(self.plain, "--line", "a")["scorers"][0]["ranked"]
        self.assertEqual([row["score"] for row in only_a], [7, 5])
        shown = self.record("tries", self.plain, "--top", "2").stdout
        self.assertIn("higher is better: 4 valid tries", shown)
        self.assertIn("best of each line:", shown)
        self.assertIn("not ranked: 1 tries with no valid score, 1 runs that produced no candidate, 3 lines", shown)
        self.assertEqual(shown.count("tries/"), 3 + 2)  # three lines' bests, then the top two

    def test_a_score_is_not_hidden_by_another_machines_failed_run_of_the_same_try(self):
        """Two clones tried one candidate; one scorer ran out of time. The merge may put that line first."""
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n6\n", "--line", "a")
        body = "n 4\n1 2\n"
        self.tried(self.plain, body, "--line", "a")
        first, scored = self.rows(self.plain)
        failed = dict(scored, score=None, valid=False, host="slow", reason="the scorer was stopped after 1 seconds")
        self.write(self.plain, "tries.jsonl", "".join(json.dumps(row) + "\n" for row in (first, failed, scored)))
        found = self.ranked(self.plain)
        (group,) = found["scorers"]
        self.assertEqual([(row["score"], row["host"]) for row in group["ranked"]], [(6, first["host"]), (3, scored["host"])])
        self.assertEqual(found["not_valid"], 0)
        again = self.tried(self.plain, body).stdout
        self.assertIn("was already recorded: score 3", again)
        self.assertEqual(len(self.rows(self.plain)), 3)

    def test_a_line_that_says_it_is_a_try_but_is_not_a_whole_one_is_counted_and_left_out(self):
        """The log is merged across machines, so a damaged or hand-written line can hold anything."""
        self.declare(self.plain)
        body = "n 4\n5\n"
        self.tried(self.plain, body, "--line", "a")
        (row,) = self.rows(self.plain)
        no_file = {key: value for key, value in row.items() if key != "file"}
        odd = [dict(row, line=name) for name in (["a", "b"], {"a": 1}, [], {}, 0, False)]
        odd += [no_file, dict(row, file=["x"]), dict(row, file=None)]
        lines = [json.dumps(dict(line, score=99)) for line in odd]
        lines += ["[" * 200000, json.dumps(dict(row, id="0" * 12, score="1e999999999", score_text=None))]
        self.write(self.plain, "tries.jsonl", "".join(line + "\n" for line in lines))
        shown = self.record("tries", self.plain).stdout
        self.assertIn("no ranked tries", shown)
        self.assertIn("9 lines `try` did not write", shown)
        self.assertIn(": score 5 ", self.tried(self.plain, body).stdout)  # the candidate they name is still open
        (group,) = self.ranked(self.plain)["scorers"]
        self.assertEqual([row["score"] for row in group["ranked"]], [5])

    def test_a_line_name_that_cannot_be_printed_does_not_stop_the_listing(self):
        self.declare(self.plain)
        for body in ("n 4\n5\n", "n 4\n9\n"):
            self.tried(self.plain, body, "--line", "a")
        first, second = self.rows(self.plain)
        second["line"] = "\ud800"  # half of a pair: JSON can hold it and no terminal can be sent it
        self.write(self.plain, "tries.jsonl", json.dumps(second) + "\n" + json.dumps(first) + "\n")
        shown = self.record("tries", self.plain).stdout
        self.assertIn("line \\ud800", shown)
        self.assertIn(first["file"], shown)

    def test_a_line_with_no_line_name_still_ranks(self):
        self.declare(self.plain)
        self.tried(self.plain, "n 4\n5\n")
        (row,) = self.rows(self.plain)
        del row["line"]
        self.write(self.plain, "tries.jsonl", json.dumps(row) + "\n")
        self.assertIn("line ?", self.record("tries", self.plain).stdout)

    def test_a_negative_top_is_refused(self):
        self.declare(self.plain)
        for body in ("n 4\n5\n", "n 4\n9\n"):
            self.tried(self.plain, body, "--line", "a")
        for given in ("-1", "x"):
            refused = self.record("tries", self.plain, "--top", given, expect=2)
            self.assertIn("--top", refused.stderr)
            self.assertEqual(refused.stdout, "")
        self.assertIn("top 0:", self.record("tries", self.plain, "--top", "0").stdout)

    def test_a_record_with_no_tries_says_so(self):
        self.assertIn("no ranked tries", self.record("tries", self.plain).stdout)


class ManyWriters(TriesCase):
    def test_worker_can_reuse_its_path_after_identification(self):
        self.declare(self.plain)
        record = load_module()
        body = "n 4\n17\n"
        candidate = self.cand(body)
        lookup = record.recorded

        def edit_after_hash(rows, try_id, scorer):
            self.write(self.tmp, candidate, "n 4\n99\n")
            return lookup(rows, try_id, scorer)

        with mock.patch.object(record, "recorded", edit_after_hash):
            row, added = record.submit(self.plain, candidate)
        self.assertTrue(added)
        self.assertEqual((row["id"], row["score"]), (hashlib.sha256(body.encode()).hexdigest()[:12], 17))
        self.assertEqual(self.read(self.plain, row["file"]), body)
        self.assertIn("score 99", self.record("try", self.plain, candidate).stdout)

    def test_concurrent_winner_is_never_replaced_even_when_it_is_wrong(self):
        self.declare(self.plain)
        record = load_module()
        link = os.link
        for wrong in (False, True):
            body = f"n 4\n{11 + wrong}\n"
            candidate = self.cand(body)
            winner = self.cand("n 4\n22\n" if wrong else body)
            kept = os.path.join(self.plain, "tries/main", hashlib.sha256(body.encode()).hexdigest()[:12] + ".txt")

            def race(*args, winner=winner, kept=kept, **kwargs):
                link(winner, kept)  # put a real file there immediately before publication
                return link(*args, **kwargs)

            with mock.patch.object(os, "link", race):
                if wrong:
                    with self.assertRaisesRegex(record.RecordError, "no longer holds"):
                        record.submit(self.plain, candidate)
                else:
                    row, _ = record.submit(self.plain, candidate)
                    self.assertEqual(row["score"], 11)
            self.assertTrue(os.path.samefile(kept, winner))
        self.assertEqual(len(self.rows(self.plain)), 1)

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_a_second_scorer_needs_no_write_beside_a_kept_copy(self):
        self.declare(self.plain)
        body = "n 4\n12\n"
        self.tried(self.plain, body)
        self.declare(self.plain, source=SCORER + "\n# new scorer\n")
        folder = os.path.join(self.plain, "tries/main")
        os.chmod(folder, 0o555)
        self.addCleanup(os.chmod, folder, 0o755)
        row, added = load_module().submit(self.plain, self.cand(body))
        self.assertEqual((added, row["score"]), (True, 12))

    def test_file_replaced_during_capture_is_captured_whole(self):
        record = load_module()
        for linked in (False, True):  # repointing a link changes nothing about the file already open
            candidate = self.cand("a" * (2 << 20))
            if linked:
                os.symlink(candidate, candidate + ".link")
                candidate += ".link"

            class ReplaceOnce(io.BytesIO):
                replaced = False

                def write(self, block, candidate=candidate):
                    if not self.replaced:
                        self.replaced = True
                        with open(candidate + ".new", "wb") as new:
                            new.write(b"b" * 7)
                        os.replace(candidate + ".new", candidate)
                    return super().write(block)

            snapshot = ReplaceOnce()
            try_id, _bits = record.snapshot_file(candidate, snapshot)
            self.assertEqual(snapshot.getvalue(), b"b" * 7)
            self.assertEqual(try_id, hashlib.sha256(b"b" * 7).hexdigest()[:12])

    def test_in_place_edit_restoring_mtime_during_capture_is_refused(self):
        record = load_module()
        candidate = self.cand("a" * (2 << 20))
        before = os.stat(candidate)

        class EditOnce(io.BytesIO):
            def write(self, block):
                if not self.tell():
                    time.sleep(0.02)  # let the filesystem clock advance
                    with open(candidate, "wb") as changed:
                        changed.write(b"b" * before.st_size)
                    os.utime(candidate, ns=(before.st_atime_ns, before.st_mtime_ns))
                return super().write(block)

        with self.assertRaisesRegex(record.RecordError, "changed while being copied"):
            record.snapshot_file(candidate, EditOnce())

    def test_volume_without_hard_links_keeps_the_file_and_no_scratch(self):
        self.declare(self.plain)
        self.sh("git", "init", "-q", cwd=self.plain)
        record = load_module()
        unsupported = (errno.ENOTSUP, errno.EOPNOTSUPP, errno.EPERM, errno.ENOSYS, errno.EACCES)
        for score, code in enumerate(unsupported, 1):
            def no_links(source, _kept, code=code):
                scratch = os.path.relpath(source, self.plain)
                self.assertTrue(os.path.isfile(source))
                stage, off, _unreadable = record.classify(self.plain)
                self.assertNotIn(scratch, stage + [path for _reason, path in off])
                raise OSError(code, "no hard links")

            with mock.patch.object(os, "link", no_links):
                row, _ = record.submit(self.plain, self.cand(f"n 4\n{score}\n"))
            self.assertEqual(row["score"], score)
            self.assertEqual(self.read(self.plain, row["file"]), f"n 4\n{score}\n")
        names = os.listdir(os.path.join(self.plain, "tries/main"))
        self.assertEqual(sorted(names), sorted(row["id"] + ".txt" for row in self.rows(self.plain)))

    def test_rename_that_fails_after_another_writer_published_is_not_an_error(self):
        self.declare(self.plain)
        record = load_module()

        def no_links(_source, _kept):
            raise OSError(errno.ENOTSUP, "no hard links")

        def busy(source, kept):
            shutil.copyfile(source, kept)
            raise OSError(errno.EACCES, "target busy")

        with mock.patch.object(os, "link", no_links), mock.patch.object(os, "rename", busy):
            row, _ = record.submit(self.plain, self.cand("n 4\n7\n"))
        self.assertEqual(row["score"], 7)
        self.assertEqual(os.listdir(os.path.join(self.plain, "tries/main")), [row["id"] + ".txt"])

    def test_scratch_copy_an_older_version_committed_can_still_be_removed(self):
        self.sh("git", "init", "-q", cwd=self.plain)
        leftover = "tries/main/aaaaaaaaaaaa.txt.part-4242-deadbeef"
        self.write(self.plain, leftover, "half")
        record = load_module()
        self.assertNotIn(leftover, record.classify(self.plain)[0])
        self.sh("git", "add", "-f", leftover, cwd=self.plain)
        os.unlink(os.path.join(self.plain, leftover))
        self.assertIn(leftover, record.classify(self.plain)[0])

    def test_changed_kept_copy_is_refused_and_left_alone(self):
        self.declare(self.plain)
        candidate = self.cand("n 4\n7\n")
        record = load_module()
        row, _ = record.submit(self.plain, candidate)
        self.write(self.plain, row["file"], "n 4\n22\n")
        self.declare(self.plain, source=SCORER + "\n# new scorer\n")
        with self.assertRaisesRegex(record.RecordError, "no longer holds"):
            record.submit(self.plain, candidate)
        self.assertEqual(self.read(self.plain, row["file"]), "n 4\n22\n")

    def test_48_writers_at_once_leave_48_whole_lines(self):
        self.declare(self.plain)
        procs = [self.start(self.plain, "n 4\n%d 1000\n" % i, "--worker", "w%d" % i) for i in range(48)]
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
        rows = self.rows(self.plain)
        self.assertEqual(len(rows), 48)
        self.assertEqual(len({row["id"] for row in rows}), 48)
        self.assertEqual(sorted(row["score"] for row in rows), [1000 + i for i in range(48)])
        for row in rows:  # each stored score is what the scorer says about the kept copy
            self.assertEqual(sum(int(w) for w in self.read(self.plain, row["file"]).split("\n")[1].split()), row["score"])

    def test_the_same_candidate_from_many_writers_at_once_is_one_line(self):
        """Scoring runs outside the lock, so every writer scores; only the first to finish writes."""
        self.declare(self.plain)
        body = "n 4\nnap 5\n"
        path = self.cand(body)
        procs = [subprocess.Popen([sys.executable, "-I", SCRIPT, "try", self.plain, path], env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(8)]
        outs = []
        for proc in procs:
            out, err = proc.communicate(timeout=120)
            self.assertEqual(proc.returncode, 0, err)
            outs.append(out)
        self.assertEqual(len(self.rows(self.plain)), 1)
        self.assertEqual(sum("was already recorded" in out for out in outs), 7)
        self.assertEqual(os.listdir(os.path.join(self.plain, "tries/main")), [self.rows(self.plain)[0]["id"] + ".txt"])

    def test_a_slow_scorer_holds_up_no_other_writer(self):
        self.declare(self.plain)
        slow = self.start(self.plain, "n 4\nslow 1\n")
        time.sleep(0.5)
        started = time.monotonic()
        self.tried(self.plain, "n 4\n2\n")
        self.assertLess(time.monotonic() - started, 3)
        self.assertIsNone(slow.poll(), "the slow scorer should still be running")
        slow.communicate(timeout=60)
        self.assertEqual([row["score"] for row in self.rows(self.plain)], [2, 1])


class TwoMachines(TriesCase):
    def test_open_gives_a_record_its_own_try_command(self):
        self.seed(self.a)
        self.declare(self.a)
        self.record("open", self.a, "--repo", self.repo)
        own = os.path.join(self.a, "record.py")
        self.record("try", self.a, self.cand("n 4\n8\n"), script=own)
        self.assertIn("8", self.record("tries", self.a, script=own).stdout)

    def test_two_clones_that_tried_apart_merge_without_conflict(self):
        self.seed(self.a)
        self.declare(self.a)
        self.record("open", self.a, "--repo", self.repo)
        self.record("sync", self.a, "-m", "scorer declared")
        self.join_b()
        shared = "n 4\n10 10\n"
        for body in ("n 4\n1\n", shared, "n 4\n3\n"):
            self.tried(self.a, body, "--line", "a-line")
        for body in ("n 4\n2\n", shared, "n 4\n4\n"):
            self.tried(self.b, body, "--line", "b-line")
        self.record("sync", self.a, "-m", "a tried")
        self.record("sync", self.b, "-m", "b tried")
        self.record("sync", self.a, "-m", "a again")

        def marks(root):
            return sorted({(row["id"], row["scorer"]) for row in self.rows(root) if row.get("kind") == "try"})

        self.assertEqual(marks(self.a), marks(self.b))
        self.assertEqual(len(marks(self.a)), 5)
        self.assertEqual(self.read(self.a, "tries.jsonl"), self.read(self.b, "tries.jsonl"))
        for root in (self.a, self.b):
            (group,) = self.ranked(root)["scorers"]
            self.assertEqual([row["score"] for row in group["ranked"]], [20, 4, 3, 2, 1])  # the shared try counts once
            for row in group["ranked"]:
                self.assertTrue(os.path.exists(os.path.join(root, row["file"])), row["file"])
        files = self.remote_files()
        self.assertTrue(all(row["file"] in files for row in self.rows(self.a) if row.get("kind") == "try"))

    def test_a_kept_copy_the_record_ignores_is_called_out(self):
        self.seed(self.a)
        self.declare(self.a)
        self.record("open", self.a, "--repo", self.repo)
        proc = self.tried(self.a, "n 4\n6\n", "--line", "build")
        self.assertIn("matches the record's ignore rules", proc.stderr)
        self.assertEqual(self.rows(self.a)[0]["score"], 6)


if __name__ == "__main__":
    unittest.main()
