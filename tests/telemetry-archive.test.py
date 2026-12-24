#!/usr/bin/env python3
"""telemetry-archive against a scratch router database, a fake gh and scratch transcripts."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/telemetry-archive.py"
DAY = 86_400_000
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
path = sys.argv[2]
with open(os.environ["GH_LOG"], "a") as f: f.write(path + "\\n")
if os.environ.get("GH_FAIL"): sys.exit("gh: HTTP 500")
def repo(name, **kw): return {"full_name": name, "fork": False, "archived": False, "permissions": {"push": True}, **kw}
if os.environ.get("GH_FAIL_REPO") and "/" + os.environ["GH_FAIL_REPO"] + "/" in path: sys.exit("gh: HTTP 403")
if path.startswith("user/repos"):
    print(json.dumps([repo("o/a"), repo("o/b"), repo("o/fork", fork=True), repo("o/old", archived=True), repo("x/theirs", permissions={"push": False})]))
else: print(json.dumps({"count": 3, "path": path}))
"""


class TelemetryArchive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "bin").mkdir()
        gh = self.root / "bin/gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.out = self.root / "out"
        self.project = self.root / "claude" / "projects" / "p"
        self.project.mkdir(parents=True)
        self.env = dict(os.environ, PATH=f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
                        HOV_ROUTER_DB=str(self.root / "r.db"), TELEMETRY_ARCHIVE_DIR=str(self.out),
                        CLAUDE_CONFIG_DIR=str(self.root / "claude"), GH_LOG=str(self.root / "gh.log"))
        self.now = time.time_ns() // 1_000_000
        self.today = self.now // DAY * DAY
        with sqlite3.connect(self.root / "r.db") as db:
            db.execute("CREATE TABLE requests (id TEXT, timestamp INTEGER, client_session_id TEXT, cost_usd REAL, project TEXT)")
            db.execute("CREATE TABLE routing_attempts (id TEXT, timestamp INTEGER)")
        self.whole = json.dumps({"device_id": "d", "session_id": "s-1", "cc_entrypoint": "cli"}, separators=(",", ":"))
        self.cut = self.whole[:self.whole.index("s-1") + 6]

    def rows(self, *rows):
        with sqlite3.connect(self.root / "r.db") as db:
            db.executemany("INSERT INTO requests VALUES (?,?,?,?,?)", rows)

    def run_it(self, *args, **env):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env={**self.env, **env}, text=True,
                              capture_output=True, check=False)

    def saved(self, days_ago):
        day = datetime.fromtimestamp((self.today - days_ago * DAY) / 1000, UTC).strftime("%Y-%m-%d")
        path = self.out / f"router/requests-{day}.jsonl.zst"
        if not path.exists():
            return None
        return [json.loads(x) for x in subprocess.check_output(["zstd", "-dcq", str(path)]).splitlines()]

    def link(self, pr, session, name="t.jsonl", **extra):
        with (self.project / name).open("a") as f:
            f.write(json.dumps({"type": "pr-link", "sessionId": session, "prUrl": f"https://github.com/{pr}", **extra},
                               separators=(",", ":")) + "\n")

    def test_saves_each_finished_day_once_with_every_column_and_never_today(self):
        self.rows(("a", self.today - 3 * DAY, self.whole, 0.5, "x"), ("b", self.today - 2 * DAY - 1, None, None, None),
                  ("c", self.now, None, 1.0, None))
        r = self.run_it("capture")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.saved(3), [
            {"id": "a", "timestamp": self.today - 3 * DAY, "client_session_id": self.whole, "cost_usd": 0.5, "project": "x"},
            {"id": "b", "timestamp": self.today - 2 * DAY - 1}])
        self.assertEqual(self.saved(2), [], "a day without requests is saved as empty, not as missing")
        self.assertIsNone(self.saved(0))
        modes = {p.stat().st_mode & 0o077 for p in [self.out, *self.out.rglob("*")]}
        self.assertEqual(modes, {0}, "only the owner can read the archive")
        # The router deletes the day; what was saved stays as it was.
        with sqlite3.connect(self.root / "r.db") as db:
            db.execute("DELETE FROM requests WHERE id='a'")
        self.assertEqual(self.run_it("capture").returncode, 0)
        self.assertEqual(len(self.saved(3)), 2)

    def test_an_interrupted_day_is_saved_again(self):
        self.rows(("a", self.today - 3 * DAY, None, 0.5, None))
        (self.out / "router").mkdir(parents=True)
        self.run_it("capture")
        path = next((self.out / "router").glob("requests-*"))
        path.rename(path.with_name(path.name + ".partial"))
        self.run_it("capture")
        self.assertEqual(len(self.saved(3)), 1)

    def test_one_failed_source_fails_the_run_and_spares_the_others(self):
        self.rows(("a", self.today - 3 * DAY, None, 0.5, None))
        r = self.run_it("capture", GH_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("github not saved", r.stderr)
        self.assertEqual(len(self.saved(3)), 1)
        self.assertEqual(list(self.out.glob("github/*.json")), [])
        r = self.run_it("capture", HOV_ROUTER_DB=str(self.root / "absent.db"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("router not saved", r.stderr)
        self.assertEqual(len(list(self.out.glob("github/*.json"))), 1)
        self.assertFalse((self.root / "absent.db").exists())

    def test_github_traffic_covers_your_own_public_repositories_once_a_day(self):
        self.run_it("capture")
        saved = json.loads(next(self.out.glob("github/*.json")).read_text())
        self.assertEqual(list(saved), ["o/a", "o/b"])
        self.assertEqual(sorted(saved["o/a"]), ["clones", "popular/paths", "popular/referrers", "views"])
        calls = len((self.root / "gh.log").read_text().splitlines())
        self.run_it("capture")
        self.assertEqual(len((self.root / "gh.log").read_text().splitlines()), calls)

    def test_one_unreadable_repository_does_not_cost_the_others_their_counts(self):
        r = self.run_it("capture", GH_FAIL_REPO="b")
        self.assertEqual(r.returncode, 1)
        self.assertIn("o/b", r.stderr)
        self.assertEqual(list(json.loads(next(self.out.glob("github/*.json")).read_text())), ["o/a"])

    def test_a_link_is_not_glued_to_a_line_a_full_disk_cut_off(self):
        self.out.mkdir()
        (self.out / "pr-sessions.jsonl").write_text('{"pr":"o/r#1","session":"s-0"')
        self.link("o/r/pull/9", "s-9")
        self.assertEqual(self.run_it("capture").returncode, 0)
        r = self.run_it("pr-cost", "o/r#9")
        self.assertEqual([s["session"] for s in json.loads(r.stdout)["prs"][0]["sessions"]], ["s-9"])

    def test_pr_cost_joins_saved_and_live_rows_and_both_shapes_of_session_id(self):
        self.rows(("a", self.today - 3 * DAY, self.cut, 0.5, None), ("b", self.now, self.whole, 0.25, None),
                  ("c", self.now, "s-1", 0.25, None), ("d", self.now, "s-2", 9.0, None))
        self.link("O/r/pull/7", "s-1")
        self.link("O/r/pull/8", "s-1")
        with (self.project / "t.jsonl").open("a") as f:
            f.write(json.dumps({"type": "user", "text": '"type":"pr-link"'}) + "\nnot json \"type\":\"pr-link\"\n")
        self.assertEqual(self.run_it("capture").returncode, 0)
        self.assertEqual(self.run_it("capture").returncode, 0)
        self.assertEqual(len((self.out / "pr-sessions.jsonl").read_text().splitlines()), 2)
        with (self.out / "pr-sessions.jsonl").open("a") as f:
            f.write(json.dumps({"pr": "o/r#7", "session": "s-1", "how": "landed"}) + "\n{\"pr\":\n")
        r = self.run_it("pr-cost", "o/r#7", "https://github.com/O/r/pull/99")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["prs"], [
            {"pr": "o/r#7", "sessions": [{"session": "s-1", "requests": 3, "list_price_usd": 1.0, "prs_in_session": 2}]},
            {"pr": "o/r#99", "sessions": []}])
        self.assertEqual(self.run_it("pr-cost", "nonsense").returncode, 2)


if __name__ == "__main__":
    unittest.main()
