#!/usr/bin/env python3
"""End-to-end tests for record.py against a local bare remote.

Two checkouts of one campaign stand in for two machines. Every test runs the real
command line, with git's global and system config switched off.

  python3 -I -m unittest discover -s <this dir> -p test_record.py -v
"""
import hashlib
import http.server
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "record.py")
# The size limit under test: above the script's own size (a record carries a copy of the script, and
# the script grows), far below the real 50 MB.
CAP = os.path.getsize(SCRIPT) + 40000
# Assembled at run time so no file in this repo holds anything shaped like a credential.
FAKE_TOKEN = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def load_module():
    spec = importlib.util.spec_from_file_location("campaign_record", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RecordCase(unittest.TestCase):
    scanner = "builtin"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="record-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = dict(os.environ)
        self.env.update(
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            HOME=self.tmp,
            CAMPAIGN_RECORD_EMAIL="1+tester@users.noreply.github.com",
            CAMPAIGN_RECORD_NAME="tester",
            CAMPAIGN_RECORD_SCANNER=self.scanner,
            CAMPAIGN_RECORD_MAX_BYTES=str(CAP),
        )
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "CAMPAIGN_RECORD_MAX_COMMIT_BYTES"):
            self.env.pop(name, None)
        self.remote = os.path.join(self.tmp, "remote.git")
        self.repo = os.path.join(self.tmp, "repo")
        self.sh("git", "init", "-q", "--bare", self.remote)
        self.sh("git", "init", "-q", "-b", "main", self.repo)
        self.sh("git", "-C", self.repo, "remote", "add", "origin", self.remote)
        self.a = os.path.join(self.tmp, "repo__campaign_workspace", "x")
        self.b = os.path.join(self.tmp, "machine-b", "x")

    # helpers
    def sh(self, *argv, check=True, cwd=None):
        proc = subprocess.run(argv, cwd=cwd, env=self.env, capture_output=True, text=True)
        if check and proc.returncode != 0:
            self.fail("%s failed (%d):\n%s\n%s" % (" ".join(argv), proc.returncode, proc.stdout, proc.stderr))
        return proc

    def record(self, *argv, expect=0, script=SCRIPT, timeout=None):
        proc = subprocess.run([sys.executable, "-I", script, *argv], env=self.env, capture_output=True, text=True,
                              timeout=timeout)
        self.assertEqual(proc.returncode, expect, "record.py %s\nstdout:\n%s\nstderr:\n%s"
                         % (" ".join(argv), proc.stdout, proc.stderr))
        return proc

    def write(self, root, rel, body, mode="w"):
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, mode) as handle:
            handle.write(body)
        return full

    def read(self, root, rel):
        with open(os.path.join(root, rel)) as handle:
            return handle.read()

    def pack(self, rel, members, mode="w:gz"):
        """Write a tar archive at rel in checkout a holding {name: text}."""
        import tarfile
        full = os.path.join(self.a, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with tarfile.open(full, mode) as archive:
            for name, text in members.items():
                inner = self.write(self.tmp, "pack-src/" + name, text)
                archive.add(inner, arcname=name)
        return full

    def listing(self, root):
        return self.sh("git", "-C", root, "config", "campaign.listing").stdout.strip()

    def listed(self, root):
        """The checkout's pushed listing, as {path: [reason, bytes, sha256, path]}."""
        body = self.remote_text(self.listing(root))
        return {row[3]: row for row in (line.split("\t") for line in body.splitlines() if not line.startswith("#"))}

    def remote_has_branch(self, branch="campaign/x"):
        proc = self.sh("git", "--git-dir", self.remote, "rev-parse", "-q", "--verify", branch, check=False)
        return proc.returncode == 0

    def remote_files(self, branch="campaign/x"):
        return set(self.sh("git", "--git-dir", self.remote, "ls-tree", "-r", "--name-only", branch).stdout.split("\n")) - {""}

    def remote_text(self, rel, branch="campaign/x"):
        return self.sh("git", "--git-dir", self.remote, "show", "%s:%s" % (branch, rel)).stdout

    def remote_head(self, branch="campaign/x"):
        return self.sh("git", "--git-dir", self.remote, "rev-parse", branch).stdout.strip()

    def seed(self, root):
        self.write(root, "BOARD.md", "# x\ntarget: 10\n")
        self.write(root, "notes.md", "# notes\n")
        self.write(root, "tries.jsonl", "")
        self.write(root, "frozen/score.py", "print(1)\n")
        self.write(root, "tries/a/prog.c", "int main(void){return 0;}\n")

    def open_a(self):
        self.seed(self.a)
        self.record("open", self.a, "--repo", self.repo)
        self.record("sync", self.a, "-m", "round 1 picked")

    def join_b(self):
        self.record("open", self.b, "--repo", self.repo)


class OpenAndSync(RecordCase):
    def test_first_sync_pushes_small_files_and_lists_the_rest(self):
        self.seed(self.a)
        big = self.write(self.a, "frozen/bank.jsonl", "d" * (CAP + 1))
        self.write(self.a, "tries/a/prog", b"\x7fELF" + b"\0" * 60, mode="wb")
        self.write(self.a, "tries/a/prog.o", "o" * 10)
        self.write(self.a, ".venv/lib/x.py", "x = 1\n")
        self.write(self.a, "tries/a/best.npy", b"\x93NUMPY" + b"\0" * 40, mode="wb")
        os.symlink("/nonexistent/elsewhere", os.path.join(self.a, "tries/a/outside"))
        os.symlink("prog.c", os.path.join(self.a, "tries/a/latest"))
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a, "-m", "round 1 picked").stdout
        self.assertIn("campaign/x", out)
        self.assertIn("pushed (first push)", out)

        self.assertEqual(
            self.remote_files(),
            {".gitattributes", ".gitignore", "README.md", "record.py", "BOARD.md", "notes.md", "tries.jsonl",
             "frozen/score.py", "tries/a/prog.c", "tries/a/best.npy", "tries/a/latest", self.listing(self.a)},
        )
        self.assertIn("git clone --single-branch --branch campaign/x %s" % self.remote, self.remote_text("README.md"))
        with open(SCRIPT) as handle:
            self.assertEqual(self.remote_text("record.py"), handle.read())
        listed = self.listed(self.a)
        with open(big, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        self.assertEqual(listed["frozen/bank.jsonl"][:3], ["size", str(CAP + 1), digest])
        self.assertEqual(listed["tries/a/prog"][0], "build-output")
        self.assertEqual(listed["tries/a/outside"][0], "link")
        self.assertEqual(listed[".venv/"][0], "ignored")
        self.assertEqual(listed["tries/a/prog.o"][0], "ignored")

        log = self.sh("git", "--git-dir", self.remote, "log", "-1", "--format=%ae|%s", "campaign/x").stdout.strip()
        self.assertEqual(log, "1+tester@users.noreply.github.com|docs(campaign/x): round 1 picked")

    def test_sync_with_nothing_changed_makes_no_commit(self):
        self.open_a()
        before = self.remote_head()
        out = self.record("sync", self.a).stdout
        self.assertEqual(self.remote_head(), before)
        self.assertIn("0 files in this commit", out)

    def test_deleted_file_is_removed_from_the_record(self):
        self.open_a()
        os.remove(os.path.join(self.a, "tries/a/prog.c"))
        self.record("sync", self.a)
        self.assertNotIn("tries/a/prog.c", self.remote_files())

    def test_sync_before_open_says_what_to_run(self):
        self.seed(self.a)
        err = self.record("sync", self.a, expect=1).stderr
        self.assertIn("record.py open", err)

    def test_open_refuses_a_root_inside_a_checkout(self):
        inside = os.path.join(self.repo, "campaigns", "x")
        err = self.record("open", inside, "--repo", self.repo, expect=1).stderr
        self.assertIn("inside the checkout", err)
        self.assertFalse(os.path.exists(os.path.join(inside, ".git")))

    def test_local_only_record_commits_without_a_remote(self):
        root = os.path.join(self.tmp, "deliverables", "y")
        self.seed(root)
        self.record("open", root)
        out = self.record("sync", root).stdout
        self.assertIn("kept on this machine only", out)
        self.assertEqual(self.sh("git", "-C", root, "rev-list", "--count", "HEAD").stdout.strip(), "1")

    def sync_board(self, board):
        """What a sync prints after its first line, with this board in checkout a."""
        self.write(self.a, "BOARD.md", board)
        return self.record("sync", self.a).stdout.split("\n", 1)[1]

    def test_sync_names_the_board_lines_that_are_missing(self):
        self.open_a()
        out = self.sync_board("# x\ntarget: 10\n")
        self.assertIn("no `public:` line", out)
        self.assertIn("no `held:` line", out)
        self.write(self.a, "rivals.md", "leader: 900 core-hours, https://example.org/post\n")
        out = self.sync_board("# x\ntarget: 10\npublic: none\nheld: none\ntoday: 3 tries, 4 core-hours against 900\n")
        self.assertNotIn("line:", out)
        self.assertNotIn("today:", out)
        self.assertNotIn("held back", out)
        self.assertNotIn("no `public:` line", self.record("sync", self.a, "--plan").stdout)

    def test_held_stops_a_job_from_filing_what_the_board_rules_out(self):
        root = os.path.join(self.tmp, "plain")  # a plain folder will do
        os.makedirs(root)
        board = ('target: 10\nheld:   `weave2r`, `weave7gr`, pack.tar.gz: "each clip on its own" (staff, https://example.org/82)\n'
                 "  - 8.5, file seven, run-1\npublic: weave9r\n")
        self.assertIn("do not file", self.record("held", root, "weave2r.zip", expect=1).stderr)  # no board
        self.write(root, "BOARD.md", "target: 10\n")
        self.assertIn("no `held:` line", self.record("held", root, "weave2r.zip", expect=1).stderr)
        self.write(root, "BOARD.md", "held:\n")
        self.record("held", root, "weave2r.zip", expect=1)
        self.write(root, "BOARD.md", board)
        for name in ("weave2r.zip", "weave2r", "subs/WEAVE2R.zip", "out/weave2r/", "weave7gr.zip", "pack.tar.gz", "8.5", "run-1.bin"):
            self.assertIn("each clip on its own" if name[0] not in "8r" else "file seven",
                          self.record("held", root, name, expect=1).stdout, name)
        for name in ("weave7r.zip", "weave2.zip", "weave9r.zip", "8.zip", "5.zip", "run-12.bin", "run.bin", "1.bin", "a.b"):
            self.assertIn("not held", self.record("held", root, name).stdout, name)
        self.assertIn("weave7gr", self.record("held", root, "ok.zip", "weave7gr.zip", expect=1).stdout)
        self.record("held", root, "ok.zip", " ", expect=1)
        self.write(root, "BOARD.md", "held: none\n")
        self.record("held", root, "weave2r.zip")
        self.write(root, "BOARD.md", "held: none yet, but not weave2r\n")
        self.record("held", root, "weave2r.zip", expect=1)

    def test_held_reads_every_way_a_board_says_it(self):
        record = load_module()
        held = ("held: `weave6r`: rule,\n`weave2r`: rule", "held: `weave6r`: rule\n- `weave2r`: rule",
                "held:\n- `weave6r`\n  wrapped\n`weave2r`: too", "held: these two\n\n- `weave2r`",
                "held: `weave6r`\n\n  - `weave2r`", "held:\n- oracle: rule\n\n- `weave2r`", "held: none\n+ weave2r",
                "held: none\n\n## Held\n\n- weave2r", "held: none\n\nHeld back: weave2r", "held: none\nheld-back: weave2r",
                "held: none\n\nheld (operator, Jan 1): weave2r", "held: none\n\n| held | why |\n|---|---|\n| weave2r | rule |",
                "held: none\nnext: x\nheld: weave2r", "**Held:** weave2r", "held: x\r\n- weave2r\r\n",
                "held: everything until the operator answers", "held: all weave entries", "held:\n- anything with test averages",
                "held:\n- **All** weave files", "held:\n- `all weave files`", "held:\n  1. every file so far", "held (Jan 1): **all** of it",
                "held: none\n\n## Held\n\n- everything until the operator answers", "held: none\n\n| held | why |\n|---|---|\n| all | rule |",
                "held: none\n\n## Held\n\n### Oracle files\n\n- weave2r", "held: see below\n\n#### since Dec 31\n- weave2r",
                "held: `weave6r`: rule (staff,\nhttps://example.org/82), also `weave2r`", "held: `weave6r`: rule\nalso: weave2r",
                "held: see below\nbaseline: rule\nweave2r: rule",
                "held: none\n**weave2r**: rule", "held: none\n**weave2r: rule**", "held: none\n**Do not file: weave2r**",
                "held: none\n**Until Will answers: weave2r waits**", "held: none yet\n**January 4 start:** weave2r",
                "held: these\n**January files: weave2r**", "held: none\n**January 4 start:** x\nheld: weave2r",
                "held: none\n- **Since January 4:** weave2r")
        for board in held:
            self.assertTrue(record.holds_naming(board, ["weave2r.zip"]), board)
        for board in ("held: none\npublic: weave2r", "held: none\n**next:** file weave2r", "held: none\n**next**: file weave2r",
                      "held: none\n\n## Next\n- weave2r", "ours: weave2r\nheld: none\n", "| held-behind-rivals | x |\nweave2r\nheld: none",
                      "target: held by us with weave2r\nheld: none", "held: weave2r-b, 1weave2r, weave2r_old, small change",
                      "held: none\n- public: weave2r", "held: none\nround 29: weave2r", "held: none\nGap: weave2r is 0.1 behind",
                      "held: none. The short one counted.\n**January 4 start: `go.py` has waited since Dec 27** for weave2r",
                      "**held:** none\n\n**January 4 start:** weave2r\nall of it waits",
                      "held: weave6r, which like\nall files of its kind waits for the host"):
            self.assertFalse(record.holds_naming(board, ["weave2r.zip"]), board)
        for name, hold in (("sub.csv.zip", "sub"), ("sub.csv.gz", "sub.csv"), ("pack.tar.gz", "pack"), ("out/weave2r/.", "weave2r"),
                           ("my_entry.zip", "my\\_entry"), ("oracle.zip", "`weave6r`\noracle: rule"), ("a+b (2).zip", "a+b (2)")):
            self.assertTrue(record.holds_naming("held: %s\n" % hold, [name]), name)
        for name, hold in (("run.v2.zip", "run"), ("0.8087", "none (0 entries)"), ("weave2r-0.8087.bin", "weave2r")):
            self.assertFalse(record.holds_naming("held: %s\n" % hold, [name]), name)

    def test_sync_asks_for_the_leaders_hours_and_how_they_work(self):
        self.open_a()
        rest = "public: none\nheld: none\n"
        out = self.sync_board(rest)
        self.assertIn("search hours beside the leaders'", out)
        self.assertIn("no rivals.md", out)
        for today in ("3 tries, 40 core-hours of search", "12 tries against a target of 20", "none",
                      "3 tries against 20, 2 GPU-hours of search", "512 files, 512 against 512. 9 CPU-hours today",
                      "2 GPU-hours, 12 tries against 20", "4 core-hours. See rivals.md",
                      "9 CPU-hours today. 512 against 512"):
            self.assertIn("search hours beside", self.sync_board(rest + "today: %s\n" % today), today)
        self.write(self.a, "rivals.md", "x\n")
        for today in ("40 core-hours against 900", "12 GPU-hours, leaders' hours unknown (read their posts)", "6 h against 60 h",
                      "3 tries, 40 core-h against 900 core-h", "100 thread-hours by 09:00Z, against 42,600 CPU-days",
                      "leaders' hours do not apply", "40 core-hours over 3 machines against 900", "40 core-hours vs 900"):
            out = self.sync_board(rest + "today: %s\n" % today)
            self.assertNotIn("search hours beside", out, today)
            self.assertNotIn("rivals.md", out)

    def test_sync_asks_whether_our_search_repeats_a_rivals_gain(self):
        self.open_a()
        rest = "held: none\ntoday: 40 core-hours against 900\n"
        for public in ("0.4306 · solution 4157", "the table itself; every network is downloadable", "**9** by someone"):
            self.assertIn("no `known step:` line", self.sync_board(rest + "public: %s\n" % public), public)
        for public in ("none", "None published", "no build anyone can download", "n/a: no board to file on"):
            self.assertNotIn("known step", self.sync_board(rest + "public: %s\n" % public), public)
        self.assertNotIn("known step", self.sync_board(rest))  # the missing `public:` line is asked for first
        for step in ("known step: 3945 -> 4157, made in 4 minutes by tilt labels, not by single moves",
                     "**Known step:** none public", "known step: does not apply, every entry is a model run"):
            self.assertNotIn("no `known step:`", self.sync_board(rest + "public: 9 by someone\n" + step + "\n"), step)

    def test_sync_prints_back_a_hold_that_quotes_no_rule(self):
        self.open_a()
        rule = 'the rules say "you may not submit code from others" https://example.org/rules'
        out = self.sync_board(
            "public: 9 by someone\n"
            "**held:** 8.5, file seven, 0.2 ahead of the leader\n"
            "        two of our names on one board, since 2026-01-04\n"
            "gates: none\n"
            "- held: 9, the public merge, " + rule + "\n"
            "held: 8.7, needs a new account, asked the operator 2026-01-05\n")
        self.assertIn("link: 8.5, file seven, 0.2 ahead of the leader two of our names on one board", out)
        self.assertEqual(out.count("held back with no quoted rule"), 1)
        self.assertNotIn("public merge", out)
        self.assertNotIn("8.7", out)
        out = self.sync_board('public: none\nheld: 8.5, "two of our names on one board"\n')
        self.assertIn("link: 8.5", out)  # quotation marks without a source are not a rule

    def test_sync_judges_each_hold_on_its_own_words(self):
        self.open_a()
        rule = '"you may not submit code from others" https://example.org/rules'
        printed = ['8.1, the "seven" file waits out of "caution" https://example.org/r',
                   "none of our three better files is filed", "nothing blocks 8.2 but we are waiting",
                   "8.3, our own choice, unlike 9 where " + rule,
                   '8.4, "two of our names on one board", not yet put to the operator, since 2026-01-04',
                   "8.5 bullet, waiting", "8.6 bullet, waiting", "8.7 bullet, waiting",
                   "8.8 bullet, the last yes covered one entry; no new entry; told the operator 2026-01-04",
                   '8.9 bullet, "yes, send one last submission" operator, 2026-01-04',
                   "8.91 bullet, asked the operator 2026-01-04 whether to file"]
        kept = ["none", "Nothing.", "none (read 2026-01-04)", "none as of 2026-01-04", "9.1, " + rule,
                '9.2, "do not submit before Friday" operator, 2026-01-04', "9.3 bullet, " + rule, "9.4, no truthful wording for what it shows"]
        out = self.sync_board(
            "\ufeffpublic: none\n" + "".join("held: %s\n" % hold for hold in printed[:5] + kept[:6] + kept[7:])
            + "## held:\n  - %s\n  - %s\n\n" % (kept[6], printed[5])
            + "held:\n" + "".join("- %s\n" % hold for hold in printed[6:]) + "held:\n  none\n")
        for hold in printed:
            self.assertIn("link: " + hold, out)
        self.assertEqual(out.count("held back with no quoted rule"), len(printed), out)
        self.assertNotIn("no `public:` line", out)
        out = self.sync_board("public:\nheld:\n")
        self.assertIn("no `public:` line", out)
        self.assertIn("no `held:` line", out)

    def test_a_hold_rests_on_words_against_filing_or_on_the_operators_own_call(self):
        record = load_module()
        said = '8.1, "%s" operator, 2026-01-04'
        for words in ("do not file", "don't file", "don\u2019t send anything else until I've looked", "not yet",
                      "keep it to ourselves for now", "keep that one back", "leave it off the board", "hold it",
                      "sit on that for the last week", "hang on to that one", "save it for the final day",
                      "nah skip that submission", "never post that one", "wait for me", "yes, but not before Friday"):
            self.assertTrue(record.held_for_a_reason(said % words), words)
        for words in ("go ahead, no problem", "yes submit it before the deadline", "ok, file it, why not",
                      "file it after you check it", "don't wait, file it now", "stop asking and just submit",
                      "yes, send one last submission", "keep going and file each one"):
            self.assertFalse(record.held_for_a_reason(said % words), words)
        for why in ("needs a paid entry", "$25 entry fees", "needs new accounts", "staking required",
                    "must join a team", "possible discovery"):
            self.assertTrue(record.held_for_a_reason("8.1, %s, asked the operator 2026-01-04" % why), why)
            self.assertFalse(record.held_for_a_reason("8.1, %s, told the operator 2026-01-04" % why), why)
        self.assertFalse(record.held_for_a_reason("8.1, no new account needed, asked the operator 2026-01-04"))

    def test_a_hold_that_waits_on_the_hosts_is_told_to_look_for_the_answer(self):
        self.open_a()
        out = self.sync_board("public: none\nheld: 8.1, may we use the new scans? asked the host 2026-01-04\n")
        self.assertIn("look for their answer now", out)

    def test_list_names_the_campaigns_on_the_remote(self):
        self.assertIn("no campaigns", self.record("list", self.repo).stdout)
        self.open_a()
        self.assertEqual(self.record("list", self.repo).stdout.split("\t")[0], "x")

    def test_plan_shows_the_sync_and_sends_nothing(self):
        self.seed(self.a)
        self.write(self.a, "frozen/bank.jsonl", "d" * (CAP + 1))
        self.write(self.a, "tries/a/config.txt", "token = %s\n" % FAKE_TOKEN)
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a, "--plan").stdout
        self.assertIn("Nothing is committed or pushed", out)
        self.assertIn("would commit", out)
        self.assertIn("frozen/bank.jsonl", out)
        self.assertIn("held back, possible secret", out)
        self.assertNotIn(FAKE_TOKEN, out)
        self.assertFalse(self.remote_has_branch())
        self.assertEqual(self.sh("git", "-C", self.a, "diff", "--cached", "--name-only").stdout.strip(), "")
        self.assertNotEqual(self.sh("git", "-C", self.a, "rev-parse", "-q", "--verify", "HEAD", check=False).returncode, 0)
        self.record("sync", self.a)
        self.assertIn("BOARD.md", self.remote_files())

    def test_a_sync_over_the_ceiling_commits_nothing(self):
        self.open_a()
        before = self.remote_head()
        for index in range(4):
            self.write(self.a, "tries/a/dump%d.txt" % index, "x" * (CAP - 100))
        self.env["CAMPAIGN_RECORD_MAX_COMMIT_BYTES"] = str(3 * CAP)
        err = self.record("sync", self.a, expect=1).stderr
        self.assertIn("not committed", err)
        self.assertIn("tries/", err)
        self.assertEqual(self.remote_head(), before)
        self.assertEqual(self.sh("git", "-C", self.a, "diff", "--cached", "--name-only").stdout.strip(), "")
        self.assertEqual(self.sh("git", "-C", self.a, "rev-list", "--count", "HEAD").stdout.strip(), "1")
        self.write(self.a, ".gitignore", "dump*.txt\n", mode="a")
        self.record("sync", self.a)
        self.assertNotIn("tries/a/dump0.txt", self.remote_files())

    def test_open_carries_over_what_the_repo_keeps_out_of_git(self):
        self.write(self.repo, ".gitignore", "state/\n.arena-credentials\n")
        self.seed(self.a)
        self.write(self.a, "tries/a/state/session.json", "{}\n")
        self.write(self.a, "tries/a/.arena-credentials", "user\n")
        self.record("open", self.a, "--repo", self.repo)
        self.record("sync", self.a)
        files = self.remote_files()
        self.assertFalse([path for path in files if "state/" in path or "credentials" in path])
        self.assertEqual(self.listed(self.a)["tries/a/state/"][0], "ignored")

    def test_a_folder_with_its_own_git_is_named_as_not_recorded(self):
        self.seed(self.a)
        self.write(self.a, "tries/a/vendor/readme.txt", "theirs\n")
        self.sh("git", "init", "-q", os.path.join(self.a, "tries/a/vendor"))
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("not recorded, has its own git: tries/a/vendor/", out)
        self.assertNotIn("tries/a/vendor/readme.txt", self.remote_files())
        self.assertEqual(self.listed(self.a)["tries/a/vendor/"][0], "nested-checkout")

    def test_a_vanished_file_does_not_fail_the_add(self):
        self.open_a()
        self.write(self.a, "tries/a/kept.txt", "kept\n")
        module = load_module()
        saved = dict(os.environ)
        os.environ.update(self.env)
        try:
            skipped = module.add_paths(self.a, ["tries/a/gone.txt", "tries/a/kept.txt"])
        finally:
            os.environ.clear()
            os.environ.update(saved)
        self.assertEqual(skipped, [])
        staged = self.sh("git", "-C", self.a, "diff", "--cached", "--name-only").stdout.split()
        self.assertEqual(staged, ["tries/a/kept.txt"])


