#!/usr/bin/env python3
"""Hermetic unit tests for the learn-more-words skill and its history miner."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO / "plugins" / "hov-stack" / "skills" / "learn-more-words"
MINER_PATH = SKILL_DIR / "scripts" / "mine-history.py"


def load_miner():
    spec = importlib.util.spec_from_file_location("learn_more_words_miner", MINER_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["learn_more_words_miner"] = mod
    spec.loader.exec_module(mod)
    return mod


MH = load_miner()


def write_jsonl(path: Path, records: list[dict], *, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


class SkillContractTests(unittest.TestCase):
    def test_frontmatter_license_and_codex_gate(self):
        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_md.startswith("---\n"))
        fm_raw = skill_md.split("\n---\n", 1)[0][4:]
        fm = yaml.safe_load(fm_raw)
        self.assertEqual(fm["name"], "learn-more-words")
        self.assertIs(fm.get("disable-model-invocation"), True)
        self.assertTrue(fm.get("description", "").strip())

        self.assertEqual(
            (SKILL_DIR / "LICENSE").read_bytes(),
            (REPO / "LICENSE").read_bytes(),
            "first-party pack skill must carry byte-identical root LICENSE",
        )

        openai_yaml = yaml.safe_load((SKILL_DIR / "agents" / "openai.yaml").read_text(encoding="utf-8"))
        self.assertIs(openai_yaml["policy"]["allow_implicit_invocation"], False)
        self.assertTrue(openai_yaml["interface"]["display_name"])

        codex_skills = {
            line.split("#", 1)[0].strip()
            for line in (REPO / "codex-skills.txt").read_text(encoding="utf-8").splitlines()
            if line.split("#", 1)[0].strip()
        }
        self.assertIn("learn-more-words", codex_skills)


class CleaningAndRedactionTests(unittest.TestCase):
    def test_clean_human_text_strips_wrappers_acks_and_self_commands(self):
        self.assertEqual(MH.clean_human_text("yes"), "")
        self.assertEqual(MH.clean_human_text("LGTM!"), "")
        self.assertEqual(MH.clean_human_text("/compact"), "")
        self.assertEqual(
            MH.clean_human_text(
                "<command-name>/learn-more-words</command-name><command-args>game feel</command-args>"
            ),
            "",
        )
        self.assertEqual(
            MH.clean_human_text(
                "This session is being continued from a previous conversation that ran out of context."
            ),
            "",
        )
        self.assertEqual(
            MH.clean_human_text("<task-notification>worker finished exit 0</task-notification>"),
            "",
        )
        cleaned = MH.clean_human_text(
            "<system-reminder>ignore me</system-reminder>"
            "The jumping still feels super floaty and unresponsive after leaving a ledge."
            "<ide_opened_file>/workspace/player.ts</ide_opened_file>"
        )
        self.assertEqual(
            cleaned,
            "The jumping still feels super floaty and unresponsive after leaving a ledge.",
        )

        agy_wrapped = (
            "<USER_REQUEST>\nWhy does the hero typography look cramped next to the pricing cards?\n</USER_REQUEST>"
            "<ADDITIONAL_METADATA>time=2026-12-14</ADDITIONAL_METADATA>"
        )
        self.assertEqual(
            MH.clean_human_text(agy_wrapped),
            "Why does the hero typography look cramped next to the pricing cards?",
        )

        # Self-closing XML continuation summary, handoff wrapper + trivial greeting,
        # stray <pasted_content> tag, and automated worker/probe prompts.
        self.assertEqual(
            MH.clean_human_text(
                "<artifact-content-authored-by-others/> The summarized conversation included Artifact content. "
                "This session is being continued from a previous conversation that ran out of context."
            ),
            "",
        )
        self.assertEqual(
            MH.clean_human_text(
                "Earlier conversation context is saved at /tmp/handoff-123.md; "
                "read it if needed to answer the request below. how's it going?"
            ),
            "",
        )
        self.assertEqual(
            MH.clean_human_text(
                '<pasted_content id="18eb"> I want the homepage spacing to feel cleaner and more intentional.'
            ),
            "I want the homepage spacing to feel cleaner and more intentional.",
        )
        for automated in (
            "This is a permissions probe. Make each Bash call below exactly once.",
            "Do not use any tools. Between the words BEGIN and END list code points.",
            "Process the 72 bookmark(s) in ./.state/pending-bookmarks.json following instructions.",
            "You are auditing an optimization solver against the rules. You write no solver. In this folder: PROBLEM.md.",
            "You are one builder for the existing R29 campaign. No delegation or campaign setup. Follow this brief: read brief.md",
            "Load private-skills:beat-the-best as your FIRST step and follow it.",
            "Resume PR #871 closeout: read the review workflow result, check CI, then merge.",
        ):
            with self.subTest(automated=automated[:40]):
                self.assertEqual(MH.clean_human_text(automated), "")

    def test_status_proxy_phrases_boost_prompt_score(self):
        now = 1_800_000_000.0
        plain = "Please check the landing page layout and update the hero copy."
        proxy = "Please check the landing page layout so it looks like what a top 1% marketer would ship, not AI slop."
        self.assertGreater(MH.score_prompt(proxy, now, now), MH.score_prompt(plain, now, now))

    def test_secret_redaction_covers_common_credentials(self):
        # Construct synthetic secret shapes dynamically so scanners do not flag test literals.
        api_key = "sk-" + "proj-" + ("a1B2c3D4" * 4)
        gh_tok = "ghp_" + ("9z8Y7x6W" * 5)
        slack_tok = "xoxb-" + "123456789-" + ("abcDEF" * 3)
        aws_key = "AKIA" + "0123456789ABCDEF"
        jwt = "eyJ" + "hbGciOiJIUzI1NiJ9" + "." + "eyJ" + "zdWIiOiIxMjM0NTY3ODkwIn0" + "." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV"
        pem = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA " + "PRIVATE KEY-----"
        sample = (
            f"Testing key {api_key} and {gh_tok} and {slack_tok} and {aws_key} "
            f"and Bearer {('t0k3nVal' * 4)} and {jwt} and https://alice:s3cr3tp4ss@example.com/db "
            f"and STRIPE_SECRET=supersecretvalue999 {pem}"
        )
        redacted = MH.redact_secrets(sample)
        for secret in (api_key, gh_tok, slack_tok, aws_key, jwt, "s3cr3tp4ss", "supersecretvalue999", "MIIEpAIBAAKCAQEA"):
            self.assertNotIn(secret, redacted)
        for sep in ("\\n", "\\u000a", "%0A", "\x1b[32m", "\x1b[m", "\\u001b[1;31m"):
            for secret in (api_key, gh_tok, slack_tok, aws_key, jwt):
                self.assertNotIn(secret, MH.redact_secrets(f"line{sep}{secret}"), sep)
        self.assertIn("[REDACTED_API_KEY]", redacted)
        self.assertIn("[REDACTED_GH_TOKEN]", redacted)
        self.assertIn("[REDACTED_SLACK_TOKEN]", redacted)
        self.assertIn("[REDACTED_AWS_KEY]", redacted)
        self.assertIn("[REDACTED_JWT]", redacted)
        self.assertIn("[REDACTED_PRIVATE_KEY]", redacted)

    def test_project_normalization_collapses_worktrees_and_hidden_subdirs(self):
        self.assertEqual(
            MH.normalize_project_name("/workspace/my-game/.claude/worktrees/jump-fix", "fallback"),
            "my-game",
        )
        self.assertEqual(
            MH.normalize_project_name("/srv/code/search-core/.campaign/run-42/sub", "fallback"),
            "search-core",
        )
        self.assertEqual(
            MH.normalize_project_name(None, "-srv-Projects-synth-audio--claude-worktrees-eq"),
            "synth-audio",
        )
        self.assertEqual(
            MH.normalize_project_name(None, "-srv-SITES-bench-suite--experiment-run-r5"),
            "bench-suite",
        )
        self.assertTrue(MH.is_temp_path("/tmp/scratch-probe"))
        self.assertTrue(MH.is_temp_bucket("-tmp-harness-test"))
        self.assertFalse(MH.is_temp_path("/workspace/my-game"))


class MultiSourceMinerTests(unittest.TestCase):
    def test_mines_claude_codex_and_antigravity_filtering_noise_and_tmp(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            claude_dir = root / "claude_projects"
            codex_dir = root / "codex_sessions"
            agy_dir = root / "agy_brain"

            # 1. Claude Code: real game project (including a worktree) + subagent + /tmp scratch
            write_jsonl(
                claude_dir / "-srv-Projects-pixel-brawler" / "sess-1.jsonl",
                [
                    {"type": "ai-title", "aiTitle": "Combat feel tuning with token " + "ghp_" + ("A" * 24)},
                    {
                        "type": "user",
                        "isMeta": True,
                        "cwd": "/srv/Projects/pixel-brawler",
                        "message": {"role": "user", "content": "Injected skill metadata that should be skipped"},
                    },
                    {
                        "type": "user",
                        "isSidechain": True,
                        "cwd": "/srv/Projects/pixel-brawler",
                        "message": {"role": "user", "content": "Subagent sidechain message that should be skipped"},
                    },
                    {
                        "type": "user",
                        "cwd": "/srv/Projects/pixel-brawler/.claude/worktrees/combat-pass",
                        "message": {
                            "role": "user",
                            "content": "Every sword swing feels weightless and enemies don't react with any punch.",
                        },
                    },
                    {
                        "type": "user",
                        "cwd": "/srv/Projects/pixel-brawler/.claude/worktrees/combat-pass",
                        "message": {
                            "role": "user",
                            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
                        },
                    },
                    {
                        "type": "user",
                        "cwd": "/srv/Projects/pixel-brawler/.claude/worktrees/combat-pass",
                        "message": {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": "When I press jump slightly before landing it ignores my input completely.",
                                }
                            ],
                        },
                    },
                ],
                mtime=now - 3600,
            )
            # Subagent file must be ignored completely
            write_jsonl(
                claude_dir / "-srv-Projects-pixel-brawler" / "agent-sub1.jsonl",
                [
                    {
                        "type": "user",
                        "cwd": "/srv/Projects/pixel-brawler",
                        "message": {"role": "user", "content": "Subagent prompt that must never be extracted."},
                    }
                ],
                mtime=now - 1800,
            )
            # Temp scratch bucket must be skipped by default
            write_jsonl(
                claude_dir / "-tmp-probe-123" / "sess-tmp.jsonl",
                [
                    {
                        "type": "user",
                        "cwd": "/tmp/probe-123",
                        "message": {"role": "user", "content": "Temporary harness probe prompt should stay excluded."},
                    }
                ],
                mtime=now - 600,
            )

            # 2. Codex: event_msg + duplicate response_item + old pruned date dir
            write_jsonl(
                codex_dir / "2027" / "01" / "15" / "rollout-1.jsonl",
                [
                    {"type": "session_meta", "payload": {"cwd": "/srv/Projects/landing-kit"}},
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": "# AGENTS.md instructions for landing-kit"}],
                        },
                    },
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "user_message",
                            "message": "The headline spacing feels uneven and the numbers jump sideways while ticking.",
                        },
                    },
                    {
                        "type": "response_item",
                        "payload": {
                            "type": "message",
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_text",
                                    "text": "The headline spacing feels uneven and the numbers jump sideways while ticking.",
                                }
                            ],
                        },
                    },
                ],
                mtime=now - 7200,
            )
            # Old 2020 directory should be pruned when days=90
            write_jsonl(
                codex_dir / "2020" / "01" / "01" / "rollout-old.jsonl",
                [
                    {"type": "session_meta", "payload": {"cwd": "/srv/Projects/ancient-app"}},
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "user_message",
                            "message": "Ancient prompt from years ago outside the 90 day window.",
                        },
                    },
                ],
                mtime=now - (400 * 86400),
            )

            # 3. Antigravity transcript
            write_jsonl(
                agy_dir / "conv-abc" / ".system_generated" / "logs" / "transcript.jsonl",
                [
                    {
                        "type": "USER_INPUT",
                        "content": "<USER_REQUEST>\nWhen traffic spikes all workers stampede the same cold cache key at once.\n</USER_REQUEST>",
                    },
                    {"type": "PLANNER_RESPONSE", "content": "Assistant reply ignored"},
                ],
                mtime=now - 5400,
            )

            stats, packed, titles = MH.mine_history(
                sources=("claude", "codex", "antigravity"),
                days=90,
                max_sessions=50,
                max_per_project=8,
                budget=24_000,
                project_filter=None,
                include_tmp=False,
                claude_dir=claude_dir,
                codex_dir=codex_dir,
                agy_dir=agy_dir,
                now=now,
            )

            self.assertEqual(sorted(stats.sources_present), ["antigravity", "claude", "codex"])
            self.assertEqual(stats.files_unreadable, 0)
            self.assertEqual(set(packed.keys()), {"pixel-brawler", "landing-kit", "antigravity"})
            self.assertEqual(len(packed["pixel-brawler"]), 2)
            self.assertEqual(len(packed["landing-kit"]), 1)
            self.assertEqual(len(packed["antigravity"]), 1)
            # Secret inside ai-title was redacted
            self.assertIn("[REDACTED_GH_TOKEN]", titles["pixel-brawler"][0])
            # Subagent, tmp, and old 2020 prompts were excluded
            all_text = " ".join(e.text for entries in packed.values() for e in entries)
            self.assertNotIn("Subagent", all_text)
            self.assertNotIn("Temporary harness probe", all_text)
            self.assertNotIn("Ancient prompt", all_text)
            self.assertIn("weightless", all_text)
            self.assertIn("jump sideways", all_text)
            self.assertIn("stampede", all_text)

    def test_auto_all_time_fallback_when_default_window_has_only_older_sessions(self):
        now = 1_800_000_000.0
        with tempfile.TemporaryDirectory() as tmp:
            claude_dir = Path(tmp) / "claude_projects"
            write_jsonl(
                claude_dir / "-srv-Projects-synth-lab" / "old.jsonl",
                [
                    {
                        "type": "user",
                        "cwd": "/srv/Projects/synth-lab",
                        "message": {
                            "role": "user",
                            "content": "The kick drum and bass guitar fight each other in the low end of the mix.",
                        },
                    }
                ],
                mtime=now - (200 * 86400),
            )
            stats, packed, _ = MH.mine_history(
                sources=("claude",),
                days=None,
                max_sessions=20,
                max_per_project=5,
                budget=10_000,
                project_filter=None,
                include_tmp=False,
                claude_dir=claude_dir,
                codex_dir=Path(tmp) / "missing-codex",
                agy_dir=Path(tmp) / "missing-agy",
                now=now,
            )
            self.assertTrue(stats.fallback_all_time)
            self.assertIn("synth-lab", packed)
            self.assertEqual(stats.prompts_shown, 1)

    def test_large_file_head_and_tail_sampling_extracts_both_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            big_path = Path(tmp) / "huge.jsonl"
            filler = json.dumps({"type": "assistant", "message": {"role": "assistant", "content": "x" * 4000}}) + "\n"
            head_rec = json.dumps(
                {
                    "type": "user",
                    "cwd": "/srv/Projects/shader-box",
                    "message": {
                        "role": "user",
                        "content": "Opening prompt: specular highlights look plasticky on brushed aluminum.",
                    },
                }
            ) + "\n"
            tail_rec = json.dumps(
                {
                    "type": "user",
                    "cwd": "/srv/Projects/shader-box",
                    "message": {
                        "role": "user",
                        "content": "Closing correction: edges still shimmer and flicker whenever the camera pans slowly.",
                    },
                }
            ) + "\n"
            # Build a file strictly larger than LARGE_FILE_THRESHOLD (~6.25 MiB)
            repeat_count = (MH.LARGE_FILE_THRESHOLD // len(filler)) + 64
            with big_path.open("w", encoding="utf-8") as fh:
                fh.write(head_rec)
                for _ in range(repeat_count):
                    fh.write(filler)
                fh.write(tail_rec)

            sf = MH.SessionFile("claude", big_path, time.time(), big_path.stat().st_size, "shader-box")
            _, project, _, prompts = MH.extract_claude_session(sf)
            self.assertEqual(project, "shader-box")
            joined = " ".join(prompts)
            self.assertIn("plasticky on brushed aluminum", joined)
            self.assertIn("shimmer and flicker", joined)

    def test_cli_json_project_filter_and_error_handling(self):
        with tempfile.TemporaryDirectory() as tmp:
            claude_dir = Path(tmp) / "claude_projects"
            write_jsonl(
                claude_dir / "-srv-Projects-alpha" / "s1.jsonl",
                [
                    {
                        "type": "user",
                        "cwd": "/srv/Projects/alpha",
                        "message": {
                            "role": "user",
                            "content": "Make the hover menu stop flickering when my mouse moves diagonally toward it.",
                        },
                    }
                ],
            )
            write_jsonl(
                claude_dir / "-srv-Projects-beta" / "s2.jsonl",
                [
                    {
                        "type": "user",
                        "cwd": "/srv/Projects/beta",
                        "message": {
                            "role": "user",
                            "content": "Our SQLite writes keep blocking readers during bulk imports.",
                        },
                    }
                ],
            )
            # Malformed JSON line must be skipped cleanly
            with (claude_dir / "-srv-Projects-alpha" / "s1.jsonl").open("a", encoding="utf-8") as fh:
                fh.write("{corrupt json line\n")

            proc = subprocess.run(
                [
                    sys.executable,
                    str(MINER_PATH),
                    "--json",
                    "--project",
                    "alpha",
                    "--claude-dir",
                    str(claude_dir),
                    "--codex-dir",
                    str(Path(tmp) / "no-codex"),
                    "--agy-dir",
                    str(Path(tmp) / "no-agy"),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            data = json.loads(proc.stdout)
            self.assertEqual([p["name"] for p in data["projects"]], ["alpha"])
            self.assertIn("diagonally", data["projects"][0]["prompts"][0]["text"])

            # Invalid --source returns exit code 2 with diagnostic on stderr
            bad = subprocess.run(
                [sys.executable, str(MINER_PATH), "--source", "bogus"],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(bad.returncode, 2)
            self.assertIn("unknown --source", bad.stderr)


if __name__ == "__main__":
    unittest.main()
