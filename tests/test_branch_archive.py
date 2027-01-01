"""scripts/branch-archive.py: which leftover branches go, and that no unfinished work goes with them.

Real git throughout: a bare origin whose path ends in github.com/o/r.git, so the script reads
it as a GitHub remote, and a clone with one branch per case. `gh` is a stub answering from a
JSON file. The backup is a folder the stub reader tars, so a test decides what it holds.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/branch-archive.py"
DAY = 86400

GH = r"""#!/usr/bin/env python3
import json, os, re, sys
prs = json.load(open(os.environ["FAKE_PRS"]))
if prs == "down":
    print('{"message":"Bad gateway"}'); sys.exit("gh: Bad gateway")
query = sys.argv[-1]
repo = {"defaultBranchRef": {"name": "main"}}
for alias, oid in re.findall(r'(o\d+): object\(oid: "([0-9a-f]{40})"\)', query):
    repo[alias] = {"associatedPullRequests": {"nodes": prs.get(oid, [])}}
print(json.dumps({"data": {"repository": repo}}))
"""
READER = """#!/usr/bin/env bash
[ -z "${DURING_READ:-}" ] || bash -ec "$DURING_READ" >&2 || exit 9
[ -d "$FAKE_BACKUP$1" ] || { echo "not found in snapshot" >&2; exit 1; }
tar -c -C "$FAKE_BACKUP" "${1#/}"
"""


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="branch-archive-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home, self.repo = self.root / "home", self.root / "work" / "r"
        self.archive, self.backup = self.home / ".claude/git-archive", self.root / "backup"
        self.backup.mkdir()
        (self.home / ".claude").mkdir(parents=True)
        bin_ = self.root / "bin"
        bin_.mkdir()
        for name, text in (("gh", GH), ("reader", READER)):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        self.prs = {}
        self.env = {
            "PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(self.home), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "FAKE_PRS": str(self.root / "prs.json"), "FAKE_BACKUP": str(self.backup),
            "HOV_BACKUP_READ": str(bin_ / "reader"),
        }
        self.origin = self.root / "github.com/o/r.git"
        self.sh("git", "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.sh("git", "init", "-q", "-b", "main", str(self.repo))
        self.git("remote", "add", "origin", str(self.origin))
        self.commit("base", 60)
        self.git("push", "-q", "origin", "main")

    def sh(self, *cmd, **env):
        return subprocess.run(cmd, env={**self.env, **env}, capture_output=True, text=True, check=True).stdout.strip()

    def git(self, *args, cwd=None, **env):
        return self.sh("git", "-C", str(cwd or self.repo), *args, **env)

    def commit(self, name, days, cwd=None, subject=None):
        when = f"{int(time.time() - days * DAY)} +0000"
        (Path(cwd or self.repo) / f"{name}.txt").write_text(name + "\n")
        self.git("add", "-A", cwd=cwd)
        self.git("commit", "-qm", subject or name, cwd=cwd, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def branch(self, name, days=30, subject=None):
        """A branch one commit ahead of main that last moved `days` ago; returns its tip."""
        when = f"{int(time.time() - days * DAY)} +0000"
        self.git("checkout", "-q", "-b", name, "main", GIT_COMMITTER_DATE=when)
        tip = self.commit(name.replace("/", "-"), days, subject=subject)
        self.git("checkout", "-q", "main")
        return tip

    def pr(self, number, tip, state="MERGED", head=None, base="main"):
        """Pull request `number`, whose head (default: the tip) origin keeps at refs/pull/N/head."""
        head = head or tip
        self.git("push", "-q", "origin", f"{head}:refs/pull/{number}/head")
        self.prs.setdefault(tip, []).append(
            {"number": number, "state": state, "headRefOid": head, "baseRefName": base})

    def run_(self, *args, dry="0", code=0, **env):
        Path(self.env["FAKE_PRS"]).write_text(json.dumps(self.prs))
        done = subprocess.run([sys.executable, "-IB", str(SCRIPT), *args], env={**self.env, "DRY_RUN": dry, **env},
                              capture_output=True, text=True, check=False, timeout=60)
        self.assertEqual(done.returncode, code, done.stderr)
        return done.stdout + (done.stderr if code else "")

    def sweep(self, dry="0", **env):
        return self.run_("sweep", str(self.repo), dry=dry, **env)

    def plant(self, name, text):
        """A program that runs in place of `name` for the script."""
        path = self.root / "bin" / name
        path.write_text(text)
        path.chmod(0o755)

    def branches(self):
        return set(self.git("for-each-ref", "--format=%(refname:lstrip=2)", "refs/heads").split()) - {"main"}

    def bundles(self):
        return sorted(self.archive.glob("branches/*/*.bundle"))

    def take_backup(self):
        target = self.backup / str(self.archive).lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        self.sh("cp", "-aT", str(self.archive), str(target))
        return target


class Merged(Case):
    def test_a_branch_a_pull_request_merged_goes_and_nothing_is_archived(self):
        self.pr(1, self.branch("shipped"))
        self.assertIn("would delete r:shipped (PR #1 merged", self.sweep(dry="1"))
        self.assertEqual(self.branches(), {"shipped"}, "a plan deletes nothing")
        self.assertIn("merged, deleted:1", self.sweep())
        self.assertEqual((self.branches(), self.bundles()), (set(), []))

    def test_a_tip_inside_the_merged_head_goes_even_when_that_head_is_not_here(self):
        tip = self.branch("part")
        other = self.root / "other"
        self.git("push", "-q", "origin", f"{tip}:refs/heads/tmp")
        self.sh("git", "clone", "-q", "-b", "tmp", str(self.origin), str(other))
        head = self.commit("more", 20, cwd=other)
        self.git("push", "-q", "origin", f"{head}:refs/pull/2/head", cwd=other)
        self.git("push", "-q", "origin", ":refs/heads/tmp")
        self.prs[tip] = [{"number": 2, "state": "MERGED", "headRefOid": head, "baseRefName": "main"}]
        refs = self.git("for-each-ref")
        self.assertIn("would delete r:part (PR #2 merged", self.sweep(dry="1"))
        self.assertEqual(self.git("for-each-ref"), refs, "a plan moves no ref")
        self.sweep()
        self.assertEqual(self.branches(), set())

    def test_commits_added_after_the_merge_are_archived_not_deleted(self):
        head = self.branch("grew")
        self.git("checkout", "-q", "grew")
        tip = self.commit("late", 20)
        self.git("checkout", "-q", "main")
        self.pr(3, tip, head=head)
        self.assertIn("archived r:grew", self.sweep())
        self.assertEqual(self.branches(), {"grew"})

    def test_merged_somewhere_else_or_not_held_by_the_server_is_not_proof(self):
        stacked, unheld = self.branch("stacked"), self.branch("unheld")
        self.pr(4, stacked, base="parent")
        self.prs[unheld] = [{"number": 5, "state": "MERGED", "headRefOid": unheld, "baseRefName": "main"}]
        out = self.sweep()
        self.assertEqual(self.branches(), {"stacked", "unheld"})
        self.assertIn("merged, deleted:0", out)
        self.assertEqual(len(self.bundles()), 1, "only the tip GitHub does not hold needs an archive")
        self.assertIn("r--unheld--", self.bundles()[0].name)


class Kept(Case):
    def test_work_github_holds_is_left_alone(self):
        self.git("push", "-q", "origin", f"{self.branch('pushed')}:refs/heads/pushed")
        self.pr(6, self.branch("open"), state="OPEN")
        self.pr(7, self.branch("closed"), state="CLOSED")
        out = self.sweep()
        self.assertEqual((self.branches(), self.bundles()), ({"pushed", "open", "closed"}, []))
        self.assertIn("left alone:3", out)

    def test_a_deleted_remote_branch_no_longer_counts_as_held(self):
        self.git("push", "-q", "-u", "origin", f"{self.branch('gone')}:refs/heads/gone")
        self.git("fetch", "-q", "origin")
        self.sh("git", "-C", str(self.origin), "update-ref", "-d", "refs/heads/gone")
        self.assertIn("archived r:gone", self.sweep())

    def test_branches_in_use_are_never_touched(self):
        for number, name in enumerate(("held", "job", "campaign/x", "today"), 10):
            self.pr(number, self.branch(name, days=0.5 if name == "today" else 30))
        self.git("worktree", "add", "-q", str(self.root / "wt"), "held")
        job = self.home / ".claude/jobs/j1/state.json"
        job.parent.mkdir(parents=True)
        job.write_text('{"state":"blocked","worktreeBranch":"job"}')
        self.sweep()
        self.assertEqual(self.branches(), {"held", "job", "campaign/x", "today"})

    def test_unfinished_work_that_moved_this_week_waits(self):
        self.branch("recent", days=3)
        self.assertIn("left alone:1", self.sweep())
        self.assertEqual(self.bundles(), [])

    def test_nothing_happens_when_github_does_not_answer(self):
        self.branch("work")
        self.prs = "down"
        said = self.sweep(code=1)
        self.assertIn("skipped r: GitHub did not answer: gh: Bad gateway", said)
        self.assertIn("no repo got an answer from GitHub", said)
        self.assertEqual((self.branches(), self.bundles()), ({"work"}, []))

    def test_a_repo_that_is_not_on_github_is_skipped_without_an_alert(self):
        self.branch("work")
        self.git("remote", "set-url", "origin", "https://example.invalid/r.git")
        self.assertIn("skipped r: origin is not on GitHub", self.sweep())

    def test_a_branch_made_today_from_an_old_merged_commit_waits(self):
        self.pr(8, self.branch("old"))
        self.git("branch", "fresh-start", "old")
        self.sweep()
        self.assertEqual(self.branches(), {"fresh-start"})


class Archived(Case):
    def test_the_branch_goes_only_after_the_backup_returns_the_same_bytes(self):
        tip = self.branch("fix/lost-work", subject="feat: half a feature")
        self.assertIn("archived now:1", self.sweep(dry="1"))
        self.assertFalse(self.archive.exists(), "a plan writes nothing")
        self.assertIn("waiting for the backup:1", self.sweep())
        self.assertEqual(self.branches(), {"fix/lost-work"}, "archived, but no snapshot has it yet")
        copy = next(self.take_backup().glob("branches/*/*.bundle"))
        good = copy.read_bytes()
        copy.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
        self.sweep()
        self.assertEqual(self.branches(), {"fix/lost-work"}, "a damaged backup copy proves nothing")
        copy.write_bytes(good)
        self.sweep(HOV_BACKUP_READ="")
        self.assertEqual(self.branches(), {"fix/lost-work"}, "no reader, no deletion")
        self.assertIn("archived and in the backup, deleted:1", self.sweep())
        self.assertEqual(self.branches(), set())
        self.assertEqual(len(self.bundles()), 1, "one archive, not one per run")

        # What an agent does next: a similar name, then the printed command, in a fresh clone.
        said = self.run_("find", str(self.repo), "lost-work-again")
        self.assertIn("fix/lost-work", said)
        self.assertIn("feat: half a feature", said)
        fresh = self.root / "fresh"
        self.sh("git", "clone", "-q", str(self.origin), str(fresh))
        self.sh("bash", "-c", f"cd '{fresh}' && {said.split('bring it back: ')[1].splitlines()[0]}")
        self.assertEqual(self.git("rev-parse", "restored/fix/lost-work", cwd=fresh), tip)
        self.git("fsck", "--strict", cwd=fresh)

    def test_a_branch_that_moved_after_its_archive_is_archived_again(self):
        self.branch("moving")
        self.sweep()
        self.take_backup()
        self.git("checkout", "-q", "moving")
        self.commit("second", 10)
        self.git("checkout", "-q", "main")
        self.sweep()
        self.assertEqual((self.branches(), len(self.bundles())), ({"moving"}, 2))

    def archived_and_backed_up(self, name):
        tip = self.branch(name)
        self.sweep()
        self.take_backup()
        return tip

    def test_a_commit_made_while_the_backup_is_read_is_kept(self):
        self.archived_and_backed_up("racing")
        late = f"git -C '{self.repo}' update-ref refs/heads/racing $(git -C '{self.repo}' commit-tree -p racing -m late racing^{{tree}})"
        self.assertIn("it moved", self.sweep(DURING_READ=late))
        self.assertEqual(self.git("log", "-1", "--format=%s", "racing"), "late")

    def test_a_branch_checked_out_while_the_backup_is_read_is_kept(self):
        self.archived_and_backed_up("resumed")
        self.sweep(DURING_READ=f"git -C '{self.repo}' worktree add -q '{self.root}/wt' resumed")
        self.assertEqual(self.branches(), {"resumed"})

    def test_a_bundle_that_lacks_an_object_is_no_archive(self):
        self.branch("two")
        self.git("checkout", "-q", "two")
        self.commit("second", 20)
        self.git("checkout", "-q", "main")
        # git hands back a valid bundle of the last commit only, as if the first were on main.
        self.plant("git", """#!/usr/bin/env bash
