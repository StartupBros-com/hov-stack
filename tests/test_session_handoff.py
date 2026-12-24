#!/usr/bin/env python3
"""Tests for scripts/session-handoff.py and the shared /pickup skill."""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "session-handoff.py"
ARCHIVE_SCRIPT = REPO / "scripts" / "session-archive.py"


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


H = load_module("session_handoff_under_test", SCRIPT)


def git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout.strip()


def init_repo_with_worktree(base: Path) -> tuple[Path, Path]:
    main_repo = base / "demo-repo"
    main_repo.mkdir()
    git(main_repo, "init", "-b", "main")
    git(main_repo, "config", "user.email", "dev@example.test")
    git(main_repo, "config", "user.name", "Test Dev")
    (main_repo / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    git(main_repo, "add", "app.py")
    git(main_repo, "commit", "-m", "initial commit")

    wt = base / "demo-repo-wt"
    git(main_repo, "worktree", "add", "-b", "feat/fix-bug", str(wt))
    return main_repo, wt


def write_jsonl(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(rec) + "\n" for rec in records)
    return path


def run_cli(args: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    for k in ("CLAUDE_CODE_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "CODEX_THREAD_ID"):
        merged.pop(k, None)
    if env:
        merged.update(env)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=merged,
        check=False,
    )


class SessionHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="session-handoff-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.main_repo, self.wt = init_repo_with_worktree(self.tmp)

    def _add_claude_session(
        self,
        sid: str,
        cwd: Path,
        *,
        branch: str = "feat/fix-bug",
        records: list[dict] | None = None,
        mtime: float | None = None,
    ) -> Path:
        slug = str(cwd).replace("/", "-")
        path = self.home / ".claude" / "projects" / slug / f"{sid}.jsonl"
        if records is None:
            records = [
                {
                    "type": "user",
                    "sessionId": sid,
                    "cwd": str(cwd),
                    "gitBranch": branch,
                    "timestamp": "2026-12-09T12:00:00Z",
                    "message": {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "<system-reminder>noise</system-reminder>Fix the division guard in app.py"},
                            {"type": "text", "text": "# Workflow authoring reference\n17k boilerplate"},
                        ],
                    },
                },
                {
                    "type": "assistant",
                    "sessionId": sid,
                    "timestamp": "2026-12-09T12:00:05Z",
                    "message": {
                        "role": "assistant",
                        "model": "claude-opus-5-5",
                        "content": [
                            {"type": "thinking", "thinking": "internal scratchpad should be omitted"},
                            {"type": "tool_use", "id": "t_read", "name": "Read", "input": {"file_path": str(cwd / "app.py")}},
                            {"type": "tool_use", "id": "t_edit", "name": "Edit", "input": {"file_path": str(cwd / "app.py")}},
                            {"type": "tool_use", "id": "t_bash", "name": "Bash", "input": {"command": "pytest -q"}},
                        ],
                    },
                },
                {
                    "type": "user",
                    "sessionId": sid,
                    "timestamp": "2026-12-09T12:00:08Z",
                    "message": {
                        "role": "user",
                        "content": [
                            {"type": "tool_result", "tool_use_id": "t_read", "content": "RAW_FILE_BODY_SHOULD_NOT_APPEAR"},
                            {"type": "tool_result", "tool_use_id": "t_edit", "content": "ok"},
                            {"type": "tool_result", "tool_use_id": "t_bash", "is_error": True, "content": "FAILED tests/test_app.py::test_div - ZeroDivisionError"},
                        ],
                    },
                },
                {
                    "type": "user",
                    "isSidechain": True,
                    "sessionId": sid,
                    "timestamp": "2026-12-09T12:00:09Z",
                    "message": {"role": "user", "content": "SIDECHAIN_NOISE_IGNORED"},
                },
                {
                    "type": "pr-link",
                    "sessionId": sid,
                    "prUrl": "https://github.com/example/demo-repo/pull/42",
                },
                {
                    "type": "assistant",
                    "sessionId": sid,
                    "timestamp": "2026-12-09T12:00:12Z",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Updated app.py, but test_div still fails on zero denominator."}],
                    },
                },
            ]
        write_jsonl(path, records)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _add_codex_session(
        self,
        sid: str,
        cwd: Path,
        *,
        branch: str = "main",
        mtime: float | None = None,
    ) -> Path:
        path = (
            self.home
            / ".codex"
            / "sessions"
            / "2026"
            / "12"
            / "09"
            / f"rollout-2026-12-09T12-00-00-{sid}.jsonl"
        )
        records = [
            {
                "timestamp": "2026-12-09T12:10:00Z",
                "type": "session_meta",
                "payload": {"id": sid, "cwd": str(cwd), "git": {"branch": branch}},
            },
            {
                "timestamp": "2026-12-09T12:10:01Z",
                "type": "turn_context",
                "payload": {"cwd": str(cwd), "model": "gpt-6-sol"},
            },
            {
                "timestamp": "2026-12-09T12:10:02Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "# AGENTS.md instructions\n\n<INSTRUCTIONS>\nCodex global rules\n</INSTRUCTIONS>"}],
                },
            },
            {
                "timestamp": "2026-12-09T12:10:03Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Audit retry backoff in worker.py"}],
                },
            },
            {
                "timestamp": "2026-12-09T12:10:04Z",
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "c1",
                    "name": "apply_patch",
                    "input": "*** Begin Patch\n*** Update File: worker.py\n@@\n*** End Patch",
                },
            },
            {
                "timestamp": "2026-12-09T12:10:05Z",
                "type": "response_item",
                "payload": {
                    "type": "local_shell_call",
                    "call_id": "c2",
                    "name": "local_shell_call",
                    "action": {"command": ["pytest", "tests/test_worker.py"]},
                },
            },
            {
                "timestamp": "2026-12-09T12:10:06Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "c2",
                    "output": "Exit code: 1\nAssertionError: expected jitter <= 5s",
                },
            },
            {
                "timestamp": "2026-12-09T12:10:08Z",
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Patched worker.py; jitter bound test still failing."}],
                },
            },
            {
                "timestamp": "2026-12-09T12:10:09Z",
                "type": "event_msg",
                "payload": {"type": "task_complete"},
            },
        ]
        write_jsonl(path, records)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def _add_agy_session(
        self,
        sid: str,
        cwd: Path,
        *,
        title: str = "Fix neon retry logic",
        parent_id: str = "",
        checkpoint: str = "",
        error_msg: str = "",
        mtime: float | None = None,
    ) -> Path:
        agy_dir = self.home / ".gemini" / "antigravity-cli"
        agy_dir.mkdir(parents=True, exist_ok=True)
        db = agy_dir / "conversation_summaries.db"
        con = sqlite3.connect(db)
        con.execute(
            "CREATE TABLE IF NOT EXISTS conversation_summaries ("
            "conversation_id TEXT PRIMARY KEY, title TEXT, workspace_uris TEXT, "
            "parent_conversation_id TEXT, status TEXT)"
        )
        con.execute(
            "INSERT OR REPLACE INTO conversation_summaries VALUES (?,?,?,?,?)",
            (sid, title, json.dumps([f"file://{cwd}"]), parent_id, "IDLE"),
        )
        con.commit()
        con.close()

        logs = agy_dir / "brain" / sid / ".system_generated" / "logs"
        path = logs / "transcript_full.jsonl"
        records: list[dict] = [
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "created_at": "2026-12-09T13:00:00Z",
                "content": (
                    "<USER_REQUEST>\nRefactor retry loop in client.ts\n</USER_REQUEST>\n"
                    "<ADDITIONAL_METADATA>\nCurrent time: 2026-12-09\n</ADDITIONAL_METADATA>"
                ),
            },
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-09T13:00:05Z",
                "model": "gemini-4-neon-xhigh",
                "thinking": "private reasoning omitted",
                "tool_calls": [
                    {"name": "edit_file", "args": {"Path": str(cwd / "client.ts")}},
                    {"name": "run_command", "args": {"CommandLine": "bun test client.test.ts"}},
                ],
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "created_at": "2026-12-09T13:00:06Z",
                "content": "Edited client.ts",
            },
            {
                "step_index": 3,
                "type": "GENERIC",
                "created_at": "2026-12-09T13:00:08Z",
                "content": "Command exited with code 0.\n3 pass, 0 fail",
            },
        ]
        if checkpoint:
            records.append(
                {
                    "step_index": 4,
                    "type": "CHECKPOINT",
                    "created_at": "2026-12-09T13:01:00Z",
                    "content": checkpoint,
                }
            )
        records.append(
            {
                "step_index": 5,
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-09T13:01:10Z",
                "model": "gemini-4-neon-xhigh",
                "content": "Refactored client.ts and verified all 3 tests pass.",
            }
        )
        if error_msg:
            records.append(
                {
                    "step_index": 6,
                    "type": "ERROR_MESSAGE",
                    "created_at": "2026-12-09T13:02:00Z",
                    "error": error_msg,
                }
            )
        write_jsonl(path, records)
        # Also write compact + chunk copies to ensure discovery does not double-count.
        write_jsonl(logs / "transcript.jsonl", records[:1])
        write_jsonl(logs / "chunks" / "transcript_full" / "00000001.jsonl", records[:1])
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_claude_pack_strips_noise_and_keeps_action_ledger(self):
        sid = "11111111-1111-4111-8111-111111111111"
        self._add_claude_session(sid, self.wt)
        (self.wt / "dirty.txt").write_text("wip\n", encoding="utf-8")

        res = run_cli(["--home", str(self.home), "pack", "--latest", "--cwd", str(self.wt), "--json"])
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        md = data["markdown"]

        self.assertEqual(data["agent"], "claude")
        self.assertEqual(data["session_id"], sid)
        self.assertIn("Fix the division guard in app.py", md)
        self.assertIn("https://github.com/example/demo-repo/pull/42", md)
        self.assertIn("ZeroDivisionError", md)
        self.assertIn("dirty.txt", md)
        self.assertIn("feat/fix-bug", md)
        # Stripped noise must not leak into pack
        self.assertNotIn("RAW_FILE_BODY_SHOULD_NOT_APPEAR", md)
        self.assertNotIn("internal scratchpad should be omitted", md)
        self.assertNotIn("17k boilerplate", md)
        self.assertNotIn("SIDECHAIN_NOISE_IGNORED", md)

    def test_codex_and_antigravity_parsing_and_subagent_filtering(self):
        codex_id = "22222222-2222-4222-8222-222222222222"
        agy_id = "33333333-3333-4333-8333-333333333333"
        sub_id = "44444444-4444-4444-8444-444444444444"
        self._add_codex_session(codex_id, self.main_repo)
        self._add_agy_session(
            agy_id,
            self.main_repo,
            checkpoint="# Compaction checkpoint\nRetained decision: exponential backoff cap 30s.",
            error_msg="Quota exhausted: resets in 2h",
        )
        self._add_agy_session(sub_id, self.main_repo, title="Child subagent", parent_id=agy_id)

        # List excludes nested agy subagent by default
        listed = run_cli(["--home", str(self.home), "list", "--cwd", str(self.main_repo), "--json"])
        self.assertEqual(listed.returncode, 0, listed.stderr)
        ids = {s["session_id"] for s in json.loads(listed.stdout)["sessions"]}
        self.assertEqual(ids, {codex_id, agy_id})

        # Codex pack
        c_res = run_cli(
            ["--home", str(self.home), "pack", "--agent", "codex", "--cwd", str(self.main_repo), "--json"]
        )
        self.assertEqual(c_res.returncode, 0, c_res.stderr)
        c_data = json.loads(c_res.stdout)
        self.assertEqual(c_data["agent"], "codex")
        self.assertEqual(c_data["stop_state"], "completed")
        self.assertIn("Audit retry backoff in worker.py", c_data["markdown"])
        self.assertIn("worker.py", c_data["markdown"])
        self.assertIn("expected jitter <= 5s", c_data["markdown"])
        self.assertNotIn("AGENTS.md instructions", c_data["markdown"])
        self.assertNotIn("Codex global rules", c_data["markdown"])

        # Antigravity pack via --agent neon alias
        a_res = run_cli(
            ["--home", str(self.home), "pack", "--agent", "neon", "--cwd", str(self.main_repo), "--json"]
        )
        self.assertEqual(a_res.returncode, 0, a_res.stderr)
        a_data = json.loads(a_res.stdout)
        self.assertEqual(a_data["agent"], "antigravity")
        self.assertEqual(a_data["stop_state"], "error")
        self.assertIn("Quota exhausted", a_data["markdown"])
        self.assertIn("exponential backoff cap 30s", a_data["markdown"])
        self.assertIn("Refactor retry loop in client.ts", a_data["markdown"])
        self.assertNotIn("<USER_REQUEST>", a_data["markdown"])
        self.assertNotIn("private reasoning omitted", a_data["markdown"])

    def test_sibling_worktree_fallback_and_cross_worktree_note(self):
        # Claude ran in self.wt; now user opens a fresh sibling worktree self.main_repo.
        sid = "55555555-5555-4555-8555-555555555555"
        self._add_claude_session(sid, self.wt, branch="feat/fix-bug")

        listed = run_cli(["--home", str(self.home), "list", "--cwd", str(self.main_repo), "--json"])
        self.assertEqual(listed.returncode, 0, listed.stderr)
        payload = json.loads(listed.stdout)
        self.assertEqual(payload["scope"], "sibling-worktree-fallback")
        self.assertEqual(len(payload["sessions"]), 1)
        self.assertEqual(payload["sessions"][0]["match_scope"], "sibling-worktree")

        packed = run_cli(["--home", str(self.home), "pack", "--latest", "--cwd", str(self.main_repo)])
        self.assertEqual(packed.returncode, 0, packed.stderr)
        self.assertIn("different worktree", packed.stdout)

    def test_a_custom_config_folder_lists_its_own_sessions(self):
        custom = self.tmp / "work-profile"
        custom.mkdir()
        self._add_claude_session("11111111-work", self.wt)
        (self.home / ".claude" / "projects").rename(custom / "projects")
        self._add_claude_session("22222222-home", self.wt)

        def listed(*args, **env):
            res = run_cli([*args, "list", "--cwd", str(self.wt), "--json"], env={"HOME": str(self.home), **env})
            self.assertEqual(res.returncode, 0, res.stderr)
            return [s["session_id"] for s in json.loads(res.stdout)["sessions"]]

        self.assertEqual(listed(CLAUDE_CONFIG_DIR=str(custom)), ["11111111-work"])
        self.assertEqual(listed(CLAUDE_CONFIG_DIR=""), ["22222222-home"])
        # --home names another home, which this user's setting says nothing about.
        other = listed("--home", str(self.home), HOME=str(self.tmp), CLAUDE_CONFIG_DIR=str(custom))
        self.assertEqual(other, ["22222222-home"])

    def test_self_exclusion_and_explicit_include_self(self):
        sid = "66666666-6666-4666-8666-666666666666"
        self._add_claude_session(sid, self.wt)

        excluded = run_cli(
            ["--home", str(self.home), "list", "--cwd", str(self.wt)],
            env={"CLAUDE_CODE_SESSION_ID": sid},
        )
        self.assertEqual(excluded.returncode, 1)

        included = run_cli(
            ["--home", str(self.home), "list", "--cwd", str(self.wt), "--include-self", "--json"],
            env={"CLAUDE_CODE_SESSION_ID": sid},
        )
        self.assertEqual(included.returncode, 0)
        self.assertEqual(len(json.loads(included.stdout)["sessions"]), 1)

    def test_budget_preserves_goal_anchor_and_stop_state(self):
        sid = "77777777-7777-4777-8777-777777777777"
        records = []
        for i in range(12):
            records.append(
                {
                    "type": "user",
                    "sessionId": sid,
                    "cwd": str(self.wt),
                    "timestamp": f"2026-12-09T12:{i:02d}:00Z",
                    "message": {
                        "role": "user",
                        "content": (
                            "ANCHOR_ORIGINAL_GOAL_TOKEN: migrate billing webhooks cleanly"
                            if i == 0
                            else f"Follow-up turn {i} " + ("x" * 600)
                        ),
                    },
                }
            )
            records.append(
                {
                    "type": "assistant",
                    "sessionId": sid,
                    "timestamp": f"2026-12-09T12:{i:02d}:30Z",
                    "message": {
                        "role": "assistant",
                        "content": f"Assistant reply {i} " + ("y" * 600),
                    },
                }
            )
        # Final unanswered user turn to verify in-progress stop state
        records.append(
            {
                "type": "user",
                "sessionId": sid,
                "cwd": str(self.wt),
                "timestamp": "2026-12-09T12:20:00Z",
                "message": {"role": "user", "content": "FINAL_PENDING_STEP_TOKEN: finish migration test"},
            }
        )
        self._add_claude_session(sid, self.wt, records=records)

        res = run_cli(
            [
                "--home",
                str(self.home),
                "pack",
                sid,
                "--cwd",
                str(self.wt),
                "--max-chars",
                "4000",
                "--json",
            ]
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        data = json.loads(res.stdout)
        self.assertLessEqual(data["chars"], 4001)
        self.assertGreater(data["omitted_turns"], 0)
        self.assertEqual(data["stop_state"], "in-progress")
        self.assertIn("ANCHOR_ORIGINAL_GOAL_TOKEN", data["markdown"])
        self.assertIn("FINAL_PENDING_STEP_TOKEN", data["markdown"])

    def test_the_fallback_rules_catch_a_token_after_an_encoded_separator(self):
        token = "gh" + "p_" + "0FAKE" * 6
        for sep in ("\\n", "\\u000a", "%0A", "\x1b[32m", "\x1b[m", "\\u001b[1;31m"):
            text = f"line{sep}{token}"
            for pattern, replacement in H._FALLBACK_REDACTIONS:
                text = pattern.sub(replacement, text)
            self.assertNotIn(token, text, sep)

    def test_redacts_secrets_by_default_and_allows_raw(self):
        sid = "88888888-8888-4888-8888-888888888888"
        fake_gh = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
        fake_db = "s3cr3tPass99"
        records = [
            {
                "type": "user",
                "sessionId": sid,
                "cwd": str(self.wt),
                "timestamp": "2026-12-09T12:00:00Z",
                "message": {
                    "role": "user",
                    "content": f"Debug login using {fake_gh} and postgres://app:{fake_db}@db.example.test/main",
                },
            },
            {
                "type": "assistant",
                "sessionId": sid,
                "timestamp": "2026-12-09T12:00:10Z",
                "message": {"role": "assistant", "content": "Checked connection string."},
            },
        ]
        self._add_claude_session(sid, self.wt, records=records)

        redacted = run_cli(["--home", str(self.home), "pack", sid, "--cwd", str(self.wt)])
        self.assertEqual(redacted.returncode, 0, redacted.stderr)
        self.assertNotIn(fake_gh, redacted.stdout)
        self.assertNotIn(fake_db, redacted.stdout)
        self.assertIn("<redacted>", redacted.stdout)

        raw = run_cli(["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--raw"])
        self.assertEqual(raw.returncode, 0, raw.stderr)
        self.assertIn(fake_gh, raw.stdout)

    def test_ambiguous_prefix_exits_2_and_archive_fallback_reads_pruned_session(self):
        id_a = "aaaaaaaa-1111-4111-8111-111111111111"
        id_b = "aaaaaaaa-2222-4222-8222-222222222222"
        self._add_claude_session(id_a, self.wt)
        self._add_claude_session(id_b, self.wt)

        amb = run_cli(["--home", str(self.home), "pack", "aaaaaaaa", "--cwd", str(self.wt)])
        self.assertEqual(amb.returncode, 2)
        self.assertIn("ambiguous", amb.stderr)

        if shutil.which("zstd") and ARCHIVE_SCRIPT.is_file():
            pruned_id = "99999999-9999-4999-8999-999999999999"
            live_file = self._add_claude_session(pruned_id, self.wt)
            store = self.tmp / "archive-store"
            cap = subprocess.run(
                [
                    sys.executable,
                    str(ARCHIVE_SCRIPT),
                    "--store",
                    str(store),
                    "--root",
                    f"claude={self.home / '.claude' / 'projects'}:1",
                    "capture",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cap.returncode, 0, cap.stderr)
            # Delete live transcript to prove archive fallback works
            live_file.unlink()
            res = run_cli(
                [
                    "--home",
                    str(self.home),
                    "pack",
                    pruned_id[:8],
                    "--cwd",
                    str(self.wt),
                    "--archive-dir",
                    str(store),
                    "--json",
                ]
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            data = json.loads(res.stdout)
            self.assertEqual(data["source"], "archive")
            self.assertEqual(data["session_id"], pruned_id)
            self.assertIn("Fix the division guard in app.py", data["markdown"])

    def test_pickup_skill_contract_across_harnesses(self):
        skill_dir = REPO / "skills-stack" / "pickup"
        skill_md = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
        openai_yaml = (skill_dir / "agents" / "openai.yaml").read_text(encoding="utf-8")
        codex_skills = (REPO / "codex-skills.txt").read_text(encoding="utf-8").splitlines()

        self.assertIn("disable-model-invocation: true", skill_md)
        self.assertIn("allow_implicit_invocation: false", openai_yaml)
        self.assertIn("pickup", [ln.strip() for ln in codex_skills if ln.strip() and not ln.strip().startswith("#")])
        self.assertEqual((skill_dir / "LICENSE").read_bytes(), (REPO / "LICENSE").read_bytes())

    def test_skills_localize_deploys_stack_pickup_to_claude_and_codex_preserving_symlinks(self):
        with tempfile.TemporaryDirectory(prefix="pickup-localize-") as td:
            root = Path(td)
            fake_home = root / "home"
            claude_skills = fake_home / ".claude" / "skills"
            codex_skills = fake_home / ".codex" / "skills"
            agents_skills = fake_home / ".agents" / "skills"
            local_dir = root / "local"
            stack_dir = root / "stack"
            codex_only = root / "codex-only"
            patches_dir = root / "patches"
            state_dir = root / "state"
            plugin_dir = root / "plugin"
            fake_bin = root / "bin"
            for d in (
                claude_skills,
                codex_skills,
                agents_skills,
                local_dir,
                stack_dir / "pickup" / "agents",
                stack_dir / "existing-link",
                codex_only,
                patches_dir,
                plugin_dir / ".claude-plugin",
                fake_bin,
            ):
                d.mkdir(parents=True, exist_ok=True)
            (plugin_dir / ".claude-plugin" / "plugin.json").write_text('{"name":"dummy"}\n', encoding="utf-8")
            jsm_stub = fake_bin / "jsm"
            jsm_stub.write_text('#!/bin/sh\nprintf "managed 1.0\\n"\n', encoding="utf-8")
            jsm_stub.chmod(0o755)

            pickup_src = REPO / "skills-stack" / "pickup"
            (stack_dir / "pickup" / "SKILL.md").write_bytes((pickup_src / "SKILL.md").read_bytes())
            (stack_dir / "pickup" / "agents" / "openai.yaml").write_bytes(
                (pickup_src / "agents" / "openai.yaml").read_bytes()
            )
            (stack_dir / "existing-link" / "SKILL.md").write_text(
                "---\nname: existing-link\ndescription: linked\n---\nbody\n", encoding="utf-8"
            )
            os.symlink(stack_dir / "existing-link", claude_skills / "existing-link")

            codex_list = root / "codex-skills.txt"
            codex_list.write_text("pickup\n", encoding="utf-8")
            plugin_list = root / "skill-plugins"
            plugin_list.write_text(f"{plugin_dir}\n", encoding="utf-8")

            env = {
                **os.environ,
                "HOME": str(fake_home),
                "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
                "SKILLS_DIR": str(claude_skills),
                "CODEX_SKILLS_DIR": str(codex_skills),
                "AGENTS_SKILLS_DIR": str(agents_skills),
                "SKILLS_LOCAL_DIR": str(local_dir),
                "SKILLS_STACK_DIR": str(stack_dir),
                "SKILLS_CODEX_ONLY_DIR": str(codex_only),
                "SKILLS_PATCHES_DIR": str(patches_dir),
                "SKILLS_LOCALIZE_STATE": str(state_dir),
                "CODEX_SKILLS_LIST": str(codex_list),
                "CODEX_SKILLS_HOST_LIST": "",
                "RETIRED_SKILLS_HOST_LIST": "",
                "SKILL_PLUGINS_LIST": str(plugin_list),
            }
            env.pop("HOV_STACK_OVERLAY", None)
            localize = REPO / "scripts" / "skills-localize.sh"

            r_apply = subprocess.run(
                ["bash", str(localize), "apply"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_apply.returncode, 0, r_apply.stdout + r_apply.stderr)
            self.assertTrue((claude_skills / "pickup" / "SKILL.md").is_file())
            self.assertTrue((codex_skills / "pickup" / "SKILL.md").is_file())
            self.assertTrue((codex_skills / "pickup" / "agents" / "openai.yaml").is_file())
            self.assertTrue((claude_skills / "existing-link").is_symlink())
            self.assertEqual(
                (claude_skills / "pickup" / "SKILL.md").read_bytes(),
                (pickup_src / "SKILL.md").read_bytes(),
            )

            # check mode must pass with 0 drift even with plugin folders enabled (check_unowned active)
            r_check = subprocess.run(
                ["bash", str(localize), "check"],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_check.returncode, 0, r_check.stdout + r_check.stderr)
            self.assertNotIn("DRIFT:", r_check.stdout)


    def _add_omp_session(
        self,
        sid: str,
        cwd: Path,
        *,
        title: str = "Fix omp handoff",
        records: list[dict] | None = None,
        mtime: float | None = None,
    ) -> Path:
        slug = str(cwd).replace("/", "-")
        path = self.home / ".omp" / "agent" / "sessions" / slug / f"2026-12-10T10-00-00-000Z_{sid}.jsonl"
        if records is None:
            records = [
                {
                    "type": "title",
                    "v": 1,
                    "title": title,
                    "source": "auto",
                    "updatedAt": "2026-12-10T10:00:00Z",
                    "pad": "   ",
                },
                {
                    "type": "session",
                    "version": 3,
                    "id": sid,
                    "timestamp": "2026-12-10T10:00:00Z",
                    "cwd": str(cwd),
                    "title": title,
                    "titleSource": "auto",
                },
                {
                    "type": "message",
                    "timestamp": "2026-12-10T10:00:05Z",
                    "message": {"role": "user", "content": "Patch app.py and run pytest"},
                },
                {
                    "type": "message",
                    "timestamp": "2026-12-10T10:00:10Z",
                    "message": {
                        "role": "assistant",
                        "model": "gemini-4-neon",
                        "content": [
                            {"type": "text", "text": "Updating app.py and running tests."},
                            {"type": "toolCall", "id": "tc_read", "name": "read", "arguments": {"path": "app.py"}},
                            {"type": "toolCall", "id": "tc_edit", "name": "edit", "arguments": {"path": "app.py"}},
                            {"type": "toolCall", "id": "tc_write", "name": "write", "arguments": {"path": "notes.txt"}},
                            {"type": "toolCall", "id": "tc_bash", "name": "bash", "arguments": {"command": "pytest -q"}},
                        ],
                    },
                },
                {
                    "type": "message",
                    "timestamp": "2026-12-10T10:00:15Z",
                    "message": {
                        "role": "toolResult",
                        "toolCallId": "tc_bash",
                        "content": [{"type": "text", "text": "2 passed in 0.1s"}],
                    },
                },
            ]
        write_jsonl(path, records)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def test_omp_discovery_and_pack(self):
        sid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        self._add_omp_session(sid, self.wt, title="OMP live session")

        res_list = run_cli(["--home", str(self.home), "list", "--cwd", str(self.wt), "--agent", "oh-my-pi", "--json"])
        self.assertEqual(res_list.returncode, 0, res_list.stderr)
        listed = json.loads(res_list.stdout)
        self.assertEqual(len(listed["sessions"]), 1)
        self.assertEqual(listed["sessions"][0]["agent"], "omp")
        self.assertEqual(listed["sessions"][0]["session_id"], sid)
        self.assertEqual(listed["sessions"][0]["title"], "OMP live session")

        res_pack = run_cli(["--home", str(self.home), "pack", sid[:8], "--cwd", str(self.wt), "--no-git", "--json"])
        self.assertEqual(res_pack.returncode, 0, res_pack.stderr)
        pack = json.loads(res_pack.stdout)
        self.assertEqual(pack["agent"], "omp")
        self.assertEqual(pack["title"], "OMP live session")
        self.assertEqual(pack["files_touched"], 2)
        self.assertIn("app.py", pack["markdown"])
        self.assertIn("notes.txt", pack["markdown"])
        self.assertIn("pytest -q", pack["markdown"])
        self.assertIn("Patch app.py and run pytest", pack["markdown"])

    def test_import_omp_invokes_omp_cli_and_falls_back_on_failure(self):
        sid = "99999999-8888-4777-8666-555555555555"
        claude_path = self._add_claude_session(sid, self.wt)

        # 1. Success path via HOV_OMP_BIN stub
        ok_bin = self.tmp / "fake-omp-ok.sh"
        ok_bin.write_text("#!/bin/sh\necho \"IMPORTED:$*\"\nexit 0\n", encoding="utf-8")
        ok_bin.chmod(0o755)
        res_ok = run_cli(
            ["--home", str(self.home), "import-omp", sid, "--cwd", str(self.wt), "--json"],
            env={"HOV_OMP_BIN": str(ok_bin)},
        )
        self.assertEqual(res_ok.returncode, 0, res_ok.stderr)
        data_ok = json.loads(res_ok.stdout)
        self.assertTrue(data_ok["imported"])
        self.assertIn(f"session import-claude {claude_path} --cwd {self.wt.resolve()}", data_ok["stdout"])

        # 2. pack --to-omp also invokes import-claude
        res_to_omp = run_cli(
            ["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--to-omp", "--json"],
            env={"HOV_OMP_BIN": str(ok_bin)},
        )
        self.assertEqual(res_to_omp.returncode, 0, res_to_omp.stderr)
        self.assertTrue(json.loads(res_to_omp.stdout)["imported"])

        # 3. Failure path falls back cleanly to rendering the handoff pack
        fail_bin = self.tmp / "fake-omp-fail.sh"
        fail_bin.write_text("#!/bin/sh\necho 'boom' >&2\nexit 1\n", encoding="utf-8")
        fail_bin.chmod(0o755)
        res_fb = run_cli(
            ["--home", str(self.home), "import-omp", str(claude_path), "--cwd", str(self.wt), "--no-git", "--json"],
            env={"HOV_OMP_BIN": str(fail_bin)},
        )
        self.assertEqual(res_fb.returncode, 0, res_fb.stderr)
        data_fb = json.loads(res_fb.stdout)
        self.assertFalse(data_fb["imported"])
        self.assertIn("boom", data_fb["import_error"])
        self.assertIn("Fix the division guard in app.py", data_fb["markdown"])

        # 4. pack --to-omp falls back the same way, and its JSON says the import failed and why
        res_pack_fb = run_cli(
            ["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--to-omp", "--no-git", "--json"],
            env={"HOV_OMP_BIN": str(fail_bin)},
        )
        self.assertEqual(res_pack_fb.returncode, 0, res_pack_fb.stderr)
        data_pack_fb = json.loads(res_pack_fb.stdout)
        self.assertFalse(data_pack_fb["imported"])
        self.assertIn("boom", data_pack_fb["import_error"])
        self.assertIn("Fix the division guard in app.py", data_pack_fb["markdown"])
        self.assertIn("falling back to handoff pack", res_pack_fb.stderr)


    def test_u17_default_harness_switch(self):
        """U17: HOV_DEFAULT_HARNESS=omp defaults `pack` target to omp; unset keeps claude pack; unknown errors."""
        sid = "88888888-7777-4666-8555-444444444444"
        claude_path = self._add_claude_session(sid, self.wt)

        ok_bin = self.tmp / "fake-omp-default.sh"
        ok_bin.write_text("#!/bin/sh\necho \"DEFAULT_IMPORT:$*\"\nexit 0\n", encoding="utf-8")
        ok_bin.chmod(0o755)

        res_omp = run_cli(
            ["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--json"],
            env={"HOV_DEFAULT_HARNESS": "omp", "HOV_OMP_BIN": str(ok_bin)},
        )
        self.assertEqual(res_omp.returncode, 0, res_omp.stderr)
        data_omp = json.loads(res_omp.stdout)
        self.assertTrue(data_omp["imported"])
        self.assertIn(f"session import-claude {claude_path}", data_omp["stdout"])

        res_claude = run_cli(
            ["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--no-git", "--json"],
            env={"HOV_DEFAULT_HARNESS": "", "HOV_OMP_BIN": str(ok_bin)},
        )
        self.assertEqual(res_claude.returncode, 0, res_claude.stderr)
        data_claude = json.loads(res_claude.stdout)
        self.assertNotIn("imported", data_claude)
        self.assertIn("markdown", data_claude)

        res_bad = run_cli(
            ["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--json"],
            env={"HOV_DEFAULT_HARNESS": "invalid-harness"},
        )
        self.assertEqual(res_bad.returncode, 2)
        self.assertIn("claude", res_bad.stderr)
        self.assertIn("omp", res_bad.stderr)

    def test_u17_reads_overlay_env_file_and_explicit_target_harness_wins(self):
        """U17: HOV_DEFAULT_HARNESS absent from process env is read from HOV_STACK_OVERLAY/env; --target-harness wins."""
        sid = "77777777-6666-4555-8444-333333333333"
        claude_path = self._add_claude_session(sid, self.wt)
        overlay = self.tmp / "hov-overlay"
        overlay.mkdir()
        (overlay / "env").write_text("export HOV_DEFAULT_HARNESS=omp\n", encoding="utf-8")

        ok_bin = self.tmp / "fake-omp-ov.sh"
        ok_bin.write_text("#!/bin/sh\necho \"OVERLAY_IMPORT:$*\"\nexit 0\n", encoding="utf-8")
        ok_bin.chmod(0o755)

        # Overlay env switches pack target to omp even when HOV_DEFAULT_HARNESS is absent from os.environ.
        res_ov = run_cli(
            ["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--json"],
            env={"HOV_STACK_OVERLAY": str(overlay), "HOV_OMP_BIN": str(ok_bin)},
        )
        self.assertEqual(res_ov.returncode, 0, res_ov.stderr)
        data_ov = json.loads(res_ov.stdout)
        self.assertTrue(data_ov["imported"])
        self.assertIn(f"session import-claude {claude_path}", data_ov["stdout"])

        # Explicit --target-harness claude overrides overlay/env HOV_DEFAULT_HARNESS=omp.
        res_exp = run_cli(
            ["--home", str(self.home), "pack", sid, "--cwd", str(self.wt), "--target-harness", "claude", "--no-git", "--json"],
            env={"HOV_STACK_OVERLAY": str(overlay), "HOV_OMP_BIN": str(ok_bin)},
        )
        self.assertEqual(res_exp.returncode, 0, res_exp.stderr)
        data_exp = json.loads(res_exp.stdout)
        self.assertNotIn("imported", data_exp)
        self.assertIn("markdown", data_exp)

        # /pickup SKILL.md pins pack commands to --pack-only so they always receive redacted Markdown under an omp overlay.
        skill_md = (REPO / "skills-stack" / "pickup" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("session-handoff.py pack <session-id> --pack-only", skill_md)
        self.assertIn("session-handoff.py pack --latest --pack-only", skill_md)
        res_pack_only = run_cli(
            ["--home", str(self.home), "pack", sid, "--pack-only", "--cwd", str(self.wt), "--no-git", "--json"],
            env={"HOV_STACK_OVERLAY": str(overlay), "HOV_OMP_BIN": str(ok_bin)},
        )
        self.assertEqual(res_pack_only.returncode, 0, res_pack_only.stderr)
        data_po = json.loads(res_pack_only.stdout)
        self.assertNotIn("imported", data_po)
        self.assertIn("markdown", data_po)
        self.assertIn("Fix the division guard in app.py", data_po["markdown"])

    def test_claude_byte_probe_handles_agent_name_order_ai_title_and_deep_user_line(self):
        sid = "55555555-6666-7777-8888-999999999999"
        slug = str(self.wt).replace("/", "-")
        cpath = self.home / ".claude" / "projects" / slug / f"{sid}.jsonl"
        cpath.parent.mkdir(parents=True, exist_ok=True)
        # >80 noise lines + two agent-name entries in tail + user line only in tail.
        recs = [
            {"type": "progress", "sessionId": sid, "cwd": str(self.wt), "gitBranch": "feat-wt", "pad": "x" * 512}
            for _ in range(90)
        ]
        recs.append({"type": "agent-name", "agentName": "first-agent-name"})
        recs.append({"type": "agent-name", "agentName": "second-agent-name"})
        recs.append({"type": "user", "message": {"role": "user", "content": "Late user message"}})
        cpath.write_text("\n".join(json.dumps(r) for r in recs) + "\n", encoding="utf-8")

        st = cpath.stat()
        cand = H._probe_claude_file(str(cpath), st)
        self.assertIsNotNone(cand)
        self.assertEqual(cand.session_id, sid)
        self.assertEqual(cand.cwd, str(self.wt))
        self.assertEqual(cand.branch, "feat-wt")
        self.assertEqual(cand.title, "first-agent-name")

        # ai-title overrides agent-name even when appended at the end of tail.
        with cpath.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "ai-title", "aiTitle": "Final AI Title"}) + "\n")
        cand2 = H._probe_claude_file(str(cpath), cpath.stat())
        self.assertEqual(cand2.title, "Final AI Title")

if __name__ == "__main__":
    unittest.main()
