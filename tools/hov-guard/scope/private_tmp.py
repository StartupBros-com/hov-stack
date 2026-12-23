"""Opt-in Linux compatibility experiment. Only runs the fixed fixtures below."""

import os
import subprocess as sp
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scope_trial as trial

SUITES = {
    "doctor-sites-symlink-dedupe": "harness-doctor",
    "marketplace-repin-merge": "marketplace-repin-merge",
}

# The directory at /tmp is a fresh private mount in *every* arm. Never open
# the host's temporary root as a Landlock grant. Install the rule after mounting.
START = """set -eu
arm=$1; shift
case "$arm" in
    direct) exec "$@" ;;
    nested) exec 3</tmp/work ;;
    private) exec 3</tmp ;;
    *) exit 125 ;;
esac
exec /scope scratch 3 "$@"
"""


class PrivateTmp(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.binary = trial.build(self.base)
        self.start = self.base / "start"
        self.start.write_text(START)
        self.peer = self.base / "peer"
        self.peer.mkdir(0o700)

    def child(self, work: Path, arm: str, *command: str) -> sp.CompletedProcess[bytes]:
        work.mkdir(mode=0o700)
        (work / "work").mkdir(mode=0o700)
        # No host home, Git metadata, network, service sockets or inherited
        # environment. Expose only the tools and the two suites' source files.
        args = [
            "/usr/bin/bwrap",
            "--die-with-parent",
            "--unshare-user",
            "--unshare-net",
            "--unshare-ipc",
            "--unshare-pid",
            "--unshare-uts",
            "--cap-drop",
            "ALL",
            "--ro-bind",
            "/usr",
            "/usr",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--ro-bind",
            str(self.start),
            "/start",
            "--ro-bind",
            str(self.binary),
            "/scope",
            "--bind",
            str(self.peer),
            "/peer",
        ]
        for name in ("bin", "lib", "lib64"):
            args.extend(["--symlink", f"usr/{name}", f"/{name}"])
        for suite, script in SUITES.items():
            for rel in (f"tests/{suite}.test.sh", f"scripts/{script}.sh"):
                args.extend(["--ro-bind", str(trial.REPO / rel), f"/repo/{rel}"])
        fd = os.open(work, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            args.extend(["--bind-fd", str(fd), "/tmp", "--chdir", "/tmp/work", "--"])
            return sp.run(
                [*args, "/bin/bash", "/start", arm, *command],
                env={
                    "PATH": "/usr/bin:/bin",
                    "HOME": "/tmp/work",
                    "TMPDIR": "/tmp/work",
                    "LC_ALL": "C",
                },
                pass_fds=(fd,),
                stdin=sp.DEVNULL,
                capture_output=True,
                check=False,
                timeout=90,
            )
        finally:
            os.close(fd)

    def test_unchanged_suites(self) -> None:
        for suite in SUITES:
            with self.subTest(suite=suite):
                command = ("/bin/bash", f"/repo/tests/{suite}.test.sh")
                direct = self.child(self.base / f"{suite}-direct", "direct", *command)
                self.assertEqual((direct.returncode, direct.stderr), (0, b""))
                self.assertRegex(
                    direct.stdout, rb"^[^\n]+: [1-9][0-9]* passed, 0 failed\n\Z"
                )
                nested = self.child(self.base / f"{suite}-nested", "nested", *command)
                self.assertEqual((nested.returncode, nested.stdout), (1, b""))
                self.assertIn(b"mktemp: failed to create directory", nested.stderr)
                self.assertIn(b"Permission denied", nested.stderr)
                private = self.child(self.base / suite, "private", *command)
                self.assertEqual((private.returncode, private.stderr), (0, b""))
                self.assertEqual(private.stdout, direct.stdout)
                self.assertEqual(
                    list((self.base / suite).iterdir()), [self.base / suite / "work"]
                )

    def test_peer_remains_outside(self) -> None:
        # The peer mount really is writable in the absence of the restriction.
        for arm in ("direct", "nested", "private"):
            p = self.child(self.base / arm, arm, "/usr/bin/mkdir", f"/peer/{arm}")
            if arm == "direct":
                self.assertEqual(p.returncode, 0, p.stderr)
            else:
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertIn(b"Permission denied", p.stderr)
        self.assertEqual(list(self.peer.iterdir()), [self.peer / "direct"])

    def test_same_name(self) -> None:
        def create(root: Path) -> None:
            p = self.child(root, "private", "/usr/bin/mkdir", "/tmp/candidate")
            self.assertEqual(p.returncode, 0, p.stderr)

        roots = [self.base / "one", self.base / "two"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(create, roots))
        a, b = (root / "candidate" for root in roots)
        self.assertTrue(a.is_dir() and b.is_dir())
        self.assertFalse(a.samefile(b))


if __name__ == "__main__":
    unittest.main()
