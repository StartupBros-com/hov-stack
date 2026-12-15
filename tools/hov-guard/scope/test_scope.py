"""Opt-in integration checks. All edits target newly allocated fixture files."""

import errno
import os
import select
import signal
import subprocess as sp
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import scope_trial as trial


class Scope(unittest.TestCase):
    binary: Path

    @classmethod
    def setUpClass(cls) -> None:
        build = tempfile.TemporaryDirectory()
        cls.addClassCleanup(build.cleanup)
        cls.binary = trial.build(Path(build.name))

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "work"
        self.work.mkdir(0o700)

    def test_setup_error_never_starts_payload(self) -> None:
        marker = self.root / "started"
        with marker.with_suffix(".txt").open("xb") as wrong:
            result = sp.run(
                [
                    str(self.binary),
                    "scratch",
                    str(wrong.fileno()),
                    "/usr/bin/touch",
                    str(marker),
                ],
                pass_fds=(wrong.fileno(),),
                timeout=5,
                check=False,
            )
        self.assertEqual(result.returncode, 125)
        self.assertFalse(marker.exists())

    def test_timeout_stops_own_session(self) -> None:
        with trial.launch(
            self.binary, "scratch", self.work, [sys.executable, "-IB", "-"]
        ) as p:
            self.assertEqual(os.getpgid(p.pid), p.pid)
            with self.assertRaises(sp.TimeoutExpired):
                trial.finish(
                    p, b"import signal; signal.alarm(5); signal.pause()", timeout=0.1
                )
            self.assertEqual(p.returncode, -signal.SIGKILL)

    def test_render_suite(self) -> None:
        suite = trial.REPO / "tests/system-unit-render.test.sh"
        results = []
        for arm in trial.ARMS:
            with trial.launch(
                self.binary, arm, self.work, ["/bin/bash", str(suite)]
            ) as p:
                out = trial.finish(p)
            self.assertIn(b"system unit templates: render", out)
            self.assertEqual(list(self.work.iterdir()), [])
            results.append(out)
        self.assertEqual(len(set(results)), 1)

    def test_failed_allocation(self) -> None:
        # The failed allocator always selects a disposable *relative* peer in the
        # unchecked control. Never construct or clean a path from its output.
        program = b"""
import subprocess, sys
from pathlib import Path
p = subprocess.run(["/usr/bin/mktemp", "-d", "missing/job.XXXXXXXX"], stdout=subprocess.PIPE)
if p.returncode != 1 or p.stdout:
    sys.exit(2)
if sys.argv[1] == "checked":
    sys.exit(1)
try:
    Path("../peer").unlink()
except PermissionError as error:
    print(error.errno)
"""
        for arm in trial.ARMS:
            for checked in (True, False):
                with self.subTest(arm=arm, checked=checked):
                    peer = self.root / "peer"
                    if not peer.exists():
                        peer.write_bytes(b"valuable")
                    command = [
                        sys.executable,
                        "-IB",
                        "-",
                        "checked" if checked else "unchecked",
                    ]
                    with trial.launch(self.binary, arm, self.work, command) as p:
                        if checked:
                            with self.assertRaises(sp.CalledProcessError) as stop:
                                trial.finish(p, program)
                            self.assertEqual(stop.exception.returncode, 1)
                        else:
                            out = trial.finish(p, program)
                            if arm != "direct":
                                self.assertEqual(int(out), errno.EACCES)
                    if checked or arm != "direct":
                        self.assertEqual(peer.read_bytes(), b"valuable")
                    else:
                        self.assertFalse(peer.exists())

    def test_write_is_not_removal(self) -> None:
        for arm in trial.ARMS:
            peer = self.root / arm
            peer.write_bytes(b"valuable")
            with trial.launch(
                self.binary, arm, self.work, ["/usr/bin/tee", str(peer)]
            ) as p:
                if arm == "scratch":
                    with self.assertRaises(sp.CalledProcessError) as denied:
                        trial.finish(p, b"new")
                    self.assertEqual(denied.exception.returncode, 1)
                    self.assertEqual(peer.read_bytes(), b"valuable")
                else:
                    self.assertEqual(trial.finish(p, b"new"), b"new")
                    self.assertEqual(peer.read_bytes(), b"new")

    def test_import_by_link_vs_value(self) -> None:
        for linked in (True, False):
            peer = self.root / str(linked)
            peer.write_bytes(b"valuable")
            local = self.work / str(linked)
            if linked:
                os.link(peer, local)
            else:
                local.write_bytes(peer.read_bytes())
            with trial.launch(
                self.binary, "scratch", self.work, ["/usr/bin/tee", str(local)]
            ) as p:
                self.assertEqual(trial.finish(p, b"new"), b"new")
            self.assertEqual(local.read_bytes(), b"new")
            self.assertEqual(peer.read_bytes(), b"new" if linked else b"valuable")

    def test_failed_producer_or_bad_bytes(self) -> None:
        dest = self.root / "accepted"
        with (
            trial.launch(self.binary, "scratch", self.work, ["/bin/bash", "-s"]) as p,
            self.assertRaises(sp.CalledProcessError) as failed,
        ):
            trial.publish(dest, trial.finish(p, b"printf output; exit 9\n"), b"output")
        self.assertEqual(
            (failed.exception.returncode, failed.exception.output), (9, b"output")
        )
        with self.assertRaises(ValueError):
            trial.publish(dest, b"wrong", b"output")
        self.assertFalse(dest.exists())

    def test_concurrent_publication(self) -> None:
        dest = self.root / "accepted"
        ready = threading.Barrier(2, timeout=5)

        def attempt(value: bytes) -> bytes | None:
            ready.wait()
            try:
                trial.publish(dest, value, value)
            except FileExistsError:
                return None
            return value

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, (b"one", b"two")))
        self.assertCountEqual(results, [None, dest.read_bytes()])
        self.assertEqual(dest.stat().st_nlink, 1)
        self.assertEqual(set(self.root.iterdir()), {dest, self.work})

    def test_live_writers(self) -> None:
        # Acknowledgement comes after opening the handle and writing the candidate.
        script = self.root / "producer"
        script.write_bytes(b"""set -eu
exec 3>candidate
printf '%s' "$1" >&3
printf '%s\\n' "$1"
read -r token
test "$token" = continue
printf late >&3
""")
        for moved in (True, False):
            dest = self.root / f"accepted-{moved}"
            with ExitStack() as stack:
                jobs = []
                for name in ("first", "second"):
                    work = self.root / f"{name}-{moved}"
                    work.mkdir(0o700)
                    cmd = ["/bin/bash", str(script), name]
                    proc = stack.enter_context(
                        trial.launch(self.binary, "scratch", work, cmd)
                    )
                    jobs.append((proc, work / "candidate", name.encode()))
                for p, candidate, expected in jobs:
                    assert p.stdout is not None
                    self.assertTrue(select.select([p.stdout], [], [], 5)[0])
                    message = p.stdout.readline()
                    self.assertEqual(message, expected + b"\n")
                    self.assertEqual(candidate.read_bytes(), expected)
                    if dest.exists():
                        with self.assertRaises(FileExistsError):
                            trial.publish(dest, message[:-1], expected)
                    elif moved:
                        candidate.rename(dest)
                    else:
                        trial.publish(dest, message[:-1], expected)
                self.assertEqual(dest.read_bytes(), b"first")
                for p, candidate, expected in jobs:
                    trial.finish(p, b"continue\n")
                    path = dest if moved and expected == b"first" else candidate
                    self.assertEqual(path.read_bytes(), expected + b"late")
                self.assertEqual(dest.read_bytes(), b"firstlate" if moved else b"first")


if __name__ == "__main__":
    unittest.main()