class SecondMachine(RecordCase):
    def test_join_clones_the_record_and_locks_the_scorer(self):
        self.open_a()
        out = self.record("open", self.b, "--repo", self.repo).stdout
        self.assertIn("joined campaign/x", out)
        self.assertEqual(self.read(self.b, "BOARD.md"), "# x\ntarget: 10\n")
        mode = stat.S_IMODE(os.stat(os.path.join(self.b, "frozen/score.py")).st_mode)
        self.assertEqual(mode & 0o222, 0)

    def test_a_plain_clone_works_with_the_records_own_script(self):
        """A platform without this skill has only git and python: the branch carries the rest."""
        self.open_a()
        folder = os.path.join(self.tmp, "other-platform", "anything")
        self.sh("git", "clone", "-q", "--single-branch", "--branch", "campaign/x", self.remote, folder)
        own = os.path.join(folder, "record.py")
        self.assertIn("is open", self.record("open", folder, script=own).stdout)
        mode = stat.S_IMODE(os.stat(os.path.join(folder, "frozen/score.py")).st_mode)
        self.assertEqual(mode & 0o222, 0)
        self.write(folder, "tries/c/run.txt", "c\n")
        self.write(folder, "notes.md", "c note\n", mode="a")
        self.assertIn("pushed", self.record("sync", folder, "-m", "line c", script=own).stdout)
        self.assertIn("tries/c/run.txt", self.remote_files())
        self.assertIn("c note", self.remote_text("notes.md"))
        log = self.sh("git", "--git-dir", self.remote, "log", "-1", "--format=%ae", "campaign/x").stdout.strip()
        self.assertEqual(log, "1+tester@users.noreply.github.com")

    def test_open_leaves_a_campaigns_own_files_alone(self):
        self.seed(self.a)
        self.write(self.a, "README.md", "mine\n")
        self.write(self.a, "record.py", "print('the campaign has its own record.py')\n")
        self.write(self.a, ".gitignore", "secret-plan.txt\n")
        self.record("open", self.a, "--repo", self.repo)
        self.assertEqual(self.read(self.a, "README.md"), "mine\n")
        self.assertIn("its own", self.read(self.a, "record.py"))
        self.assertEqual(self.read(self.a, ".gitignore"), "secret-plan.txt\n")

    def test_open_refuses_a_second_record_under_a_taken_name(self):
        self.open_a()
        other = os.path.join(self.tmp, "elsewhere", "x")
        self.write(other, "BOARD.md", "# a different x\n")
        err = self.record("open", other, "--repo", self.repo, expect=1).stderr
        self.assertIn("already exists", err)
        self.assertFalse(os.path.exists(os.path.join(other, ".git")))

    def test_two_writers_appending_lose_nothing(self):
        self.open_a()
        self.join_b()
        for index in range(3):
            self.write(self.a, "notes.md", "a note %d\n" % index, mode="a")
            self.write(self.a, "tries.jsonl", '{"line": "a", "n": %d}\n' % index, mode="a")
            self.write(self.a, "tries/a/run%d.txt" % index, "a\n")
            self.write(self.b, "notes.md", "b note %d\n" % index, mode="a")
            self.write(self.b, "tries.jsonl", '{"line": "b", "n": %d}\n' % index, mode="a")
            self.write(self.b, "tries/b/run%d.txt" % index, "b\n")
            self.write(self.b, "tries/b/data.bin", "z" * (CAP + 10 + index))
            self.record("sync", self.a)
            self.assertIn("merged what others pushed", self.record("sync", self.b).stdout)
        self.write(self.a, ".venv/lib/x.py", "x = 1\n")
        self.record("sync", self.a)
        self.record("sync", self.b)
        self.record("sync", self.a)

        expected_notes = {"a note %d" % i for i in range(3)} | {"b note %d" % i for i in range(3)}
        for where in (self.read(self.a, "notes.md"), self.read(self.b, "notes.md"), self.remote_text("notes.md")):
            lines = [line for line in where.splitlines() if line.endswith(tuple("012"))]
            self.assertEqual(sorted(lines), sorted(expected_notes))
        tries = self.remote_text("tries.jsonl").splitlines()
        self.assertEqual(len(tries), 6)
        self.assertEqual(len(set(tries)), 6)
        self.assertTrue(os.path.exists(os.path.join(self.a, "tries/b/run2.txt")))
        self.assertTrue(os.path.exists(os.path.join(self.b, "tries/a/run2.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.a, "tries/b/data.bin")))
        # each checkout lists what it keeps off git in a file of its own
        self.assertNotEqual(self.listing(self.a), self.listing(self.b))
        self.assertEqual(self.listed(self.a)[".venv/"][0], "ignored")
        self.assertEqual(self.listed(self.b)["tries/b/data.bin"][0], "size")
        # nothing is left uncommitted on the joiner except the one file kept off git for size
        self.assertEqual(self.sh("git", "-C", self.b, "status", "--porcelain").stdout.strip(), "?? tries/b/data.bin")

    def test_same_file_changed_twice_is_refused_and_nothing_is_lost(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "BOARD.md", "# x\ntarget: 10\nours: 4 (a)\n")
        self.write(self.b, "BOARD.md", "# x\ntarget: 10\nours: 5 (b)\n")
        self.write(self.b, "tries/b/run.txt", "b\n")
        self.record("sync", self.a)
        after_a = self.remote_head()
        err = self.record("sync", self.b, expect=2).stderr
        self.assertIn("BOARD.md", err)
        self.assertIn("not pushed", err)
        self.assertEqual(self.remote_head(), after_a)
        self.assertFalse(os.path.exists(os.path.join(self.b, ".git", "MERGE_HEAD")))
        self.assertEqual(self.read(self.b, "BOARD.md"), "# x\ntarget: 10\nours: 5 (b)\n")
        self.assertIn("ours: 5 (b)", self.sh("git", "-C", self.b, "show", "HEAD:BOARD.md").stdout)
        self.assertEqual(self.sh("git", "-C", self.b, "status", "--porcelain").stdout.strip(), "")

        # the board's one writer settles it, then the same command goes through
        self.sh("git", "-C", self.b, "merge", "origin/campaign/x", check=False)
        self.write(self.b, "BOARD.md", "# x\ntarget: 10\nours: 5 (b)\n")
        self.sh("git", "-C", self.b, "add", "BOARD.md")
        self.sh("git", "-C", self.b, "commit", "-q", "--no-edit")
        self.record("sync", self.b)
        self.assertEqual(self.remote_text("BOARD.md"), "# x\ntarget: 10\nours: 5 (b)\n")
        self.assertIn("tries/b/run.txt", self.remote_files())

    def test_sync_refuses_while_a_merge_is_half_done(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "BOARD.md", "a\n")
        self.write(self.b, "BOARD.md", "b\n")
        self.record("sync", self.a)
        self.record("sync", self.b, expect=2)
        self.sh("git", "-C", self.b, "merge", "origin/campaign/x", check=False)
        err = self.record("sync", self.b, expect=1).stderr
        self.assertIn("merge in progress", err)

    def test_a_large_uncommitted_file_survives_a_merge(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "tries/a/log.txt", "small\n")
        self.record("sync", self.a)
        grown = "g" * (CAP + 500)
        self.write(self.a, "tries/a/log.txt", grown)
        self.write(self.b, "tries/b/run.txt", "b\n")
        self.record("sync", self.b)
        out = self.record("sync", self.a).stdout
        self.assertIn("merged what others pushed", out)
        self.assertIn("grew past the size limit, the record keeps its older version: tries/a/log.txt", out)
        self.assertEqual(self.read(self.a, "tries/a/log.txt"), grown)
        self.assertEqual(self.remote_text("tries/a/log.txt"), "small\n")
        self.assertTrue(os.path.exists(os.path.join(self.a, "tries/b/run.txt")))
        self.assertEqual(self.listed(self.a)["tries/a/log.txt"][:2], ["size", str(CAP + 500)])

    def test_campaign_opened_separately_on_two_machines_is_refused(self):
        self.seed(self.a)
        self.record("open", self.a, "--repo", self.repo)
        other = os.path.join(self.tmp, "machine-c", "x")
        self.seed(other)
        self.write(other, "BOARD.md", "# x from c\n")
        self.record("open", other, "--repo", self.repo)
        self.record("sync", other)
        head = self.remote_head()
        err = self.record("sync", self.a, expect=2).stderr
        self.assertIn("not pushed", err)
        self.assertIn("opened separately", err)
        self.assertEqual(self.remote_head(), head)
        self.assertFalse(os.path.exists(os.path.join(self.a, ".git", "MERGE_HEAD")))
        self.assertEqual(self.sh("git", "-C", self.a, "rev-list", "--count", "HEAD").stdout.strip(), "1")
        self.assertEqual(self.read(self.a, "BOARD.md"), "# x\ntarget: 10\n")

    def test_push_that_loses_a_race_merges_and_pushes_again(self):
        self.open_a()
        self.join_b()
        self.write(self.b, "tries/b/run.txt", "b\n")
        marker = os.path.join(self.tmp, "raced")
        hook = os.path.join(self.a, ".git", "hooks", "pre-push")
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, "w") as handle:
            handle.write(
                "#!/bin/sh\n"
                "if [ ! -e '%s' ]; then\n"
                "  : > '%s'\n"
                "  unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE\n"
                "  '%s' -I '%s' sync '%s' >/dev/null 2>&1 || exit 1\n"
                "fi\n"
                "exit 0\n" % (marker, marker, sys.executable, SCRIPT, self.b)
            )
        os.chmod(hook, 0o755)
        self.write(self.a, "tries/a/run.txt", "a\n")
        out = self.record("sync", self.a).stdout
        self.assertTrue(os.path.exists(marker))
        self.assertIn("merged what others pushed", out)
        self.assertLessEqual({"tries/a/run.txt", "tries/b/run.txt"}, self.remote_files())

    def test_two_syncs_at_once_on_one_folder_both_finish(self):
        self.open_a()
        for index in range(20):
            self.write(self.a, "tries/a/f%d.txt" % index, "a\n")
        argv = [sys.executable, "-I", SCRIPT, "sync", self.a]
        procs = [subprocess.Popen(argv, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(3)]
        results = [proc.communicate() + (proc.returncode,) for proc in procs]
        self.assertEqual([code for _out, _err, code in results], [0, 0, 0], results)
        self.assertIn("tries/a/f19.txt", self.remote_files())
        self.assertEqual(self.sh("git", "-C", self.a, "status", "--porcelain").stdout.strip(), "")


class LocalFilesSurviveAMerge(RecordCase):
    def test_an_ignored_local_file_is_never_overwritten(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "tries/shared/x.dat", "theirs\n")
        self.record("sync", self.a)
        after_a = self.remote_head()
        self.write(self.b, ".gitignore", "*.dat\n", mode="a")
        self.write(self.b, "tries/shared/x.dat", "MINE\n")
        err = self.record("sync", self.b, expect=2).stderr
        self.assertIn("tries/shared/x.dat", err)
        self.assertIn("not in the record", err)
        self.assertEqual(self.read(self.b, "tries/shared/x.dat"), "MINE\n")
        self.assertEqual(self.remote_head(), after_a)
        os.rename(os.path.join(self.b, "tries/shared/x.dat"), os.path.join(self.b, "tries/shared/mine.dat"))
        self.record("sync", self.b)
        self.assertEqual(self.read(self.b, "tries/shared/x.dat"), "theirs\n")
        self.assertEqual(self.read(self.b, "tries/shared/mine.dat"), "MINE\n")

    def test_an_identical_local_file_does_not_block_the_merge(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "tries/shared/same.txt", "same\n")
        self.record("sync", self.a)
        self.write(self.b, "tries/shared/same.txt", "same\n")
        self.write(self.b, "tries/b/run.txt", "b\n")
        self.assertIn("merged what others pushed", self.record("sync", self.b).stdout)

    def test_a_large_local_file_where_another_writer_records_one_is_named(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "tries/shared/data.txt", "small\n")
        self.record("sync", self.a)
        big = "B" * (CAP + 50)
        self.write(self.b, "tries/shared/data.txt", big)
        err = self.record("sync", self.b, expect=2).stderr
        self.assertIn("tries/shared/data.txt", err)
        self.assertIn("Move or rename yours", err)
        self.assertEqual(self.read(self.b, "tries/shared/data.txt"), big)

    def test_a_recorded_file_changed_on_both_sides_and_kept_out_here_is_named(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "tries/a/log.txt", "one\n")
        self.record("sync", self.a)
        self.record("sync", self.b)
        self.write(self.a, "tries/a/log.txt", "one\ntwo\n")
        self.record("sync", self.a)
        grown = "g" * (CAP + 9)
        self.write(self.b, "tries/a/log.txt", grown)
        err = self.record("sync", self.b, expect=2).stderr
        self.assertIn("tries/a/log.txt", err)
        self.assertIn("Move your copy aside", err)
        self.assertEqual(self.read(self.b, "tries/a/log.txt"), grown)

    def test_default_limit_records_2mb_and_lists_60mb_under_size(self):
        self.env.pop("CAMPAIGN_RECORD_MAX_BYTES")
        self.open_a()
        self.write(self.a, "tries/a/two.bin", "q" * (2 * 1000 * 1000))
        with open(os.path.join(self.a, "tries/a/sixty.bin"), "wb") as handle:
            handle.truncate(60 * 1000 * 1000)
        self.record("sync", self.a)
        self.assertIn("tries/a/two.bin", self.remote_files())
        self.assertNotIn("tries/a/sixty.bin", self.remote_files())
        self.assertEqual(self.listed(self.a)["tries/a/sixty.bin"][:2], ["size", str(60 * 1000 * 1000)])
        self.assertNotIn("tries/a/two.bin", self.listed(self.a))

    def test_default_limits_are_50mb_per_file_and_1_5gb_per_sync(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("CAMPAIGN_RECORD_")}
        with mock.patch.dict(os.environ, env, clear=True):
            module = load_module()
        self.assertEqual(module.MAX_BYTES, 50000000)
        self.assertEqual(module.MAX_COMMIT_BYTES, 1500000000)

    def test_the_campaigns_memory_is_recorded_whatever_its_size(self):
        self.open_a()
        self.write(self.a, "tries.jsonl", '{"n": 1}\n' * (CAP // 9 + 10))
        out = self.record("sync", self.a).stdout
        self.assertNotIn("size limit", out)
        self.assertGreater(len(self.remote_text("tries.jsonl")), CAP)

    def test_a_recorded_file_replaced_by_a_binary_is_named(self):
        self.open_a()
        self.write(self.a, "tries/a/prog.c", b"\x7fELF" + b"\0" * 60, mode="wb")
        out = self.record("sync", self.a).stdout
        self.assertIn("is now a compiled binary, the record keeps its older version: tries/a/prog.c", out)
        self.assertEqual(self.remote_text("tries/a/prog.c"), "int main(void){return 0;}\n")

    def test_the_scorer_is_read_only_again_after_a_merge_rewrites_it(self):
        self.open_a()
        self.join_b()
        self.write(self.a, "frozen/score.py", "print(2)\n")
        self.record("sync", self.a)
        self.write(self.b, "tries/b/run.txt", "b\n")
        self.record("sync", self.b)
        self.assertEqual(self.read(self.b, "frozen/score.py"), "print(2)\n")
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.b, "frozen/score.py")).st_mode) & 0o222, 0)

    def test_opening_a_record_in_a_folder_leaves_the_owners_file_modes_alone(self):
        """A lead who keeps part of frozen/ writable finds it writable after open, sync and re-open."""
        self.seed(self.a)
        loose = self.write(self.a, "frozen/bank.jsonl", "{}\n")
        locked = os.path.join(self.a, "frozen/score.py")
        os.chmod(loose, 0o644)
        os.chmod(locked, 0o444)
        self.record("open", self.a, "--repo", self.repo)
        self.record("sync", self.a)
        self.record("open", self.a, "--repo", self.repo)
        self.assertEqual(stat.S_IMODE(os.stat(loose).st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(os.stat(locked).st_mode), 0o444)

    def test_a_merge_keeps_a_scorer_file_its_owner_left_writable(self):
        self.seed(self.a)
        loose = self.write(self.a, "frozen/bank.jsonl", "{}\n")
        os.chmod(loose, 0o644)
        os.chmod(os.path.join(self.a, "frozen/score.py"), 0o444)
        self.record("open", self.a, "--repo", self.repo)
        self.record("sync", self.a)
        self.join_b()
        theirs = os.path.join(self.b, "frozen/bank.jsonl")
        os.chmod(theirs, 0o644)
        self.write(self.b, "frozen/bank.jsonl", '{"more": 1}\n')
        self.write(self.b, "frozen/extra.py", "print(3)\n")
        self.record("sync", self.b)
        self.write(self.a, "tries/a/next.txt", "a\n")
        self.record("sync", self.a)
        self.assertEqual(self.read(self.a, "frozen/bank.jsonl"), '{"more": 1}\n')
        self.assertEqual(stat.S_IMODE(os.stat(loose).st_mode) & 0o200, 0o200)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.a, "frozen/score.py")).st_mode) & 0o222, 0)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.a, "frozen/extra.py")).st_mode) & 0o222, 0)


