"""claude-env.sh is sourced before every Claude Code Bash call. Its GOFLAGS line
keeps Go module caches writable: Go fills them with 0555 dirs, and Claude
Code's session delete is a plain recursive rm, so one cache in a job's tmp
can leave that job undeletable (EACCES)."""

import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[1] / "claude-env.sh"


def _env_without_goflags(**extra):
    env = {k: v for k, v in os.environ.items() if k != "GOFLAGS"}
    env.update(extra)
    return env


def _sourced(script, env, cwd=None):
    return subprocess.run(
        ["bash", "-c", f'set -u; source "$1"; {script}', "_", str(ENV_FILE)],
        env=env,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _goflags(start=None, times=1):
    env = (
        _env_without_goflags() if start is None else _env_without_goflags(GOFLAGS=start)
    )
    sources = "; ".join(['source "$1"'] * (times - 1)) or ":"
    return _sourced(f'{sources}; printf "%s" "$GOFLAGS"', env)


class GoflagsTests(unittest.TestCase):
    def test_unset_gains_the_flag(self):
        self.assertEqual(_goflags(), "-modcacherw")

    def test_empty_gains_the_flag(self):
        self.assertEqual(_goflags(""), "-modcacherw")

    def test_flags_a_caller_set_are_kept(self):
        self.assertEqual(
            _goflags("-mod=mod -trimpath"), "-mod=mod -trimpath -modcacherw"
        )

    def test_a_flag_already_there_is_not_doubled(self):
        self.assertEqual(_goflags("-modcacherw"), "-modcacherw")
        self.assertEqual(_goflags("-mod=mod -modcacherw"), "-mod=mod -modcacherw")

    def test_sourcing_again_is_a_no_op(self):
        self.assertEqual(_goflags(times=3), "-modcacherw")

    def test_a_lookalike_flag_still_gains_it(self):
        self.assertEqual(_goflags("-modcacherwx"), "-modcacherwx -modcacherw")


def _read_only_dirs(root):
    return [d for d, _, _ in os.walk(root) if not os.access(d, os.W_OK)]


@unittest.skipUnless(shutil.which("go"), "needs a go toolchain")
class ModuleCacheTests(unittest.TestCase):
    """A real `go mod download` from a local file proxy, no network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        v = self.d / "proxy" / "example.com" / "m" / "@v"
        v.mkdir(parents=True)
        (v / "list").write_text("v1.0.0\n")
        (v / "v1.0.0.info").write_text(
            '{"Version":"v1.0.0","Time":"2026-01-01T00:00:00Z"}\n'
        )
        (v / "v1.0.0.mod").write_text("module example.com/m\n")
        with zipfile.ZipFile(v / "v1.0.0.zip", "w") as z:
            z.writestr("example.com/m@v1.0.0/go.mod", "module example.com/m\n")
            z.writestr("example.com/m@v1.0.0/m.go", "package m\n")

    def tearDown(self):
        self.tmp.cleanup()  # resets the control cache's modes itself

    def _download(self, cache, source_env_file):
        env = _env_without_goflags(
            GOMODCACHE=str(cache),
            GOCACHE=str(self.d / "gocache"),
            GOENV="off",
            GOPROXY=f"file://{self.d / 'proxy'}",
            GOSUMDB="off",
            GOWORK="off",
            GOTOOLCHAIN="local",
        )
        cmd = "go mod download example.com/m@v1.0.0"
        if source_env_file:
            _sourced(cmd, env, cwd=self.d)
        else:
            subprocess.run(
                ["bash", "-c", cmd],
                env=env,
                cwd=self.d,
                capture_output=True,
                text=True,
                check=True,
            )
        self.assertTrue((cache / "example.com" / "m@v1.0.0" / "m.go").is_file())

    def test_without_the_env_file_go_leaves_the_cache_read_only(self):
        """The control: proves this test can see the failure it guards."""
        cache = self.d / "mc-plain"
        self._download(cache, source_env_file=False)
        self.assertNotEqual(_read_only_dirs(cache), [])
        with self.assertRaises(PermissionError):
            shutil.rmtree(cache)

    def test_after_sourcing_a_plain_recursive_rm_removes_the_cache(self):
        cache = self.d / "mc-sourced"
        self._download(cache, source_env_file=True)
        self.assertEqual(_read_only_dirs(cache), [])
        shutil.rmtree(cache)
        self.assertFalse(cache.exists())


class GuardRmTests(unittest.TestCase):
    """HOV_GUARD_RM=on puts hov-guard's rm stand-in first on a tool shell's PATH.
    Nothing else does: an installed stand-in stays unused until the switch is set."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="guard-rm-env-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.dir = self.home / ".local" / "lib" / "hov-guard" / "bin"
        self._stand_in(self.dir)

    @staticmethod
    def _stand_in(folder):
        folder.mkdir(parents=True)
        (folder / "rm").write_text("#!/bin/sh\n")
        (folder / "rm").chmod(0o755)

    def path(self, times=1, start="/usr/bin:/bin", **extra):
        env = {
            "HOME": str(self.home),
            "PATH": start,
            "CLAUDE_CODE_SESSION_ID": "abc",
            "CLAUDE_CONFIG_DIR": str(self.home / "no-config"),
            "HOV_STACK_OVERLAY": str(self.home / "overlay"),
            "HOV_STACK_TOOL_SCOPE_TEST_MODE": "1",
            "HOV_STACK_TOOL_SCOPE_TEST_CGROUP_ROOT": str(self.home / "no-cgroup"),
        }
        env.update(extra)
        env = {k: v for k, v in env.items() if v is not None}
        sources = "; ".join(['source "$1"'] * times)
        return subprocess.run(
            [
                "bash",
                "-c",
                f'set -u; {sources}; printf "%s" "$PATH"',
                "_",
                str(ENV_FILE),
            ],
            env=env,
            cwd=self.home,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split(":")

    def test_off_until_the_switch_is_set(self):
        for value in (None, "", "off", "1", "true", "ON"):
            self.assertEqual(self.path(HOV_GUARD_RM=value), ["/usr/bin", "/bin"], value)

    def test_on_puts_the_stand_in_first_once(self):
        self.assertEqual(
            self.path(times=3, HOV_GUARD_RM="on"), [str(self.dir), "/usr/bin", "/bin"]
        )

    def test_a_line_in_the_overlay_env_file_turns_it_on(self):
        (self.home / "overlay").mkdir()
        (self.home / "overlay" / "env").write_text("HOV_GUARD_RM=on\n")
        self.assertEqual(self.path()[0], str(self.dir))

    def test_only_a_claude_code_tool_shell_gets_it(self):
        self.assertEqual(
            self.path(HOV_GUARD_RM="on", CLAUDE_CODE_SESSION_ID=None),
            ["/usr/bin", "/bin"],
        )

    def test_a_missing_stand_in_changes_nothing(self):
        (self.dir / "rm").unlink()
        self.assertEqual(self.path(HOV_GUARD_RM="on"), ["/usr/bin", "/bin"])

    def test_another_folder_can_be_named_and_must_be_usable_on_path(self):
        other = self.home / "other"
        self._stand_in(other)
        self.assertEqual(
            self.path(HOV_GUARD_RM="on", HOV_GUARD_RM_DIR=str(other))[0], str(other)
        )
        colon = self.home / "a:b"
        self._stand_in(colon)
        # The relative folder exists, with an executable rm, under the directory the
        # shell runs in: only the absolute-path check keeps it off PATH.
        self._stand_in(self.home / "relative" / "bin")
        for unusable in (str(colon), "relative/bin", ""):
            got = self.path(HOV_GUARD_RM="on", HOV_GUARD_RM_DIR=unusable)
            expected = [str(self.dir)] if unusable == "" else []
            self.assertEqual(got, expected + ["/usr/bin", "/bin"], unusable)

    def test_in_place_means_first_on_path(self):
        d = str(self.dir)
        self.assertEqual(
            self.path(start=f"/usr/bin:{d}:/bin", HOV_GUARD_RM="on"),
            [d, "/usr/bin", "/bin"],
        )
        self.assertEqual(
            self.path(start=f"{d}:/usr/bin:/bin", HOV_GUARD_RM="on"),
            [d, "/usr/bin", "/bin"],
        )

    def test_a_wrapper_inherited_from_another_session_is_dropped(self):
        # Claude Code puts its own rm wrapper in front of this PATH afterwards, and that
        # wrapper runs the first rm behind its LAST entry. A session started from another
        # session's shell inherits such an entry, and left in place it hides the stand-in.
        d = str(self.dir)
        old = f"{self.home}/.claude/rm-guard/0123abcd"
        for start in (
            f"{old}:{d}:/usr/bin:/bin",
            f"{old}:{old}2:/usr/bin:/bin",
            f"/usr/bin:{old}:{old}:/bin",
            f"{d}:/usr/bin:/bin:{old}",
            f"{d}:{old}:/usr/bin:/bin",
        ):
            self.assertEqual(
                self.path(start=start, HOV_GUARD_RM="on"),
                [d, "/usr/bin", "/bin"],
                start,
            )
        # With the stand-in off, that wrapper is the only check there is, and it stays.
        self.assertEqual(self.path(start=f"{old}:/usr/bin:/bin")[0], old)

    def test_a_trailing_slash_on_the_folder_is_ignored(self):
        d = str(self.dir)
        self.assertEqual(
            self.path(times=2, HOV_GUARD_RM="on", HOV_GUARD_RM_DIR=d + "/"),
            [d, "/usr/bin", "/bin"],
        )
        self.assertEqual(
            self.path(
                start=f"{d}:/usr/bin", HOV_GUARD_RM="on", HOV_GUARD_RM_DIR=d + "/"
            ),
            [d, "/usr/bin"],
        )


class ErrexitTests(unittest.TestCase):
    """`set -e` in a tool command. Claude Code runs a command inside `... && eval '<command>' && pwd ...`,
    where bash ignores errexit; claude-env.sh runs a command that asks for errexit outside that list.
    `_tool` builds the line Claude Code 2.1.358 builds: this file's text, plugin exports, then the list."""

    LEAD = (
        ": && \\builtin shopt -u extglob failglob 2>/dev/null || true"
        " && { \\builtin unalias -- 'which'; \\builtin unset -f -- 'which'; } >/dev/null 2>&1 || true"
        " && { 'eval' 'case x in y) ;; esac' 2>/dev/null || :; }"
        ' && { { \\builtin export PATH=/opt/guard"${PATH:+:$PATH}"; } 2>/dev/null || :; }'
    )

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="errexit-env-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _tool(self, command, end=" < /dev/null && pwd -P >| {cwd}", **extra):
        cwd_file = self.tmp / "cwd"
        cwd_file.unlink(missing_ok=True)
        quoted = "'" + command.replace("'", "'\"'\"'") + "'"
        line = (
            f"{ENV_FILE.read_text()}\nexport PLUGIN_X='1'\n{self.LEAD} && eval {quoted}"
            + end.format(cwd=cwd_file)
        )
        env = {
            "HOME": str(self.tmp),
            "PATH": os.environ["PATH"],
            "HOV_STACK_OVERLAY": str(self.tmp / "overlay"),
            **extra,
        }
        done = subprocess.run(
            ["bash", "-c", line],
            check=False,
            env=env,
            cwd="/",
            capture_output=True,
            text=True,
        )
        cwd = cwd_file.read_text().strip() if cwd_file.exists() else None
        return done.returncode, done.stdout, cwd, done.stderr

    def _check(self, cases):
        for command, code, out, cwd in cases:
            with self.subTest(command=command):
                got = self._tool(command)
                self.assertEqual(got[:3], (code, out, cwd), got[3])

    def test_a_failed_step_ends_the_command_with_its_exit_code(self):
        self._check(
            [
                ("set -e; false; echo NO", 1, "", None),
                ("set -euo pipefail; echo a; (exit 7) | cat; echo NO", 7, "a\n", None),
                ('echo "it\'s"; set -e; (exit 7); echo NO', 7, "it's\n", None),
                ("cd /tmp && set -e; false; echo NO", 1, "", None),
                ("set -o errexit; false; echo NO", 1, "", None),
                ("set -e; f(){ false; echo NO; }; f; echo NO", 1, "", None),
                ("set -e; x=$(false); echo NO", 1, "", None),
                ("set -eu; echo $UNDEF_X; echo NO", 1, "", None),
                ("set -e; trap 'echo bye' EXIT; false", 1, "bye\n", None),
                ("( set -e; false; echo NO ); echo rc=$?", 0, "rc=1\n", "/"),
            ]
        )

    def test_the_failed_step_is_named_once(self):
        err = self._tool("set -e\nls /no/such/dir >/dev/null 2>&1\necho NO")[3]
        self.assertEqual(err.count("set -e stopped this command"), 1)
        self.assertIn("ls /no/such/dir", err)

    def test_every_way_of_asking_counts(self):
        asks = (
            "set -o pipefail -e",
            "set -u -e",
            "set -x -e 2>/dev/null",
            "set -o pipefail -o errexit",
            "shopt -so errexit",
            "shopt -s -o errexit",
            "set -o pipefail \\\n -e",
            "case a in a)set -e;; esac",
            "\\set -e",
            'set "-e"',
        )
        self._check([(f"{ask}; false; echo NO", 1, "", None) for ask in asks])

    def test_a_command_that_sources_this_file_runs_once(self):
        count = self.tmp / "count"
        for source in (f". {ENV_FILE}", f"( . {ENV_FILE} )"):
            with self.subTest(source=source):
                count.unlink(missing_ok=True)
                got = self._tool(
                    f"set -e; echo x >> {count}; [ $(wc -l < {count}) -gt 3 ] || {source}; echo done"
                )
                self.assertEqual((got[0], got[1]), (0, "done\n"), got[3])
                self.assertEqual(count.read_text(), "x\n")

    def test_the_message_does_not_mislead(self):
        pipe = self._tool("set -euo pipefail; (exit 7) | cat; echo NO")[3]
        self.assertIn("the pipeline ending in `cat` returned 7 (its parts: 7 0)", pipe)
        test = self._tool("set -euo pipefail; true | true; [[ 1 == 2 ]]; echo NO")[3]
        self.assertIn("`[[ 1 == 2 ]]` returned 1", test)
        ended = self._tool("set -e; false && true")
        self.assertEqual((ended[0], ended[3]), (1, ""))
        traced = self._tool("set -ex; echo a")[3]
        self.assertNotIn("_hov_e", traced)

    def test_a_badly_encoded_byte_does_not_switch_it_off(self):
        got = self._tool("set -e\nx='caf\udce9'\nfalse\necho NO", LC_ALL="C.UTF-8")
        self.assertEqual(got[:3], (1, "", None), got[3])

    def test_the_commands_own_err_trap_runs_once(self):
        self._check(
            [
                ("set -e; trap 'echo E' ERR; false; echo NO", 1, "E\n", None),
                ("set -e; set +e; trap 'echo E' ERR; false", 1, "E\n", None),
                ("set -e; trap 'echo E' ERR; false && true", 1, "", None),
                ("set -e; trap 'echo E' ERR; cd /usr", 0, "", "/usr"),
            ]
        )

    def test_only_a_command_with_an_err_trap_is_added_to(self):
        self._check(
            [
                ("set -e\ncat <<'X'\nERROR: body", 0, "ERROR: body\n", "/"),
                ("set -e; echo STDERR \\", 0, "STDERR \\\n", "/"),
            ]
        )

    def test_what_bash_lets_pass_still_passes(self):
        self._check(
            [
                ("set -e; false || true; echo yes", 0, "yes\n", "/"),
                ("set -e; if false; then :; fi; echo yes", 0, "yes\n", "/"),
                ("set -e; set +e; false; echo yes", 0, "yes\n", "/"),
            ]
        )

    def test_a_command_that_does_not_ask_is_left_alone(self):
        self._check(
            [
                ("false; echo yes", 0, "yes\n", "/"),
                ("cat <<'X'\nset -e\nX\nfalse; echo yes", 0, "set -e\nyes\n", "/"),
            ]
        )

    def test_the_rest_of_the_list_still_applies(self):
        self._check(
            [
                ("set -e; cd /usr", 0, "", "/usr"),
                ("set -e; echo $PLUGIN_X ${PATH%%:*}", 0, "1 /opt/guard\n", "/"),
                ("set -e; echo '&& eval '\\''x'; cd /usr", 0, "&& eval 'x\n", "/usr"),
                (
                    "set -e; echo a && pwd -P >| /dev/null; false; echo NO",
                    1,
                    "a\n",
                    None,
                ),
            ]
        )

    def test_another_shape_or_the_switch_runs_as_before(self):
        command = "set -e; false; echo as-before"
        self.assertEqual(self._tool(command, end=" < /dev/null && :")[1], "as-before\n")
        self.assertEqual(self._tool(command, HOV_STACK_ERREXIT="off")[1], "as-before\n")


if __name__ == "__main__":
    unittest.main()
