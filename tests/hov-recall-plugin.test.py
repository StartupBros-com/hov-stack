#!/usr/bin/env python3
"""The hov-recall plugin is bin/recall.py with the harness's own credential rules, and nothing in it has fallen behind.

  python3 tests/hov-recall-plugin.test.py --write     bring the plugin's two copied files up to date"""
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "hov-recall"
HEAD = '''"""The credential shapes recall masks. Written by tests/hov-recall-plugin.test.py --write; do not edit.

The first part is from bin/papercut.py and the rest from scripts/session-search.py, in the hov-stack repo."""
from __future__ import annotations

import re

'''
RULES = '''

def redaction_rules():
    return REDACTIONS + EXTRA_REDACTIONS


'''


def cut(path, first, after):
    """The source from `first` up to `after`."""
    text = (ROOT / path).read_text()
    start = text.find("\n" + first) + 1
    end = text.find(after, start)
    if not start or end < 0:
        raise SystemExit(f"{path} no longer runs from {first!r} to {after!r}: update copies() in {__file__}")
    return text[start:end].rstrip() + "\n"


def copies():
    search = "scripts/session-search.py"
    redact = HEAD + cut("bin/papercut.py", "_KEY_BLOCK = ", "\n_REDACT_TRIGGER = ") + "\n" + cut(search, "WITHHELD = ", "\n_rules: ") \
        + RULES + cut(search, "def apply_redactions(", "\ndef load_archive(")
    return {"lib/recall.py": (ROOT / "bin" / "recall.py").read_text(), "lib/redact.py": redact}


class RecallPlugin(unittest.TestCase):
    def test_the_copies_are_current(self):
        for name, text in copies().items():
            self.assertTrue((PLUGIN / name).read_text() == text, f"plugins/hov-recall/{name} is behind. Run: python3 tests/hov-recall-plugin.test.py --write")

    def test_the_harness_suite_passes_on_the_plugin(self):
        r = subprocess.run([sys.executable, "-B", str(ROOT / "tests" / "recall.test.py")], check=False, capture_output=True, text=True,
                           env={**os.environ, "RECALL_UNDER_TEST": str(PLUGIN / "lib" / "recall.py")}, timeout=240)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])

    def test_the_note_is_the_harness_note(self):
        hook = (ROOT / "hooks" / "SessionStart" / "compact-recall.js").read_text()
        parts = re.findall(r"""(['"])(.*?)\1(?=\s*(?:\+|;))""", hook[hook.index("const NOTE"):hook.index("function onPath")])
        note = "".join(p for _, p in parts)
        self.assertTrue(note.startswith("This session was just compacted."), note)
        note = note.replace("`recall WORDS` first", "`recall -s WORDS`$with first")
        self.assertIn(note.replace("`recall ", "\\`$recall ").replace(")`", ")\\`").replace("WORDS`", "WORDS\\`"), (PLUGIN / "hooks" / "compacted.sh").read_text())

    def test_the_plugins_own_tests(self):
        r = subprocess.run([str(PLUGIN / "tests" / "ci.sh")], check=False, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        for name, text in copies().items():
            (PLUGIN / name).write_text(text)
    else:
        unittest.main()
