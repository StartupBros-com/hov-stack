"""The gws, gcloud and aws stand-ins (bin/accounts, harness/multi-account-standins.md).

Each test runs the real launcher against a fake tool on PATH and a fake HOME, so it
checks what an agent sees: the real tool's stdout and exit code unchanged, and on
stderr the other signed-in accounts with a command that uses one of them.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = ROOT / "bin" / "accounts"
ENV_FILE = ROOT / "claude-env.sh"
PYTHON = "/usr/bin/python3"

LOG = textwrap.dedent('''\
    import json, os, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_LOG"], "a") as fh:
        fh.write(json.dumps({"tool": TOOL, "args": args,
                             "dir": os.environ.get("GOOGLE_WORKSPACE_CLI_CONFIG_DIR"),
                             "token": os.environ.get("GOOGLE_WORKSPACE_CLI_TOKEN"),
                             "nested": os.environ.get("HOV_ACCOUNT_STANDIN_ACTIVE")}) + "\\n")
''')

FAKE_GWS = '''
d = os.environ.get("GOOGLE_WORKSPACE_CLI_CONFIG_DIR") or os.path.join(os.environ["HOME"], ".config", "gws")
sys.stderr.write("Using keyring backend: keyring\\n")
def user():
    if os.environ.get("GOOGLE_WORKSPACE_CLI_TOKEN"):  # gws ranks a token above the config dir
        return "token-holder@example.com"
    try:
        return open(os.path.join(d, "user")).read().strip()
    except OSError:
        return None
if args[:2] == ["auth", "status"]:
    print(json.dumps({"user": user(), "scope_count": 4}))
elif "+triage" in args:
    p = os.path.join(d, "triage.json")
    if os.path.exists(p):
        sys.stdout.write(open(p).read())
    else:
        q = args[args.index("--query") + 1] if "--query" in args else ""
        sys.stderr.write("No messages found matching query: %s\\n" % q)
elif args[:3] == ["gmail", "users", "getProfile"]:
    print(json.dumps({"emailAddress": user()}))
elif args[:3] == ["drive", "files", "list"]:
    n = int(os.environ.get("FAKE_BIG", "0"))
    if n:
        sys.stdout.write(json.dumps({"files": [{"id": "x" * 100}] * n}))
    else:
        print(json.dumps({"files": [], "kind": "drive#fileList"}))
elif args[:1] == ["denied"]:
    print(json.dumps({"error": {"code": 403, "message": "denied"}}))
    sys.stderr.write("error[api]: denied\\n")
    sys.exit(1)
elif "+send" in args:
    print("SENT")
elif "+watch" in args:
    import time
    for i in range(200):
        print(json.dumps({"n": i}), flush=True)
        with open(os.environ["FAKE_LOG"] + ".watch", "w") as fh:
            fh.write(str(i + 1))
        time.sleep(0.01)
else:
    print(json.dumps({"args": args}))
'''

FAKE_GCLOUD = '''
cfg = os.environ.get("CLOUDSDK_CONFIG") or os.path.join(os.environ["HOME"], ".config", "gcloud")
acct = next((a.split("=", 1)[1] for a in args if a.startswith("--account=")), None) or os.environ.get("CLOUDSDK_CORE_ACCOUNT")
mode = os.environ.get("FAKE_GCLOUD", "")
if args[:2] == ["auth", "list"]:
    sys.stdout.write(open(os.path.join(cfg, "fake_accounts.json")).read())
elif mode == "interleave":
    for i in range(6):
        os.write(2, b"E%d\\n" % i)
        os.write(1, b"O%d\\n" % i)
elif mode == "reauth" and not acct:
    sys.stderr.write("ERROR: (gcloud.projects.list) There was a problem refreshing your current auth tokens: "
                     "Reauthentication failed. cannot prompt during non-interactive execution.\\n")
    sys.exit(1)
elif mode == "denied" and not acct:
    sys.stderr.write("ERROR: (gcloud.projects.describe) [x@example.com] does not have permission to access "
                     "projects instance [p] (or it may not exist)\\n")
    sys.exit(1)
elif mode == "adc":
    sys.stderr.write("ERROR: (gcloud.auth.application-default.print-access-token) Your default credentials "
                     "were not found. To set up Application Default Credentials, see the docs.\\n")
    sys.exit(1)
elif "ssh" in args:
    import subprocess
    subprocess.Popen(["sleep", "3"])  # a backgrounded ssh keeps the output open after gcloud exits
    print("ssh started")
elif "list" in args:
    if mode == "empty":
        sys.stderr.write("Listed 0 items.\\n")
    else:
        print("proj-1")
else:
    print("ok " + (acct or ""))
'''

FAKE_AWS = '''
prof = next((a.split("=", 1)[1] for a in args if a.startswith("--profile=")), None)
if "--profile" in args:
    prof = args[args.index("--profile") + 1]
prof = prof or os.environ.get("AWS_PROFILE")
if args[:2] == ["configure", "list-profiles"]:
    sys.stdout.write(open(os.path.join(os.environ["HOME"], ".aws", "fake_profiles")).read())
elif args[:1] == ["configure"]:
    print("configure")
elif not prof and os.environ.get("FAKE_AWS") != "chain":
    sys.stderr.write('\\naws: [ERROR]: An error occurred (NoCredentials): Unable to locate credentials. '
                     'You can configure credentials by running "aws login".\\n')
    sys.exit(253)
elif "help" in args or "--help" in args:
    print("AWS help")
else:
    print(json.dumps({"Account": "1", "Profile": prof}))
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="account-standins-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.fakebin = self.tmp / "fakebin"
        self.fakebin.mkdir(parents=True)
        self.home.mkdir()
        self.log = self.tmp / "log.jsonl"
        for tool, body in (("gws", FAKE_GWS), ("gcloud", FAKE_GCLOUD), ("aws", FAKE_AWS)):
            path = self.fakebin / tool
            path.write_text(f"#!{PYTHON} -I\nTOOL = {tool!r}\n" + LOG + body)
            path.chmod(0o755)

    def env(self, **extra):
        env = {
            "HOME": str(self.home),
            "PATH": f"{ACCOUNTS}:{self.fakebin}:/usr/bin:/bin",
            "XDG_CACHE_HOME": str(self.tmp / "cache"),
            "FAKE_LOG": str(self.log),
            "LANG": "C.UTF-8",
        }
        env.update(extra)
        return {k: v for k, v in env.items() if v is not None}

    def run_tool(self, tool, *args, **env):
        return subprocess.run([str(ACCOUNTS / tool), *args], env=self.env(**env),
                              capture_output=True, text=True, timeout=60, check=False)

    def run_merged(self, tool, *args, **env):
        """Run with stderr joined to the stdout pipe, as `2>&1 | jq` does."""
        return subprocess.run([str(ACCOUNTS / tool), *args], env=self.env(**env), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=60, check=False)

    def run_shell(self, script, **env):
        """Run a bash snippet with the stand-ins first on PATH."""
        return subprocess.run(["bash", "-c", script], env=self.env(**env), capture_output=True, text=True,
                              timeout=60, check=False)

    def run_into_file(self, path, *argv, **env):
        """Run with stdout and stderr on one regular file this (non-shell) process opened, the shape
        of a Claude Code tool shell's output file. Returns (exit code, file text)."""
        with open(path, "w") as fh:
            code = subprocess.run(list(argv), env=self.env(**env), stdout=fh, stderr=fh, timeout=60,
                                  check=False).returncode
        return code, Path(path).read_text()

    def run_on_socket(self, *argv, **env):
        """Run with stdout and stderr on one socket. Returns (exit code, bytes read)."""
        import socket
        ours, theirs = socket.socketpair()
        with ours, theirs:
            proc = subprocess.Popen(list(argv), env=self.env(**env), stdout=theirs.fileno(),
                                    stderr=theirs.fileno())
            theirs.close()
            data = b""
            while chunk := ours.recv(65536):
                data += chunk
            return proc.wait(timeout=60), data.decode()

    def run_fake(self, tool, *args, **env):
        return subprocess.run([str(self.fakebin / tool), *args], env=self.env(**env),
                              capture_output=True, text=True, timeout=60, check=False)

    def calls(self, tool=None):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [r for r in rows if tool is None or r["tool"] == tool]

    def reset_log(self):
        if self.log.exists():
            self.log.unlink()


