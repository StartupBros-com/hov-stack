"""Tests for the link hov keeps pointed at the installed copy (follow_install, hov-stack#1138). Stdlib unittest only.

Each test builds a Claude Code config folder of its own, laid out as a marketplace install leaves it: version folders
under `plugins/cache/<marketplace>/hov/`, each with a copy of this plugin's script and a VERSION of its own, and
`plugins/installed_plugins.json` naming one of them. `HOV_BIN_LINK` points hov at a link in the test's folder, so no
run here reads or changes the real `~/.local/bin/hov`. The planted negatives are the cases the issue names: a link
to a checkout, a regular file, a link into another plugin's folder, a record naming a folder that does not exist.
"""

from __future__ import annotations

import errno
import importlib.machinery
import importlib.util
import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from test_relay import ENV_BIN, PY, SID_B, Host

HOV = Path(__file__).resolve().parents[1] / "scripts" / "hov"
MARKET = "mkt"


def load_hov():
    loader = importlib.machinery.SourceFileLoader("hov_follow_mod", str(HOV))
    spec = importlib.util.spec_from_loader("hov_follow_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Layout:
    """A scratch config folder with hov installed from one marketplace, and a link to keep pointed at it."""

    def __init__(self, root: Path):
        self.root = root
        self.config = root / "config"
        self.plugins = self.config / "plugins"
        self.cache = self.plugins / "cache" / MARKET / "hov"
        self.cache.mkdir(parents=True)
        self.bindir = root / "bin"
        self.bindir.mkdir()
        self.link = self.bindir / "hov"
        self.state = root / "state"
        self.state.mkdir()

    def version(self, ver: str, folder: Path | None = None) -> Path:
        """A copy of the plugin at `folder` (by default the cache's `<ver>` folder); returns its script."""
        plug = folder or self.cache / ver
        (plug / "scripts").mkdir(parents=True)
        shutil.copy(HOV, plug / "scripts" / "hov")
        (plug / "VERSION").write_text(ver + "\n")
        return plug / "scripts" / "hov"

    def record(self, *entries: dict, key: str = f"hov@{MARKET}") -> None:
        """Write installed_plugins.json as Claude Code does: a version and, per plugin, a list of installs."""
        tmp = self.plugins / "installed_plugins.json.tmp"
        tmp.write_text(json.dumps({"version": 2, "plugins": {key: list(entries)}}))
        os.replace(tmp, self.plugins / "installed_plugins.json")

    def entry(self, ver: str, scope: str = "user", path: Path | None = None) -> dict:
        return {"scope": scope, "installPath": str(path or self.cache / ver), "version": ver,
                "installedAt": "2026-12-05T00:00:00.000Z", "lastUpdated": "2026-12-05T00:00:00.000Z", "gitCommitSha": "0" * 40}

    def env(self, **more) -> dict:
        return {"PATH": os.environ.get("PATH", ""), "HOV_STATE_DIR": str(self.state), "HOV_HOST": "testhost",
                "HOV_AGENTS_CMD": f"{shutil.which('cat')} {self.root / 'agents.json'}", "HOV_BIN_LINK": str(self.link),
                "CLAUDE_CONFIG_DIR": str(self.config), **more}

    def hov(self, *args, script: Path = HOV, stdin: str | None = None, **env) -> subprocess.CompletedProcess:
        (self.root / "agents.json").write_text("[]")
        return subprocess.run([PY, "-I", str(script), *args], check=False, input=stdin, capture_output=True, text=True,
                              env=self.env(**env), timeout=60)

    def log(self) -> str:
        p = self.state / "hov.log"
        return p.read_text() if p.exists() else ""


class FollowCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Layout(Path(tmp.name))

    def snapshot(self, path: Path):
        """Everything about `path` a repoint could change: kind, target or bytes, mode."""
        st = os.lstat(path)
        return (path.is_symlink(), os.readlink(path) if path.is_symlink() else path.read_bytes(), st.st_mode)

    # repointed

    def test_a_command_repoints_a_link_into_an_older_version_folder(self):
        old, new = self.t.version("9.9.1"), self.t.version("9.9.2")
        self.t.link.symlink_to(old)
        self.t.record(self.t.entry("9.9.2"))
        res = self.t.hov("whoami", script=self.t.link)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(os.readlink(self.t.link), str(new))
        self.assertIn(f"bin-link-follow link={self.t.link} from={old} to={new}", self.t.log())
        self.assertEqual(self.t.hov("--version", script=self.t.link).stdout.strip(), "hov 9.9.2")
        # once: a second run finds the link where it belongs and logs nothing more
        self.t.hov("whoami", script=self.t.link)
        self.assertEqual(self.t.log().count("bin-link-follow"), 1)
        self.assertEqual([p.name for p in self.t.bindir.iterdir()], ["hov"], "the swap leaves no temporary link behind")

    def test_the_session_start_hook_repoints_a_link_whose_folder_claude_code_removed(self):
        """Day 14: Claude Code has deleted the old version folder, so the link dangles and nothing can run through
        it. The installed copy's SessionStart hook, which Claude Code runs from the new folder, repoints it."""
        old, new = self.t.version("9.9.1"), self.t.version("9.9.2")
        self.t.link.symlink_to(old)
        self.t.record(self.t.entry("9.9.2"))
        shutil.rmtree(self.t.cache / "9.9.1")
        self.assertFalse(self.t.link.exists())
        payload = json.dumps({"session_id": "aaaaaaaa-1111-2222-3333-444444444444", "cwd": str(self.t.root), "hook_event_name": "SessionStart"})
        res = self.t.hov("hook", "SessionStart", script=new, stdin=payload)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(os.readlink(self.t.link), str(new))

    def test_a_relative_link_is_read_from_its_own_folder(self):
        self.t.version("9.9.1")
        new = self.t.version("9.9.2")
        self.t.link.symlink_to(os.path.relpath(self.t.cache / "9.9.1" / "scripts" / "hov", self.t.bindir))
        self.t.record(self.t.entry("9.9.2"))
        self.t.hov("whoami")
        self.assertEqual(os.readlink(self.t.link), str(new))

    def test_a_link_to_the_installed_copy_is_left_alone(self):
        self.t.version("9.9.2")
        self.t.link.symlink_to(self.t.cache / "9.9.2" / "scripts" / "hov")
        self.t.record(self.t.entry("9.9.2"))
        before = self.snapshot(self.t.link)
        self.t.hov("whoami")
        self.assertEqual(self.snapshot(self.t.link), before)
        self.assertNotIn("bin-link-follow", self.t.log())

    # planted negatives: each must leave the path exactly as it was

    def assert_untouched(self, msg: str) -> None:
        before = self.snapshot(self.t.link) if os.path.lexists(self.t.link) else None
        res = self.t.hov("whoami")
        self.assertEqual(res.returncode, 0, res.stderr)
        after = self.snapshot(self.t.link) if os.path.lexists(self.t.link) else None
        self.assertEqual(after, before, msg)
        self.assertNotIn("bin-link-follow link=", self.t.log(), msg)

    def test_a_link_to_a_checkout_is_never_repointed(self):
        checkout = self.t.version("9.9.1", folder=self.t.root / "hov-stack" / "plugins" / "hov")
        self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"))
        self.t.link.symlink_to(checkout)
        self.assert_untouched("a development host's link to its checkout")

    def test_a_link_spelled_through_a_symlinked_folder_into_a_checkout_is_never_repointed(self):
        """#1148: `<old>/scripts/jump/../hov`, with `jump` a symlink to `<checkout>/scripts/child`. Read as written the
        text names a cache version folder, but the link runs the checkout's hov, so it is left as it is."""
        old = self.t.version("9.9.1")
        self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"))
        checkout = self.t.version("9.9.0", folder=self.t.root / "hov-stack" / "plugins" / "hov")
        (checkout.parent / "child").mkdir()
        (old.parent / "jump").symlink_to(checkout.parent / "child")
        self.t.link.symlink_to(f"{old.parent / 'jump'}/../hov")
        self.assertEqual(os.path.realpath(self.t.link), os.path.realpath(checkout), "the layout: the link runs the checkout")
        self.assert_untouched("a link whose text names a cache folder but which runs a checkout")

    def test_a_regular_file_is_never_replaced(self):
        self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"))
        shutil.copy(HOV, self.t.link)
        self.t.link.chmod(0o755)
        self.assert_untouched("a copied script at the link's path")

    def test_a_link_into_another_plugins_folder_is_not_followed(self):
        other = self.t.version("9.9.1", folder=self.t.plugins / "cache" / MARKET / "other" / "9.9.1")
        self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"))
        self.t.link.symlink_to(other)
        self.assert_untouched("a link into another plugin's version folder")

    def test_a_record_naming_another_plugins_folder_is_not_linked_to(self):
        old = self.t.version("9.9.1")
        elsewhere = self.t.version("9.9.2", folder=self.t.plugins / "cache" / MARKET / "other" / "9.9.2")
        self.t.record(self.t.entry("9.9.2", path=elsewhere.parent.parent))
        self.t.link.symlink_to(old)
        self.assert_untouched("an installPath outside hov's own cache folder")

    def test_a_record_naming_a_folder_that_does_not_exist_is_not_linked_to(self):
        old = self.t.version("9.9.1")
        self.t.record(self.t.entry("9.9.2"))  # no 9.9.2 folder on disk
        self.t.link.symlink_to(old)
        self.assert_untouched("an installPath with no script")

    def test_two_user_installs_or_only_a_project_install_are_left_to_the_user(self):
        old = self.t.version("9.9.1")
        self.t.version("9.9.2")
        self.t.version("9.9.3")
        self.t.link.symlink_to(old)
        self.t.record(self.t.entry("9.9.2"), self.t.entry("9.9.3"))
        self.assert_untouched("two user-scope installs: which one is not hov's to choose")
        self.t.record(self.t.entry("9.9.2", scope="project"))
        self.assert_untouched("project-scope installs are not changed")

    def test_a_record_under_another_marketplace_is_not_read(self):
        old = self.t.version("9.9.1")
        self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"), key="hov@elsewhere")
        self.t.link.symlink_to(old)
        self.assert_untouched("the link's folder names marketplace mkt; a record for hov@elsewhere is not its record")

    def test_a_missing_link_is_not_created_and_an_empty_setting_keeps_no_link(self):
        self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"))
        self.assert_untouched("no link at the path")
        self.assertFalse(os.path.lexists(self.t.link))
        old = self.t.version("9.9.1")
        self.t.link.symlink_to(old)
        res = self.t.hov("whoami", HOV_BIN_LINK="")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(os.readlink(self.t.link), str(old))

    def test_a_junk_record_changes_no_command_output(self):
        """The check runs before every command: no record it can meet may change what the command prints or its
        exit status. Planted: unreadable JSON, the wrong shapes, and nesting deep enough to break the parser."""
        old = self.t.version("9.9.1")
        self.t.version("9.9.2")
        self.t.link.symlink_to(old)
        (self.t.plugins / "installed_plugins.json").write_text("[]")
        baseline = self.t.hov("whoami", "--json")
        self.assertEqual(baseline.returncode, 0, baseline.stderr)
        junk = ["{", "null", "[]", '{"plugins": []}', '{"plugins": {"hov@mkt": {"scope": "user"}}}',
                '{"plugins": {"hov@mkt": [{"scope": "user", "installPath": 7}]}}',
                '{"plugins": {"hov@mkt": [null]}}', "[" * 200000 + "]" * 200000]
        for text in junk:
            with self.subTest(text=text[:40]):
                (self.t.plugins / "installed_plugins.json").write_text(text)
                res = self.t.hov("whoami", "--json")
                self.assertEqual((res.returncode, res.stdout), (baseline.returncode, baseline.stdout), res.stderr)
                self.assertEqual(os.readlink(self.t.link), str(old))

    def test_a_link_that_cannot_be_replaced_is_logged_once_per_process(self):
        old = self.t.version("9.9.1")
        self.t.version("9.9.2")
        self.t.link.symlink_to(old)
        self.t.record(self.t.entry("9.9.2"))
        mod = load_hov()
        with mock.patch.dict(os.environ, self.t.env(), clear=True), \
                mock.patch.object(mod.os, "symlink", side_effect=PermissionError(13, "Permission denied")):
            self.assertIsNone(mod.follow_install())
            self.assertIsNone(mod.follow_install())
        self.assertEqual(self.t.log().count("bin-link-follow-failed"), 1, self.t.log())
        self.assertEqual(os.readlink(self.t.link), str(old))

    # another writer at the path while hov moves it (#1141): a barrier just before the swap

    def race(self, put):
        """Run follow_install with `put(link)` called at the last moment before hov's swap, as another writer would.
        Returns what follow_install returned."""
        mod = load_hov()
        real = mod.exchange
        calls = []

        def racing(a, b):
            if not calls:
                put(self.t.link)
            calls.append((a, b))
            return real(a, b)

        with mock.patch.dict(os.environ, self.t.env(), clear=True), mock.patch.object(mod, "exchange", racing):
            return mod.follow_install()

    def old_and_new(self):
        old, new = self.t.version("9.9.1"), self.t.version("9.9.2")
        self.t.link.symlink_to(old)
        self.t.record(self.t.entry("9.9.2"))
        return old, new

    def put_atomically(self, link: Path, make) -> None:
        aside = link.with_name(".writer-tmp")
        make(aside)
        os.replace(aside, link)

    def test_a_file_put_at_the_link_while_hov_moves_it_is_kept(self):
        self.old_and_new()
        wrapper = b"#!/bin/sh\nexec /opt/hov/bin/hov \"$@\"\n"
        res = self.race(lambda link: self.put_atomically(link, lambda p: p.write_bytes(wrapper)))
        self.assertIsNone(res)
        self.assertFalse(self.t.link.is_symlink())
        self.assertEqual(self.t.link.read_bytes(), wrapper, "the file another writer put there must survive")
        self.assertIn("bin-link-follow-kept", self.t.log())
        self.assertEqual([p.name for p in self.t.bindir.iterdir()], ["hov"], "hov's own new link is cleaned up")

    def test_a_link_to_a_checkout_put_while_hov_moves_it_is_kept(self):
        self.old_and_new()
        checkout = self.t.version("0.0.0-dev", folder=self.t.root / "checkout" / "plugins" / "hov")
        self.race(lambda link: self.put_atomically(link, lambda p: p.symlink_to(checkout)))
        self.assertEqual(os.readlink(self.t.link), str(checkout))
        self.assertEqual([p.name for p in self.t.bindir.iterdir()], ["hov"])

    def test_a_second_writer_between_hovs_two_swaps_loses_nothing(self):
        """One writer puts a file at the path just before hov's swap, a second puts a link just before hov's swap-back.
        The swap-back then carries the second writer's link to hov's temporary name, which hov must not remove."""
        self.old_and_new()
        wrapper = b"#!/bin/sh\n# first writer\n"
        checkout = self.t.version("0.0.0-dev", folder=self.t.root / "checkout" / "plugins" / "hov")
        mod = load_hov()
        real = mod.exchange
        calls = []

        def racing(a, b):
            calls.append((a, b))
            if len(calls) == 1:
                self.put_atomically(self.t.link, lambda p: p.write_bytes(wrapper))
            elif len(calls) == 2:
                self.put_atomically(self.t.link, lambda p: p.symlink_to(checkout))
            return real(a, b)

        with mock.patch.dict(os.environ, self.t.env(), clear=True), mock.patch.object(mod, "exchange", racing):
            self.assertIsNone(mod.follow_install())
        self.assertEqual(self.t.link.read_bytes(), wrapper, "the first writer's file is back at the path")
        kept = [p for p in self.t.bindir.iterdir() if p.name != "hov"]
        self.assertEqual(len(kept), 1, "the second writer's link survives under hov's temporary name")
        self.assertEqual(os.readlink(kept[0]), str(checkout))
        self.assertIn(f"the second is at {kept[0]}", self.t.log(), "the log says where the second change went")

    def test_a_link_spelled_like_the_new_copy_but_leading_elsewhere_is_kept(self):
        """Pro review of #1144: `<new>/scripts/jump/../hov` reads like the new copy once `..` is collapsed as text, but
        `jump` is a link into a checkout, so it resolves to the checkout's `hov`. Only the exact text hov writes counts
        as another hov's move; this one is swapped back and kept."""
        _, new = self.old_and_new()
        child = self.t.root / "checkout" / "child"
        child.mkdir(parents=True)
        (self.t.root / "checkout" / "hov").write_text("#!/bin/sh\n# the checkout's hov\n")
        (new.parent / "jump").symlink_to(child)
        spelled = str(new.parent / "jump" / ".." / "hov")
        self.assertEqual(os.path.normpath(spelled), str(new), "the spelling collapses to the new copy as text")
        self.assertEqual(os.path.realpath(spelled), os.path.realpath(self.t.root / "checkout" / "hov"))
        res = self.race(lambda link: self.put_atomically(link, lambda p: p.symlink_to(spelled)))
        self.assertIsNone(res)
        self.assertEqual(os.readlink(self.t.link), spelled, "the writer's link is back at the path, as written")
        self.assertIn("bin-link-follow-kept", self.t.log())
        self.assertEqual([p.name for p in self.t.bindir.iterdir()], ["hov"])

    def test_two_hov_processes_moving_it_at_once_both_succeed(self):
        """The common case after an update: many sessions start at once. The one that loses finds the new link
        already there and counts that as done, without a failure line."""
        _, new = self.old_and_new()
        res = self.race(lambda link: self.put_atomically(link, lambda p: p.symlink_to(new)))
        self.assertEqual(res, str(new))
        self.assertEqual(os.readlink(self.t.link), str(new))
        self.assertNotIn("bin-link-follow-failed", self.t.log())
        self.assertNotIn("bin-link-follow-kept", self.t.log())
        self.assertEqual([p.name for p in self.t.bindir.iterdir()], ["hov"])

    def test_a_link_already_moved_before_hov_looks_again_counts_as_done(self):
        """The other ordering of the same race: the other process wins before this one's re-check."""
        _, new = self.old_and_new()
        mod = load_hov()
        real_readlink = os.readlink
        reads = []

        def readlink(p, *a, **k):
            reads.append(p)
            if len(reads) == 2 and Path(p) == self.t.link:  # the re-check just before the swap
                self.put_atomically(self.t.link, lambda q: q.symlink_to(new))
            return real_readlink(p, *a, **k)

        with mock.patch.dict(os.environ, self.t.env(), clear=True), mock.patch.object(mod.os, "readlink", readlink):
            self.assertEqual(mod.follow_install(), str(new))
        self.assertEqual(os.readlink(self.t.link), str(new))
        self.assertNotIn("bin-link-follow-failed", self.t.log())
        self.assertEqual([p.name for p in self.t.bindir.iterdir()], ["hov"])

    def test_without_an_atomic_swap_the_link_is_left_as_it_is(self):
        old, _ = self.old_and_new()
        mod = load_hov()
        no_swap = OSError(errno.EINVAL, "Invalid argument")
        with mock.patch.dict(os.environ, self.t.env(), clear=True), mock.patch.object(mod, "exchange", side_effect=no_swap):
            self.assertIsNone(mod.follow_install())
            self.assertIsNone(mod.follow_install())
        self.assertEqual(os.readlink(self.t.link), str(old), "no plain rename stands in for the swap")
        self.assertEqual(self.t.log().count("bin-link-follow-failed"), 1, self.t.log())
        self.assertEqual([p.name for p in self.t.bindir.iterdir()], ["hov"])

    def test_this_host_swaps_two_names_in_one_step(self):
        """The real call, no mock: two names trade places, including a file and a link."""
        mod = load_hov()
        a, b = self.t.root / "a", self.t.root / "b"
        a.write_text("file")
        b.symlink_to("/somewhere")
        mod.exchange(a, b)
        self.assertEqual((os.readlink(a), b.read_text()), ("/somewhere", "file"))

    def test_no_error_escapes_the_check(self):
        mod = load_hov()
        env = mock.patch.dict(os.environ, self.t.env(HOV_BIN_LINK=""), clear=True)
        no_home = mock.patch.object(mod, "bin_link", side_effect=RuntimeError("Could not determine home directory."))
        with env, no_home:
            self.assertIsNone(mod.follow_install())
        self.assertIn("bin-link-follow-failed err=RuntimeError", self.t.log())


class FollowRelayCase(unittest.TestCase):
    """A relay that a peer's `hov link` started through the link moves to the new version after an update, with
    nobody restarting it: its watch repoints the link, sees a changed script behind the path it was started through,
    says bye when nothing is crossing, and the dialing end's next connection starts the installed copy."""

    LOOK_S = "0.2"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.root = Path(tmp.name)
        self.t = Layout(self.root / "leafside")
        self.hub = Host(self.root, "hubhost", [])
        self.leaf = Host(self.root, "leafhost", [{"sessionId": SID_B, "name": "bob", "cwd": "/tmp/b", "state": "idle", "status": "idle"}])
        hubplug = self.root / "hubplug"
        (hubplug / "scripts").mkdir(parents=True)
        shutil.copy(HOV, hubplug / "scripts" / "hov")
        (hubplug / "VERSION").write_text("9.9.0\n")
        self.hub_script = hubplug / "scripts" / "hov"
        self.proc: subprocess.Popen | None = None
        self.addCleanup(tmp.cleanup)
        self.addCleanup(self.stop)

    def stop(self):
        p = self.proc
        if p is None:
            return
        if p.returncode is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        p.wait()
        for f in (p.stdout, p.stderr):
            f.close()

    def wait_log(self, host: Host, needle: str, timeout: float = 40) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if needle in host.log():
                return host.log()
            time.sleep(0.05)
        self.fail(f"{host.label}'s log never held {needle!r} within {timeout}s:\n{host.log()[-3000:]}")

    def wait_mail(self, mid: str, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if mid in self.leaf.ids():
                return
            time.sleep(0.05)
        self.fail(f"{mid} never reached leafhost:\n{self.hub.log()[-2000:]}")

    def test_a_relay_started_through_the_link_moves_to_the_installed_version(self):
        old = self.t.version("9.9.1")
        self.t.link.symlink_to(old)
        self.t.record(self.t.entry("9.9.1"))
        parts = [ENV_BIN, f"HOV_STATE_DIR={self.leaf.state}", "HOV_HOST=leafhost", f"HOV_AGENTS_CMD={self.leaf.env['HOV_AGENTS_CMD']}",
                 "HOV_RELAY_POLL_MS=50", f"HOV_BIN_LINK={self.t.link}", PY, "-I", str(self.t.link), "relay"]
        via = " ".join(shlex.quote(p) for p in parts)
        self.proc = subprocess.Popen([PY, "-I", str(self.hub_script), "link", "leafhost", "--via", via],
                                     env={**self.hub.env, "HOV_LINK_STALE_CHECK_S": self.LOOK_S},
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.wait_log(self.hub, "link peer=leafhost hello role=leaf proto=1 ver='9.9.1'")
        mid = self.hub.send("leafhost:bob", "before the update")
        self.wait_mail(mid)
        # the update, as Claude Code does it: a new version folder, then the record names it
        new = self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"))
        self.wait_log(self.leaf, f"bin-link-follow link={self.t.link} from={old} to={new}")
        log = self.wait_log(self.hub, "link peer=leafhost hello role=leaf proto=1 ver='9.9.2'")
        self.assertIn("relay script-changed from=9.9.1 to=9.9.2", self.leaf.log())
        self.assertIsNone(self.proc.poll(), "the dialing link must still be the process that was started")
        self.assertNotIn("link peer=leafhost re-exec", log, "the hub's own script did not change")
        mid = self.hub.send("leafhost:bob", "after the update")
        self.wait_mail(mid)
        self.assertEqual(os.readlink(self.t.link), str(new))

    def test_a_link_started_through_the_kept_link_re_execs_into_the_installed_version(self):
        """The dialing end, as the systemd unit starts it: `hov link` run through the kept link. After the update its
        watch repoints the link, finds a changed script behind it and replaces itself: same process, new version."""
        old = self.t.version("9.9.1")
        self.t.link.symlink_to(old)
        self.t.record(self.t.entry("9.9.1"))
        parts = [ENV_BIN, f"HOV_STATE_DIR={self.leaf.state}", "HOV_HOST=leafhost", f"HOV_AGENTS_CMD={self.leaf.env['HOV_AGENTS_CMD']}",
                 "HOV_RELAY_POLL_MS=50", "HOV_BIN_LINK=", PY, "-I", str(self.hub_script), "relay"]
        via = " ".join(shlex.quote(p) for p in parts)
        self.proc = subprocess.Popen([PY, "-I", str(self.t.link), "link", "leafhost", "--via", via],
                                     env={**self.hub.env, "HOV_LINK_STALE_CHECK_S": self.LOOK_S, "HOV_BIN_LINK": str(self.t.link)},
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        self.wait_log(self.leaf, "relay peer=hubhost hello role=hub proto=1 ver='9.9.1'")
        new = self.t.version("9.9.2")
        self.t.record(self.t.entry("9.9.2"))
        self.wait_log(self.hub, f"bin-link-follow link={self.t.link} from={old} to={new}")
        self.wait_log(self.hub, "link peer=leafhost re-exec from=9.9.1 to=9.9.2")
        self.wait_log(self.leaf, "relay peer=hubhost hello role=hub proto=1 ver='9.9.2'")
        self.assertIsNone(self.proc.poll(), "the link's process must still be the one that was started")
        mid = self.hub.send("leafhost:bob", "after the update")
        self.wait_mail(mid)


if __name__ == "__main__":
    unittest.main()