class OddCheckouts(RecordCase):
    def test_a_copied_folder_gets_a_listing_of_its_own(self):
        self.open_a()
        self.write(self.a, ".venv/lib/x.py", "x = 1\n")
        self.record("sync", self.a)
        copy = os.path.join(self.tmp, "copied", "x")
        shutil.copytree(self.a, copy, symlinks=True)
        self.write(copy, "tries/c/run.txt", "c\n")
        self.record("sync", copy)
        self.assertNotEqual(self.listing(copy), self.listing(self.a))
        self.write(self.a, "tries/a/more.txt", "a\n")
        self.record("sync", self.a)
        self.assertLessEqual({self.listing(copy), self.listing(self.a)}, self.remote_files())

    def test_a_moved_folder_replaces_its_old_listing(self):
        self.open_a()
        self.write(self.a, ".venv/lib/x.py", "x = 1\n")
        self.record("sync", self.a)
        old = self.listing(self.a)
        moved = os.path.join(self.tmp, "moved", "x")
        os.makedirs(os.path.dirname(moved))
        os.rename(self.a, moved)
        self.record("sync", moved)
        self.assertNotEqual(self.listing(moved), old)
        self.assertNotIn(old, self.remote_files())
        self.assertIn(self.listing(moved), self.remote_files())

    def test_a_left_over_index_lock_stops_the_sync_before_anything_is_merged(self):
        self.open_a()
        self.write(self.a, ".git/index.lock", "")
        self.write(self.a, "tries/a/new.txt", "a\n")
        err = self.record("sync", self.a, expect=1).stderr
        self.assertIn("nothing was committed or pushed", err)
        self.assertIn("index.lock", err)
        self.assertNotIn("commit is kept", err)

    def test_a_damaged_hash_cache_is_ignored(self):
        self.open_a()
        self.write(self.a, ".git/campaign-record-hashes.json", '["not", "a", "table"]')
        self.write(self.a, "frozen/bank.jsonl", "d" * (CAP + 1))
        self.record("sync", self.a)
        self.write(self.a, ".git/campaign-record-hashes.json", '{"frozen/bank.jsonl": "wrong shape"}')
        self.record("sync", self.a)
        self.assertEqual(self.listed(self.a)["frozen/bank.jsonl"][0], "size")

    def test_a_checkout_whose_git_folder_is_elsewhere_syncs(self):
        host = os.path.join(self.tmp, "host")
        self.sh("git", "init", "-q", "-b", "main", host)
        self.sh("git", "-C", host, "-c", "user.name=t", "-c", "user.email=t@users.noreply.github.com",
                "commit", "-q", "--allow-empty", "-m", "start")
        tree = os.path.join(self.tmp, "trees", "w")
        self.sh("git", "-C", host, "worktree", "add", "-q", "-b", "campaign/w", tree)
        self.assertTrue(os.path.isfile(os.path.join(tree, ".git")))
        self.seed(tree)
        self.record("open", tree)
        self.assertIn("kept on this machine only", self.record("sync", tree).stdout)

    def test_an_unreachable_remote_says_the_commit_is_kept(self):
        self.open_a()
        self.sh("git", "-C", self.a, "remote", "set-url", "origin", os.path.join(self.tmp, "gone.git"))
        self.write(self.a, "tries/a/new.txt", "a\n")
        err = self.record("sync", self.a, expect=3).stderr
        self.assertIn("not pushed: could not reach", err)
        self.assertIn("is kept here", err)
        self.assertEqual(self.sh("git", "-C", self.a, "status", "--porcelain").stdout.strip(), "")

    def test_a_checked_out_commit_is_explained(self):
        self.open_a()
        self.sh("git", "-C", self.a, "checkout", "-q", "--detach")
        err = self.record("sync", self.a, expect=1).stderr
        self.assertIn("not on a branch", err)
        self.assertIn("checkout campaign/", err)

    def test_opening_beside_existing_campaigns_names_them(self):
        self.open_a()
        other = os.path.join(self.tmp, "elsewhere", "other-work")
        self.write(other, "BOARD.md", "# mine\n")
        out = self.record("open", other, "--repo", self.repo).stdout
        self.assertIn("NEW campaign", out)
        self.assertIn("already has: x", out)

    def test_the_repos_ignore_rules_never_drop_the_campaigns_memory(self):
        self.write(self.repo, ".gitignore", "*.jsonl\nnotes.md\n*.md\n")
        self.seed(self.a)
        self.write(self.a, "tries/a/data.jsonl", "{}\n")
        self.record("open", self.a, "--repo", self.repo)
        self.record("sync", self.a)
        files = self.remote_files()
        self.assertLessEqual({"BOARD.md", "notes.md", "tries.jsonl", "README.md"}, files)
        self.assertNotIn("tries/a/data.jsonl", files)

    def test_a_machines_own_global_ignore_file_changes_nothing(self):
        ignore = self.write(self.tmp, "global-ignore", "*.log\n")
        config = self.write(self.tmp, "global-config", "[core]\n\texcludesFile = %s\n" % ignore)
        self.env["GIT_CONFIG_GLOBAL"] = config
        self.seed(self.a)
        self.write(self.a, "tries/a/run.log", "step 1\n")
        self.record("open", self.a, "--repo", self.repo)
        self.record("sync", self.a)
        self.assertIn("tries/a/run.log", self.remote_files())