class GwsTests(Base):
    def setUp(self):
        super().setUp()
        self.profiles = {}
        for name, user in (("gws", "a@example.com"), ("gws-work", "b@example.org"), ("gws-side", "c@example.net")):
            self.add_profile(name, user)

    def add_profile(self, name, user):
        d = self.home / ".config" / name
        d.mkdir(parents=True)
        (d / "credentials.enc").write_text("x")
        (d / "user").write_text(user)
        self.profiles[name] = d
        return d

    def status_calls(self):
        return [c for c in self.calls("gws") if c["args"][:2] == ["auth", "status"]]

    def work_calls(self):
        return [c for c in self.calls("gws") if c["args"][:2] != ["auth", "status"]]

    def test_off_switch_passes_the_command_through_unchanged(self):
        r = self.run_tool("gws", "--account", "work", "gmail", "users", "getProfile", HOV_ACCOUNT_STANDINS="off")
        direct = self.run_fake("gws", "--account", "work", "gmail", "users", "getProfile")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (direct.returncode, direct.stdout, direct.stderr))
        self.assertEqual([c["args"] for c in self.calls("gws")],
                         [["--account", "work", "gmail", "users", "getProfile"]] * 2)
        self.assertIsNone(self.calls("gws")[0]["nested"])

    def test_unpinned_call_names_the_account_used_and_the_others(self):
        r = self.run_tool("gws", "gmail", "users", "getProfile")
        direct = self.run_fake("gws", "gmail", "users", "getProfile")
        self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout))
        self.assertIn("as a@example.com (the default profile), 1 of 3 accounts signed in here; "
                      "also c@example.net (--account side), b@example.org (--account work). "
                      "Pick one with --account <profile>", r.stderr)
        self.assertIn("--account all", r.stderr)
        self.assertIn("gws auth list", r.stderr)
        self.assertNotIn("Using keyring backend", r.stderr)

    def test_empty_search_names_the_accounts_not_searched_with_a_rerun(self):
        r = self.run_tool("gws", "gmail", "+triage", "--query", "from:x y")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertIn("No messages found matching query: from:x y", r.stderr)
        self.assertIn("nothing found as a@example.com; 2 other accounts were not searched "
                      "(c@example.net (--account side), b@example.org (--account work)).", r.stderr)
        self.assertIn("Search all: " + shlex.join(["gws", "--account", "all", "gmail", "+triage", "--query", "from:x y"]),
                      r.stderr)

    def test_empty_list_field_counts_as_empty(self):
        r = self.run_tool("gws", "drive", "files", "list")
        self.assertIn("nothing found as a@example.com", r.stderr)

    def test_results_get_no_empty_hint(self):
        (self.profiles["gws"] / "triage.json").write_text(json.dumps({"messages": [{"id": "m1"}], "resultSizeEstimate": 1}))
        r = self.run_tool("gws", "gmail", "+triage", "--query", "q")
        self.assertEqual(json.loads(r.stdout)["messages"], [{"id": "m1"}])
        self.assertIn("1 of 3 accounts", r.stderr)
        self.assertNotIn("nothing found", r.stderr)

    def test_large_output_passes_through_whole(self):
        r = self.run_tool("gws", "drive", "files", "list", FAKE_BIG="20000")
        direct = self.run_fake("gws", "drive", "files", "list", FAKE_BIG="20000")
        self.assertGreater(len(r.stdout), 2_000_000)
        self.assertEqual(r.stdout, direct.stdout)
        self.assertNotIn("nothing found", r.stderr)

    def test_account_picks_the_profile_by_email_name_or_local_part(self):
        for spelling in (["--account", "b@example.org"], ["--account=work"], ["--account", "B@EXAMPLE.ORG"],
                         ["--account", "b"], ["--account", "gws-work"], ["--account", str(self.profiles["gws-work"])]):
            self.reset_log()
            r = self.run_tool("gws", *spelling, "gmail", "users", "getProfile")
            self.assertEqual(json.loads(r.stdout), {"emailAddress": "b@example.org"}, spelling)
            work = self.work_calls()
            self.assertEqual([c["args"] for c in work], [["gmail", "users", "getProfile"]], spelling)
            self.assertEqual(work[0]["dir"], str(self.profiles["gws-work"]), spelling)
            self.assertNotIn("1 of 3", r.stderr, spelling)

    def test_account_after_the_command_and_from_the_environment(self):
        r = self.run_tool("gws", "gmail", "users", "getProfile", "--account", "side")
        self.assertEqual(json.loads(r.stdout), {"emailAddress": "c@example.net"})
        r = self.run_tool("gws", "gmail", "users", "getProfile", GOOGLE_WORKSPACE_CLI_ACCOUNT="work")
        self.assertEqual(json.loads(r.stdout), {"emailAddress": "b@example.org"})

    def test_account_after_the_separator_is_left_alone(self):
        r = self.run_tool("gws", "chat", "--", "--account", "work")
        self.assertEqual(json.loads(r.stdout)["args"], ["chat", "--", "--account", "work"])

    def test_misspelled_account_flag_is_read_as_account(self):
        r = self.run_tool("gws", "--acount", "work", "gmail", "users", "getProfile")
        self.assertEqual(json.loads(r.stdout), {"emailAddress": "b@example.org"})
        self.assertIn("read --acount as --account", r.stderr)

    def test_unknown_account_lists_the_accounts_and_runs_nothing(self):
        r = self.run_tool("gws", "--account", "nobody@example.com", "gmail", "+triage")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(json.loads(r.stdout)["error"]["reason"], "validationError")
        self.assertIn("no gws account here matches 'nobody@example.com'", r.stderr)
        self.assertIn("a@example.com (--account default), c@example.net (--account side), "
                      "b@example.org (--account work)", r.stderr)
        self.assertIn("pick one: gws --account default gmail +triage", r.stderr)
        self.assertEqual(self.work_calls(), [])

    def test_profile_flag_is_refused_with_the_right_flag(self):
        r = self.run_tool("gws", "--profile", "work", "gmail", "+triage")
        self.assertEqual(r.returncode, 3)
        self.assertIn("gws has no --profile", r.stderr)
        self.assertIn("b@example.org (--account work)", r.stderr)
        self.assertEqual(self.work_calls(), [])

    def test_auth_list_prints_every_account_default_first(self):
        r = self.run_tool("gws", "auth", "list")
        self.assertEqual(r.returncode, 0)
        data = json.loads(r.stdout)
        self.assertEqual([(a["account"], a["profile"], a["default"]) for a in data["accounts"]],
                         [("a@example.com", "default", True), ("c@example.net", "side", False),
                          ("b@example.org", "work", False)])
        self.assertEqual(self.work_calls(), [])

    def test_auth_default_teaches_per_call_account(self):
        r = self.run_tool("gws", "auth", "default", "work")
        self.assertEqual(r.returncode, 3)
        self.assertIn("gws keeps no default account to switch", r.stderr)
        self.assertEqual(self.work_calls(), [])

    def test_account_all_runs_a_read_on_every_account_in_order(self):
        (self.profiles["gws-work"] / "triage.json").write_text(json.dumps({"messages": [{"id": "m1"}], "resultSizeEstimate": 1}))
        r = self.run_tool("gws", "--account", "all", "gmail", "+triage", "--query", "q")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual([row["account"] for row in data["accounts"]], ["a@example.com", "c@example.net", "b@example.org"])
        self.assertEqual(data["with_results"], ["b@example.org"])
        self.assertEqual(data["empty"], ["a@example.com", "c@example.net"])
        self.assertEqual(data["accounts"][2]["result"]["messages"], [{"id": "m1"}])
        self.assertIn("ran on 3 accounts; results in b@example.org", r.stderr)
        work = self.work_calls()
        self.assertEqual(sorted(c["dir"] for c in work), sorted(str(p) for p in self.profiles.values()))
        self.assertTrue(all(c["nested"] == "1" for c in work))

    def test_account_all_with_a_text_format_prints_each_account_under_a_header(self):
        (self.profiles["gws-work"] / "triage.json").write_text("ID  SUBJECT\nm1  hello\n")
        for fmt in (["--format", "table"], ["--format=table"]):
            r = self.run_tool("gws", "--account", "all", "gmail", "+triage", "--query", "q", *fmt)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout, "== a@example.com (--account default): nothing found\n"
                                       "== c@example.net (--account side): nothing found\n"
                                       "== b@example.org (--account work): results\n"
                                       "ID  SUBJECT\nm1  hello\n")
            self.assertIn("ran on 3 accounts; results in b@example.org", r.stderr)
        r = self.run_tool("gws", "--account", "all", "gmail", "+triage", "--query", "q", "--format", "json")
        self.assertEqual(json.loads(r.stdout)["searched"], 3)

    def test_a_chosen_account_is_not_overridden_by_a_token_in_the_environment(self):
        r = self.run_tool("gws", "--account", "work", "gmail", "users", "getProfile",
                          GOOGLE_WORKSPACE_CLI_TOKEN="t0k")
        self.assertEqual(json.loads(r.stdout), {"emailAddress": "b@example.org"})
        self.assertIn("--account work leaves out GOOGLE_WORKSPACE_CLI_TOKEN", r.stderr)
        r = self.run_tool("gws", "--account", "all", "drive", "files", "list", GOOGLE_WORKSPACE_CLI_TOKEN="t0k")
        data = json.loads(r.stdout)
        self.assertEqual([row["account"] for row in data["accounts"]], ["a@example.com", "c@example.net", "b@example.org"])
        self.assertTrue(all(c["token"] is None for c in self.calls("gws") if c["args"][:1] != ["--version"]))
        # With no account named, a token in the environment is the caller's pin: untouched.
        r = self.run_tool("gws", "gmail", "users", "getProfile", GOOGLE_WORKSPACE_CLI_TOKEN="t0k")
        self.assertEqual((json.loads(r.stdout), r.stderr), ({"emailAddress": "token-holder@example.com"},
                                                           "Using keyring backend: keyring\n"))

    def test_a_closed_reader_stops_a_streaming_command(self):
        cmd = f"{shlex.quote(str(ACCOUNTS / 'gws'))} --account work gmail +watch | head -n1"
        r = subprocess.run(["/bin/sh", "-c", cmd], env=self.env(), capture_output=True, text=True,
                           timeout=60, check=False)
        self.assertEqual(r.stdout, '{"n": 0}\n')
        written = int(Path(str(self.log) + ".watch").read_text())
        self.assertLess(written, 20, "the tool kept running after its reader closed the pipe")

    def test_the_default_profile_root_follows_gws_not_xdg_config_home(self):
        alt = self.tmp / "alt"
        (alt / "gws-elsewhere").mkdir(parents=True)
        (alt / "gws-elsewhere" / "credentials.enc").write_text("x")
        r = self.run_tool("gws", "auth", "list", XDG_CONFIG_HOME=str(alt))
        data = json.loads(r.stdout)
        self.assertEqual(data["config_root"], str(self.home / ".config"))
        self.assertEqual([a["profile"] for a in data["accounts"]], ["default", "side", "work"])

    def test_stderr_joined_to_a_pipe_keeps_a_successful_result_parseable(self):
        r = self.run_merged("gws", "gmail", "users", "labels", "list")
        self.assertEqual(json.loads(r.stdout), {"args": ["gmail", "users", "labels", "list"]})
        (self.profiles["gws-work"] / "triage.json").write_text(json.dumps({"messages": [{"id": "m1"}]}))
        r = self.run_merged("gws", "--account", "all", "gmail", "+triage", "--query", "q")
        self.assertEqual(json.loads(r.stdout)["with_results"], ["b@example.org"])
        # An empty result still names the accounts not searched: that output was not data.
        r = self.run_merged("gws", "drive", "files", "list")
        self.assertIn("nothing found as a@example.com", r.stdout)

    def test_account_all_refuses_a_write_and_runs_nothing(self):
        r = self.run_tool("gws", "--account", "all", "gmail", "+send", "--to", "x@example.com", "--subject", "s")
        self.assertEqual(r.returncode, 3)
        self.assertIn("--account all runs reads only", r.stderr)
        self.assertEqual(r.stderr.count("run it on one account: gws --account "), 3)
        self.assertIn("run it on one account: gws --account work gmail +send", r.stderr)
        # Paste-ready commands carry profile names, never an address.
        self.assertNotIn("--account b@example.org", r.stderr)
        self.assertEqual(self.work_calls(), [])

    def test_a_failure_offers_the_same_call_as_each_other_account(self):
        r = self.run_tool("gws", "denied")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(json.loads(r.stdout)["error"]["code"], 403)
        self.assertIn("that failed as a@example.com; the same call as another account:", r.stderr)
        self.assertIn("  gws --account side denied\n", r.stderr)
        self.assertIn("  gws --account work denied\n", r.stderr)

    def test_pinned_config_dir_is_pure_passthrough(self):
        r = self.run_tool("gws", "gmail", "users", "getProfile",
                          GOOGLE_WORKSPACE_CLI_CONFIG_DIR=str(self.profiles["gws-work"]))
        self.assertEqual(json.loads(r.stdout), {"emailAddress": "b@example.org"})
        self.assertEqual(r.stderr, "Using keyring backend: keyring\n")
        self.assertEqual(self.status_calls(), [])

    def test_one_account_is_pure_passthrough(self):
        shutil.rmtree(self.profiles["gws-work"])
        shutil.rmtree(self.profiles["gws-side"])
        r = self.run_tool("gws", "gmail", "+triage", "--query", "q")
        self.assertEqual(r.stderr, "Using keyring backend: keyring\nNo messages found matching query: q\n")

    def test_help_names_the_accounts_before_the_help(self):
        for args in (["--help"], [], ["gmail", "+send", "--help"], ["help"], ["drive", "-h"]):
            r = self.run_tool("gws", *args)
            direct = self.run_fake("gws", *args)
            self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout), args)
            first, rest = r.stderr.split("\n", 1)
            self.assertEqual(rest, direct.stderr, args)
            self.assertIn("gws: 3 accounts are signed in here: a@example.com (--account default), "
                          "c@example.net (--account side), b@example.org (--account work).", first, args)
            self.assertIn("--account all", first, args)
            self.assertIn("gws auth list", first, args)
        # Help text is not data: the line survives `2>&1 | head -1`, which keeps only it.
        r = self.run_shell("gws --help 2>&1 | head -1")
        self.assertIn("accounts are signed in here", r.stdout)

    def test_version_schema_and_pinned_help_pass_through_untouched(self):
        for args, env in ((["--version"], {}), (["-V"], {}), (["schema", "gmail.users.messages.list"], {}),
                          (["--help"], {"GOOGLE_WORKSPACE_CLI_CONFIG_DIR": str(self.profiles["gws-work"])})):
            r = self.run_tool("gws", *args, **env)
            direct = self.run_fake("gws", *args, **env)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (direct.returncode, direct.stdout, direct.stderr),
                             (args, env))
        self.assertEqual(self.status_calls(), [])
        shutil.rmtree(self.profiles["gws-work"])
        shutil.rmtree(self.profiles["gws-side"])
        r = self.run_tool("gws", "--help")
        self.assertEqual(r.stderr, "Using keyring backend: keyring\n")

    def test_a_reader_that_left_early_keeps_the_tools_exit_code(self):
        # The failure hint meets a closed pipe; pipefail still sees gws's own code, not Python's 120.
        r = self.run_shell("gws denied 2>&1 | true; echo ${PIPESTATUS[0]}")
        self.assertEqual(r.stdout.strip(), "1")
        r = self.run_shell("gws auth list | true; echo ${PIPESTATUS[0]}")
        self.assertEqual(r.stdout.strip(), "0")
        # --account all writes its envelope itself; a reader that leaves after 10 bytes is not a failure.
        r = self.run_shell("gws --account all drive files list | head -c 10 >/dev/null; echo ${PIPESTATUS[0]}",
                           FAKE_BIG="40000")
        self.assertEqual(r.stdout.strip(), "0", r.stderr[-400:])
        self.assertNotIn("BrokenPipe", r.stderr)

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "the command-line file rule reads /proc")
    def test_a_read_line_stays_out_of_a_file_the_command_line_opened(self):
        out = self.tmp / "out.json"
        r = self.run_shell(f"gws gmail users getProfile > {out} 2>&1; echo $?")
        self.assertEqual(r.stdout.strip(), "0")
        self.assertEqual(json.loads(out.read_text()), {"emailAddress": "a@example.com"})
        code, text = self.run_into_file(self.tmp / "harness.txt", str(ACCOUNTS / "gws"), "gmail", "users",
                                        "getProfile")
        self.assertEqual(code, 0)
        self.assertIn("gws: as a@example.com (the default profile), 1 of 3 accounts signed in here", text)

    def test_nested_calls_pass_through_untouched(self):
        r = self.run_tool("gws", "--account", "work", "gmail", HOV_ACCOUNT_STANDIN_ACTIVE="1")
        self.assertEqual(json.loads(r.stdout)["args"], ["--account", "work", "gmail"])
        self.assertEqual(self.status_calls(), [])

    def test_accounts_are_cached_until_a_credentials_file_changes(self):
        self.run_tool("gws", "gmail", "users", "getProfile")
        self.assertEqual(len(self.status_calls()), 3)
        self.reset_log()
        self.run_tool("gws", "gmail", "users", "getProfile")
        self.assertEqual(self.status_calls(), [])
        (self.profiles["gws-work"] / "credentials.enc").write_text("changed")
        (self.profiles["gws-work"] / "user").write_text("d@example.org")
        r = self.run_tool("gws", "gmail", "users", "getProfile")
        self.assertEqual([c["dir"] for c in self.status_calls()], [str(self.profiles["gws-work"])])
        self.assertIn("d@example.org", r.stderr)
        cache = self.tmp / "cache" / "hov-stack" / "accounts" / "gws.json"
        self.assertEqual(cache.stat().st_mode & 0o777, 0o600)

    def test_missing_real_tool_is_exit_127(self):
        r = self.run_tool("gws", "gmail", PATH=f"{ACCOUNTS}:/usr/bin:/bin")
        self.assertEqual(r.returncode, 127)
        self.assertIn("command not found", r.stderr)

    def inline(self, patch, *args):
        code = (f"import sys; sys.path.insert(0, {str(ACCOUNTS)!r}); import standin; {patch}; "
                f"sys.exit(standin.main({['gws', *args]!r}))")
        return subprocess.run([PYTHON, "-IB", "-c", code], env=self.env(), capture_output=True, text=True, timeout=60, check=False)

    def test_a_broken_hint_before_the_run_falls_back_to_the_real_tool(self):
        r = self.inline("standin.gws_profiles = lambda *a: 1 / 0", "gmail", "users", "getProfile")
        self.assertEqual(json.loads(r.stdout), {"emailAddress": "a@example.com"})
        self.assertIn("account hints unavailable (ZeroDivisionError", r.stderr)
        self.assertEqual(len(self.work_calls()), 1)

    def test_a_broken_hint_after_the_run_never_runs_the_command_twice(self):
        r = self.inline("standin.gws_after = lambda *a: 1 / 0", "denied")
        self.assertEqual(r.returncode, 1)
        self.assertIn("account hint failed after the command ran", r.stderr)
        self.assertEqual(len(self.work_calls()), 1)


