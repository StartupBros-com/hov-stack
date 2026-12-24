#!/usr/bin/env python3
"""Verify settings.json permission rules for hov-search:
- read-only query/diagnostic subcommands are allowed
- disabling redaction (--no-redact) escalates to ask
- write/resident/bulk-export subcommands (embed, export, serve) stay unallowed (prompt)
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "settings.json"
RULES = Path(__file__).resolve().parent / "permission_rules.py"

_spec = importlib.util.spec_from_file_location("permission_rules", RULES)
assert _spec is not None and _spec.loader is not None
_rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_rules)
decide = _rules.decide


class HovSearchPermissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.permissions = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]

    def test_readonly_subcommands_are_allowed(self) -> None:
        allowed = [
            "hov-search search \"oauth refresh\" --json --limit 5",
            "hov-search show codex/abc.jsonl:42 -C 5",
            "hov-search sessions --workspace /tmp/repo --days 14 --json",
            "hov-search said \"merge it\" --since 2026-12-01 --json",
            "hov-search timeline --days 7",
            "hov-search stats --json",
            "hov-search status",
            "hov-search doctor --json",
            "hov-search explain \"foo AND bar\"",
            "hov-search --version",
            "hov-search --help",
        ]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertEqual(decide(cmd, self.permissions), "allow")

    def test_no_redact_escalates_to_ask(self) -> None:
        redaction_bypass = [
            "hov-search search \"token\" --no-redact --json",
            "hov-search show codex/abc.jsonl:1 --no-redact",
            "hov-search sessions --no-redact --json",
            "hov-search export codex/abc.jsonl --no-redact",
        ]
        for cmd in redaction_bypass:
            with self.subTest(cmd=cmd):
                self.assertEqual(decide(cmd, self.permissions), "ask")

    def test_write_export_and_server_subcommands_are_not_allowed(self) -> None:
        must_prompt = [
            "hov-search",
            "hov-search embed --limit 100",
            "hov-search export codex/abc.jsonl",
            "hov-search serve --mcp",
            "hov-search --index-dir /tmp/other search foo",
            "CLAUDE_CONFIG_DIR=/tmp/other hov-search said foo",
            "hov-search --archive-dir /tmp/other doctor --json",
        ]
        for cmd in must_prompt:
            with self.subTest(cmd=cmd):
                self.assertEqual(decide(cmd, self.permissions), "prompt")


class HovSkillsPermissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.permissions = json.loads(SETTINGS.read_text(encoding="utf-8"))["permissions"]

    def test_readonly_subcommands_are_allowed(self) -> None:
        allowed = [
            "hov-skills probe",
            "hov-skills probe --json",
            "hov-skills check",
            "hov-skills check --json",
            "hov-skills doctor --json",
            "hov-skills doctor --fail-on unredirected-markdown,stale-overlays,version-lag",
            "hov-skills --version",
            "hov-skills --help",
        ]
        for cmd in allowed:
            with self.subTest(cmd=cmd):
                self.assertEqual(decide(cmd, self.permissions), "allow")

    def test_mutating_subcommands_are_not_allowed(self) -> None:
        must_prompt = [
            "hov-skills",
            "hov-skills compile",
            "hov-skills compile --adopt",
            "hov-skills jsm-wrap -- install rg-optimized",
        ]
        for cmd in must_prompt:
            with self.subTest(cmd=cmd):
                self.assertEqual(decide(cmd, self.permissions), "prompt")


if __name__ == "__main__":
    unittest.main(verbosity=2)