class Identity(RecordCase):
    def test_the_machines_own_identity_is_never_used(self):
        """No gh, no override, a private address in the global config and in the environment."""
        self.open_a()
        private = "someone@private.example"
        config = self.write(self.tmp, "global-config", "[user]\n\tname = Real Name\n\temail = %s\n" % private)
        bin_dir = os.path.join(self.tmp, "bin")
        gh = self.write(bin_dir, "gh", "#!/bin/sh\nexit 1\n")
        os.chmod(gh, 0o755)
        self.env.update(GIT_CONFIG_GLOBAL=config, PATH=bin_dir + os.pathsep + self.env["PATH"],
                        GIT_AUTHOR_EMAIL=private, GIT_COMMITTER_EMAIL=private)
        self.env.pop("CAMPAIGN_RECORD_EMAIL")
        self.env.pop("CAMPAIGN_RECORD_NAME")
        folder = os.path.join(self.tmp, "other-platform", "anything")
        self.sh("git", "clone", "-q", "--single-branch", "--branch", "campaign/x", self.remote, folder)
        self.write(folder, "tries/c/run.txt", "c\n")
        self.write(self.a, "tries/a/run.txt", "a\n")
        self.sh("git", "-C", self.a, "config", "--local", "--unset", "user.email")
        self.record("sync", self.a)
        self.record("sync", folder)  # a plain clone, never opened; this sync also makes a merge commit
        people = self.sh("git", "--git-dir", self.remote, "log", "--format=%ae %ce %an", "campaign/x").stdout
        self.assertNotIn(private, people)
        self.assertNotIn("Real Name", people)
        self.assertIn("campaign-record@users.noreply.github.com", people)

    def test_a_password_in_the_remotes_address_is_never_written_down(self):
        module = load_module()
        secret = "s3" + "cretpw"
        url = "https://bob:%s@github.com/o/r.git" % secret
        self.assertEqual(module.clean_url(url), "https://github.com/o/r.git")
        self.assertEqual(module.clean_url("ssh://git@github.com/o/r.git"), "ssh://git@github.com/o/r.git")
        self.assertEqual(module.clean_url("git@github.com:o/r.git"), "git@github.com:o/r.git")
        self.assertNotIn(secret, module.scrub("fatal: unable to access '%s/': denied" % url))
        folder = os.path.join(self.tmp, "guide")
        os.makedirs(folder)
        module.write_guide(folder, "campaign/x", url)
        self.assertNotIn(secret, self.read(folder, "README.md"))
        self.assertIn("https://github.com/o/r.git", self.read(folder, "README.md"))


