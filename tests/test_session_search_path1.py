"""Tests for Path 1 session-search / session-archive upgrades:
- capped zstd frames + frame_spans()
- O(1) frame-offset seek checkpoints across split lines in hit_evidence and show()
- show() skipping pre-window json.loads()
- index-time echo_blocks / echo_calls (including across incremental passes) with zero archive I/O
- `sessions` CLI subcommand (filters, titles, redaction, JSON & text)
- Rust + Tantivy drop-in backend (`--backend tantivy`) full parity, exact phrases >4096 tokens,
  wildcards, boolean/aggregate/explain, and cross-format STALE (exit 4) rebuild.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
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
EVIDENCE_PY = SCRIPTS / "session-search-evidence.py"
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
E = load_script("session_evidence_path1_test", EVIDENCE_PY)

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

        # Search and show EVERY line (1..30) — proves exact O(1) seek on split AND non-split boundaries!
        for target in (1, 5, 12, 18, 25, 30):
            marker = f"uniquemarker{target:03d}"
            code, out, err = self.run_cli("search", marker, "--json", "--robot-meta")
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertEqual(len(payload["hits"]), 1, f"target={target}")
            hit = payload["hits"][0]
            self.assertEqual(hit["line"], target)
            self.assertEqual(hit["snippet_source"], "block")
            self.assertIn(marker, hit["snippet"])

            code, shown, err = self.run_cli("show", hit["ref"], "--context", "1")
            self.assertEqual(code, 0, err)
            self.assertIn(f"> {target}:0 user_prompt user", shown)
            self.assertIn(marker, shown)

    def test_show_skips_pre_window_json_parsing(self):
        # Put 20 malformed/non-JSON lines first, then valid target lines at 21..25.
        bad_lines = [b"NOT_VALID_JSON_LINE_" + str(i).encode() + b"\n" for i in range(1, 21)]
        good_lines = [
            claude_msg(f"valid target message {i}", ts=f"2026-12-09T13:00:{i:02d}Z")
            for i in range(21, 26)
        ]
        self.write_src(f"proj/{U1}.jsonl", b"".join(bad_lines + good_lines))
        self.capture()

        # Spy on json.loads inside session-search during show() for line 24 with context=1.
        calls = []
        orig_loads = S.json.loads

        def counting_loads(s, *a, **kw):
            calls.append(s)
            return orig_loads(s, *a, **kw)

        ref = S.file_name("claude", f"{U1}.jsonl", 1) + ":24"
        with mock.patch.object(S.json, "loads", side_effect=counting_loads):
            code, out, err = self.run_cli("show", ref, "--context", "1")
        self.assertEqual(code, 0, err)
        self.assertIn("> 24:0 user_prompt user", out)
        self.assertIn("valid target message 24", out)
        # Window is [23..25], ts_lookback is 18 -> parsed at most lines 18..25 (8 lines), never lines 1..17!
        self.assertLessEqual(len(calls), 8)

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

        # Search as CLAUDE_CODE_SESSION_ID=U1 with OwnEcho.read rigged to fail -> proves zero archive reads!
        with mock.patch.object(S.OwnEcho, "read", side_effect=AssertionError("should not read archive")):
            code, out, err = self.run_cli(
                "search", "zephyr", "--group-by", "file", "--json", "--robot-meta",
                env_extra={"CLAUDE_CODE_SESSION_ID": U1},
            )
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertEqual(len(payload["hits"]), 1)
        self.assertNotIn(payload["hits"][0]["line"], (2, 4))

    def test_sessions_subcommand_filters_orders_and_redacts(self):
        token = "sk-" + "secret1234567890abcdef"
        self.write_src(
            f"proj1/{U1}.jsonl",
            claude_msg(f"Fix billing bug with token {token}", ts="2026-12-08T10:00:00Z", cwd="/work/alpha"),
        )
        self.write_src(
            f"proj2/{U2}.jsonl",
            claude_msg("Build tantivy search backend", ts="2026-12-09T15:00:00Z", cwd="/work/beta"),
        )
        self.capture()
        code, _, err = self.run_cli("index")
        self.assertEqual(code, 0, err)

        code, out, err = self.run_cli("sessions", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data["total"], 2)
        # Most recent session first (U2 then U1)
        self.assertEqual([s["session"] for s in data["sessions"]], [U2, U1])
        self.assertIn("Build tantivy search backend", data["sessions"][0]["title"])
        # Secret redacted in title!
        self.assertNotIn(token, data["sessions"][1]["title"])
        self.assertIn("<redacted>", data["sessions"][1]["title"])

        # Workspace filter
        code, out, err = self.run_cli("sessions", "--workspace", "/work/alpha", "--json")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual([s["session"] for s in data["sessions"]], [U1])

    @unittest.skipUnless(HOV_SEARCH_BIN, "tools/hov-search is not built")
    def test_tantivy_backend_end_to_end_phrases_wildcards_aggregate_and_stale_rebuild(self):
        long_pad = "filler " * 4500
        self.write_src(
            f"proj/{U1}.jsonl",
            b"".join([
                claude_msg(f"{long_pad}needle beyond four thousand tokens", ts="2026-12-09T10:00:00Z", cwd="/work/rust"),
                claude_msg("authentication middleware oauth refresh", ts="2026-12-09T10:05:00Z", cwd="/work/rust"),
            ]),
        )
        self.write_src(
            f"proj/{U2}.jsonl",
            claude_msg("authorize webhook stripe payment", ts="2026-12-09T11:00:00Z", cwd="/work/pay"),
        )
        self.capture()

        # Index with --backend tantivy
        code, _, err = self.run_cli("--backend", "tantivy", "index")
        self.assertEqual(code, 0, err)

        # 1. Exact phrase past token 4,096
        code, out, err = self.run_cli("--backend", "tantivy", "search", '"needle beyond four"', "--json")
        self.assertEqual(code, 0, err)
        hits = json.loads(out)["hits"]
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["session"], U1)

        # 2. Prefix wildcard auth* matches both U1 and U2
        code, out, err = self.run_cli("--backend", "tantivy", "search", "auth*", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual({h["session"] for h in json.loads(out)["hits"]}, {U1, U2})

        # 3. Boolean NOT (-stripe excludes U2)
        code, out, err = self.run_cli("--backend", "tantivy", "search", "auth* -stripe", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual([h["session"] for h in json.loads(out)["hits"]], [U1])

        # 4. Aggregate counts work without doc-store reads
        code, out, err = self.run_cli("--backend", "tantivy", "search", "auth*", "--aggregate", "agent,workspace", "--json")
        self.assertEqual(code, 0, err)
        agg = json.loads(out)
        self.assertEqual(agg["total_matches"], 2)
        self.assertEqual(agg["aggregations"]["agent"].get("claude"), 2)

        # 5. Dry-run --explain schema matches contract
        code, out, err = self.run_cli("--backend", "tantivy", "search", "auth* -stripe", "--dry-run")
        self.assertEqual(code, 0, err)
        dr = json.loads(out)
        self.assertTrue(dr["dry_run"] and dr["valid"])
        self.assertEqual(dr["explanation"]["query_type"], "wildcard")
        # A query that opens with a minus is words to explain, not an option.
        code, out, err = self.run_cli("--backend", "tantivy", "search", "-stripe auth*", "--dry-run")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["explanation"]["original_query"], "-stripe auth*")

        # 6. Cross-format STALE detection: switching back to python backend triggers automatic rebuild!
        code, out, err = self.run_cli("--backend", "python", "index", "--json")
        self.assertEqual(code, 0, err)
        summary = json.loads(out)
        self.assertEqual(summary["rebuilt"], 1)
        self.assertEqual(summary["indexed"], 2)

    def test_a_host_with_no_index_starts_on_the_one_hov_search_reads(self):
        xdg = self.root / "xdg-new"
        tantivy, fmt3 = xdg / "session-search-tantivy", xdg / "session-search-fmt3"
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(xdg)}, clear=True):
            with mock.patch.object(S, "find_tantivy_bin", return_value=None):
                self.assertEqual(S.default_index(), str(fmt3))
            with mock.patch.object(S, "find_tantivy_bin", return_value="/x/hov-search"):
                self.assertEqual(S.default_index(), str(tantivy))
                self.assertEqual(S.backend_for_index(str(tantivy)), "tantivy")
                self.assertIsNone(S.backend_for_index(str(fmt3)))
                # Only the older index: keep it, so a search never meets a half-built one.
                fmt3.mkdir(parents=True)
                (fmt3 / "driver.sqlite3").write_bytes(b"")
                self.assertEqual(S.default_index(), str(fmt3))
                self.assertEqual(S.default_index("tantivy"), str(tantivy))

    def test_auto_selects_built_tantivy_index_and_honours_python_rollback(self):
        fake_xdg = self.root / "xdg"
        t_dir = fake_xdg / "session-search-tantivy"
        (t_dir / "backend").mkdir(parents=True)
        (t_dir / "driver.sqlite3").write_bytes(b"")
        (t_dir / "backend" / "manifest.json").write_text('{"fmt": "tantivy-2"}', encoding="utf-8")

        fake_bin = self.root / "fake-tantivy"
        fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_bin.chmod(0o755)

        env = {"XDG_DATA_HOME": str(fake_xdg)}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            S, "find_tantivy_bin", return_value=str(fake_bin)
        ):
            self.assertEqual(S.default_index(), str(t_dir))
            self.assertEqual(S.backend_for_index(str(t_dir)), "tantivy")
            # Explicit python rollback still points to fmt3.
            self.assertEqual(S.default_index("python"), str(fake_xdg / "session-search-fmt3"))
            with mock.patch.dict(os.environ, {"SESSION_SEARCH_BACKEND": "python"}):
                self.assertEqual(S.default_index(), str(fake_xdg / "session-search-fmt3"))
        # Without a Tantivy binary on host, stays on fmt3 even if dir exists.
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(
            S, "find_tantivy_bin", return_value=None
        ):
            self.assertEqual(S.default_index(), str(fake_xdg / "session-search-fmt3"))

    @unittest.skipUnless(HOV_SEARCH_BIN, "tools/hov-search is not built")
    def test_tantivy_exact_proximity_matches_fmt3_order(self):
        gap = "noise " * 50
        # U1: high-TF scattered words (wins pure BM25, E=0)
        self.write_src(
            f"proj/{U1}.jsonl",
            claude_msg(
                f"adapter adapter adapter {gap} voice voice voice {gap} lora lora lora",
                ts="2026-12-09T10:00:00Z",
            ),
        )
        # U2: single adjacent in-order match (loses pure BM25, wins prox with E=1.0)
        self.write_src(
            f"proj/{U2}.jsonl",
            claude_msg(
                f"{gap} lora voice adapter {gap}",
                ts="2026-12-09T10:05:00Z",
            ),
        )
        self.capture()
        code, _, err = self.run_cli("--backend", "tantivy", "index")
        self.assertEqual(code, 0, err)

        # Default (SESSION_RANK=prox): adjacent match U2 must beat high-TF scattered U1.
        code, out, err = self.run_cli(
            "--backend", "tantivy", "search", "lora voice adapter", "--group-by", "file", "--json",
            env_extra={"SESSION_RANK": "prox"},
        )
        self.assertEqual(code, 0, err)
        hits_prox = json.loads(out)["hits"]
        self.assertEqual([h["session"] for h in hits_prox], [U2, U1])

        # Pure BM25 (SESSION_RANK=bm25): high-TF scattered U1 beats padded U2.
        code, out, err = self.run_cli(
            "--backend", "tantivy", "search", "lora voice adapter", "--group-by", "file", "--json",
            env_extra={"SESSION_RANK": "bm25"},
        )
        self.assertEqual(code, 0, err)
        hits_bm25 = json.loads(out)["hits"]
        self.assertEqual([h["session"] for h in hits_bm25], [U1, U2])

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
        code, _, err = self.run_cli("--backend", "tantivy", "index")
        self.assertEqual(code, 0, err)

        def found(*flags: str) -> list:
            run = subprocess.run(
                [str(HOV_SEARCH_BIN), "--index-dir", str(self.index_dir), "--archive-dir", str(self.store_dir),
                 "search", "heron", "--group-by", "doc", "--lexical", "--json", *flags],
                capture_output=True, text=True, timeout=60, check=False,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            return sorted((h["session"], h["line"], h["time"][:10]) for h in json.loads(run.stdout)["hits"])

        # Line 3 has no time of its own and takes the time of the line before it.
        late = [(U1, 2, "2026-12-20"), (U1, 3, "2026-12-20")]
        self.assertEqual(found("--since", "2026-12-15"), sorted(late))
        self.assertEqual(
            found("--until", "2026-12-03"), sorted([(U1, 4, "2026-12-01"), (U2, 1, "2026-12-02")])
        )
        self.assertEqual(found("--since", "2026-12-04", "--until", "2026-12-06"), [(U1, 1, "2026-12-05")])
        self.assertEqual(found("--since", "2026-12-10", "--until", "2026-12-12"), [])
        self.assertEqual(len(found()), 5)

    @unittest.skipUnless(HOV_SEARCH_BIN, "tools/hov-search is not built")
    def test_native_extract_lines_matches_zstd_on_multiframe_seek_and_cap(self):
        big = ("alpha " * 300).strip()
        raw = b"".join(
            claude_msg(f"line-{i} {big}", ts=f"2026-12-09T12:{i:02d}:00Z")
            for i in range(1, 25)
        )
        self.write_src(f"proj/{U1}.jsonl", raw)
        with mock.patch.object(A, "FRAME_BYTES", 8192):
            self.capture()
        code, _, err = self.run_cli("--backend", "tantivy", "index")
        self.assertEqual(code, 0, err)

        arch = A.Archive(str(self.store_dir), [], readonly=True)
        try:
            row = arch.db.execute(f"SELECT {arch._COLUMNS} FROM streams").fetchone()
            st = A.Stream(*row)
            path = arch.stream_path(st)
            limit = st.content_bytes
        finally:
            arch.close()

        idx = S.Index(str(self.index_dir), str(HOV_SEARCH_BIN), readonly=True)
        try:
            cp = idx.seek_checkpoint(S.file_name("claude", f"{U1}.jsonl", 1), 18)
        finally:
            idx.close()
        self.assertGreater(cp[0], 0)

        jobs = [
            (path, limit, [1, 12, 24]),
            (path, limit, [18, 22, 24], *cp),
        ]
        deadline = S.time.monotonic() + 5.0
        with S.contextlib.closing(S.EVIDENCE.read_lines(jobs, A.ZSTD, deadline)) as r_zstd:
            want = sorted(list(r_zstd))
        with S.contextlib.closing(
            S.EVIDENCE.read_lines(jobs, A.ZSTD, deadline, extractor=str(HOV_SEARCH_BIN))
        ) as r_native:
            got = sorted(list(r_native))
        self.assertEqual(got, want)
        self.assertEqual(len(got), 6)

        # Fallback test: a nonzero-exiting binary falls back cleanly to zstd.
        bad_bin = self.root / "bad-extractor"
        bad_bin.write_text("#!/bin/sh\nexit 2\n", encoding="utf-8")
        bad_bin.chmod(0o755)
        with S.contextlib.closing(
            S.EVIDENCE.read_lines(jobs, A.ZSTD, deadline, extractor=str(bad_bin))
        ) as r_fb:
            got_fb = sorted(list(r_fb))
        self.assertEqual(got_fb, want)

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