class GcloudTests(Base):
    ACCOUNTS = ({"account": "x@example.com", "status": "ACTIVE"}, {"account": "y@example.com", "status": ""},
                {"account": "svc@proj.iam.gserviceaccount.com", "status": ""})

    def setUp(self):
        super().setUp()
        self.cfg = self.home / ".config" / "gcloud"
        self.cfg.mkdir(parents=True)
        (self.cfg / "credentials.db").write_text("x")
        (self.cfg / "active_config").write_text("default")
        self.set_accounts(self.ACCOUNTS)

    def set_accounts(self, rows):
        (self.cfg / "fake_accounts.json").write_text(json.dumps(list(rows)))
        (self.cfg / "credentials.db").write_text("x" * (len(rows) + 1))

    def list_calls(self):
        return [c for c in self.calls("gcloud") if c["args"][:2] == ["auth", "list"]]

    def retries(self, stderr):
        return [line.strip() for line in stderr.splitlines() if line.startswith("  gcloud ")]

    def test_reauth_failure_offers_the_service_account_first(self):
        r = self.run_tool("gcloud", "projects", "list", FAKE_GCLOUD="reauth")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Reauthentication failed", r.stderr)
        self.assertIn("that ran as x@example.com, the active account, and 2 other accounts are signed in here", r.stderr)
        self.assertEqual(self.retries(r.stderr)[:2], [
            ("gcloud projects list --account=svc@proj.iam.gserviceaccount.com   "
             "(service account: no interactive reauthentication)"),
            "gcloud projects list --account=y@example.com"])

    def test_options_before_the_command_still_get_hints(self):
        for args in (["--format", "json", "projects", "list"], ["--format=json", "projects", "list"],
                     ["--project", "p", "projects", "list"]):
            r = self.run_tool("gcloud", *args, FAKE_GCLOUD="reauth")
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("Retry as one of them:", r.stderr, args)
        r = self.run_tool("gcloud", "--project", "p", "config", "list", FAKE_GCLOUD="reauth")
        self.assertNotIn("Retry as one of them:", r.stderr)

    def test_permission_failure_keeps_gcloud_order(self):
        r = self.run_tool("gcloud", "projects", "describe", "p", FAKE_GCLOUD="denied")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.retries(r.stderr)[0], "gcloud projects describe p --account=y@example.com")

    def test_list_names_the_accounts_that_may_list_more(self):
        r = self.run_tool("gcloud", "projects", "list")
        self.assertEqual((r.returncode, r.stdout), (0, "proj-1\n"))
        self.assertIn("listed as x@example.com, the active account; 2 other signed-in accounts may list different "
                      "items: y@example.com, svc@proj.iam.gserviceaccount.com. "
                      "Another: gcloud projects list --account=y@example.com", r.stderr)

    def test_empty_list_says_nothing_was_listed(self):
        r = self.run_tool("gcloud", "projects", "list", FAKE_GCLOUD="empty")
        self.assertIn("Listed 0 items.", r.stderr)
        self.assertIn("listed nothing as x@example.com", r.stderr)

    def test_off_switch_runs_the_real_tool_untouched(self):
        # The agy shell and inherited PATHs put the stand-ins on PATH without claude-env.sh, so the
        # switch must work in the stand-in itself, per command.
        r = self.run_tool("gcloud", "projects", "list", FAKE_GCLOUD="empty", HOV_ACCOUNT_STANDINS="off")
        direct = self.run_fake("gcloud", "projects", "list", FAKE_GCLOUD="empty")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (direct.returncode, direct.stdout, direct.stderr))
        self.assertEqual(self.list_calls(), [])
        self.assertIn("listed nothing as", self.run_tool("gcloud", "projects", "list", FAKE_GCLOUD="empty").stderr)

    def test_ssh_runs_the_real_tool_directly(self):
        out = self.tmp / "ssh.out"
        with open(out, "w") as fh:
            start = time.monotonic()
            r = subprocess.run([str(ACCOUNTS / "gcloud"), "compute", "ssh", "vm", "--", "-f"],
                               env=self.env(), stdout=fh, stderr=fh, timeout=60, check=False)
            elapsed = time.monotonic() - start
        self.assertEqual(r.returncode, 0)
        self.assertLess(elapsed, 2.5, "the stand-in waited on a backgrounded child's output")
        self.assertEqual(out.read_text(), "ssh started\n")
        self.assertIsNone(self.calls("gcloud")[-1]["nested"])
        r = self.run_tool("gcloud", "compute", "ssh", "vm", FAKE_GCLOUD="reauth")
        direct = self.run_fake("gcloud", "compute", "ssh", "vm", FAKE_GCLOUD="reauth")
        self.assertEqual((r.returncode, r.stderr), (direct.returncode, direct.stderr))

    def test_a_list_piped_with_stderr_joined_stays_data_unless_empty(self):
        r = self.run_merged("gcloud", "projects", "list", "--format=json")
        self.assertEqual((r.returncode, r.stdout), (0, "proj-1\n"))
        r = self.run_merged("gcloud", "projects", "list", FAKE_GCLOUD="empty")
        self.assertIn("listed nothing as x@example.com", r.stdout)

    def test_adc_failure_points_at_the_signed_in_accounts(self):
        r = self.run_tool("gcloud", "auth", "application-default", "print-access-token", FAKE_GCLOUD="adc")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Application Default Credentials are not set, but 3 accounts are signed in", r.stderr)
        self.assertEqual(self.retries(r.stderr)[0],
                         "gcloud auth print-access-token --account=svc@proj.iam.gserviceaccount.com")

    def test_an_explicit_account_or_config_is_pure_passthrough(self):
        for args, env in ((["projects", "list", "--account=y@example.com"], {}),
                          (["projects", "list", "--configuration", "other"], {}),
                          (["projects", "list"], {"CLOUDSDK_CORE_ACCOUNT": "y@example.com"}),
                          (["projects", "list"], {"CLOUDSDK_ACTIVE_CONFIG_NAME": "other"}),
                          (["config", "list", "--account=y@example.com"], {}),
                          (["--help"], {"CLOUDSDK_CORE_ACCOUNT": "y@example.com"}),
                          (["--version"], {}), (["version"], {}), (["config", "set", "project", "p"], {})):
            r = self.run_tool("gcloud", *args, FAKE_GCLOUD="reauth", **env)
            direct = self.run_fake("gcloud", *args, FAKE_GCLOUD="reauth", **env)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (direct.returncode, direct.stdout, direct.stderr),
                             (args, env))
        self.assertEqual(self.list_calls(), [])

    def test_help_names_the_accounts_before_the_help(self):
        for args in (["--help"], ["help"], ["compute", "instances", "list", "--help"], ["projects", "list", "-h"]):
            r = self.run_tool("gcloud", *args, FAKE_GCLOUD="reauth")
            direct = self.run_fake("gcloud", *args, FAKE_GCLOUD="reauth")
            self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout), args)
            first, rest = r.stderr.split("\n", 1)
            self.assertEqual(rest, direct.stderr, args)
            self.assertEqual(first, "gcloud: 3 accounts are signed in to gcloud here; x@example.com is active "
                                    "(calls without --account run as it); the others are y@example.com, "
                                    "svc@proj.iam.gserviceaccount.com. One call as another: add "
                                    "--account=<account> (gcloud auth list names them).", args)

    def test_orientation_calls_name_the_other_accounts_after_success(self):
        for args in (["config", "list"], ["config", "get-value", "account"], ["config", "get", "project"],
                     ["--verbosity", "error", "config", "list"], ["info"]):
            r = self.run_tool("gcloud", *args)
            direct = self.run_fake("gcloud", *args)
            self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout), args)
            self.assertIn("x@example.com is active", r.stderr, args)
            self.assertIn("the others are y@example.com, svc@proj.iam.gserviceaccount.com", r.stderr, args)

    def test_orientation_calls_stay_quiet_when_their_output_is_data_or_they_fail(self):
        # `$(gcloud config get-value project 2>&1)` and `2>&1 | jq` read stderr as data.
        r = self.run_merged("gcloud", "config", "get-value", "project")
        self.assertEqual((r.returncode, r.stdout), (0, "ok \n"))
        r = self.run_shell("v=$(gcloud config get-value project 2>&1); printf '%s' \"$v\"")
        self.assertEqual(r.stdout, "ok ")
        r = self.run_tool("gcloud", "config", "list", FAKE_GCLOUD="reauth")
        direct = self.run_fake("gcloud", "config", "list", FAKE_GCLOUD="reauth")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (direct.returncode, direct.stdout, direct.stderr))

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "the command-line file rule reads /proc")
    def test_identity_lines_go_where_the_agent_reads_text_only(self):
        # `> out.txt 2>&1` and `&> out.txt` make a file a later step may parse: no line.
        out = self.tmp / "out.txt"
        for redirect in (f"> {out} 2>&1", f"&> {out}"):
            r = self.run_shell(f"gcloud config get-value project {redirect}; echo $?")
            self.assertEqual((r.stdout, out.read_text()), ("0\n", "ok \n"), redirect)
        # A script's whole output sent to a file by the shell that ran it: still the command line's file.
        script = self.tmp / "s.sh"
        script.write_text("gcloud config get-value project\n")
        r = self.run_shell(f"bash {script} > {out} 2>&1; echo $?")
        self.assertEqual(out.read_text(), "ok \n")
        # One socket for both streams (a program reading a child's merged output): no line.
        code, data = self.run_on_socket(str(ACCOUNTS / "gcloud"), "config", "get-value", "project")
        self.assertEqual((code, data), (0, "ok \n"))
        # The harness's own output file (a Claude Code tool shell's): the line shows.
        code, text = self.run_into_file(self.tmp / "harness.txt", str(ACCOUNTS / "gcloud"), "config", "list")
        self.assertEqual(code, 0)
        self.assertIn("x@example.com is active", text)

    def test_identity_calls_leave_stderr_order_and_terminal_to_the_tool(self):
        # The tool writes its own stderr, so merged output keeps the tool's order.
        code, text = self.run_into_file(self.tmp / "h.txt", str(ACCOUNTS / "gcloud"), "config", "get-value",
                                        "project", FAKE_GCLOUD="interleave")
        _, direct = self.run_into_file(self.tmp / "d.txt", str(self.fakebin / "gcloud"), "config", "get-value",
                                       "project", FAKE_GCLOUD="interleave")
        kept = [line for line in text.splitlines(True) if not line.startswith("gcloud: ")]
        self.assertEqual((code, "".join(kept)), (0, direct))
        self.assertIn("x@example.com is active", text)
        r = self.run_merged("gcloud", "config", "list", FAKE_GCLOUD="interleave")
        direct = subprocess.run([str(self.fakebin / "gcloud"), "config", "list"],
                                env=self.env(FAKE_GCLOUD="interleave"), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, timeout=60, check=False)
        self.assertEqual(r.stdout, direct.stdout)

    def test_a_closed_stdout_keeps_the_tools_exit_code(self):
        fake = self.fakebin / "gcloud"
        r = self.run_shell(f"gcloud config get-value project >&-; echo $?; {fake} config get-value project >&-; "
                           "echo $?")
        self.assertEqual(r.stdout.split(), ["0", "0"], r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        r = self.run_shell("gcloud projects list >&- 2>&-; echo $?")
        self.assertEqual(r.stdout.strip(), "0")

    def test_a_help_flag_after_the_separator_belongs_to_another_command(self):
        r = self.run_tool("gcloud", "projects", "list", "--", "-h")
        self.assertEqual(r.stdout, "proj-1\n")
        self.assertIn("listed as x@example.com", r.stderr)
        self.assertNotIn("accounts are signed in to gcloud here", r.stderr)

    def test_one_account_is_pure_passthrough(self):
        self.set_accounts(self.ACCOUNTS[:1])
        for args in (["--help"], ["config", "list"]):
            r = self.run_tool("gcloud", *args)
            direct = self.run_fake("gcloud", *args)
            self.assertEqual((r.stdout, r.stderr), (direct.stdout, direct.stderr), args)
        r = self.run_tool("gcloud", "projects", "list")
        self.assertEqual((r.stdout, r.stderr), ("proj-1\n", ""))

    def test_the_account_list_is_cached_until_credentials_change(self):
        self.run_tool("gcloud", "projects", "list")
        self.run_tool("gcloud", "projects", "list")
        self.assertEqual(len(self.list_calls()), 1)
        self.set_accounts(self.ACCOUNTS[:2])
        r = self.run_tool("gcloud", "projects", "list")
        self.assertEqual(len(self.list_calls()), 2)
        self.assertIn("1 other signed-in account may list", r.stderr)


class AwsTests(Base):
    def setUp(self):
        super().setUp()
        aws = self.home / ".aws"
        aws.mkdir()
        (aws / "config").write_text("[profile dev]\n[profile ops]\n")
        (aws / "fake_profiles").write_text("dev\nops\n")

    def test_no_credentials_names_the_profiles_with_retries(self):
        r = self.run_tool("aws", "sts", "get-caller-identity")
        self.assertEqual(r.returncode, 253)
        self.assertIn("Unable to locate credentials", r.stderr)
        self.assertIn("no profile was given, and 2 profiles are configured here: dev, ops.", r.stderr)
        self.assertIn("  aws sts get-caller-identity --profile=dev\n", r.stderr)
        self.assertIn("  aws sts get-caller-identity --profile=ops\n", r.stderr)

    def test_options_before_the_command_still_get_hints(self):
        for args in (["--region", "us-east-1", "sts", "get-caller-identity"],
                     ["--output=json", "sts", "get-caller-identity"]):
            r = self.run_tool("aws", *args)
            self.assertEqual(r.returncode, 253, args)
            self.assertIn("2 profiles are configured here: dev, ops.", r.stderr, args)
        r = self.run_tool("aws", "--output", "json", "configure", "list", FAKE_AWS="chain")
        direct = self.run_fake("aws", "--output", "json", "configure", "list", FAKE_AWS="chain")
        self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout))
        self.assertIn("2 named profiles are configured here: dev, ops.", r.stderr)

    def test_a_profile_is_pure_passthrough(self):
        for args, env in ((["sts", "get-caller-identity", "--profile", "dev"], {}),
                          (["sts", "get-caller-identity", "--profile=dev"], {}),
                          (["sts", "get-caller-identity"], {"AWS_PROFILE": "dev"}),
                          (["configure", "list", "--profile", "dev"], {})):
            r = self.run_tool("aws", *args, **env)
            self.assertEqual((r.returncode, r.stderr), (0, ""), (args, env))
        for args, env in ((["--version"], {}), (["configure", "set", "region", "x"], {}),
                          (["help"], {"AWS_PROFILE": "dev"})):
            r = self.run_tool("aws", *args, **env)
            direct = self.run_fake("aws", *args, **env)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (direct.returncode, direct.stdout, direct.stderr),
                             (args, env))
        self.assertEqual([c for c in self.calls("aws") if c["args"][:2] == ["configure", "list-profiles"]], [])

    def test_help_names_the_profiles_before_the_help(self):
        for args in (["help"], ["s3", "help"], ["s3", "ls", "help"], ["--help"]):
            r = self.run_tool("aws", *args)
            direct = self.run_fake("aws", *args)
            self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout), args)
            self.assertEqual(r.stderr.split("\n", 1)[0],
                             "aws: 2 named profiles are configured here: dev, ops. Without --profile, aws uses "
                             "its default credential chain; pick one per call with --profile <name> "
                             "(aws configure list-profiles names them).", args)

    def test_a_value_named_help_is_not_a_help_call(self):
        for args in (["ssm", "get-parameter", "--name", "help"], ["s3api", "get-object", "--key=x", "--bucket", "help"]):
            r = self.run_tool("aws", *args)
            direct = self.run_fake("aws", *args)
            self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout), args)
            self.assertNotIn("named profiles are configured here", r.stderr, args)
            self.assertIn(f"  aws {' '.join(args)} --profile=dev\n", r.stderr, args)

    @unittest.skipUnless(os.path.exists("/proc/self/stat"), "the command-line file rule reads /proc")
    def test_configure_list_keeps_out_of_a_file_the_command_line_opened(self):
        out = self.tmp / "out.txt"
        r = self.run_shell(f"aws configure list &> {out}; echo $?", FAKE_AWS="chain")
        self.assertEqual((r.stdout, out.read_text()), ("0\n", "configure\n"))
        r = self.run_merged("aws", "configure", "list", FAKE_AWS="chain")
        self.assertEqual(r.stdout, "configure\n")

    def test_identity_calls_name_the_profiles_after_success(self):
        r = self.run_tool("aws", "sts", "get-caller-identity", FAKE_AWS="chain")
        direct = self.run_fake("aws", "sts", "get-caller-identity", FAKE_AWS="chain")
        self.assertEqual((r.returncode, r.stdout), (direct.returncode, direct.stdout))
        self.assertIn("aws: that answered through the default credential chain. 2 named profiles", r.stderr)
        r = self.run_merged("aws", "sts", "get-caller-identity", FAKE_AWS="chain")
        self.assertEqual(json.loads(r.stdout), {"Account": "1", "Profile": None})

    def test_only_a_default_profile_gets_no_hint(self):
        (self.home / ".aws" / "fake_profiles").write_text("default\n")
        r = self.run_tool("aws", "sts", "get-caller-identity")
        self.assertEqual(r.returncode, 253)
        self.assertNotIn("profiles are configured", r.stderr)


class HelperTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ACCOUNTS))
        self.addCleanup(sys.path.remove, str(ACCOUNTS))
        import standin
        self.m = standin

    def test_flags_go_before_the_separator(self):
        self.assertEqual(self.m.with_flag(["a", "--", "b"], "--x"), ["a", "--x", "--", "b"])
        self.assertEqual(self.m.with_flag(["a"], "--x"), ["a", "--x"])

    def test_reads_and_writes_are_told_apart(self):
        for args in (["gmail", "+triage"], ["gmail", "users", "messages", "list"], ["drive", "files", "get"],
                     ["calendar", "+agenda"], ["auth", "status"], ["gmail", "users", "getProfile"]):
            self.assertTrue(self.m.gws_is_read(args), args)
        for args in (["gmail", "+send"], ["gmail", "users", "messages", "delete"], ["drive", "files", "create"],
                     ["drive", "+upload"], ["auth", "login"], ["sheets", "spreadsheets", "values", "update"]):
            self.assertFalse(self.m.gws_is_read(args), args)

    def test_dropped_line_detection_holds_only_a_possible_prefix(self):
        self.assertTrue(self.m.could_drop(self.m.GWS_KEYRING, b"Using key"))
        self.assertFalse(self.m.could_drop(self.m.GWS_KEYRING, b"Enter code: "))


class ActivationTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Path(tempfile.mkdtemp(prefix="standin-cfg-"))
        self.addCleanup(shutil.rmtree, self.cfg, True)
        (self.cfg / "bin").mkdir()
        os.symlink(ACCOUNTS, self.cfg / "bin" / "accounts")

    def path_after_sourcing(self, times=1, **extra):
        env = {"HOME": str(self.cfg), "PATH": "/usr/bin:/bin", "CLAUDE_CONFIG_DIR": str(self.cfg),
               "HOV_STACK_OVERLAY": str(self.cfg / "no-overlay"), "HOV_STACK_TOOL_SCOPE_TEST_MODE": "1",
               "HOV_STACK_TOOL_SCOPE_TEST_CGROUP_ROOT": str(self.cfg / "no-cgroup")}
        env.update(extra)
        env = {k: v for k, v in env.items() if v is not None}
        sources = "; ".join(['source "$1"'] * times)
        return subprocess.run(["bash", "-c", f'set -u; {sources}; printf "%s" "$PATH"', "_", str(ENV_FILE)],
                              env=env, capture_output=True, text=True, check=True).stdout

    def test_a_claude_code_tool_shell_gets_the_stand_ins_first(self):
        path = self.path_after_sourcing(times=2, CLAUDE_CODE_SESSION_ID="abc")
        self.assertTrue(path.startswith(f"{self.cfg}/bin/accounts:"), path)
        self.assertEqual(path.split(":").count(f"{self.cfg}/bin/accounts"), 1)

    def test_off_switch_and_other_shells_keep_the_real_tools(self):
        self.assertNotIn("bin/accounts", self.path_after_sourcing(CLAUDE_CODE_SESSION_ID="abc", HOV_ACCOUNT_STANDINS="off"))
        self.assertNotIn("bin/accounts", self.path_after_sourcing())


if __name__ == "__main__":
    unittest.main()
