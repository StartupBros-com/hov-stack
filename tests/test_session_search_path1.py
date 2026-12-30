"""The archive and the indexer against the real hov-search:
- capped zstd frames, and a hit in any of them read back by its line
- index-time echo_blocks / echo_calls, including across incremental passes
- date filters by each message's own time
- a new index, one in another format, and a host where hov-search is missing
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
ARCHIVE_PY = SCRIPTS / "session-archive.py"
SEARCH_PY = SCRIPTS / "session-search.py"
# Built by CI's Rust job, which then runs this file; elsewhere the tests that need it skip.
HOV_SEARCH_BIN = next(
    (p for p in (ROOT / "tools" / "hov-search" / "target" / kind / "hov-search" for kind in ("debug", "release")) if p.is_file()),
    None,
)


def load_script(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


A = load_script("session_archive_path1_test", ARCHIVE_PY)
S = load_script("session_search_path1_test", SEARCH_PY)

U1 = "11111111-1111-1111-1111-111111111111"
U2 = "22222222-2222-2222-2222-222222222222"


def claude_msg(text: str, *, role: str = "user", ts: str = "2026-12-09T12:00:00Z", cwd: str = "/work/app") -> bytes:
    rec = {
        "type": role,
        "timestamp": ts,
        "cwd": cwd,
        "message": {"role": role, "content": [{"type": "text", "text": text}]},
    }
    return (json.dumps(rec) + "\n").encode("utf-8")


def claude_tool_call(call_id: str, command: str, *, ts: str = "2026-12-09T12:01:00Z", cwd: str = "/work/app") -> bytes:
    rec = {
        "type": "assistant",
        "timestamp": ts,
        "cwd": cwd,
        "message": {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}],
        },
    }
    return (json.dumps(rec) + "\n").encode("utf-8")


def claude_tool_result(call_id: str, output: str, *, ts: str = "2026-12-09T12:01:05Z", cwd: str = "/work/app") -> bytes:
    rec = {
        "type": "user",
        "timestamp": ts,
        "cwd": cwd,
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": call_id, "content": output}],
        },
    }
    return (json.dumps(rec) + "\n").encode("utf-8")


class Path1ArchiveAndSeekTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ss-path1-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.claude_dir = self.root / "claude"
        self.store_dir = self.root / "store"
        self.index_dir = self.root / "index"
        self.claude_dir.mkdir()

    def write_src(self, rel: str, data: bytes, *, append: bool = False) -> Path:
        p = self.claude_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "ab" if append else "wb") as fh:
            fh.write(data)
        return p

    def capture(self, frame_bytes: int | None = None):
        env_patch = {}
        if frame_bytes is not None:
            env_patch["SESSION_ARCHIVE_FRAME_BYTES"] = str(frame_bytes)
        with mock.patch.dict(os.environ, env_patch):
            roots = [A.Root("claude", str(self.claude_dir), 1)]
            arch = A.Archive(str(self.store_dir), roots)
            try:
                arch.capture(full=True)
            finally:
                arch.close()

    def run_cli(self, *args: str, env_extra: dict | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        env = dict(env_extra or {})
        with mock.patch.dict(os.environ, env), mock.patch.object(
            S, "TANTIVY_BIN", str(HOV_SEARCH_BIN or S.TANTIVY_BIN)
        ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = S.main(["--store", str(self.store_dir), "--index", str(self.index_dir), *args])
        return code, out.getvalue(), err.getvalue()

    def hov_search(self, *args: str) -> dict:
        run = subprocess.run(
            [str(HOV_SEARCH_BIN), "--index-dir", str(self.index_dir), "--archive-dir", str(self.store_dir),
             *args, "--json"],
            capture_output=True, text=True, timeout=60, check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        return json.loads(run.stdout)

    @unittest.skipUnless(HOV_SEARCH_BIN, "tools/hov-search is not built")
    def test_capped_zstd_frames_split_large_append_and_seek_across_split_lines(self):
        # Craft a transcript with ~30 lines (~12 KB total) and cap frames at 2048 bytes so
        # lines inevitably split across zstd frame boundaries.
        lines = []
        for i in range(1, 31):
            marker = f"uniquemarker{i:03d}"
            pad = f"padding_{i}_" * 35
            lines.append(claude_msg(f"line {i} {marker} {pad}", ts=f"2026-12-09T12:{i:02d}:00Z"))
        raw = b"".join(lines)
        self.write_src(f"proj/{U1}.jsonl", raw)

        # Capture with 2 KiB frame cap -> multiple independent zstd frames.
        self.capture(frame_bytes=2048)

        arch = A.Archive(str(self.store_dir), [], readonly=True)
        try:
            _, st, _ = next(iter(arch.listed("claude", f"{U1}.jsonl")))
            zst_path = arch.stream_path(st)
            spans = A.frame_spans(zst_path, 0, st.store_bytes)
            self.assertGreaterEqual(len(spans), 4)
            self.assertEqual(spans[0][0], 0)
            self.assertEqual(spans[-1][1], st.store_bytes)
            self.assertEqual(A.frame_scan(zst_path, st.store_bytes), st.store_bytes)
            # Plain zstd -dc still decodes byte-identically.
            dec = subprocess.run([A.ZSTD, "-dcq", zst_path], capture_output=True, check=True)
            self.assertEqual(dec.stdout, raw)
        finally:
            arch.close()

        # Index and verify frame_offsets recorded multiple checkpoints including skip_partial=1.
        code, _, err = self.run_cli("index")
        self.assertEqual(code, 0, err)
        db = sqlite3.connect(str(self.index_dir / "driver.sqlite3"))
        try:
            cps = db.execute(
                "SELECT first_line, store_off, content_off, skip_partial FROM frame_offsets ORDER BY first_line"
            ).fetchall()
            self.assertGreaterEqual(len(cps), 4)
            self.assertTrue(any(cp[1] > 0 for cp in cps))
            self.assertTrue(any(cp[3] == 1 for cp in cps), f"expected at least one split-line frame: {cps}")
        finally:
            db.close()

        # A hit on a line at, before or after a split is found and read back from the archive.
        for target in (1, 5, 12, 18, 25, 30):
            marker = f"uniquemarker{target:03d}"
            hits = self.hov_search("search", marker, "--lexical")["hits"]
            self.assertEqual([h["line"] for h in hits], [target])
            self.assertIn(marker, hits[0]["snippet"])
            self.assertIn(marker, json.dumps(self.hov_search("show", hits[0]["ref"], "--context", "1")))

    @unittest.skipUnless(HOV_SEARCH_BIN, "tools/hov-search is not built")
    def test_index_time_echo_table_drops_own_search_echoes_without_reading_archive(self):
        # Pass 1: user message + search tool_use + ordinary tool_use.
        part1 = b"".join([
            claude_msg("investigate zephyr deployment bug", ts="2026-12-09T14:00:00Z"),
            claude_tool_call("call-search-1", 'python3 ~/.claude/scripts/session-search.py search "zephyr"', ts="2026-12-09T14:00:10Z"),
            claude_tool_call("call-other-1", 'echo "zephyr normal command"', ts="2026-12-09T14:00:20Z"),
        ])
        self.write_src(f"proj/{U1}.jsonl", part1)
        self.capture()
        code, _, err = self.run_cli("index")
        self.assertEqual(code, 0, err)

        # Pass 2 (incremental append): tool_results arrive for both calls!
        part2 = b"".join([
            claude_tool_result("call-search-1", "zephyr search output echo", ts="2026-12-09T14:00:30Z"),
            claude_tool_result("call-other-1", "zephyr normal output", ts="2026-12-09T14:00:40Z"),
        ])
        self.write_src(f"proj/{U1}.jsonl", part2, append=True)
        self.capture()
        code, _, err = self.run_cli("index")
        self.assertEqual(code, 0, err)

        # Verify echo_blocks has line 2 (search tool_use) and line 4 (its tool_result), NOT lines 1, 3, 5.
        db = sqlite3.connect(str(self.index_dir / "driver.sqlite3"))
        try:
            echo_lines = {r[0] for r in db.execute("SELECT line FROM echo_blocks").fetchall()}
            self.assertEqual(echo_lines, {2, 4})
        finally:
            db.close()

    @unittest.skipUnless(HOV_SEARCH_BIN, "tools/hov-search is not built")
    def test_an_index_in_another_format_is_built_again(self):
        self.write_src(f"proj/{U1}.jsonl", claude_msg("filler " * 4500 + "needle beyond four thousand words"))
        self.capture()
        code, out, err = self.run_cli("index", "--json")
        self.assertEqual((code, json.loads(out)["rebuilt"]), (0, 0), err)
        manifest = self.index_dir / "backend" / "manifest.json"
        current = json.loads(manifest.read_text(encoding="utf-8"))
        manifest.write_text(json.dumps({**current, "fmt": "tantivy-1"}), encoding="utf-8")
        code, out, err = self.run_cli("index", "--json")
        summary = json.loads(out)
        self.assertEqual((code, summary["rebuilt"], summary["indexed"]), (0, 1, 1), err)
        self.assertEqual(json.loads(manifest.read_text(encoding="utf-8"))["fmt"], current["fmt"])
        hits = self.hov_search("search", '"needle beyond four"', "--lexical")["hits"]
        self.assertEqual([h["session"] for h in hits], [U1])

    def test_without_hov_search_a_run_says_how_to_install_it_and_writes_nothing(self):
        self.write_src(f"proj/{U1}.jsonl", claude_msg("heron"))
        self.capture()
        for args in (("index",), ("--backend", "tantivy", "index"), ("--backend", "python", "index")):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"SESSION_SEARCH_BACKEND": ""}), mock.patch.object(
                S, "find_tantivy_bin", return_value=None
            ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = S.main(["--store", str(self.store_dir), "--index", str(self.index_dir), *args])
            self.assertEqual((code, out.getvalue()), (1, ""))
            self.assertIn("scripts/install-hov-search.sh", err.getvalue())
            self.assertFalse(self.index_dir.exists())

    def test_the_index_folder_is_the_one_hov_search_reads(self):
        xdg = self.root / "xdg"
        (xdg / "session-search-fmt3").mkdir(parents=True)  # the retired engine's folder is never used again
        (xdg / "session-search-fmt3" / "driver.sqlite3").write_bytes(b"")
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg), "HOME": "/x/home"}, clear=True):
            self.assertEqual(S.default_index(), str(xdg / "session-search-tantivy"))
            os.environ.pop("XDG_DATA_HOME")
            self.assertEqual(S.default_index(), "/x/home/.local/share/session-search-tantivy")
            os.environ["SESSION_SEARCH_DIR"] = "/x/elsewhere"
            self.assertEqual(S.default_index(), "/x/elsewhere")

    @unittest.skipUnless(HOV_SEARCH_BIN, "tools/hov-search is not built")
    def test_date_filters_go_by_each_messages_own_time(self):
        # One long session, its lines out of time order, and one short old session.
        undated = json.dumps(
            {"type": "user", "cwd": "/work/app", "message": {"role": "user", "content": "heron undated"}}
        ).encode()
        self.write_src(
            f"proj/{U1}.jsonl",
            claude_msg("heron heron heron first", ts="2026-12-05T10:00:00Z")
            + claude_msg("heron late", ts="2026-12-20T10:00:00Z")
            + undated + b"\n"
            + claude_msg("heron early", ts="2026-12-01T10:00:00Z"),
        )
        self.write_src(f"proj/{U2}.jsonl", claude_msg("heron old", ts="2026-12-02T10:00:00Z"))
        self.capture()
        code, _, err = self.run_cli("index")
        self.assertEqual(code, 0, err)

        def found(*flags: str) -> list:
            hits = self.hov_search("search", "heron", "--group-by", "doc", "--lexical", *flags)["hits"]
            return sorted((h["session"], h["line"], h["time"][:10]) for h in hits)

        # Line 3 has no time of its own and takes the time of the line before it.
        late = [(U1, 2, "2026-12-20"), (U1, 3, "2026-12-20")]
        self.assertEqual(found("--since", "2026-12-15"), sorted(late))
        self.assertEqual(
            found("--until", "2026-12-03"), sorted([(U1, 4, "2026-12-01"), (U2, 1, "2026-12-02")])
        )
        self.assertEqual(found("--since", "2026-12-04", "--until", "2026-12-06"), [(U1, 1, "2026-12-05")])
        self.assertEqual(found("--since", "2026-12-10", "--until", "2026-12-12"), [])
        self.assertEqual(len(found()), 5)

    def test_zero_backtrack_redact_preserves_prefixed_secrets_and_urls(self):
        samples = [
            ("PGPASSWORD=supersecret1234", "PGPASSWORD=<redacted>"),
            ("MY_" + "X" * 80 + "_API_KEY=abcd123456", "MY_" + "X" * 80 + "_API_KEY=<redacted>"),
            ("postgres+psycopg2://user:hunter2@" + "example.com:5432/app", "postgres+psycopg2://user:<redacted>@" + "example.com:5432/app"),
            ('\\"github_token\\": \\"secretvalue123\\"', '\\"github_token\\": \\"<redacted>\\"'),
        ]
        for raw, expected in samples:
            self.assertEqual(S.redact(raw), expected)


if __name__ == "__main__":
    unittest.main()
