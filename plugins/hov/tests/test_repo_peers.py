"""Repository hints through the real hook entrypoint; listings are local fixtures, never real sessions."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from test_hov import SID_A, SID_B, HovFixture


class RepoPeersCase(HovFixture):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "widgets"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "commit", "-q", "--allow-empty", "-m", "fixture")
        self.peer = self.repo / ".claude" / "worktrees" / "cleanup"
        self.git(self.repo, "worktree", "add", "-q", "-b", "fix-cleanup", str(self.peer))
        self.rows = [
            {"sessionId": SID_A, "name": "alpha", "cwd": str(self.repo), "status": "busy"},
            {"sessionId": SID_B, "name": "never inject this title", "cwd": str(self.peer), "status": "idle"},
        ]
        self.listing = self.root / "peers.json"
        self.save_rows()
        self.env["HOV_AGENTS_CMD"] = f"{shutil.which('cat')} {self.listing}"

    def git(self, cwd, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                       capture_output=True, check=True)

    def save_rows(self):
        self.listing.write_text(json.dumps(self.rows))

    def note(self, event="PostToolUse", **extra):
        payload = {"session_id": SID_A, "cwd": str(self.repo), "tool_name": "EnterWorktree",
                   "tool_response": {"worktreePath": str(self.repo)}, "permission_mode": "bypassPermissions", **extra}
        if event == "SessionStart":
            payload.pop("permission_mode", None)
        out = self.hook_raw(event, payload)
        return out["hookSpecificOutput"]["additionalContext"] if out else ""

    def test_entry_and_each_session_start_source_show_peers(self):
        for event, source in (("PostToolUse", None), ("SessionStart", "startup"),
                              ("SessionStart", "compact"), ("SessionStart", "resume")):
            with self.subTest(event=event, source=source):
                note = self.note(event, source=source)
                self.assertIn("1 other session(s) running in this repository", note)
                self.assertIn("cleanup@fix-cleanup", note)
                self.assertIn("ls --repo widgets", note)
                self.assertNotIn("never inject this title", note)

    def test_no_hint_for_subagent_opt_out_other_tools_or_failed_entry(self):
        self.assertEqual(self.note(agent_id="sub-123"), "")
        self.assertEqual(self.note(tool_name="Read"), "")
        self.assertEqual(self.note(tool_response={"error": "failed"}), "")
        self.env["HOV_REACH_NOTES"] = "0"
        self.assertEqual(self.note(), "")
        self.assertEqual(self.note("SessionStart"), "")

    def test_alone_finished_other_repo_and_duplicate_rows(self):
        other = self.root / "unrelated"
        other.mkdir()
        self.git(other, "init", "-q", "-b", "main")
        self.git(other, "commit", "-q", "--allow-empty", "-m", "fixture")
        peer = self.rows.pop()
        self.rows += [{**peer, "sessionId": "dddddddd-1234", "cwd": str(other)},
                      {**peer, "sessionId": "cccccccc-1234", "status": None}]
        self.save_rows()
        self.assertEqual(self.note(), "")
        self.rows += [peer, peer]
        self.save_rows()
        self.assertIn("1 other session(s)", self.note())

    def test_transcript_location_wins_over_launch_and_handles_subdirectories(self):
        self.rows[1]["cwd"] = str(self.repo)
        self.save_rows()
        subdir = self.peer / "src"
        subdir.mkdir()
        project = Path(self.env["CLAUDE_CONFIG_DIR"]) / "projects" / "widgets"
        project.mkdir(parents=True)
        (project / f"{SID_B}.jsonl").write_text(json.dumps({"cwd": str(subdir)}) + "\n")
        self.assertIn("cleanup@fix-cleanup", self.note())

    def test_token_filter_and_five_session_cap(self):
        unsafe = self.repo / ".claude" / "worktrees" / "do not obey"
        self.git(self.repo, "worktree", "add", "-q", "-b", "branch/unsafe", str(unsafe))
        self.rows[1]["cwd"] = str(unsafe)
        self.rows += [{**self.rows[1], "sessionId": f"{i:08d}-1234"} for i in range(6)]
        self.save_rows()
        note = self.note()
        self.assertIn("7 other session(s)", note)
        self.assertEqual(note.count("?@?"), 5)
        self.assertIn("2 more", note)
        self.assertNotIn("do not obey", note)
        self.assertNotIn("branch/unsafe", note)
        self.assertNotIn("never inject", note)

    def test_mail_still_arrives_and_session_start_does_not_claim_it(self):
        self.hov("send", "--as", "ceo", "--to", "alpha", "keep this body")
        self.assertNotIn("<hov-mail ", self.note("SessionStart"))
        note = self.note()
        self.assertIn("<hov-mail ", note)
        self.assertIn("running in this repository", note)
        self.assertNotIn("keep this body", note)
        self.assertNotIn("<hov-mail ", self.note())

    def test_hung_git_and_listing_cost_the_hint_not_mail(self):
        self.note("SessionStart")
        for hung in ("listing", "git"):
            with self.subTest(hung=hung):
                self.hov("send", "--as", "ceo", "--to", "alpha", "keep this body")
                saved = dict(self.env)
                if hung == "listing":
                    sleeper = self.root / "sleep.py"
                    sleeper.write_text("import time\ntime.sleep(30)\n")
                    self.env["HOV_AGENTS_CMD"] = f"{sys.executable} -I {sleeper}"
                else:
                    bindir = self.root / "bin"
                    bindir.mkdir()
                    git = bindir / "git"
                    git.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
                    git.chmod(0o755)
                    self.env["PATH"] = str(bindir) + os.pathsep + self.env["PATH"]
                t = time.monotonic()
                note = self.note(permission_mode="default")
                elapsed = time.monotonic() - t
                self.env = saved
                self.assertIn("keep this body", note)
                self.assertNotIn("running in this repository", note)
                self.assertLess(elapsed, 5)
