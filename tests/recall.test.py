#!/usr/bin/env python3
"""bin/recall.py: finds what a compaction dropped, in this session only, and never prints a key."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

RECALL = Path(__file__).resolve().parents[1] / "bin" / "recall.py"
SID = "11111111-2222-3333-4444-555555555555"


def user(text, **kw):
    return {"type": "user", "timestamp": "2026-12-01T10:00:00Z", "message": {"content": text}, **kw}


def call(id_, command):
    return {"type": "assistant", "timestamp": "2026-12-01T10:01:00Z",
            "message": {"content": [{"type": "tool_use", "id": id_, "name": "Bash", "input": {"command": command}}]}}


def result(id_, text):
    return {"type": "user", "timestamp": "2026-12-01T10:02:00Z",
            "message": {"content": [{"type": "tool_result", "tool_use_id": id_, "content": text}]}}


class Recall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def write(self, records, sid=SID, project="-a-b"):
        d = self.home / ".claude" / "projects" / project
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sid}.jsonl").write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in records))

    def recall(self, *args, sid=SID):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "CLAUDE_CODE_SESSION_ID": sid}
        return subprocess.run([sys.executable, "-IB", str(RECALL), *args], check=False, capture_output=True, text=True, env=env, timeout=30)

    def test_the_dropped_detail_outranks_the_summary_that_mentions_it(self):
        self.write([call("a", "python3 /tmp/x9/timing.py --out /tmp/x9/r.json"),
                    user("Summary: ran the timing script", isCompactSummary=True)])
        first = self.recall("timing", "script", "tmp").stdout.splitlines()[0]
        self.assertIn("/tmp/x9/timing.py", first)
        self.assertIn("tool call, line 1", first)

    def test_an_earlier_lookup_never_outranks_the_record(self):
        self.write([result("r", "export folder is /srv/out42"), call("b", "recall export folder"),
                    result("b", "[2026 result, line 1] export folder is /srv/out42 export folder")])
        self.assertIn("result, line 1]", self.recall("export", "folder").stdout.splitlines()[0])

    def test_user_only(self):
        self.write([user("never email the list"), result("r", "never email appears in this file"),
                    user("never email, from a hook", isMeta=True)])
        out = self.recall("-u", "never email").stdout
        self.assertIn("line 1]", out)
        self.assertNotIn("line 2]", out)
        self.assertNotIn("line 3]", out)

    def test_another_session_in_the_same_folder_is_never_searched(self):
        self.write([user("our plan is alpha")])
        self.write([user("their plan is omega")], sid="99999999-2222-3333-4444-555555555555")
        self.assertIn("nothing in this transcript", self.recall("omega").stdout)
        for sid in ("", "../../x", "00000000-0000-0000-0000-000000000000"):
            r = self.recall("omega", sid=sid)
            self.assertEqual((r.returncode, r.stdout), (2, ""), sid)

    def test_keys_are_not_printed_even_when_the_passage_cuts_one(self):
        key = "sk-ant-" + "a1B2" * 12
        self.write([result("r", f"deploy token {key} end")])
        for width in ("40", "60", "320"):
            out = self.recall("-w", width, "deploy").stdout
            self.assertNotIn("a1B2a1B2", out, width)
        self.assertIn("[secret]", self.recall("deploy").stdout)

    def test_half_written_last_line_and_other_letters(self):
        self.write([user("the café menu is in İstanbul/plan.md"), '{"type":"user","message":{"content":"café'])
        r = self.recall("café")
        self.assertEqual(r.returncode, 0)
        self.assertIn("İstanbul/plan.md", r.stdout)

    def test_a_large_transcript_is_quick(self):
        filler = json.dumps(result("f", "lorem ipsum dolor " * 3000))
        self.write([filler] * 1200 + [result("r", "needle lives in /opt/needle.cfg")] + [filler] * 50)
        t = time.monotonic()
        self.assertIn("/opt/needle.cfg", self.recall("needle").stdout)
        self.assertLess(time.monotonic() - t, 10)


if __name__ == "__main__":
    unittest.main()