[[ " $* " == *" bundle create "* ]] && set -- "${@:1:$#-1}" refs/heads/two~1
exec /usr/bin/git "$@"
""")
        self.assertIn("the bundle lacks 3 of 6 objects", self.sweep())
        self.assertEqual((self.bundles(), (self.archive / "INDEX.tsv").exists()), ([], False))

    def shallow_clone(self):
        """self.repo becomes a depth-1 clone of an origin whose main has two commits."""
        self.commit("newer", 40)
        self.git("push", "-q", "origin", "main")
        shallow = self.root / "work/shallow"
        self.sh("git", "clone", "-q", "--depth=1", f"file://{self.origin}", str(shallow))
        self.repo = shallow

    def test_a_shallow_clone_is_completed_and_then_archived(self):
        self.shallow_clone()
        tip = self.branch("work")
        self.assertIn("would archive shallow:work", self.sweep(dry="1"))
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository"), "true", "a plan fetches no history")
        self.assertIn("archived now:1 ", self.sweep())
        bundle, = self.bundles()
        self.assertIn(tip, self.git("bundle", "list-heads", str(bundle)))
        self.assertEqual(self.git("rev-list", "--count", "main"), "2")

    def test_a_shallow_clone_origin_cannot_complete_keeps_only_the_cut_off_branch(self):
        self.shallow_clone()
        self.branch("work")
        self.pr(1, self.branch("shipped"))
        self.plant("git", """#!/usr/bin/env bash