class SecretCheck(RecordCase):
    def test_a_token_is_held_back_and_the_rest_is_pushed(self):
        self.seed(self.a)
        self.write(self.a, "tries/a/config.txt", "token = %s\n" % FAKE_TOKEN)
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("held back, possible secret", out)
        self.assertNotIn(FAKE_TOKEN, out)
        files = self.remote_files()
        self.assertNotIn("tries/a/config.txt", files)
        self.assertIn("tries/a/prog.c", files)
        self.assertEqual(self.listed(self.a)["tries/a/config.txt"][0], "possible-secret")
        self.assertTrue(os.path.exists(os.path.join(self.a, "tries/a/config.txt")))
        blobs = self.sh("git", "--git-dir", self.remote, "grep", "-c", FAKE_TOKEN, "campaign/x", check=False)
        self.assertEqual(blobs.stdout.strip(), "")

    def test_a_tracked_file_that_gains_a_token_keeps_its_old_version(self):
        self.open_a()
        self.write(self.a, "notes.md", "# notes\nuse %s\n" % FAKE_TOKEN)
        self.write(self.a, "tries/a/run.txt", "a\n")
        out = self.record("sync", self.a).stdout
        self.assertIn("held back, possible secret", out)
        self.assertEqual(self.remote_text("notes.md"), "# notes\n")
        self.assertIn("tries/a/run.txt", self.remote_files())


    def test_credential_files_stay_on_the_machine_by_name(self):
        self.seed(self.a)
        names = [".netrc", "tries/a/.git-credentials", "tries/a/cookies.txt", "tries/a/id_ed25519", "tries/a/.npmrc"]
        for name in names:
            self.write(self.a, name, "nothing that looks like a credential\n")
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        files, listed = self.remote_files(), self.listed(self.a)
        for name in names:
            self.assertNotIn(name, files)
            self.assertEqual(listed[name][0], "credential-file")
            self.assertIn("a credential file by its name: %s" % name, out)

    def test_shapes_the_default_rules_miss_are_held(self):
        """Made-up values, assembled here so this file holds nothing shaped like a credential."""
        shapes = {
            "db.txt": "DATABASE_URL=postgres://" + "admin:" + "hunter2pass" + "@db.example.com:5432/app\n",
            "supabase.txt": "token " + "sb" + "p_" + "0123456789abcdef" * 2 + "01234567\n",
            "resend.txt": "key " + "r" + "e_" + "AbCdEfGh" + "_" + "0123456789abcdefABCDEF\n",
            "bearer.txt": "Authorization" + ": Bearer " + "abcDEF0123456789abcDEF0123456789\n",
            "fal.txt": "FAL_KEY=" + "01234567-89ab-cdef-0123-456789abcdef" + ":" + "0123456789abcdef" * 2 + "\n",
        }
        self.seed(self.a)
        for name, body in shapes.items():
            self.write(self.a, "tries/a/" + name, body)
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        files = self.remote_files()
        for name in shapes:
            self.assertNotIn("tries/a/" + name, files, name)
            self.assertIn("held back, possible secret: tries/a/" + name, out)
        self.assertIn("tries/a/prog.c", files)

    def test_a_token_in_the_message_stops_the_sync(self):
        self.open_a()
        before = self.remote_head()
        self.write(self.a, "tries/a/new.txt", "a\n")
        err = self.record("sync", self.a, "-m", "used %s for the run" % FAKE_TOKEN, expect=1).stderr
        self.assertIn("reword it", err)
        self.assertNotIn(FAKE_TOKEN, err)
        self.assertEqual(self.remote_head(), before)
        self.assertEqual(self.sh("git", "-C", self.a, "rev-list", "--count", "HEAD").stdout.strip(), "1")

    def test_a_token_in_a_file_name_is_held_and_never_printed_or_listed(self):
        self.open_a()
        self.write(self.a, "tries/a/%s.txt" % FAKE_TOKEN, "plain\n")
        self.write(self.a, ".venv/%s/x.py" % FAKE_TOKEN, "x = 1\n")
        proc = self.record("sync", self.a)
        self.assertIn("held back, possible secret", proc.stdout)
        self.assertNotIn(FAKE_TOKEN, proc.stdout + proc.stderr)
        self.assertFalse([path for path in self.remote_files() if FAKE_TOKEN in path])
        self.assertNotIn(FAKE_TOKEN, self.remote_text(self.listing(self.a)))
        log = self.sh("git", "--git-dir", self.remote, "log", "-p", "campaign/x").stdout
        self.assertNotIn(FAKE_TOKEN, log)

    def test_a_cleared_line_stays_cleared(self):
        self.seed(self.a)
        self.write(self.a, "tries/a/config.txt", "token = %s\n" % FAKE_TOKEN)
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        places = [line.strip() for line in out.splitlines() if line.startswith("      tries/a/config.txt:")]
        self.assertEqual(len(places), 1, out)
        self.write(self.a, ".gitleaksignore", places[0] + "\n")
        self.assertNotIn("held back", self.record("sync", self.a).stdout)
        self.assertIn("tries/a/config.txt", self.remote_files())

    def test_a_token_inside_a_small_archive_is_held(self):
        self.seed(self.a)
        self.pack("tries/a/pack.tar.gz", {"in/secret.txt": "token = %s\n" % FAKE_TOKEN})
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("held back, possible secret: tries/a/pack.tar.gz", out)
        self.assertNotIn("tries/a/pack.tar.gz", self.remote_files())

    def test_a_token_in_a_zip_a_gz_or_an_archive_inside_an_archive_is_held(self):
        import gzip
        import zipfile
        self.seed(self.a)
        os.makedirs(os.path.join(self.a, "tries/a"), exist_ok=True)
        with zipfile.ZipFile(os.path.join(self.a, "tries/a/run.zip"), "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("out/log.txt", "ok\nauth %s\n" % FAKE_TOKEN)
        with gzip.open(os.path.join(self.a, "tries/a/log.txt.gz"), "wt") as handle:
            handle.write("ok\n" * 3 + "auth %s\n" % FAKE_TOKEN)
        inner = self.pack("tries/a/inner.tar.gz", {"in/secret.txt": "token = %s\n" % FAKE_TOKEN})
        with zipfile.ZipFile(os.path.join(self.a, "tries/a/outer.zip"), "w") as archive:
            archive.write(inner, "deep/inner.tar.gz")
        os.remove(inner)
        with zipfile.ZipFile(os.path.join(self.a, "tries/a/clean.zip"), "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("out/log.txt", "nothing to see\n")
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        files = self.remote_files()
        for name in ("run.zip", "log.txt.gz", "outer.zip"):
            self.assertIn("held back, possible secret: tries/a/" + name, out)
            self.assertNotIn("tries/a/" + name, files)
        self.assertIn("tries/a/clean.zip", files)
        self.assertIn("tries/a/outer.zip!deep/inner.tar.gz!in/secret.txt:", out)
        # A lone compressed file is named as itself, the line counted in what it unpacks to.
        places = [line.strip() for line in out.splitlines() if line.startswith("      tries/a/log.txt.gz")]
        self.assertEqual(len(places), 1, out)
        self.assertTrue(places[0].startswith("tries/a/log.txt.gz:") and places[0].endswith(":4"), places)
        self.assertNotIn(FAKE_TOKEN, out)

    def test_hits_in_two_members_on_the_same_line_are_both_listed(self):
        self.seed(self.a)
        self.pack("tries/a/pack.tar.gz", {"in/one.txt": "token = %s\n" % FAKE_TOKEN,
                                          "in/two.txt": "token = %s\n" % FAKE_TOKEN})
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("tries/a/pack.tar.gz!in/one.txt:", out)
        self.assertIn("tries/a/pack.tar.gz!in/two.txt:", out)

    def test_an_archive_hit_is_cleared_by_the_line_the_sync_printed(self):
        self.seed(self.a)
        self.pack("tries/a/pack.tar.gz", {"in/a.txt": "fine\n", "in/secret.txt": "x\ntoken = %s\n" % FAKE_TOKEN})
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        places = [line.strip() for line in out.splitlines() if line.startswith("      tries/a/pack.tar.gz")]
        self.assertEqual(len(places), 1, out)  # one place, though two checks may both see it
        self.assertTrue(places[0].startswith("tries/a/pack.tar.gz!in/secret.txt:"), places)
        self.assertTrue(places[0].endswith(":2"), places)
        self.write(self.a, ".gitleaksignore", places[0] + "\n")
        out = self.record("sync", self.a).stdout
        self.assertNotIn("held back", out)
        self.assertIn("tries/a/pack.tar.gz", self.remote_files())


class BuiltinArchiveCheck(RecordCase):
    """The built-in check's own behaviour: its default, its reading budget, and archives it cannot finish."""

    def test_the_default_check_is_the_builtin_one_and_never_starts_gitleaks(self):
        self.env.pop("CAMPAIGN_RECORD_SCANNER")
        fake = self.write(self.tmp, "bin/gitleaks", "#!/bin/sh\ntouch \"$0.ran\"\nexit 3\n")
        os.chmod(fake, 0o755)
        self.env["PATH"] = os.path.dirname(fake) + os.pathsep + self.env.get("PATH", "")
        self.seed(self.a)
        self.write(self.a, "tries/a/config.txt", "token = %s\n" % FAKE_TOKEN)
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("held back, possible secret: tries/a/config.txt", out)
        self.assertNotIn("tries/a/config.txt", self.remote_files())
        self.assertFalse(os.path.exists(fake + ".ran"), "the default check started gitleaks")

    def test_a_token_straight_after_an_encoded_separator_is_held(self):
        module = load_module()
        hit = lambda text: [rule for rule, p in module.SECRET_PATTERNS if p.search(text.encode())]
        for sep in ("\\n", "\\u000a", "\\x0a", "%0A", "\x1b[32m", "\\u001b[1;31m"):
            self.assertTrue(hit('{"out": "line%s%s"}' % (sep, FAKE_TOKEN)), sep)
        self.assertTrue(hit("\\n" + "authori" + "zation: bearer " + "0FAKE" * 6))
        self.assertFalse(hit("x" + FAKE_TOKEN), "a token's shape inside a longer word is not one")
        self.assertNotIn(FAKE_TOKEN, module.mask("tries/x%0A" + FAKE_TOKEN))

    def test_a_token_across_a_read_chunk_edge_is_held_at_its_line(self):
        chunk = load_module().SCAN_CHUNK
        filler_lines = (chunk - 10) // 100
        text = ("a" * 99 + "\n") * filler_lines + "b" * ((chunk - 10) - filler_lines * 100) + " %s\n" % FAKE_TOKEN
        self.assertLess(text.index(FAKE_TOKEN), chunk)
        self.assertGreater(text.index(FAKE_TOKEN) + len(FAKE_TOKEN), chunk)
        self.seed(self.a)
        self.pack("tries/a/big.tar.gz", {"big.txt": text})
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("tries/a/big.tar.gz!big.txt:github-token:%d" % (filler_lines + 1), out)
        self.assertNotIn("tries/a/big.tar.gz", self.remote_files())

    def test_an_archive_past_the_reading_budget_is_recorded_with_a_notice(self):
        self.env["CAMPAIGN_RECORD_ARCHIVE_SCAN_BYTES"] = "2000"
        self.seed(self.a)
        self.pack("tries/a/early.tar.gz", {"in/a.txt": "token = %s\n" % FAKE_TOKEN})
        self.pack("tries/a/late.tar.gz", {"in/b.txt": "z" * 5000 + "\n"})
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("held back, possible secret: tries/a/early.tar.gz", out)
        self.assertIn("recorded, but only partly checked for secrets (past the 2.0 KB", out)
        self.assertIn("tries/a/late.tar.gz", self.remote_files())

    def test_a_truncated_archive_is_recorded_with_a_notice(self):
        self.seed(self.a)
        text = "".join("%d %s\n" % (n, hashlib.sha256(str(n).encode()).hexdigest()) for n in range(800))
        full = self.pack("tries/a/cut.tar.gz", {"in/data.txt": text})
        with open(full, "rb") as handle:
            body = handle.read()
        with open(full, "wb") as handle:
            handle.write(body[: len(body) // 2])
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        self.assertIn("recorded, but only partly checked for secrets (it could not be read to its end", out)
        self.assertIn("tries/a/cut.tar.gz", self.remote_files())

    @unittest.skipUnless(shutil.which("zstd"), "zstd is not installed")
    def test_a_token_in_a_zstd_tar_is_held_and_trailing_padding_does_not_hang_the_check(self):
        self.seed(self.a)
        plain = self.pack("tries/a/pack.tar", {"in/secret.txt": "token = %s\n" % FAKE_TOKEN}, mode="w")
        with open(plain, "ab") as handle:
            handle.write(b"\0" * (512 << 10))  # far past a pipe's buffer, after the archive's end marker
        self.sh("zstd", "-q", "--rm", plain, "-o", plain + ".zst")
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a, timeout=120).stdout
        self.assertIn("tries/a/pack.tar.zst!in/secret.txt:github-token:1", out)
        self.assertNotIn("tries/a/pack.tar.zst", self.remote_files())


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks is not installed")
class SecretCheckWithGitleaks(SecretCheck):
    scanner = "auto"

    def test_nothing_inside_the_folder_switches_the_check_off(self):
        self.seed(self.a)
        allow_all = self.write(self.a, ".gitleaks.toml", '[allowlist]\npaths = [".*"]\n')
        self.env["GITLEAKS_CONFIG"] = allow_all
        self.write(self.a, "tries/a/plain.txt", "token = %s\n" % FAKE_TOKEN)
        self.write(self.a, "tries/a/inline.txt", "token = %s  # gitleaks:allow\n" % FAKE_TOKEN)
        # A shape only gitleaks' own rules catch, so this file shows its settings stayed in force.
        generic = "Zx9Qm2Lp7Vb4" + "Ns8Kd3Hf6Jt1" + "Wr5Yc0Ge"
        self.write(self.a, "tries/a/generic.txt", 'api_key = "%s"\n' % generic)
        self.write(self.a, "tries/a/generic-inline.txt", 'api_key = "%s"  # gitleaks:allow\n' % generic)
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        files = self.remote_files()
        for name in ("tries/a/plain.txt", "tries/a/inline.txt", "tries/a/generic.txt", "tries/a/generic-inline.txt"):
            self.assertNotIn(name, files)
            self.assertIn("held back, possible secret: " + name, out)

    def test_a_false_alarm_is_cleared_by_the_line_the_sync_printed(self):
        self.seed(self.a)
        self.write(self.a, "tries/a/config.txt", "token = %s\n" % FAKE_TOKEN)
        self.record("open", self.a, "--repo", self.repo)
        out = self.record("sync", self.a).stdout
        places = [line.strip() for line in out.splitlines() if line.startswith("      tries/a/config.txt:")]
        self.assertEqual(len(places), 1, out)
        self.assertNotIn("tries/a/config.txt", self.remote_files())
        self.write(self.a, ".gitleaksignore", places[0] + "\n")
        out = self.record("sync", self.a).stdout
        self.assertNotIn("held back", out)
        self.assertIn("tries/a/config.txt", self.remote_files())
        self.assertNotIn("tries/a/config.txt", self.remote_text(self.listing(self.a)) if self.listing(self.a) in self.remote_files() else "")


class PrivateRemotesOnly(RecordCase):
    """A record goes only to a remote confirmed private. Nothing in these tests reaches the network."""

    PUBLIC = "https://github.com/example-org/public-thing.git"

    def setUp(self):
        super().setUp()
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        fake = os.path.join(bin_dir, "gh")
        with open(fake, "w") as handle:
            handle.write('#!/bin/sh\necho "$@" >> "$FAKE_GH_LOG"\n'
                         'if [ "$FAKE_GH_ANSWER" = fail ]; then echo "gh: not signed in" >&2; exit 1; fi\n'
                         'echo "$FAKE_GH_ANSWER"\n')
        os.chmod(fake, 0o755)
        self.gh_log = os.path.join(self.tmp, "gh.log")
        dead = "http://127.0.0.1:9"  # a closed port: a request that gets past the check fails here, offline
        self.env.update(PATH=bin_dir + os.pathsep + self.env.get("PATH", ""), FAKE_GH_LOG=self.gh_log,
                        FAKE_GH_ANSWER="false", CAMPAIGN_RECORD_GITHUB_API=dead)
        for name in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
            self.env[name] = dead
        self.env.pop("CAMPAIGN_RECORD_REMOTE_PRIVATE", None)
        self.env["no_proxy"] = self.env["NO_PROXY"] = "127.0.0.1"  # the stand-in lookup server below

    def gh_asked(self):
        if not os.path.exists(self.gh_log):
            return ""
        with open(self.gh_log) as handle:
            return handle.read()

    def lookup_server(self, code):
        """A stand-in for GitHub's answer to a caller who is not signed in."""
        class Answer(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(code)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return "http://127.0.0.1:%d" % server.server_address[1]

    def test_open_refuses_a_repo_whose_origin_is_public(self):
        self.seed(self.a)
        self.sh("git", "-C", self.repo, "remote", "set-url", "origin", self.PUBLIC)
        proc = self.record("open", self.a, "--repo", self.repo, expect=1)
        self.assertIn("nothing was opened: example-org/public-thing is a public repository", proc.stderr)
        self.assertIn("api repos/example-org/public-thing", self.gh_asked())
        self.assertFalse(os.path.exists(os.path.join(self.a, ".git")))

    def test_sync_refuses_a_public_push_url_and_keeps_the_commit(self):
        self.open_a()
        before = self.remote_head()
        self.sh("git", "-C", self.a, "remote", "set-url", "--push", "origin", self.PUBLIC)
        self.write(self.a, "notes.md", "# notes\nround 2\n")
        proc = self.record("sync", self.a, "-m", "round 2", expect=3)
        self.assertIn("not pushed: example-org/public-thing is a public repository", proc.stderr)
        self.assertIn("api repos/example-org/public-thing", self.gh_asked())
        self.assertEqual(self.remote_head(), before)
        self.assertEqual(self.sh("git", "-C", self.a, "log", "-1", "--format=%s").stdout.strip(),
                         "docs(campaign/x): round 2")

    def test_only_a_remote_confirmed_private_passes(self):
        module = load_module()

        def verdict(url, answer="false", api=None, vouched=False):
            env = dict(self.env, FAKE_GH_ANSWER=answer)
            if api:
                env["CAMPAIGN_RECORD_GITHUB_API"] = api
            if vouched:
                env["CAMPAIGN_RECORD_REMOTE_PRIVATE"] = "1"
            with mock.patch.dict(os.environ, env, clear=True):
                return module.publishes(url)

        self.assertIsNone(verdict(self.PUBLIC, answer="true"))
        self.assertIn("is a public repository", verdict(self.PUBLIC, answer="false"))
        self.assertIn("could not confirm example-org/public-thing is private", verdict(self.PUBLIC, answer="fail"))
        # Without a working gh, GitHub's anonymous answer decides: 404 hides a private repository.
        self.assertIsNone(verdict(self.PUBLIC, answer="fail", api=self.lookup_server(404)))
        self.assertIn("is a public repository", verdict(self.PUBLIC, answer="fail", api=self.lookup_server(200)))
        self.assertIn("GitHub answered 403", verdict(self.PUBLIC, answer="fail", api=self.lookup_server(403)))
        for spelling in ("git@github.com:example-org/public-thing.git", "ssh://git@github.com/example-org/public-thing",
                         "https://someone@github.com/example-org/public-thing/"):
            self.assertIn("example-org/public-thing is a public repository", verdict(spelling), spelling)
        os.remove(self.gh_log)
        for local in (self.remote, "file://" + self.remote, "../elsewhere/remote.git"):
            self.assertIsNone(verdict(local), local)
        self.assertEqual(self.gh_asked(), "")
        self.assertIn("not a github.com repository", verdict("git@git.example.net:team/record.git"))
        self.assertIsNone(verdict("git@git.example.net:team/record.git", vouched=True))


if __name__ == "__main__":
    unittest.main()
