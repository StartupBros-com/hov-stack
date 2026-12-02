"""Integration tests. A synthetic CLI PID owns real Bash/procps subprocesses."""

import errno
import io
import os
import runpy
import shlex
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
REAL = Path("/usr/bin")
QUOTE = shlex.quote


class Standins(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="procps-test-")
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        config = self.tmp / "config"
        self.bin = config / "bin/procps"
        shutil.copytree(ROOT / "bin/procps", self.bin, symlinks=True)
        self.env = {
            "HOME": str(self.tmp),
            "PATH": "/usr/bin:/bin",
            "LC_ALL": "C",
            "CLAUDE_CONFIG_DIR": str(config),
            "XDG_RUNTIME_DIR": str(self.tmp),
            "CLAUDE_PID": str(os.getpid()),
            "CLAUDE_CODE_SESSION_ID": str(uuid.uuid4()),
        }
        self.token = "standin-" + uuid.uuid4().hex

    def run_command(self, command, *, prelude=None, env=None):
        if prelude is None:
            prelude = f". {QUOTE(str(ROOT / 'claude-env.sh'))}"
        return subprocess.run(
            ["/bin/bash", "-c", f'{prelude}\n{command}\nrc=$?; exit "$rc"'],
            env=self.env if env is None else env,
            cwd=self.tmp,
            capture_output=True,
            timeout=8,
            check=False,
        )

    def native(self, tool, *args):
        return subprocess.run(
            [REAL / tool, *args],
            env=self.env,
            capture_output=True,
            timeout=8,
            check=False,
        )

    def child(self, argv, executable, *, env=None):
        child = subprocess.Popen(
            argv,
            executable=executable,
            env=self.env if env is None else env,
            cwd=self.tmp,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(self.finish_child, child)
        return child

    @staticmethod
    def finish_child(child):
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=5)

    def compare(self, tool, *args, warning=False):
        expected = self.native(tool, *args)
        actual = self.run_command(shlex.join([tool, *args]))
        if warning:
            line, _, stderr = actual.stderr.partition(b"\n")
            self.assertIn(b"self-match correction unavailable", line)
            actual.stderr = stderr
        self.check_result(actual, expected.stdout, expected.stderr, expected.returncode)

    def check_result(self, result, out, err, status):
        self.assertEqual(result.stdout, out, "stdout")
        self.assertEqual(result.stderr, err, "stderr")
        self.assertEqual(result.returncode, status, "status")

    def test_absent_target_in_marked_wrapper_with_changed_suffix(self):
        self.check_result(self.run_command(f"pgrep -f {self.token}"), b"", b"", 1)
        self.check_result(self.run_command(f"pgrep -fc {self.token}"), b"0\n", b"", 1)

    def test_corrupt_receipt_falls_back_then_next_prelude_repairs_it(self):
        receipt = self.tmp / "hov-procps" / self.env["CLAUDE_CODE_SESSION_ID"]
        result = self.run_command(
            f"printf 'extra\\n' >>{QUOTE(str(receipt))}; pgrep -f {self.token}"
        )
        self.assertTrue(result.stdout.strip().isdigit(), result.stdout)
        self.assertIn(b"activation receipt is stale or invalid", result.stderr)
        self.assertEqual(result.returncode, 0)
        self.check_result(self.run_command(f"pgrep -fc {self.token}"), b"0\n", b"", 1)

    def test_native_display_and_selection(self):
        first = self.child([f"  {self.token}-A  ", "40"], REAL / "sleep")
        second = self.child([f"{self.token}-B", "40"], REAL / "sleep")
        self.assertNotEqual(first.pid, second.pid)
        for args in [
            ("-fc", self.token),
            ("-fl", self.token),
            ("-fa", self.token),
            ("-fd,", self.token),
            ("-d", "--", "-f", self.token),
            ("-f", "-d", "\t", self.token),
            ("-fal", self.token),
            ("-fla", self.token),
            ("-fni", self.token.upper()),
            ("-fo", self.token),
            ("-fcn", self.token),
            ("--full", "--exact", f"  {self.token}-A   40"),
            ("-f", "--", f"-{self.token}"),
            ("-fi", f"{self.token}-[AB]"),
            ("-f", "-P", str(os.getpid()), self.token),
        ]:
            with self.subTest(args=args):
                self.compare("pgrep", *args)

    def test_native_ties(self):
        def start(child):
            return (
                Path(f"/proc/{child.pid}/stat")
                .read_bytes()
                .rsplit(b") ", 1)[1]
                .split()[19]
            )

        by_tick = {}
        for i in range(32):
            child = self.child([f"{self.token}-{i}", "40"], REAL / "sleep")
            tied = by_tick.setdefault(start(child), [])
            tied.append((i, child))
            if len(tied) == 2:
                break
        else:
            self.fail("test needs two real children in one tick")

        only_tied = f"^{self.token}-({tied[0][0]}|{tied[1][0]}) 40$"
        for flag, winner in (("-fn", tied[1][1]), ("-fo", tied[0][1])):
            self.check_result(
                self.native("pgrep", flag, only_tied),
                f"{winner.pid}\n".encode(),
                b"",
                0,
            )
            self.compare("pgrep", flag, only_tied)

    def test_late_native_selection(self):
        # The fixture runs in an activated wrapper and starts a real child
        # at the selector boundary, after the stand-in has read /proc.
        for flag, gone in (("-fn", False), ("-fo", False), ("-fn", True)):
            with self.subTest(flag=flag, gone=gone):
                fixture = (
                    "import runpy, sys; "
                    'case = runpy.run_path(sys.argv[1])["Standins"](); '
                    "case.check_late_selection(sys.argv[2], sys.argv[3], sys.argv[4])"
                )
                command = shlex.join(
                    [
                        str(REAL / "python3"),
                        "-IB",
                        "-c",
                        fixture,
                        __file__,
                        flag,
                        self.token,
                        "gone" if gone else "live",
                    ]
                )
                result = self.run_command(command)
                self.assertEqual(result.stderr, b"", result.stderr.decode())
                self.check_result(result, b"", b"", 0)

    def check_late_selection(self, flag, token, lifetime):
        self.setUp()
        try:
            main = runpy.run_path(str(ROOT / "bin/procps/standin.py"))["main"]
            select = main.__globals__["native_selection"]
            args = [flag, "-P", str(os.getpid()), f"^{token} 40$"]
            gone = lifetime == "gone"
            old = None if gone else self.child([token, "40"], REAL / "sleep")
            if old is not None:
                time.sleep(0.05)
            expected = b""

            def select_with_newborn(options, pattern, display):
                nonlocal expected
                new = self.child([token, "40"], REAL / "sleep")
                rows = select(options, pattern, display)
                self.assertIn(new.pid, [pid for pid, _ in rows])
                winner = old if flag == "-fo" else new
                native_out = f"{winner.pid}\n".encode()
                self.check_result(self.native("pgrep", *args), native_out, b"", 0)
                if gone:
                    self.finish_child(new)
                else:
                    expected = native_out
                return rows

            with (
                io.TextIOWrapper(io.BytesIO()) as stdout,
                patch("sys.stdout", stdout),
                patch.dict(main.__globals__, native_selection=select_with_newborn),
            ):
                status = main(str(REAL / "pgrep"), args)
                stdout.flush()
                self.assertEqual(stdout.buffer.getvalue(), expected, "stdout")
                self.assertEqual(status, 1 if gone else 0, "status")
        finally:
            self.doCleanups()

    def test_late_effect_reducers_preserve_target_and_identity_checks(self):
        fixture = (
            "import runpy, sys; "
            'case = runpy.run_path(sys.argv[1])["Standins"](); '
            "case.check_late_effect_reducer(sys.argv[2], sys.argv[3])"
        )
        for tool in ("pkill", "pidwait"):
            with self.subTest(tool=tool):
                command = shlex.join(
                    [
                        str(REAL / "python3"),
                        "-IB",
                        "-c",
                        fixture,
                        __file__,
                        tool,
                        self.token,
                    ]
                )
                self.check_result(self.run_command(command), b"", b"", 0)

    def check_late_effect_reducer(self, tool, token):
        self.setUp()
        try:
            main = runpy.run_path(str(ROOT / "bin/procps/standin.py"))["main"]
            prepare = main.__globals__["prepare"]
            select = main.__globals__["native_selection"]
            old = self.child([token, "40"], REAL / "sleep")
            time.sleep(0.05)
            newborn = []

            def select_with_newborn(options, pattern, display):
                newborn.append(self.child([token, "40"], REAL / "sleep"))
                return select(options, pattern, display)

            args = ["-fn", "-P", str(os.getpid()), f"^{token} 40$"]
            with patch.dict(main.__globals__, native_selection=select_with_newborn):
                flags, _, sig, rows, identities, _ = prepare(tool, args)
            new = newborn[0]
            self.assertEqual([pid for pid, _ in rows], [new.pid])
            self.assertNotIn(
                new.pid, identities, "effect identity must not be invented"
            )
            with io.StringIO() as stderr, patch("sys.stderr", stderr):
                status = main.__globals__["effects"](tool, flags, sig, rows, identities)
                self.assertEqual(status, 1)
                self.assertIn(str(new.pid), stderr.getvalue())
            self.assertIsNone(old.poll(), "must not act on the older target")
            self.assertIsNone(new.poll(), "unverified new target must remain untouched")
        finally:
            self.doCleanups()

    def test_native_fallback_and_terminal_argv(self):
        child = self.child([self.token, "40"], REAL / "sleep")
        pattern = f"^{self.token} 40$"
        for tool, args in [
            ("pgrep", ("-fno", pattern)),
            ("pgrep", ("-fZ", pattern)),
            ("pgrep", ("-f", "[")),
            ("pgrep", ("-f", "--newest=bad", pattern)),
            ("pgrep", ("-f", "-d")),
            ("pgrep", ("-f", "-l", pattern, pattern)),
            ("pgrep", ("-fA", pattern)),
            ("pgrep", ("--fu", pattern)),
            ("pkill", ("-0", "-fa", pattern)),
            ("pkill", ("-0", "-f", "-q", "3", pattern)),
            ("pkill", ("-0", "-fH", pattern)),
            ("pkill", ("-f", "--signal", "nope", pattern)),
            ("pidwait", ("-f", "-l", pattern)),
        ]:
            with self.subTest(tool=tool, args=args):
                self.compare(tool, *args, warning=True)
        self.assertIsNone(child.poll())
        (self.bin / "standin.py").unlink()
        out = self.run_command(shlex.join(["pgrep", "-f", pattern]))
        self.assertIn(b"interpreter or helper missing", out.stderr)
        self.assertEqual(out.stdout, f"{child.pid}\n".encode())
        self.assertEqual(out.returncode, 0)
        terminal = {k: v for k, v in self.env.items() if not k.startswith("CLAUDE_")}
        out = self.run_command(
            shlex.join([str(self.bin / "pgrep"), "-f", self.token]),
            prelude=":",
            env=terminal,
        )
        self.assertEqual(out.returncode, 0)
        self.assertEqual(out.stderr, b"")
        self.assertIn(f"{child.pid}\n".encode(), out.stdout)
        self.assertGreaterEqual(len(out.stdout.splitlines()), 2)

    def test_launcher_missing_interpreter_or_proc_simulated(self):
        launcher = self.bin / "launcher"
        original = launcher.read_text()
        pattern = f"^{self.token} 40$"
        child = self.child([self.token, "40"], REAL / "sleep")
        self.assertIsNone(child.poll())
        for unavailable in ("/usr/bin/python3", "/proc/self/stat"):
            with self.subTest(unavailable=unavailable):
                launcher.write_text(
                    original.replace(unavailable, str(self.tmp / "absent"))
                )
                out = self.run_command(
                    shlex.join([str(self.bin / "pgrep"), "-f", pattern])
                )
                expected = self.native("pgrep", "-f", pattern)
                self.assertEqual(out.stdout, expected.stdout)
                self.assertEqual(out.returncode, expected.returncode)
                warning, _, stderr = out.stderr.partition(b"\n")
                self.assertIn(b"interpreter or helper missing", warning)
                self.assertEqual(stderr, expected.stderr)

    def test_pipeline_background_and_wrappers(self):
        for command in [
            f"pgrep -f {self.token} | {{ cat; sleep .1; }}; exit ${{PIPESTATUS[0]}}",
            f'{{ sleep .1; :; }} & pgrep -f {self.token}; rc=$?; wait; exit "$rc"',
            f'echo "$(pgrep -fc {self.token})"; exit 1',
            f"timeout 2 env A=1 nohup nice -n 1 pgrep -f {self.token}",
            f"timeout 2 sh -c 'pgrep -f {self.token}; rc=$?; exit \"$rc\"'",
            f'sh -c \'timeout 2 bash -c "pgrep -f {self.token}"; rc=$?; exit "$rc"\'',
            f"printf '%s\\n' {self.token} | xargs pgrep -f; test \"$?\" -ne 123",
            f"sh -c 'pgrep -f {self.token}; rc=$?; exit \"$rc\"'",
            f"bash -c 'pgrep -f {self.token}; rc=$?; exit \"$rc\"'",
            f'PAT={self.token}; pgrep -f "$PAT"',
        ]:
            with self.subTest(command=command):
                out = b"0\n" if command.startswith("echo") else b""
                self.check_result(self.run_command(command), out, b"", 1)

    def test_script_counts_itself(self):
        script = self.tmp / f"{self.token}.sh"
        script.write_text(f'pgrep -fc {self.token}; rc=$?; exit "$rc"\n')
        self.check_result(
            self.run_command(shlex.join(["bash", str(script)])), b"1\n", b"", 0
        )

    def test_nested_query_pipeline_forks_are_hidden(self):
        self.check_result(
            self.run_command(
                shlex.join(
                    ["sh", "-c", f"pgrep -fc {self.token} | {{ cat; sleep .2; }}"]
                )
            ),
            b"0\n",
            b"",
            0,  # sh reports the right side's status.
        )
        for invocation in ("pkill -0", "pidwait"):
            with self.subTest(invocation=invocation):
                payload = (
                    f'{{ {invocation} -fc {self.token}; printf "%s\\n" "$?"; }}'
                    " | { cat; sleep .2; }"
                )
                self.check_result(
                    self.run_command(shlex.join(["timeout", "2", "sh", "-c", payload])),
                    b"0\n1\n",
                    b"",
                    0,
                )

    def test_identical_nested_argv_outside_carrier_tree_is_visible(self):
        payload = (
            'if [ "$STANDIN_OTHER" = 1 ]; then : >nested-ready; sleep 3; else '
            f"pgrep -f {self.token} | {{ cat; sleep .2; }}; fi"
        )
        argv = ["sh", "-c", payload]
        other = self.child(argv, "/bin/sh", env={**self.env, "STANDIN_OTHER": "1"})
        deadline = time.monotonic() + 2
        while not (self.tmp / "nested-ready").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue((self.tmp / "nested-ready").exists())
        self.check_result(
            self.run_command(shlex.join(argv)),
            f"{other.pid}\n".encode(),
            b"",
            0,
        )

    def test_identical_other_wrapper_and_orphan_are_visible(self):
        prelude = f". {QUOTE(str(ROOT / 'claude-env.sh'))}"
        ready = self.tmp / "ready"
        command = (
            'if [ "$STANDIN_OTHER" = 1 ]; then : >ready; sleep 3; else '
            f"pgrep -f {self.token}; fi"
        )
        argv = ["/bin/bash", "-c", f'{prelude}\n{command}\nrc=$?; exit "$rc"']
        other = self.child(
            argv,
            "/bin/bash",
            env={
                **self.env,
                "STANDIN_OTHER": "1",
                "CLAUDE_CODE_SESSION_ID": str(uuid.uuid4()),
            },
        )
        deadline = time.monotonic() + 2
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(ready.exists())
        self.check_result(
            subprocess.run(
                argv,
                env=self.env,
                cwd=self.tmp,
                capture_output=True,
                timeout=8,
                check=False,
            ),
            f"{other.pid}\n".encode(),
            b"",
            0,
        )
        # A detached child with a unique argv outlives its short-lived parent.
        started = self.run_command(
            f"bash -c 'exec -a {self.token}-orphan sleep 10' </dev/null >/dev/null 2>&1 & echo $!",
            prelude=":",
        )
        pid = int(started.stdout)
        fd = os.pidfd_open(pid)
        self.addCleanup(os.close, fd)

        def stop_orphan():
            try:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
            except ProcessLookupError:
                pass

        self.addCleanup(stop_orphan)
        state = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[1].split()
        self.assertNotEqual(int(state[1]), os.getpid())
        self.check_result(
            self.run_command(f"pgrep -f {self.token}-orphan"),
            f"{pid}\n".encode(),
            b"",
            0,
        )

    def test_kill_disposable_child_and_continue(self):
        child = self.child([self.token, "40"], REAL / "sleep")
        self.check_result(
            self.run_command(f'pkill -fec {self.token}; rc=$?; echo after; exit "$rc"'),
            f"sleep killed (pid {child.pid})\n1\nafter\n".encode(),
            b"",
            0,
        )
        self.assertEqual(child.wait(timeout=5), -15)
        self.compare("pkill", "-0", "-fce", self.token)

    def test_snapshot_refusal_keeps_sacrificial_parent(self):
        snapshot = """\
pkill() {
  local result
  result=$(command pgrep "$@") || return $?
  if grep -Fxq "$CLAUDE_PID" <<<"$result"; then
    echo 'snapshot refusal' >&2
    return 1
  fi
  command pkill "$@"
}
"""
        tool = f"{snapshot}\n. {QUOTE(str(ROOT / 'claude-env.sh'))}\n"
        tool += f'pgrep -f {self.token}; pkill -f {self.token}; rc=$?; echo "after=$rc"'
        # The fake CLI stays alive while launching the wrapped tool call. Its
        # argv includes the token and no actual Claude process does.
        command = (
            'export CLAUDE_PID=$BASHPID; /bin/bash -c "$1"; echo "parent=$BASHPID"'
        )
        result = subprocess.run(
            ["/bin/bash", "-c", command, self.token, tool],
            env=self.env,
            cwd=self.tmp,
            capture_output=True,
            timeout=8,
            check=False,
        )
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 3, result)
        self.assertEqual(lines[2], b"parent=" + lines[0])
        self.assertEqual(lines[1], b"after=1")
        self.assertEqual(result.stderr, b"snapshot refusal\n")
        self.assertEqual(result.returncode, 0)

    def test_rejects_marker_from_other_tree_and_reused_start_tick(self):
        child = self.child([self.token, "40"], REAL / "sleep")
        start = (
            Path(f"/proc/{child.pid}/stat")
            .read_bytes()
            .rsplit(b") ", 1)[1]
            .split()[19]
            .decode()
        )
        for marker in (f"{child.pid}:{start}", "$BASHPID:0"):
            with self.subTest(marker=marker):
                result = self.run_command(
                    f'export HOV_PROCPS_WRAPPER="{marker}"; pgrep -f {self.token}'
                )
                self.assertIn(f"{child.pid}\n".encode(), result.stdout)
                self.assertIn(b"tool-shell identity is stale or outside", result.stderr)
                self.assertEqual(result.returncode, 0)

    def test_wait_multiple_targets_count_and_echo(self):
        children = [self.child([self.token, "1"], REAL / "sleep") for _ in range(2)]
        pattern = f"^{self.token} 1$"
        native = subprocess.Popen(
            [REAL / "pidwait", "-fce", pattern],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(self.finish_child, native)
        actual = self.run_command(shlex.join(["pidwait", "-fce", pattern]))
        stdout, stderr = native.communicate(timeout=5)
        self.assertEqual(native.returncode, 0)
        self.assertEqual(
            stdout,
            b"2\n"
            + b"".join(f"waiting for sleep (pid {p.pid})\n".encode() for p in children),
        )
        self.check_result(actual, stdout, stderr, native.returncode)
        for child in children:
            self.assertEqual(child.wait(timeout=5), 0)
        self.compare("pidwait", "-fce", self.token)

    def test_pidwait_already_zombie(self):
        child = self.child([self.token], REAL / "true")
        os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        with (self.tmp / "zombie.pid").open("w") as handle:
            print(child.pid, file=handle)
        # Use the exact PID for the native reference and the disposable
        # fixture's parent PID and zombie state for the corrected query.
        expected = self.native(
            "pidwait", "-fce", "-F", str(self.tmp / "zombie.pid"), ".*"
        )
        actual = self.run_command(f"pidwait -fce -P {os.getpid()} -r Z '.*'")
        self.assertEqual(expected.returncode, 0, expected)
        self.check_result(actual, expected.stdout, expected.stderr, expected.returncode)

    def test_pidwait_opens_all_pidfds_before_any_target_exits(self):
        children = [self.child([self.token, "40"], REAL / "sleep") for _ in range(2)]
        wanted = {p.pid for p in children}
        prelude = f". {QUOTE(str(ROOT / 'claude-env.sh'))}"
        # exec keeps the prelude's PID, so fdinfo names the waiter directly.
        waiter = self.child(
            ["/bin/bash", "-c", f"{prelude}; exec pidwait -f {self.token}"],
            "/bin/bash",
        )
        fdinfo = Path(f"/proc/{waiter.pid}/fdinfo")
        deadline = time.monotonic() + 3
        observed = set()
        while time.monotonic() < deadline and waiter.poll() is None:
            observed = set()
            for entry in fdinfo.iterdir():
                try:
                    data = entry.read_text()
                except FileNotFoundError:
                    continue
                for line in data.splitlines():
                    if line.startswith("Pid:"):
                        observed.add(int(line.split()[1]))
            if observed == wanted:
                break
            time.sleep(0.01)
        self.assertEqual(observed, wanted, "all targets must be registered together")
        for child in children:
            self.assertIsNone(child.poll())
            child.terminate()
        self.assertEqual(waiter.wait(timeout=5), 0)

    def test_pidfd_effect_errors_and_read_failures_simulated(self):
        # Use real child pidfds. Inject identities and an effect failure at the
        # syscall seam so a PID reuse and a partial failure are deterministic.
        module = runpy.run_path(str(ROOT / "bin/procps/standin.py"))
        main = module["main"]
        effects = module["effects"]
        one = self.child([self.token, "40"], REAL / "sleep")
        two = self.child([self.token, "40"], REAL / "sleep")
        rows = [(p.pid, f"{p.pid} sleep".encode()) for p in (one, two)]
        identities = {pid: module["proc_stat"](pid)[1] for pid, _ in rows}
        for tool in ("pkill", "pidwait"):
            for state in (None, (os.getpid(), -1, b"S")):
                with (
                    self.subTest(tool=tool, state=state),
                    patch.dict(
                        effects.__globals__, proc_stat=lambda pid, state=state: state
                    ),
                    patch("sys.stderr") as stderr,
                ):
                    self.assertEqual(
                        effects(tool, set(), signal.SIGTERM, rows, identities), 1
                    )
                    self.assertIn("failed", str(stderr.write.call_args_list))
        self.assertIsNone(one.poll())
        self.assertIsNone(two.poll())
        send = signal.pidfd_send_signal
        calls = []

        def fail_second(fd, sig):
            calls.append(fd)
            if len(calls) == 2:
                raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
            send(fd, sig)

        with (
            patch.dict(
                main.__globals__,
                prepare=lambda *_: (set(), b"\n", signal.SIGTERM, rows, identities, -1),
            ),
            patch("signal.pidfd_send_signal", side_effect=fail_second),
            patch("os.execv") as fallback,
            patch("sys.stderr") as stderr,
        ):
            self.assertEqual(main("/usr/bin/pkill", ["-f", self.token]), 0)
            fallback.assert_not_called()
            self.assertIn(
                f"killing pid {two.pid} failed", str(stderr.write.call_args_list)
            )
        self.assertEqual(one.wait(timeout=5), -signal.SIGTERM)
        self.assertIsNone(two.poll())


if __name__ == "__main__":
    unittest.main(verbosity=2)