[[ " $* " == *" --unshallow "* ]] && { echo "fatal: shallow.lock exists" >&2; exit 128; }
exec /usr/bin/git "$@"
""")
        out = self.sweep()
        self.assertIn("shallow stays a shallow clone: git fetch: fatal: shallow.lock exists", out)
        self.assertIn("kept shallow:work: a shallow clone cannot say", out)
        self.assertRegex(out, r"merged, deleted:1 .*archived now:0 .*undecided:1 ")
        self.assertEqual((self.branches(), self.bundles()), ({"work"}, []))

    def test_a_shallow_clone_with_nothing_to_archive_stays_shallow(self):
        self.shallow_clone()
        self.branch("recent", days=3)
        self.commit("unpushed-on-main", 30)
        self.git("checkout", "-q", "--detach")  # main itself is now an idle branch off the server
        self.sweep()
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository"), "true")

    def test_a_cut_outside_the_branchs_history_does_not_stop_the_archive(self):
        other = self.root / "elsewhere.git"
        self.sh("git", "init", "-q", "--bare", "-b", "main", str(other))
        self.git("push", "-q", str(other), f"{self.branch('theirs')}:refs/heads/main")
        self.git("branch", "-qD", "theirs")
        self.git("fetch", "-q", "--depth=1", f"file://{other}", "main:refs/remotes/other/main")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.branch("work")
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository"), "true")
        self.assertIn("archived now:1 ", self.sweep())
        self.assertEqual(self.git("rev-parse", "--is-shallow-repository"), "true", "origin has no such commit")

    def test_an_archive_the_backup_still_lacks_after_days_is_an_alert(self):
        self.branch("stuck")
        self.sweep()
        index = self.archive / "INDEX.tsv"
        index.write_text(index.read_text().replace(time.strftime("%Y-%m-%d"), "2026-01-01"))
        self.assertIn("the backup still lacks 1 archives", self.sweep(code=1))
        self.assertIn("waiting for the backup:1", self.sweep(HOV_BACKUP_READ=""), "no reader was ever promised")
        self.assertEqual(self.branches(), {"stuck"})

    def test_names_that_differ_only_in_punctuation_each_keep_an_archive(self):
        self.branch("feat/x-y")
        self.git("branch", "feat-x-y", "feat/x-y")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.assertIn("archived now:2", self.sweep())
        self.assertIn("archived now:0", self.sweep())
        self.take_backup()
        self.sweep()
        self.assertEqual((self.branches(), len(self.bundles())), (set(), 2))

    def test_a_name_with_a_line_separator_is_a_name_like_any_other(self):
        self.archived_and_backed_up("odd\u2028name")
        self.assertIn("deleted:1", self.sweep())
        self.assertEqual((self.branches(), len(self.bundles())), (set(), 1))

    def test_an_archive_opens_after_the_default_branch_was_rewritten(self):
        tip = self.archived_and_backed_up("work")
        self.sweep()
        self.assertEqual(self.branches(), set())
        self.git("checkout", "-q", "--orphan", "rewritten")
        self.commit("other history", 1)
        self.git("branch", "-M", "main")
        self.git("push", "-qf", "origin", "main")
        self.git("reflog", "expire", "--expire=now", "--all")
        self.git("gc", "-q", "--prune=now")
        command = self.run_("find", str(self.repo), "work").split("bring it back: ")[1].splitlines()[0]
        self.sh("bash", "-c", f"cd '{self.repo}' && {command}")
        self.assertEqual(self.git("rev-parse", "restored/work"), tip)

    def test_a_damaged_archive_is_written_again(self):
        self.branch("work")
        self.sweep()
        self.bundles()[0].write_bytes(b"")
        self.assertIn("archived r:work", self.sweep())
        self.assertGreater(self.bundles()[0].stat().st_size, 0)

    def test_the_index_names_the_session_noted_before_the_worktree_went(self):
        self.branch("wt-work")
        tree = self.repo / ".claude/worktrees/some-name"
        logs = self.home / ".claude/projects" / "".join(c if c.isalnum() else "-" for c in str(tree))
        logs.mkdir(parents=True)
        (logs / "1111-2222.jsonl").write_text("{}\n")
        self.run_("note", str(self.repo), "wt-work", str(tree))
        self.sweep()
        self.assertIn("\t1111-2222\t", (self.archive / "INDEX.tsv").read_text())

    def test_the_session_index_names_the_last_session_and_odd_paths_do_not_hang_it(self):
        self.branch("indexed")
        tree = str(self.repo / ".claude/worktrees/indexed")
        cache = self.home / ".cache/hov-stack-wt-session-hold"
        cache.mkdir(parents=True)
        (cache / "x.v3.json").write_text(json.dumps({"version": 3, "entries": {
            "a": {"owner": "older", "paths": {tree + "/src/a.py": 100}},
            "b": {"owner": "newer", "paths": {tree: 200, "//": 300, "//host/x": 300, "": 300, "rel": 300}},
            "c": {"owner": "elsewhere", "paths": {str(self.repo): 900}}}}))
        self.sweep()
        self.assertIn("\tnewer\t", (self.archive / "INDEX.tsv").read_text())

    def test_archives_are_private_files(self):
        self.branch("work")
        self.sweep()
        self.assertEqual(self.bundles()[0].stat().st_mode & 0o077, 0)
        self.assertEqual(os.stat(self.archive / "INDEX.tsv").st_mode & 0o077, 0)

    def test_find_stays_quiet_about_names_that_share_one_common_word(self):
        self.branch("fix/lost-work")
        self.sweep()
        self.assertEqual(self.run_("find", str(self.repo), "fix/other-work"), "")

    def test_find_always_shows_the_branch_of_exactly_that_name(self):
        names = ["worktree-agent-a3fe675a86d569f65", "fix-1302-r3", "worktree-fix-1302-r3", *(f"verify-{n}" for n in range(190, 195))]
        for name in names:
            self.branch(name)
        self.sweep()
        for name in names:
            first = self.run_("find", str(self.repo), name).split("\n")[0]
            self.assertIn(f"unfinished: {name} (", first)
        self.assertIn("worktree-agent-a3fe", self.run_("find", str(self.repo), "agent-a3fe675a86d569f65"),
                      "the worktree's own name, which EnterWorktree puts after worktree-")
        self.assertEqual(self.run_("find", str(self.repo), "worktree-agent-a0000000000000000"), "")

    def test_find_answers_from_inside_a_worktree(self):
        self.branch("fix/lost-work")
        self.sweep()
        tree = self.repo / ".claude/worktrees/elsewhere"
        self.git("worktree", "add", "-q", "--detach", str(tree))
        self.assertIn("fix/lost-work", self.run_("find", str(tree), "fix/lost-work"))


class Sweep(Case):
    """The timer's own command, wt-sweep.sh, with the setting where the host keeps it."""

    def wt_sweep(self, dry="0", code=0):
        Path(self.env["FAKE_PRS"]).write_text(json.dumps(self.prs))
        overlay = self.root / "overlay"
        overlay.mkdir(exist_ok=True)
        (overlay / "env").write_text(f"export HOV_BACKUP_READ={self.root}/bin/reader\n")
        env = {k: v for k, v in self.env.items() if k != "HOV_BACKUP_READ"}
        done = subprocess.run(["bash", str(SCRIPT.parent / "wt-sweep.sh")], capture_output=True, text=True, check=False,
                              timeout=60, env={**env, "ROOT": str(self.repo.parent), "DRY_RUN": dry,
                                               "HOV_STACK_OVERLAY": str(overlay), "WT_CLAUDE_HOME": str(self.home / ".claude"),
                                               "REPO_ROUTE_RESOLVER": str(self.root / "bin/routes"),
                                               "WT_SWEEP_ALLOW_TMP": "1", "ACTIVE_MIN": "0"})
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def setUp(self):
        super().setUp()
        self.plant("routes", """#!/usr/bin/env python3
import json
print(json.dumps({"schema": "repo-route-scan.v1", "verified": True, "routes": []}))
""")

    def test_it_plans_archives_deletes_and_fails_with_the_branch_pass(self):
        self.pr(1, self.branch("shipped"))
        self.branch("unfinished")
        self.assertIn("would archive r:unfinished", self.wt_sweep(dry="1"))
        self.assertEqual((self.branches(), self.bundles()), ({"shipped", "unfinished"}, []))
        self.wt_sweep()
        self.assertEqual((self.branches(), len(self.bundles())), ({"unfinished"}, 1))
        self.take_backup()
        self.wt_sweep()
        self.assertEqual(self.branches(), set(), "the reader came from the overlay's env")
        self.branch("more")
        self.prs = "down"
        self.assertIn("branch-archive.py failed (exit 1)", self.wt_sweep(code=1))

    def test_a_worktree_it_removes_leaves_its_session_in_the_index(self):
        tree = self.repo / ".claude/worktrees/half"
        self.git("worktree", "add", "-q", "-b", "renamed-later", str(tree), "main")
        self.commit("half", 30, cwd=tree)
        logs = self.home / ".claude/projects" / "".join(c if c.isalnum() else "-" for c in str(tree))
        logs.mkdir(parents=True)
        log = logs / "3333-4444.jsonl"
        log.write_text("{}\n")
        for path in (log, tree):
            os.utime(path, (time.time() - 30 * DAY,) * 2)
        said = self.wt_sweep()
        self.assertFalse(tree.exists(), said)
        self.assertEqual(self.git("config", "branch.renamed-later.wtsession"), "3333-4444")


if __name__ == "__main__":
    unittest.main()
