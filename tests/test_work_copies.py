"""scripts/work-copies.py: what a lost checkout gets back, and what saving never touches."""

import fcntl
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "work-copies.py"


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="work-copies-test.")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.roots = self.tmp / "roots"
        self.store = self.tmp / "store"
        self.home.mkdir()
        self.roots.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("GIT_", "WORK_COPIES_", "XDG_", "HOV_"))}
        self.env.update(HOME=str(self.home), ROOT=str(self.roots),
                        WORK_COPIES_DIR=str(self.store), GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")

    def git(self, where, *args):
        return subprocess.run(["git", "-C", str(where), *args], env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def repo(self, name="app", remote=True):
        repo = self.roots / name
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")
        for file in ("tracked.txt", "doomed.txt", "old name.txt"):
            (repo / file).write_text(file + " v1\n")
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-qm", "base")
        if remote:
            bare = self.tmp / (name + "-remote.git")
            self.git(self.tmp, "clone", "-q", "--bare", str(repo), str(bare))
            self.git(repo, "remote", "add", "origin", str(bare))
            self.git(repo, "fetch", "-q", "origin")
        return repo

    def commit(self, where, file, message):
        (where / file).write_text(message + "\n")
        self.git(where, "add", "--", file)
        self.git(where, "commit", "-qm", message)
        return self.git(where, "rev-parse", "HEAD")

    def run_tool(self, *args, code=0, env=None):
        done = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], env=env or self.env,
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, code, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def copies(self, kind, path):
        """(id, content column) of each copy of path, newest first."""
        rows = [line.split("\t") for line in self.run_tool("list", "--limit", "0").splitlines()]
        return [(r[0], r[4]) for r in rows if len(r) == 6 and r[3] == kind and r[5] == str(path)]

    def restore(self, ident, *extra, name="out"):
        out = self.tmp / name
        self.run_tool("restore", ident, str(out), *extra)
        return out

    def snapshot(self, root):
        seen = {}
        for folder, dirs, files in os.walk(root):
            for name in dirs + files + ["."]:
                path = os.path.join(folder, name)
                info = os.lstat(path)
                data = b""
                if stat.S_ISREG(info.st_mode):
                    with open(path, "rb") as handle:
                        data = hashlib.sha256(handle.read()).digest()
                seen[path] = (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ino, data)
        return seen

    def stored(self):
        return {str(p.relative_to(self.store)) for p in self.store.rglob("*") if p.is_file()}


    def test_restores_a_removed_worktree(self):
        repo = self.repo()
        tree = self.tmp / "tree"
        self.git(repo, "worktree", "add", "-q", "-b", "side", str(tree))
        (tree / "tracked.txt").write_text("edited\n")
        (tree / "doomed.txt").unlink()
        self.git(tree, "mv", "old name.txt", "new name.txt")
        odd = "a b\nc.txt"
        (tree / odd).write_text("odd\n")
        (tree / "big.bin").write_bytes(b"x" * (5 * 1024 * 1024 + 1))
        (tree / "dir").mkdir()
        (tree / "dir" / "new.sh").write_text("#!/bin/sh\n")
        (tree / "dir" / "new.sh").chmod(0o755)
        os.symlink("/etc/hostname", tree / "link")
        (tree / "secret.log").write_text("ignored\n")
        (repo / ".git" / "info" / "exclude").write_text("*.log\n")
        self.run_tool("save")
        shutil.rmtree(tree)
        self.run_tool("save")  # the worktree is gone; its copy stays
        (ident, what), = self.copies("files", tree)
        self.assertEqual(what, "5 files, 2 deleted, 1 left out")
        shutil.rmtree(repo)  # restoring files needs only the store
        out = self.restore(ident)
        files = out / "files"
        self.assertEqual((files / "tracked.txt").read_text(), "edited\n")
        self.assertEqual((files / "new name.txt").read_text(), "old name.txt v1\n")
        self.assertEqual((files / odd).read_text(), "odd\n")
        self.assertTrue(os.access(files / "dir" / "new.sh", os.X_OK))
        self.assertEqual(os.readlink(files / "link"), "/etc/hostname")
        self.assertFalse((files / "big.bin").exists())
        self.assertFalse((files / "secret.log").exists())
        manifest = (out / "MANIFEST.txt").read_text()
        self.assertIn("deleted: files/doomed.txt\n", manifest)
        self.assertIn("deleted: files/old name.txt\n", manifest)
        self.assertIn("left out (5242881 bytes, over 5 MB): files/big.bin\n", manifest)

    def test_keeps_a_staged_version_that_differs_from_the_file(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("staged\n")
        self.git(repo, "add", "tracked.txt")
        (repo / "tracked.txt").write_text("later\n")
        (repo / "only-in-index.txt").write_text("index\n")
        self.git(repo, "add", "only-in-index.txt")
        (repo / "only-in-index.txt").unlink()
        self.run_tool("save")
        out = self.restore(self.copies("files", repo)[0][0])
        self.assertEqual((out / "files" / "tracked.txt").read_text(), "later\n")
        self.assertEqual((out / "staged" / "tracked.txt").read_text(), "staged\n")
        self.assertEqual((out / "staged" / "only-in-index.txt").read_text(), "index\n")

    def test_keeps_a_conflicted_file_and_never_reads_through_a_linked_folder(self):
        repo = self.repo()
        self.git(repo, "branch", "other")
        (repo / "tracked.txt").write_text("ours\n")
        self.git(repo, "commit", "-qam", "ours")
        self.git(repo, "checkout", "-q", "other")
        self.git(repo, "rm", "-q", "tracked.txt")
        self.git(repo, "commit", "-qm", "delete")
        self.git(repo, "checkout", "-q", "main")
        (repo / "sub").mkdir()
        self.commit(repo, "sub/in.txt", "inside")
        merge = subprocess.run(["git", "-C", str(repo), "merge", "other"], env=self.env,
                               capture_output=True)
        self.assertNotEqual(merge.returncode, 0)  # left unmerged: "deleted by them"
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "in.txt").write_text("not ours\n")
        shutil.rmtree(repo / "sub")
        os.symlink(outside, repo / "sub")
        self.run_tool("save")
        out = self.restore(self.copies("files", repo)[0][0])
        self.assertEqual((out / "files" / "tracked.txt").read_text(), "ours\n")
        self.assertEqual(os.readlink(out / "files" / "sub"), str(outside))
        self.assertIn("deleted: files/sub/in.txt\n", (out / "MANIFEST.txt").read_text())

    def test_restores_unpushed_commits_detached_heads_and_stashes(self):
        repo = self.repo()
        first = self.commit(repo, "one.txt", "one")
        tree = self.tmp / "tree"
        self.git(repo, "worktree", "add", "-q", "--detach", str(tree), "origin/main")
        detached = self.commit(tree, "loose.txt", "loose")
        (repo / "tracked.txt").write_text("stash me first\n")
        self.git(repo, "stash", "push", "-q")
        older = self.git(repo, "rev-parse", "stash@{0}")
        (repo / "tracked.txt").write_text("stash me second\n")
        self.git(repo, "stash", "push", "-q")
        self.run_tool("save")
        second = self.commit(repo, "two.txt", "two")  # the next pass adds only this
        self.run_tool("save")
        self.assertEqual(len(list((self.store / "packs").iterdir())), 2)
        ident, what = self.copies("commits", repo / ".git")[0]
        self.assertIn("4 tips", what)
        remote = self.tmp / "app-remote.git"
        shutil.rmtree(repo)
        shutil.rmtree(tree)

        # Without the source repository the history below comes from the remote.
        said = self.run_tool("restore", ident, str(self.tmp / "alone"), code=1)
        self.assertIn("--from", said)
        out = self.restore(ident, "--from", str(remote)) / "repo.git"
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), second)
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main~1"), first)
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/stash/1"), older)
        self.assertEqual(self.git(out, "show", "refs/restored/stash/1:tracked.txt"),
                         "stash me first")
        self.assertIn(detached, self.git(out, "for-each-ref", "refs/restored/worktree-head"))
        self.assertNotIn("remote.origin", self.git(out, "config", "--list", "--local"))

    def test_a_repository_without_a_remote_restores_from_the_store_alone(self):
        repo = self.repo(remote=False)
        head = self.git(repo, "rev-parse", "HEAD")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        shutil.rmtree(repo)
        out = self.restore(ident) / "repo.git"
        self.assertEqual(self.git(out, "log", "--format=%H", "refs/restored/heads/main"), head)

    def test_restore_works_when_clones_name_their_remote_something_else(self):
        repo = self.repo()
        head = self.commit(repo, "one.txt", "one")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        (self.home / ".gitconfig").write_text("[clone]\n\tdefaultRemoteName = upstream\n")
        out = self.restore(ident) / "repo.git"
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), head)
        self.assertEqual(self.git(out, "remote"), "")

    def test_a_sha256_repository_restores_from_the_store_alone(self):
        repo = self.roots / "long"
        self.git(self.tmp, "init", "-q", "-b", "main", "--object-format=sha256", str(repo))
        head = self.commit(repo, "one.txt", "one")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        shutil.rmtree(repo)
        out = self.restore(ident) / "repo.git"
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), head)

    def test_list_finds_a_worktree_named_with_a_trailing_slash(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("edited\n")
        self.run_tool("save")
        self.assertIn("\tfiles\t", self.run_tool("list", "--worktree", str(repo) + "/"))
        self.assertIn("no copies", self.run_tool("list", "--worktree", str(repo)[:-1] + "/"))

    def test_restore_writes_only_into_a_new_folder_outside_checkouts(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("edited\n")
        self.run_tool("save")
        ident = self.copies("files", repo)[0][0]
        full = self.tmp / "full"
        full.mkdir()
        (full / "mine").write_text("keep")
        for target in (full, repo, repo / "sub", self.store / "sub"):
            self.run_tool("restore", ident, str(target), code=1)
        self.assertEqual(os.listdir(full), ["mine"])
        self.assertFalse((repo / "sub").exists())
        self.run_tool("restore", "../../x", str(self.tmp / "no"), code=1)
        # An empty .git, as a sandbox can leave one, makes no checkout.
        (self.tmp / ".git").mkdir()
        self.run_tool("restore", ident, str(self.tmp / "out"))
        self.assertTrue((self.tmp / "out").is_dir())

    def test_saving_leaves_the_repository_byte_for_byte(self):
        repo = self.repo()
        self.commit(repo, "one.txt", "one")
        (repo / "tracked.txt").write_text("stashed\n")
        self.git(repo, "stash", "push", "-q")
        (repo / "tracked.txt").write_text("staged\n")
        self.git(repo, "add", "tracked.txt")
        (repo / "tracked.txt").write_text("later\n")
        (repo / "new.txt").write_text("new\n")
        os.utime(repo / "doomed.txt", (1, 1))  # stale stat data: status would refresh the index
        ran = self.tmp / "ran"
        hook = self.tmp / "hook.sh"
        hook.write_text("#!/bin/sh\necho ran >> '%s'\ncat\n" % ran)
        hook.chmod(0o755)
        (repo / ".git" / "info" / "attributes").write_text("*.txt filter=probe\n")
        self.git(repo, "config", "filter.probe.clean", str(hook))
        self.git(repo, "config", "filter.probe.required", "true")
        self.git(repo, "config", "core.fsmonitor", str(hook))
        before = self.snapshot(repo)
        self.run_tool("save")
        self.assertEqual(self.snapshot(repo), before)
        self.assertFalse(ran.exists())

    def test_a_partial_clone_is_not_made_to_fetch(self):
        source = self.repo("source", remote=False)
        self.git(source, "config", "uploadpack.allowFilter", "true")
        clone = self.roots / "partial"
        self.git(self.tmp, "clone", "-q", "--filter=blob:none", "--no-checkout",
                 source.as_uri(), str(clone))
        before = self.snapshot(clone / ".git" / "objects")
        self.run_tool("save")
        self.assertEqual(self.snapshot(clone / ".git" / "objects"), before)

    def test_a_broken_repository_does_not_stop_a_healthy_one(self):
        broken = self.repo("broken")
        healthy = self.repo("healthy")
        for repo in (broken, healthy):
            (repo / "tracked.txt").write_text("edited\n")
        (broken / ".git" / "index").write_bytes(b"not an index")
        (healthy / ".git" / "index.lock").write_text("")
        said = self.run_tool("save")
        self.assertIn("not saved: %s" % broken, said)
        self.assertEqual(self.copies("files", healthy)[0][1], "1 files, 0 deleted, 0 left out")
        self.assertEqual(self.copies("files", broken), [])

    def test_an_unchanged_worktree_adds_nothing(self):
        repo = self.repo()
        self.commit(repo, "one.txt", "one")
        (repo / "tracked.txt").write_text("edited\n")
        clean = self.repo("clean")
        self.run_tool("save")
        before = self.stored()
        said = self.run_tool("save")
        self.assertIn(" 0 new copies, 0 errors", said)
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.copies("files", clean) + self.copies("commits", clean / ".git"), [])

    def test_the_store_is_private(self):
        repo = self.repo()
        (repo / ".env").write_text("secret\n")
        self.commit(repo, "one.txt", "one")
        self.run_tool("save")
        for path in [self.store, *self.store.rglob("*")]:
            want = 0o700 if path.is_dir() else 0o600
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), want, path)

    def test_a_folder_that_is_not_a_store_is_left_alone(self):
        self.store.mkdir()
        (self.store / "mine").write_text("keep")
        self.assertIn("not a store", self.run_tool("save", code=1))
        self.run_tool("prune", code=1)
        self.assertEqual(os.listdir(self.store), ["mine"])

    def test_one_checkout_is_copied_on_request_and_says_how_to_get_it_back(self):
        repo, other = self.repo(), self.repo("other")
        self.assertEqual(self.run_tool("save", "--worktree", str(repo)), "")
        self.assertFalse(self.store.exists(), "a store no full pass prunes was started")
        self.run_tool("save")
        self.assertEqual(self.run_tool("save", "--worktree", str(repo)), "", "nothing to copy")

        (repo / "dir").mkdir()
        (repo / "tracked.txt").write_text("edited\n")
        (repo / "dir" / "new.txt").write_text("new\n")
        (other / "tracked.txt").write_text("not asked for\n")
        said = self.run_tool("save", "--worktree", str(repo / "dir"))
        self.assertIn("copied 2 changed files first.", said)
        (ident, content), = self.copies("files", repo)
        self.assertEqual(content, "2 files, 0 deleted, 0 left out")
        self.assertEqual(self.copies("files", other), [])
        self.assertIn("%s restore %s <new empty folder>" % (SCRIPT, ident), said)
        out = self.restore(ident)
        self.assertEqual((out / "files" / "tracked.txt").read_text(), "edited\n")
        self.assertEqual((out / "files" / "dir" / "new.txt").read_text(), "new\n")

        # The same state again is the same copy, for either kind of pass.
        self.assertIn(ident, self.run_tool("save", "--worktree", str(repo)))
        self.run_tool("save")
        self.assertEqual([i for i, _ in self.copies("files", repo)], [ident])

    def test_one_checkout_with_its_ignored_files_but_not_its_ignored_folders(self):
        repo = self.repo()
        self.run_tool("save")
        (repo / ".git" / "info" / "exclude").write_text(".env\nnode_modules\n")
        (repo / ".env").write_text("KEY=1\n")
        (repo / "node_modules").mkdir()
        (repo / "node_modules" / "a.js").write_text("a\n")
        self.assertEqual(self.run_tool("save", "--worktree", str(repo)), "")
        said = self.run_tool("save", "--worktree", str(repo), "--ignored")
        self.assertIn("copied 1 changed file first.", said)
        out = self.restore(self.copies("files", repo)[0][0])
        self.assertEqual((out / "files" / ".env").read_text(), "KEY=1\n")
        self.assertFalse((out / "files" / "node_modules").exists())

    def test_the_way_back_names_the_copy_just_made_and_not_a_later_one(self):
        repo = self.repo()
        self.run_tool("save")
        (repo / ".git" / "info" / "exclude").write_text(".env\n")
        (repo / ".env").write_text("KEY=1\n")
        (repo / "tracked.txt").write_text("edited\n")
        # A full pass, which takes no ignored files, copies the checkout in between.
        said = self.run_patched(
            "one = wc.save_worktree\n"
            "def both(store, repo, tree, others, ignored=False):\n"
            "    made = one(store, repo, tree, others, ignored)\n"
            "    one(store, repo, tree, others)\n"
            "    return made\n"
            "wc.save_worktree = both\n",
            "save", "--worktree", str(repo), "--ignored")
        self.assertGreater(len(self.copies("files", repo)), 1)
        out = self.restore(said.split(" restore ")[1].split()[0])
        self.assertEqual((out / "files" / ".env").read_text(), "KEY=1\n")

    def test_an_edit_made_during_the_copy_is_in_it(self):
        repo = self.repo()
        self.run_tool("save")
        (repo / "tracked.txt").write_text("edited\n")
        said = self.run_patched(
            "one, edits = wc.save_worktree, ['later\\n', 'last\\n']\n"
            "def edited(store, repo, tree, *rest):\n"
            "    made = one(store, repo, tree, *rest)\n"
            "    if edits:\n"
            "        open(tree['worktree'] + '/tracked.txt', 'w').write(edits.pop(0))\n"
            "    return made\n"
            "wc.save_worktree = edited\n",
            "save", "--worktree", str(repo))
        out = self.restore(said.split(" restore ")[1].split()[0])
        self.assertEqual((out / "files" / "tracked.txt").read_text(), "last\n")

    def test_a_staged_version_alone_is_worth_a_way_back(self):
        repo = self.repo()
        self.run_tool("save")
        (repo / "tracked.txt").write_text("staged\n")
        self.git(repo, "add", "tracked.txt")
        (repo / "tracked.txt").unlink()
        self.assertIn("copied 1 changed file first.", self.run_tool("save", "--worktree", str(repo)))

    def test_one_checkout_is_copied_while_a_full_pass_holds_the_store_but_not_while_it_prunes(self):
        repo = self.repo()
        self.run_tool("save")
        (repo / "tracked.txt").write_text("edited\n")
        with open(self.store / "lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("copied 1 changed file", self.run_tool("save", "--worktree", str(repo)))
        (repo / "tracked.txt").write_text("edited again\n")
        with open(self.store / "writers", "a") as pruning:
            fcntl.flock(pruning, fcntl.LOCK_EX)
            waiting = subprocess.Popen([sys.executable, "-I", str(SCRIPT), "save", "--worktree", str(repo)],
                                       env=self.env, stdout=subprocess.PIPE, text=True)
            with self.assertRaises(subprocess.TimeoutExpired):
                waiting.wait(1.5)
            self.assertEqual(len(self.copies("files", repo)), 1)
        self.assertIn("copied 1 changed file", waiting.communicate(timeout=60)[0])
        self.assertEqual(len(self.copies("files", repo)), 2)

    def test_a_second_run_leaves_the_store_to_the_first(self):
        repo = self.repo()
        self.run_tool("save")
        (repo / "tracked.txt").write_text("edited\n")
        with open(self.store / "lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("another run", self.run_tool("save"))
        self.assertEqual(self.copies("files", repo), [])

    def test_a_killed_run_leaves_the_earlier_copies_readable(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("first\n")
        self.run_tool("save")
        ident = self.copies("files", repo)[0][0]
        self.commit(repo, "one.txt", "one")
        (repo / "tracked.txt").write_text("second\n")
        # A git that kills the run while it is writing the commits' pack.
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "git"
        wrapper.write_text('#!/bin/sh\ncase " $* " in *" pack-objects "*) echo partial; '
                           'kill -9 $PPID; exit 1 ;; esac\nexec "%s" "$@"\n' % shutil.which("git"))
        wrapper.chmod(0o755)
        env = dict(self.env, PATH="%s%s%s" % (bin_dir, os.pathsep, self.env["PATH"]))
        self.run_tool("save", code=-signal.SIGKILL, env=env)
        self.assertTrue(os.listdir(self.store / "tmp"))
        out = self.restore(ident)
        self.assertEqual((out / "files" / "tracked.txt").read_text(), "first\n")
        self.run_tool("save")
        self.assertEqual(os.listdir(self.store / "tmp"), [])
        self.assertIn("1 unpushed commits", self.copies("commits", repo / ".git")[0][1])


    def recover(self, ident, remote, name="out"):
        """Restore a commits copy from the store and the remote's URL alone."""
        args = ("--from", remote.as_uri()) if remote else ()
        return self.restore(ident, *args, name=name) / "repo.git"

    def test_commits_a_remote_dropped_are_saved_though_no_tip_moved(self):
        for how in ("branch deleted", "remote removed"):
            with self.subTest(how):
                name = how.split()[1]
                repo = self.repo(name)
                self.git(repo, "checkout", "-q", "-b", "done")
                done = self.commit(repo, "done.txt", "done")
                self.git(repo, "push", "-q", "origin", "done")
                self.git(repo, "checkout", "-q", "-b", "keepme", "main")
                self.commit(repo, "keep.txt", "keep")
                self.run_tool("save")
                if how == "branch deleted":
                    self.git(repo, "push", "-q", "origin", "--delete", "done")
                else:
                    self.git(repo, "remote", "remove", "origin")
                self.run_tool("save")
                ident, _ = self.copies("commits", repo / ".git")[0]
                shutil.rmtree(repo)
                remote = self.tmp / (name + "-remote.git") if how == "branch deleted" else None
                out = self.recover(ident, remote, name="out-" + name)
                self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/done"), done)

    def test_a_bookmark_under_refs_remotes_does_not_count_as_pushed(self):
        repo = self.repo()
        mine = self.commit(repo, "mine.txt", "mine")
        self.git(repo, "update-ref", "refs/remotes/pr-merged/main", mine)
        self.run_tool("save")
        ident, _ = self.copies("commits", repo / ".git")[0]
        shutil.rmtree(repo)
        out = self.recover(ident, self.tmp / "app-remote.git")
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), mine)

    def test_a_ref_another_fetch_rule_fills_counts_as_pushed(self):
        repo = self.repo()
        self.git(repo, "config", "--add", "remote.origin.fetch", "+refs/pull/*/head:refs/remotes/pr/*")
        mine = self.commit(repo, "mine.txt", "mine")
        self.git(repo, "push", "-q", "origin", "main:refs/pull/7/head")
        self.git(repo, "fetch", "-q", "origin")
        self.assertEqual(self.git(repo, "rev-parse", "refs/remotes/pr/7"), mine)
        self.run_tool("save")
        self.assertEqual(self.copies("commits", repo / ".git"), [])

    def test_a_pushed_parent_the_remote_deleted_is_packed_again(self):
        repo = self.repo()
        self.git(repo, "checkout", "-q", "-b", "parent")
        parent = self.commit(repo, "parent.txt", "parent")
        self.git(repo, "push", "-q", "origin", "parent")
        self.git(repo, "checkout", "-q", "-b", "child")
        self.commit(repo, "child.txt", "child")
        self.git(repo, "branch", "-q", "-D", "parent")
        self.run_tool("save")
        self.git(repo, "push", "-q", "origin", "--delete", "parent")
        child = self.commit(repo, "more.txt", "more")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        shutil.rmtree(repo)
        out = self.recover(ident, self.tmp / "app-remote.git")
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/child"), child)
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/child~2"), parent)

    def test_a_partly_wiped_source_does_not_block_restore(self):
        repo = self.repo(remote=False)
        head = self.git(repo, "rev-parse", "HEAD")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        (repo / ".git" / "HEAD").unlink()
        out = self.restore(ident) / "repo.git"
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), head)


    def blob_of(self, text):
        name = hashlib.sha256(text.encode()).hexdigest()
        return self.store / "blobs" / name[:2] / name

    def test_a_damaged_blob_costs_one_file_and_the_next_save_repairs_it(self):
        repo = self.repo()
        for name in ("a.txt", "b.txt", "c.txt"):
            (repo / name).write_text(name + "\n")
            os.utime(repo / name, (1, 1))
        self.run_tool("save")
        ident = self.copies("files", repo)[0][0]
        self.blob_of("b.txt\n").write_bytes(b"x")
        said = self.run_tool("restore", ident, str(self.tmp / "hurt"), code=1)
        self.assertNotIn("Traceback", said)
        self.assertEqual(sorted(os.listdir(self.tmp / "hurt" / "files")), ["a.txt", "c.txt"])
        self.assertIn("NOT RESTORED", (self.tmp / "hurt" / "MANIFEST.txt").read_text())
        self.run_tool("save")
        self.assertEqual((self.restore(ident) / "files" / "b.txt").read_text(), "b.txt\n")

    def test_a_damaged_pack_is_named_and_not_built_on(self):
        repo = self.repo()
        first = self.commit(repo, "one.txt", "one")
        self.run_tool("save")
        pack, = (self.store / "packs").iterdir()
        good = pack.read_bytes()
        pack.write_bytes(good[:-30] + bytes(30))
        ident = self.copies("commits", repo / ".git")[0][0]
        said = self.run_tool("restore", ident, str(self.tmp / "hurt"), code=1)
        self.assertNotIn("Traceback", said)
        self.assertIn("damaged pack " + pack.name, said)
        second = self.commit(repo, "two.txt", "two")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        shutil.rmtree(repo)
        out = self.recover(ident, self.tmp / "app-remote.git")
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), second)
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main~1"), first)

    def test_an_emptied_pack_is_written_again_though_nothing_moved(self):
        repo = self.repo(remote=False)
        self.run_tool("save")
        pack, = (self.store / "packs").iterdir()
        pack.write_bytes(b"")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        shutil.rmtree(repo)
        self.recover(ident, None)

    def test_an_unreadable_record_does_not_keep_data_for_ever(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("secret\n")
        self.run_tool("save")
        record, = (self.store / "copies").rglob("*.json")
        record.write_bytes(b"")
        (self.store / "copies" / ".DS_Store").write_bytes(b"x")
        blob = self.blob_of("secret\n")
        (repo / "tracked.txt").write_text("tracked.txt v1\n")
        self.assertIn("stored data kept", self.run_tool("prune"))  # young: may be all there is
        self.assertTrue(blob.exists())
        self.age(8)
        self.assertNotIn("stored data kept", self.run_tool("prune"))
        self.assertFalse(record.exists())
        self.assertFalse(blob.exists())


    def test_a_bad_detached_head_does_not_drop_the_other_commits(self):
        repo = self.repo()
        head = self.commit(repo, "one.txt", "one")
        tree = self.tmp / "tree"
        self.git(repo, "worktree", "add", "-q", "--detach", str(tree))
        (repo / ".git" / "worktrees" / "tree" / "HEAD").write_text("1" * 40 + "\n")
        said = self.run_tool("save")
        self.assertIn("worktree-head of %s names a missing commit" % tree, said)
        ident = self.copies("commits", repo / ".git")[0][0]
        out = self.recover(ident, self.tmp / "app-remote.git")
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), head)

    def test_a_store_that_cannot_be_written_fails_the_pass(self):
        repo = self.repo()
        self.repo("clean")
        self.run_tool("save")
        (repo / "tracked.txt").write_text("edited\n")
        blobs = self.store / "blobs"
        blobs.chmod(0o500)
        self.addCleanup(blobs.chmod, 0o700)
        self.assertIn("cannot write the store", self.run_tool("save", code=1))

    def test_finding_no_repository_fails_the_pass(self):
        self.run_tool("save", code=1)

    def test_checkouts_git_lists_elsewhere_are_copied(self):
        repo = self.repo()
        trees = self.tmp / "trees"
        self.git(repo, "worktree", "add", "-q", "-b", "feature", str(trees / "before"))
        (trees / "before").rename(trees / "after")
        split = self.roots / "split"
        self.git(self.tmp, "clone", "-q", "--separate-git-dir", str(self.tmp / "split.git"),
                 str(self.tmp / "app-remote.git"), str(split))
        stranger = trees / "stranger"
        self.git(self.tmp, "clone", "-q", str(self.tmp / "app-remote.git"), str(stranger))
        for checkout in (trees / "after", split, stranger):
            (checkout / "new.txt").write_text(checkout.name + "\n")
        self.run_tool("save")
        for n, checkout in enumerate((trees / "after", split)):
            (ident, _), = self.copies("files", checkout)
            out = self.restore(ident, name="out%d" % n)
            self.assertEqual((out / "files" / "new.txt").read_text(), checkout.name + "\n")
        self.assertEqual(self.copies("files", stranger), [])  # another repository, outside ROOT

    def test_a_branch_that_cannot_be_packed_costs_only_itself(self):
        repo = self.repo()
        self.git(repo, "checkout", "-q", "-b", "broken")
        (repo / "folder").mkdir()
        self.commit(repo, "folder/lost.txt", "lost")
        lost = self.git(repo, "rev-parse", "HEAD:folder")
        self.git(repo, "checkout", "-q", "main")
        good = self.commit(repo, "good.txt", "good")
        (repo / ".git" / "objects" / lost[:2] / lost[2:]).unlink()
        said = self.run_tool("save")
        self.assertIn("heads/broken lacks part of its history or files", said)
        ident = self.copies("commits", repo / ".git")[0][0]
        self.assertIn("the last pass did not save: %s: heads/broken" % (repo / ".git"), self.run_tool("list"))
        self.git(repo, "branch", "-qD", "broken")
        self.run_tool("save")
        self.assertNotIn("the last pass did not save", self.run_tool("list"))
        shutil.rmtree(repo)
        out = self.recover(ident, self.tmp / "app-remote.git")
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), good)

    def test_a_partial_clone_keeps_saving_after_a_remote_branch_goes(self):
        seed = self.repo("seed")
        origin = self.tmp / "seed-remote.git"
        self.git(origin, "config", "uploadpack.allowFilter", "true")
        self.git(seed, "checkout", "-q", "-b", "gone")
        self.commit(seed, "f", "one")
        self.commit(seed, "f", "two")
        self.git(seed, "push", "-q", "origin", "gone")
        self.git(self.roots, "clone", "-q", "--filter=blob:none", "file://%s" % origin, "partial")
        repo = self.roots / "partial"
        self.git(repo, "checkout", "-q", "-b", "on-gone", "origin/gone")
        self.git(repo, "checkout", "-q", "-b", "mine", "origin/main")
        self.run_tool("save")
        self.git(seed, "push", "-q", "origin", ":gone")
        self.git(repo, "fetch", "-q", "--prune")
        mine = self.commit(repo, "mine.txt", "mine")
        self.assertIn("heads/on-gone lacks part", self.run_tool("save"))
        ident = self.copies("commits", repo / ".git")[0][0]
        out = self.recover(ident, origin)
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/mine"), mine)

    def test_a_bitmap_does_not_leave_a_file_out_of_the_pack(self):
        repo = self.repo()
        self.git(repo, "checkout", "-q", "-b", "other")
        self.commit(repo, "shared.txt", "\n".join(map(str, range(500))))
        self.git(repo, "push", "-q", "origin", "other")
        self.git(repo, "checkout", "-q", "main")
        self.git(repo, "branch", "-qD", "other")
        self.git(repo, "repack", "-adbq")
        self.git(repo, "checkout", "-q", "origin/other", "--", "shared.txt")
        self.git(repo, "commit", "-qm", "take the file only")
        self.run_tool("save")
        self.git(repo, "push", "-q", "origin", ":other")
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        origin = self.tmp / "app-remote.git"
        self.git(origin, "gc", "-q", "--prune=now")
        shutil.rmtree(repo)
        out = self.recover(ident, origin)
        self.assertIn("499", self.git(out, "show", "refs/restored/heads/main:shared.txt"))

    def test_a_branch_name_that_is_not_utf8_does_not_stop_restore(self):
        repo = self.repo()
        head = self.commit(repo, "one.txt", "one")
        for name in (b"b-\xe9", b"zz-after"):
            subprocess.run([b"git", b"-C", os.fsencode(repo), b"branch", name], env=self.env, check=True)
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        self.run_tool("restore", ident, str(self.tmp / "out"), env=dict(self.env, PYTHONIOENCODING="utf-8:strict"))
        self.assertEqual(self.git(self.tmp / "out" / "repo.git", "rev-parse", "refs/restored/heads/zz-after"), head)

    def test_a_pack_damaged_in_place_is_found_and_written_again(self):
        repo = self.repo(remote=False)
        self.run_tool("save")
        pack, = (self.store / "packs").iterdir()
        good = pack.read_bytes()
        pack.write_bytes(good[:-30] + bytes(30))
        os.utime(self.store / "pruned", (1, 1))  # packs are read back when a prune is due
        self.run_tool("save")
        ident = self.copies("commits", repo / ".git")[0][0]
        shutil.rmtree(repo)
        self.recover(ident, None)

    def test_a_credential_in_a_remote_address_is_not_stored(self):
        repo = self.repo()
        self.commit(repo, "one.txt", "one")
        for n, url in enumerate(("HTTPS://u:SECRET@example.invalid/a", "https://u:SEC/RET@example.invalid/b",
                                 "https://example.invalid/c?private_token=SECRET", "hg::https://SECRET@example.invalid/d",
                                 "u:SECRET@example.invalid:e", "git@example.invalid:kept/f")):
            self.git(repo, "config", "remote.name with space %d.url" % n, url)
        self.run_tool("save")
        record = b"".join(p.read_bytes() for p in (self.store / "copies").rglob("*.json"))
        self.assertNotIn(b"SEC", record)
        self.assertNotIn(b"RET", record)
        for kept in (b'"git@example.invalid:kept/f"', b'"HTTPS://example.invalid/a"', b'"https://example.invalid/c"'):
            self.assertIn(kept, record)

    def test_a_stash_without_a_reflog_is_saved(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("stashed\n")
        self.git(repo, "stash", "-q")
        stash = self.git(repo, "rev-parse", "refs/stash")
        (repo / ".git" / "logs" / "refs" / "stash").unlink()
        self.run_tool("save")
        out = self.recover(self.copies("commits", repo / ".git")[0][0], None)
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/stash/0"), stash)

    def test_a_removed_worktrees_commits_are_found_by_its_path(self):
        repo = self.repo()
        tree = self.tmp / "wt-feature"
        self.git(repo, "worktree", "add", "-q", "--detach", str(tree))
        loose = self.commit(tree, "loose.txt", "loose")
        self.run_tool("save")
        self.git(repo, "worktree", "remove", str(tree))
        self.run_tool("save")
        rows = [line.split("\t") for line in
                self.run_tool("list", "--worktree", "wt-feature").splitlines()]
        found = [r[0] for r in rows if len(r) == 6 and r[3] == "commits"]
        self.assertEqual(len(found), 1, rows)
        said = self.run_tool("restore", found[0], str(self.tmp / "out"))
        self.assertIn("%s refs/restored/worktree-head/" % loose, said)
        self.assertIn("(worktree %s)" % tree, said)

    def test_commits_in_a_clean_tree_add_no_empty_copies(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("edited\n")
        self.run_tool("save")
        self.git(repo, "commit", "-qam", "done")
        self.run_tool("save")
        for n in range(3):
            self.commit(repo, "n%d.txt" % n, "n%d" % n)
            self.run_tool("save")
        self.assertEqual([what.split()[0] for _, what in self.copies("files", repo)], ["0", "1"])

    def test_a_filter_named_with_an_equals_sign_does_not_run(self):
        repo = self.repo()
        ran = self.tmp / "ran"
        hook = self.tmp / "hook.sh"
        hook.write_text("#!/bin/sh\necho ran >> '%s'\ncat\n" % ran)
        hook.chmod(0o755)
        (repo / ".git" / "info" / "attributes").write_text("*.txt filter=a=b\n")
        self.git(repo, "config", "filter.a=b.clean", str(hook))
        os.utime(repo / "doomed.txt", (1, 1))
        self.run_tool("save")
        self.assertFalse(ran.exists())

    def test_an_old_git_without_worktree_list_z_still_saves(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("edited\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        wrapper = bin_dir / "git"
        wrapper.write_text('#!/bin/sh\ncase " $* " in *" worktree list --porcelain -z "*) '
                           'echo "error: unknown switch" >&2; exit 129 ;; esac\n'
                           'exec "%s" "$@"\n' % shutil.which("git"))
        wrapper.chmod(0o755)
        path = "%s%s%s" % (bin_dir, os.pathsep, self.env["PATH"])
        self.run_tool("save", env=dict(self.env, PATH=path))
        self.assertEqual(len(self.copies("files", repo)), 1)

    @unittest.skipIf(os.geteuid() == 0, "root reads a mode-000 folder")
    def test_a_folder_that_cannot_be_read_is_named_in_the_copy(self):
        repo = self.repo()
        (repo / "locked").mkdir()
        (repo / "locked" / "x").write_text("x\n")
        (repo / "locked").chmod(0)
        self.addCleanup((repo / "locked").chmod, 0o700)
        self.run_tool("save")
        ident, what = (self.copies("files", repo) or [("", "")])[0]
        self.assertEqual(what, "0 files, 0 deleted, 1 left out")
        self.assertIn("left out (Permission denied): files/locked\n",
                      (self.restore(ident) / "MANIFEST.txt").read_text())


    def run_patched(self, patch, *args):
        """The tool with one thing changed from inside, for what a test cannot time."""
        code = ("import importlib.util, os, sys\n"
                "spec = importlib.util.spec_from_file_location('wc', sys.argv[1])\n"
                "wc = importlib.util.module_from_spec(spec); spec.loader.exec_module(wc)\n"
                + patch + "sys.exit(wc.main(sys.argv[2:]))\n")
        done = subprocess.run([sys.executable, "-I", "-c", code, str(SCRIPT), *args],
                              env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_list_survives_a_copy_pruned_while_it_reads(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("edited\n")
        self.run_tool("save")
        self.run_patched("load = wc.Store.load\n"
                         "def gone(self, key, name):\n"
                         "    record = load(self, key, name)\n"
                         "    os.unlink(self.at('copies', key, name))\n"
                         "    return record\n"
                         "wc.Store.load = gone\n", "list")

    def test_a_long_pack_chain_starts_over(self):
        repo = self.repo()
        for n in range(4):
            head = self.commit(repo, "n%d.txt" % n, "n%d" % n)
            self.run_patched("wc.MAX_CHAIN = 2\n", "save")
        ident = self.copies("commits", repo / ".git")[0][0]
        newest = max((self.store / "copies").rglob("*.json"), key=lambda p: p.stat().st_mtime_ns)
        self.assertLessEqual(len(json.loads(newest.read_text())["packs"]), 2)
        shutil.rmtree(repo)
        out = self.recover(ident, self.tmp / "app-remote.git")
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/main"), head)

    def test_a_keep_days_that_is_not_a_positive_number_is_not_obeyed(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("last words\n")
        self.run_tool("save")
        shutil.rmtree(repo)
        for bad in ("0", "-1", "7d"):
            said = self.run_tool("prune", env=dict(self.env, WORK_COPIES_KEEP_DAYS=bad))
            self.assertIn("using 7", said)
        self.assertEqual(len(self.copies("files", repo)), 1)

    def test_settings_come_from_the_overlay_as_under_the_timer(self):
        overlay = self.home / ".config" / "hov-stack"
        overlay.mkdir(parents=True)
        self.store = self.tmp / "elsewhere"
        (overlay / "env").write_text("WORK_COPIES_DIR='%s'\nWORK_COPIES_KEEP_DAYS=30\n"
                                     % self.store)
        del self.env["WORK_COPIES_DIR"]
        repo = self.repo()
        (repo / "tracked.txt").write_text("edited\n")
        self.run_tool("save")
        shutil.rmtree(repo)
        self.age(8)
        self.run_tool("prune")
        self.assertEqual(len(self.copies("files", repo)), 1)

    def test_a_rebase_stopped_on_a_conflict_is_still_saved(self):
        repo = self.repo()
        self.git(repo, "checkout", "-q", "-b", "side")
        mine = self.commit(repo, "tracked.txt", "mine")
        self.git(repo, "checkout", "-q", "main")
        self.commit(repo, "tracked.txt", "theirs")
        stopped = subprocess.run(["git", "-C", str(repo), "rebase", "main", "side"],
                                 env=self.env, capture_output=True)
        self.assertNotEqual(stopped.returncode, 0)
        self.run_tool("save")
        ident = self.copies("files", repo)[0][0]
        self.assertIn("<<<<<<<", (self.restore(ident) / "files" / "tracked.txt").read_text())
        ident = self.copies("commits", repo / ".git")[0][0]
        out = self.recover(ident, self.tmp / "app-remote.git", name="commits")
        self.assertEqual(self.git(out, "rev-parse", "refs/restored/heads/side"), mine)


    def age(self, days):
        then = time.time() - days * 86400
        for record in (self.store / "copies").rglob("*.json*"):
            os.utime(record, (then, then))

    def test_the_first_pass_after_a_long_gap_keeps_the_only_copy_of_lost_work(self):
        repo = self.repo()
        tree = self.tmp / "tree"
        self.git(repo, "worktree", "add", "-q", "-b", "side", str(tree))
        (repo / "tracked.txt").write_text("reset away\n")
        (tree / "tracked.txt").write_text("removed with its worktree\n")
        self.run_tool("save")
        self.age(8)  # no pass ran for longer than the keep time
        os.utime(self.store / "pruned", (1, 1))
        self.git(repo, "checkout", "-q", "--", "tracked.txt")
        shutil.rmtree(tree)
        self.run_tool("save")
        for path, text in ((repo, "reset away\n"), (tree, "removed with its worktree\n")):
            ident = [i for i, what in self.copies("files", path) if what.startswith("1 files")]
            self.assertEqual(len(ident), 1, path)
            out = self.restore(ident[0], name="out-" + path.name)
            self.assertEqual((out / "files" / "tracked.txt").read_text(), text)
        self.age(6)
        self.run_tool("prune")
        self.assertEqual(len(self.copies("files", tree)), 1)
        self.age(8)
        self.run_tool("prune")
        self.assertEqual(self.copies("files", tree), [])
        self.assertEqual([what for _, what in self.copies("files", repo)],
                         ["0 files, 0 deleted, 0 left out"])

    def test_a_copy_that_was_current_again_gets_its_full_age_again(self):
        repo = self.repo()
        tree = self.tmp / "tree"
        self.git(repo, "worktree", "add", "-q", "-b", "side", str(tree))
        (tree / "tracked.txt").write_text("twice lost\n")
        self.run_tool("save")
        shutil.move(tree, self.tmp / "away")
        self.run_tool("prune")
        for note in (self.store / "copies").rglob("*.left"):
            os.utime(note, (1, 1))
        shutil.move(self.tmp / "away", tree)
        self.run_tool("save")  # current again, then lost before another prune
        then = time.time() - 8 * 86400
        for record in (self.store / "copies").rglob("*.json"):
            os.utime(record, (then, then))
        shutil.rmtree(tree)
        self.run_tool("prune")
        self.assertEqual(len(self.copies("files", tree)), 1)

    def test_old_copies_go_and_current_ones_stay(self):
        repo = self.repo()
        gone = self.repo("gone")
        (repo / "tracked.txt").write_text("old\n")
        (gone / "tracked.txt").write_text("last words\n")
        self.run_tool("save")
        (repo / "tracked.txt").write_text("new\n")
        self.run_tool("save")
        shutil.rmtree(gone)
        self.age(6)
        self.run_tool("prune")
        self.assertEqual(len(self.copies("files", repo)), 2)
        self.assertEqual(len(self.copies("files", gone)), 1)  # kept for the full age
        self.age(8)
        blobs = len(list((self.store / "blobs").rglob("?" * 64)))
        self.run_tool("prune")
        (ident, _), = self.copies("files", repo)  # the newest of a live worktree stays
        self.assertEqual(self.copies("files", gone), [])
        self.assertEqual(len(list((self.store / "blobs").rglob("?" * 64))), blobs - 2)
        self.assertEqual((self.restore(ident) / "files" / "tracked.txt").read_text(), "new\n")

    def test_prune_deletes_nothing_outside_the_store(self):
        repo = self.repo()
        (repo / "tracked.txt").write_text("edited\n")
        self.run_tool("save")
        outside = self.tmp / "outside"
        (outside / "ab").mkdir(parents=True)
        planted = [outside / ("a" * 64), outside / "ab" / ("b" * 64),
                   outside / "20000101T000000000000Z.json"]
        for path in planted:
            path.write_text('{"kind": "files", "path": "/nowhere"}')
            os.utime(path, (1, 1))
        os.symlink(outside, self.store / "copies" / ("c" * 16))
        os.symlink(outside, self.store / "blobs" / "cd")
        os.symlink(planted[0], self.store / "packs" / ("d" * 64))
        (self.store / "pruned").unlink()
        os.symlink(planted[1], self.store / "pruned")
        before = planted[1].read_text()
        self.age(30)
        self.assertIn("stored data kept", self.run_tool("prune"))
        self.assertEqual([p.exists() for p in planted], [True] * 3)
        os.unlink(self.store / "copies" / ("c" * 16))
        self.assertIn("blobs/cd is not a folder", self.run_tool("prune"))
        self.assertEqual([p.exists() for p in planted], [True] * 3)
        self.assertFalse(os.path.lexists(self.store / "packs" / ("d" * 64)))  # the link, not its file
        self.assertEqual(planted[1].read_text(), before)
        # A store folder replaced by a link is refused, not followed.
        shutil.rmtree(self.store / "copies")
        os.symlink(outside, self.store / "copies")
        self.run_tool("prune", code=1)
        self.assertEqual([p.exists() for p in planted], [True] * 3)


if __name__ == "__main__":
    unittest.main()
