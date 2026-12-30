#!/usr/bin/env python3
"""Tests for the format 3 index and the query front end of session-search.py.

Everything is checked against brute-force expectations computed here from the fixture's own data: a
reference that called the code under test would agree with it by construction. Three groups:

  FrontEndTests    a tiny archive (12 Claude and 4 Codex sessions, made with session-archive.py's Archive
                   and the real zstd), indexed by the shipped backend; every filter, aggregate, paging and
                   output flag of `session-search.py search` against sets derived by scanning the fixture rows.
  OperatorTests    a synthetic archive of 3,120 docs in 26 batches, so that segments merge, with one file
                   removed; hand-written and random boolean queries (OR, AND, NOT, -x, wildcards, phrases)
                   against a predicate written next to each query. Top-level OR queries take the backend's
                   FastOr path; its output is also compared byte for byte with the full Gen evaluation it
                   replaces (SESSION_GEN_SHIPPED=1), the one place a reference is the code's own older path,
                   because that order (summed BM25 with its ties) is what FastOr must keep.
  FormatTests      index format 3 itself: manifest fmt and fpw, o_vocab, the format 2 rebuild path,
                   proximity as the default rank, and the default index folder.

Time is pinned with SESSION_SEARCH_NOW; every SESSION_* variable is cleared first, so the caller's
environment cannot change a result.
"""

import calendar
import collections
import contextlib
import importlib.util
import io
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "session-search.py"
BACKEND = REPO / "scripts" / "session-index-backend.py"

_spec = importlib.util.spec_from_file_location("session_search_query_module", SCRIPT)
assert _spec is not None and _spec.loader is not None
S = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = S
_spec.loader.exec_module(S)
A = S.load_archive()

NOW = calendar.timegm((2026, 11, 30, 12, 0, 0))
TOKEN = re.compile(r"[^\W_]+")


def setUpModule():
    # A missing compressor must fail this suite, never skip it: the store cannot be read without zstd.
    if A.ZSTD is None:
        raise RuntimeError(
            "zstd is not installed; session-search cannot be tested or run without it"
        )


def clean_environ(**extra):
    """A patch of os.environ with every SESSION_* variable gone, plus `extra`. Returns the started patcher."""
    patcher = mock.patch.dict(os.environ, clear=False)
    patcher.start()
    for name in [n for n in os.environ if n.startswith("SESSION_")]:
        del os.environ[name]
    os.environ.update(extra)
    return patcher


def run_backend(*args, env=None):
    """The shipped backend as a subprocess: (exit code, stdout lines as text, stderr)."""
    done = subprocess.run(
        [sys.executable, "-I", "-B", str(BACKEND), *args],
        check=False,
        capture_output=True,
        env=os.environ if env is None else env,
    )
    return done.returncode, done.stdout.decode().splitlines(), done.stderr.decode()


def query_ids(index, query, env=None, limit="100000000"):
    code, out, err = run_backend(
        "query", index, limit, query, "--group-by", "doc", env=env
    )
    if code:
        return None, err
    return [json.loads(line)["id"] for line in out if line.strip()], err


def write_docs(path, docs):
    with open(path, "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(doc) + "\n" for doc in docs)


def doc_row(i, text, file="f.jsonl", session=None):
    return {
        "id": f"claude:{file}:{i}:0",
        "session": session or f"s{i}",
        "file": file,
        "text": text,
    }


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


class FrontEndTests(unittest.TestCase):
    tmp: str
    store: str
    index_dir: str
    rows: list[dict[str, Any]]
    sessions: dict[str, dict[str, Any]]
    WORDS = (
        "heron",
        "weir",
        "kingfisher",
        "otter",
        "wagtail",
        "dusk",
        "reed",
        "marsh",
        "configure",
        "config",
        "station",
        "nation",
    )

    @classmethod
    def setUpClass(cls):
        patcher = clean_environ(SESSION_SEARCH_NOW=str(NOW))
        cls.addClassCleanup(patcher.stop)
        cls.tmp = tempfile.mkdtemp(prefix="session-search-query-fe-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        src = {
            a: os.path.join(cls.tmp, a) for a in ("claude", "codex", "pi", "factory")
        }
        for d in src.values():
            os.makedirs(d)
        cls.store = os.path.join(cls.tmp, "store")
        cls.index_dir = os.path.join(cls.tmp, "index")
        cls.rows = []
        cls.sessions = {}
        rng = random.Random(5)
        for i in range(16):
            agent = "claude" if i < 12 else "codex"
            cwd = ["/work/alpha", "/work/beta", "/work/gamma"][i % 3]
            uid = f"{i:08d}-0000-4000-8000-{i:012d}"
            start = (
                NOW
                - rng.choice(
                    [3600, 7200, 86400 + 3600, 86400 * 3, 86400 * 8, 86400 * 20]
                )
                - i * 61
            )
            stamps = [start + 60 * n for n in range(rng.randint(2, 5))]
            if agent == "claude":
                key = f"proj/{uid}.jsonl"
            else:
                key = f"2026/11/20/rollout-2026-11-20T10-00-00-{uid}.jsonl"
            f = f"{agent}/{key.replace('proj/', '', 1)}"
            data = b""
            for n, ts in enumerate(stamps):
                text = " ".join(rng.choice(cls.WORDS) for _ in range(rng.randint(2, 6)))
                if agent == "claude":
                    rec = {
                        "type": "user",
                        "timestamp": iso(ts),
                        "cwd": cwd,
                        "message": {"role": "user", "content": text},
                    }
                else:
                    rec = {
                        "type": "response_item",
                        "timestamp": iso(ts),
                        "payload": {"type": "message", "role": "user", "content": text},
                    }
                    if n == 0:
                        data += (
                            json.dumps(
                                {
                                    "type": "session_meta",
                                    "timestamp": iso(ts),
                                    "payload": {"cwd": cwd},
                                }
                            )
                            + "\n"
                        ).encode()
                data += (json.dumps(rec) + "\n").encode()
                cls.rows.append(
                    {
                        "file": f,
                        "agent": agent,
                        "cwd": cwd,
                        "text": text,
                        "tokens": set(TOKEN.findall(text)),
                    }
                )
            path = os.path.join(src[agent], key)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(data)
            os.utime(path, (start, start))
            cls.sessions[f] = {
                "agent": agent,
                "cwd": cwd,
                "first": stamps[0],
                "last": stamps[-1],
                "session": uid,
            }
        roots = [
            A.Root("claude", src["claude"], 1),
            A.Root("codex", src["codex"], 0),
            A.Root("pi", src["pi"], 1),
            A.Root("factory", src["factory"], 1),
        ]
        arch = A.Archive(cls.store, roots)
        try:
            arch.capture()
        finally:
            arch.close()
        code, out, err = cls.cli("index", "--max-seconds", "0", "--max-bytes", "0")
        assert code == 0, (code, out, err)

    @classmethod
    def cli(cls, *args, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        old = sys.stdin
        if stdin is not None:
            sys.stdin = io.StringIO(stdin)
        try:
            # The same environment locally as in CI: a Claude Code shell names its own session, which search leaves out.
            with (
                contextlib.redirect_stdout(out),
                contextlib.redirect_stderr(err),
                mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}),
            ):
                try:
                    code = S.main(
                        [
                            "--store",
                            cls.store,
                            "--index",
                            cls.index_dir,
                            "--backend",
                            str(BACKEND),
                            *args,
                        ]
                    )
                except SystemExit as e:
                    code = e.code
        finally:
            sys.stdin = old
        return code, out.getvalue(), err.getvalue()

    def hits(self, *args):
        code, out, err = self.cli(
            "search", *args, "--limit", "0", "--group-by", "file", "--json"
        )
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    @staticmethod
    def files_of(res):
        return {h["ref"].rsplit(":", 1)[0] for h in res["hits"]}

    def expect_files(self, pred, q_pred):
        return {
            f
            for f, s in self.sessions.items()
            if pred(s) and any(q_pred(r["tokens"]) for r in self.rows if r["file"] == f)
        }

    def heron(self):
        return self.expect_files(lambda s: True, lambda t: "heron" in t)

    def test_baseline_and_repeatable_filters(self):
        qp = lambda t: "heron" in t
        base = self.heron()
        self.assertTrue(base)
        self.assertEqual(
            self.files_of(self.hits("heron")), base, "baseline: every file with a match"
        )
        self.assertEqual(
            self.files_of(self.hits("heron", "--agent", "claude", "--agent", "codex")),
            base,
            "repeatable --agent (two values = either)",
        )
        self.assertEqual(
            self.files_of(self.hits("heron", "--agent", "codex")),
            self.expect_files(lambda s: s["agent"] == "codex", qp),
            "--agent single",
        )
        self.assertEqual(
            self.files_of(
                self.hits("heron", "--workspace", "alpha", "--workspace", "beta")
            ),
            self.expect_files(lambda s: "alpha" in s["cwd"] or "beta" in s["cwd"], qp),
            "repeatable --workspace",
        )
        got = self.hits(
            "heron",
            "--agent",
            "claude",
            "--agent",
            "codex",
            "--workspace",
            "gamma",
            "--workspace",
            "alpha",
        )
        self.assertEqual(
            self.files_of(got),
            self.expect_files(lambda s: s["cwd"] in ("/work/gamma", "/work/alpha"), qp),
            "repeatable agent and workspace together",
        )

    def test_relative_time_flags(self):
        qp = lambda t: "heron" in t
        day0 = NOW - NOW % 86400
        cases = [
            ("--today", lambda s: s["last"] >= day0),
            (
                "--yesterday",
                lambda s: s["last"] >= day0 - 86400 and s["first"] <= day0 - 1,
            ),
            ("--week", lambda s: s["last"] >= NOW - 7 * 86400),
            ("--days 2", lambda s: s["last"] >= NOW - 2 * 86400),
        ]
        for flag, pred in cases:
            with self.subTest(flag):
                self.assertEqual(
                    self.files_of(self.hits("heron", *flag.split())),
                    self.expect_files(pred, qp),
                )

    def test_since_and_until(self):
        qp = lambda t: "heron" in t
        day0 = NOW - NOW % 86400
        cases = [
            ("--since", "-7d", lambda s: s["last"] >= NOW - 7 * 86400),
            ("--since", "-24h", lambda s: s["last"] >= NOW - 86400),
            ("--since", "-90m", lambda s: s["last"] >= NOW - 5400),
            ("--since", "-1w", lambda s: s["last"] >= NOW - 604800),
            ("--since", "yesterday", lambda s: s["last"] >= day0 - 86400),
            ("--since", "today", lambda s: s["last"] >= day0),
            ("--since", "now", lambda s: s["last"] >= NOW),
            (
                "--since",
                "2026-11-25",
                lambda s: s["last"] >= calendar.timegm((2026, 11, 25, 0, 0, 0)),
            ),
            (
                "--since",
                "2026-11-29T20:00:00",
                lambda s: s["last"] >= calendar.timegm((2026, 11, 29, 20, 0, 0)),
            ),
            ("--until", "-7d", lambda s: s["first"] <= NOW - 7 * 86400),
            ("--until", "yesterday", lambda s: s["first"] <= day0 - 1),
            (
                "--until",
                "2026-11-25",
                lambda s: s["first"] <= calendar.timegm((2026, 11, 25, 23, 59, 59)),
            ),
        ]
        for flag, val, pred in cases:
            with self.subTest(flag=flag, value=val):
                self.assertEqual(
                    self.files_of(self.hits("heron", flag, val)),
                    self.expect_files(pred, qp),
                )

    def test_aggregate_counts(self):
        want_a: collections.Counter[str] = collections.Counter()
        want_w: collections.Counter[str] = collections.Counter()
        want_d: collections.Counter[str] = collections.Counter()
        total = 0
        for r in self.rows:
            if "heron" in r["tokens"] or "otter" in r["tokens"]:
                total += 1
                s = self.sessions[r["file"]]
                want_a[s["agent"]] += 1
                want_w[s["cwd"]] += 1
                want_d[time.strftime("%Y-%m-%d", time.gmtime(s["last"]))] += 1
        code, out, err = self.cli(
            "search", "heron OR otter", "--aggregate", "agent,workspace,date,match_type"
        )
        self.assertEqual(code, 0, err)
        got = json.loads(out)
        ag = got["aggregations"]
        self.assertEqual(ag["agent"], dict(want_a))
        self.assertEqual(ag["workspace"], dict(want_w))
        self.assertEqual(ag["date"], dict(want_d))
        self.assertEqual(ag["match_type"], {"exact": total})
        self.assertEqual(got["total_matches"], total)

    def test_aggregate_with_filter_and_wildcard(self):
        want = sum(
            1
            for r in self.rows
            if self.sessions[r["file"]]["agent"] == "codex"
            and any(t.startswith("conf") for t in r["tokens"])
        )
        code, out, err = self.cli(
            "search", "conf*", "--aggregate", "agent,match_type", "--agent", "codex"
        )
        self.assertEqual(code, 0, err)
        ag = json.loads(out)["aggregations"]
        self.assertEqual(ag.get("agent"), {"codex": want} if want else {})
        self.assertEqual(ag.get("match_type"), {"prefix": want} if want else {})

    def test_aggregate_with_limit_returns_buckets_and_hits(self):
        scan = {
            f
            for f in self.sessions
            if any(
                ("heron" in r["tokens"] or "otter" in r["tokens"])
                for r in self.rows
                if r["file"] == f
            )
        }
        code, out, err = self.cli(
            "search", "heron OR otter", "--aggregate", "agent", "--limit", "2"
        )
        self.assertEqual(code, 0, err)
        got = json.loads(out)
        self.assertEqual(len(got["hits"]), 2)
        self.assertIn("aggregations", got)
        self.assertTrue(all(h["ref"].rsplit(":", 1)[0] in scan for h in got["hits"]))

    def full_ranking(self):
        code, out, err = self.cli(
            "search", "otter OR heron", "--limit", "0", "--group-by", "file", "--json"
        )
        self.assertEqual(code, 0, err)
        return [h["ref"] for h in json.loads(out)["hits"]]

    def test_offset_pages_concatenate_to_the_full_ranking(self):
        allhits = self.full_ranking()
        pages, off = [], 0
        while off < len(allhits):
            code, out, err = self.cli(
                "search",
                "otter OR heron",
                "--limit",
                "3",
                "--offset",
                str(off),
                "--group-by",
                "file",
                "--json",
            )
            self.assertEqual(code, 0, err)
            pages += [h["ref"] for h in json.loads(out)["hits"]]
            off += 3
        scan = {
            f
            for f in self.sessions
            if any(
                ("otter" in r["tokens"] or "heron" in r["tokens"])
                for r in self.rows
                if r["file"] == f
            )
        }
        self.assertEqual(pages, allhits)
        self.assertGreater(len(allhits), 6)
        self.assertEqual({h.rsplit(":", 1)[0] for h in allhits}, scan)

    def test_cursor_chain_walks_the_full_ranking(self):
        allhits = self.full_ranking()
        pages, cur = [], None
        for _ in range(20):
            args = [
                "search",
                "otter OR heron",
                "--limit",
                "3",
                "--group-by",
                "file",
                "--json",
            ]
            if cur:
                args += ["--cursor", cur]
            code, out, err = self.cli(*args)
            self.assertEqual(code, 0, err)
            j = json.loads(out)
            pages += [h["ref"] for h in j["hits"]]
            cur = j.get("next_cursor")
            if not cur:
                break
        self.assertEqual(pages, allhits)

    def test_sessions_robot_format_and_sessions_from(self):
        base = self.heron()
        code, out, err = self.cli(
            "search",
            "heron",
            "--limit",
            "0",
            "--group-by",
            "file",
            "--robot-format",
            "sessions",
        )
        self.assertEqual(code, 0, err)
        chain = [x for x in out.splitlines() if x]
        self.assertEqual(
            set(chain), base, "--robot-format sessions lists one file per hit"
        )
        self.assertEqual(len(chain), len(base))

        code, out, err = self.cli(
            "search",
            "otter OR wagtail",
            "--limit",
            "0",
            "--group-by",
            "file",
            "--sessions-from",
            "-",
            "--json",
            stdin="\n".join(chain) + "\n",
        )
        self.assertEqual(code, 0, err)
        want = {
            f
            for f in base
            if any(
                ("otter" in r["tokens"] or "wagtail" in r["tokens"])
                for r in self.rows
                if r["file"] == f
            )
        }
        self.assertEqual(
            self.files_of(json.loads(out)),
            want,
            "--sessions-from - restricts a second search",
        )

        lst = os.path.join(self.tmp, "list.txt")
        listed = set(sorted(chain)[:2])
        Path(lst).write_text("\n".join(sorted(chain)[:2]) + "\n")
        code, out, err = self.cli(
            "search",
            "otter OR wagtail OR heron",
            "--limit",
            "0",
            "--group-by",
            "file",
            "--sessions-from",
            lst,
            "--json",
        )
        want = {
            f
            for f in listed
            if any(
                (
                    "otter" in r["tokens"]
                    or "wagtail" in r["tokens"]
                    or "heron" in r["tokens"]
                )
                for r in self.rows
                if r["file"] == f
            )
        }
        self.assertEqual(code, 0, err)
        self.assertEqual(self.files_of(json.loads(out)), want)
        self.assertGreaterEqual(len(want), 1)

    def test_dry_run_and_explain(self):
        code, out, err = self.cli("search", "heron OR otter -wagtail", "--dry-run")
        self.assertEqual(code, 0, err)
        j = json.loads(out)
        self.assertTrue(j["dry_run"])
        self.assertEqual(
            j["explanation"]["parsed"]["structure"], "heron OR (otter AND NOT wagtail)"
        )
        code, out, err = self.cli("search", "heron", "--explain", "--json")
        self.assertEqual(code, 0, err)
        j = json.loads(out)
        self.assertEqual(j["explanation"]["parsed"]["structure"], "heron")
        self.assertGreater(j["count"], 0)

    def line_ok(self, h):
        f = h["source_path"]
        # lines are numbered from 1 in the transcript (codex adds a meta line first)
        off = 1 if self.sessions[f]["agent"] == "codex" else 0
        own = [r for r in self.rows if r["file"] == f]
        k = h["line_number"] - 1 - off
        return 0 <= k < len(own) and "heron" in own[k]["tokens"]

    def test_fields_select_keys_and_values(self):
        code, out, err = self.cli(
            "search",
            "heron",
            "--json",
            "--limit",
            "0",
            "--group-by",
            "file",
            "--fields",
            "source_path,line_number,agent",
        )
        self.assertEqual(code, 0, err)
        hs = json.loads(out)["hits"]
        for h in hs:
            self.assertEqual(set(h), {"source_path", "line_number", "agent"})
            self.assertEqual(h["agent"], self.sessions[h["source_path"]]["agent"])
            self.assertTrue(self.line_ok(h), h)
        self.assertEqual({h["source_path"] for h in hs}, self.heron())

    def test_fields_minimal(self):
        code, out, err = self.cli(
            "search",
            "heron",
            "--json",
            "--limit",
            "0",
            "--group-by",
            "file",
            "--fields",
            "minimal",
        )
        self.assertEqual(code, 0, err)
        for h in json.loads(out)["hits"]:
            self.assertEqual(
                set(h),
                {"source_path", "line_number", "agent", "source_id", "conversation_id"},
            )
            self.assertEqual(
                h["conversation_id"], self.sessions[h["source_path"]]["session"]
            )
            self.assertTrue(self.line_ok(h), h)

    def test_max_content_length_highlight_timeout_meta_jsonl(self):
        code, out, err = self.cli(
            "search", "heron", "--json", "--max-content-length", "6"
        )
        self.assertEqual(code, 0, err)
        hs = json.loads(out)["hits"]
        code, out, err = self.cli("search", "heron", "--json")
        full = {x["ref"]: x["preview"] for x in json.loads(out)["hits"]}
        for x in hs:
            long = len(full[x["ref"]]) > 6
            self.assertEqual(
                x["preview"], full[x["ref"]][:3] + "..." if long else full[x["ref"]]
            )
            self.assertEqual(bool(x.get("preview_truncated")), long)
        self.assertTrue(any(x.get("preview_truncated") for x in hs))

        code, out, err = self.cli("search", "heron", "--json", "--highlight")
        self.assertEqual(code, 0, err)
        hs = json.loads(out)["hits"]
        self.assertTrue(hs)
        self.assertTrue(all("**heron**" in x["preview"] for x in hs), hs[:2])

        code, out, err = self.cli("search", "heron", "--json", "--timeout", "1")
        self.assertEqual(code, 0, err)
        self.assertIs(
            json.loads(out).get("timed_out"),
            True,
            "--timeout 1 ms is a timed_out result, not a failure",
        )

        code, out, err = self.cli("search", "heron", "--json", "--timeout", "600000")
        j = json.loads(out)
        self.assertEqual(code, 0, err)
        self.assertFalse(j.get("timed_out"))
        self.assertGreater(j["count"], 0)

        code, out, err = self.cli(
            "search", "heron", "--json", "--robot-meta", "--request-id", "abc"
        )
        j = json.loads(out)
        self.assertEqual(j["_meta"]["request_id"], "abc")
        self.assertIn("elapsed_ms", j["_meta"])
        self.assertEqual(j["_meta"]["group_by"], "session")
        self.assertEqual(
            (j["_meta"]["session_order"], j["_meta"]["ranking_order"]),
            ("best-file", "card"),
        )
        code, out, err = self.cli(
            "search", "heron", "--json", "--robot-meta", "--session-order", "baseline"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            (
                json.loads(out)["_meta"]["session_order"],
                json.loads(out)["_meta"]["ranking_order"],
            ),
            ("baseline", "baseline"),
        )

        code, out, err = self.cli(
            "search", "heron", "--robot-format", "jsonl", "--limit", "2"
        )
        self.assertEqual(code, 0, err)
        lines = out.strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(all("session" in json.loads(x) for x in lines))

    def test_plain_json_keys_unchanged(self):
        code, out, err = self.cli("search", "heron", "--json")
        self.assertEqual(code, 0, err)
        j = json.loads(out)
        self.assertEqual(set(j), {"query", "count", "hits"})
        # The keys a hit always had, in their order, then what it shows of its conversation.
        self.assertEqual(
            list(j["hits"][0]),
            [
                "session",
                "agent",
                "workspace",
                "ref",
                "stream",
                "version",
                "line",
                "block",
                "last_active",
                "preview",
                "title",
                "snippet",
                "snippet_source",
                "kind",
                "words",
            ],
        )


BASE = [
    "alpha",
    "beta",
    "gamma",
    "delta",
    "epsilon",
    "zeta",
    "theta",
    "iota",
    "kappa",
    "lambda",
    "sigma",
    "omega",
    "config",
    "configure",
    "configured",
    "reconfig",
    "cfgfile",
    "tion",
    "nation",
    "station",
    "relation",
    "ration",
    "deploy",
    "deployment",
    "deployed",
    "redeploy",
    "x1",
    "x2",
    "x12",
    "foo",
    "foobar",
    "barfoo",
    "bar",
    "baz",
    "unicodeé",
    "日本語",
    "naïve",
    "q",
    "qq",
    "zz9",
]


def has_phrase(toks, ph):
    n = len(ph)
    return any(toks[i : i + n] == ph for i in range(len(toks) - n + 1))


def wild(pattern):
    rx = re.compile("^" + ".*".join(re.escape(x) for x in pattern.split("*")) + "$")
    return lambda tokens: any(rx.match(t) for t in tokens)


# Query builders return (query text, predicate over a doc's token list), so a query and its meaning are
# written together and the reference never touches the backend.
def term(w):
    return (w, lambda t, w=w: w in t)


def phrase(ws):
    return ('"' + " ".join(ws) + '"', lambda t, ws=ws: has_phrase(t, ws))


def wc(p):
    f = wild(p)
    return (p, lambda t, f=f: f(set(t)))


def OR(*xs):
    return (" OR ".join(x[0] for x in xs), lambda t, xs=xs: any(x[1](t) for x in xs))


def AND(*xs):
    return (" ".join(x[0] for x in xs), lambda t, xs=xs: all(x[1](t) for x in xs))


def paren(x):
    return ("(" + x[0] + ")", x[1])


def NOT(x):
    return ("-" + x[0], lambda t, x=x: not x[1](t))


FIXED = [
    OR(term("alpha"), term("beta")),
    (
        "alpha beta OR gamma delta",
        lambda t: ("alpha" in t and "beta" in t) or ("gamma" in t and "delta" in t),
    ),
    ("alpha NOT beta", lambda t: "alpha" in t and "beta" not in t),
    ("alpha -beta", lambda t: "alpha" in t and "beta" not in t),
    ("-beta alpha", lambda t: "alpha" in t and "beta" not in t),
    ("alpha AND beta", lambda t: "alpha" in t and "beta" in t),
    (
        "alpha OR beta -gamma",
        lambda t: "alpha" in t or ("beta" in t and "gamma" not in t),
    ),
    ("(alpha OR beta) gamma", lambda t: ("alpha" in t or "beta" in t) and "gamma" in t),
    (
        "(alpha OR beta) -gamma",
        lambda t: ("alpha" in t or "beta" in t) and "gamma" not in t,
    ),
    (
        "alpha -(beta OR gamma)",
        lambda t: "alpha" in t and not ("beta" in t or "gamma" in t),
    ),
    (
        'alpha -"beta gamma"',
        lambda t: "alpha" in t and not has_phrase(t, ["beta", "gamma"]),
    ),
    (
        '"alpha beta" OR "gamma delta"',
        lambda t: has_phrase(t, ["alpha", "beta"]) or has_phrase(t, ["gamma", "delta"]),
    ),
    (
        '"alpha beta" -gamma',
        lambda t: has_phrase(t, ["alpha", "beta"]) and "gamma" not in t,
    ),
    ("conf*", lambda t: any(x.startswith("conf") for x in t)),
    ("config*", lambda t: any(x.startswith("config") for x in t)),
    ("*tion", lambda t: any(x.endswith("tion") for x in t)),
    ("*ratio*", lambda t: any("ratio" in x for x in t)),
    ("re*ig", lambda t: any(x.startswith("re") and x.endswith("ig") for x in t)),
    ("dep* alpha", lambda t: any(x.startswith("dep") for x in t) and "alpha" in t),
    ("dep* OR conf*", lambda t: any(x.startswith(("dep", "conf")) for x in t)),
    (
        "dep* -redeploy",
        lambda t: any(x.startswith("dep") for x in t) and "redeploy" not in t,
    ),
    (
        "foo* -bar*",
        lambda t: (
            any(x.startswith("foo") for x in t)
            and not any(x.startswith("bar") for x in t)
        ),
    ),
    ("x1*", lambda t: any(x.startswith("x1") for x in t)),
    ("unicode*", lambda t: any(x.startswith("unicode") for x in t)),
    ("日*", lambda t: any(x.startswith("日") for x in t)),
    ("alpha OR", lambda t: "alpha" in t),
    ("zzzznotthere OR alpha", lambda t: "alpha" in t),
    ("zzzznot*", lambda t: False),
    ("alpha zzzznotthere", lambda t: False),
    ("alpha OR NOT beta", lambda t: "alpha" in t or "beta" not in t),
    ("alpha NOT OR beta", lambda t: "alpha" in t or "beta" in t),
    ("alpha -", lambda t: "alpha" in t),
    ("(alpha beta", lambda t: "alpha" in t and "beta" in t),
    ("alpha) beta", lambda t: "alpha" in t and "beta" in t),
    ("alpha OR OR beta", lambda t: "alpha" in t or "beta" in t),
    ("AND alpha", lambda t: "alpha" in t),
]

# Lowercase and/or/not are ordinary words unless SESSION_OPS_UPPERCASE_ONLY=0 (the cass-compatible mode).
LOWERCASE = [
    ("alpha not beta", lambda t: "alpha" in t and "beta" not in t),
    ("alpha or beta", lambda t: "alpha" in t or "beta" in t),
    ("alpha not", lambda t: "alpha" in t),
]


class FileCardOrderTests(unittest.TestCase):
    tmp: str
    source: Path
    store: str
    index_dir: str

    @classmethod
    def setUpClass(cls):
        patcher = clean_environ()
        cls.addClassCleanup(patcher.stop)
        cls.tmp = tempfile.mkdtemp(prefix="file-card-order-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.source = Path(cls.tmp, "source")
        cls.source.mkdir()
        cls.store = str(Path(cls.tmp, "store"))
        cls.index_dir = str(Path(cls.tmp, "index"))
        for i in range(137):
            # Baseline evidence is identical. Base rank 20 also has useful
            # prose in its EOF carry, which is deliberately not a lexical doc.
            record = {"type": "user", "message": {"role": "user", "content": "heron"}}
            text = json.dumps(record) + "\n"
            if i == 117:
                record = {
                    "type": "assistant",
                    "message": {"role": "assistant", "content": "heron " * 50},
                }
                text += json.dumps(record)
            Path(cls.source, f"{i:03d}.jsonl").write_text(text)
        archive = A.Archive(cls.store, [A.Root("claude", str(cls.source), 0)])
        try:
            report = archive.capture()
            assert report["store_errors"] == 0, report
        finally:
            archive.close()
        code, out, err = cls.cli("index", "--max-seconds", "0", "--max-bytes", "0")
        assert code == 0, (out, err)

    @classmethod
    def cli(cls, *args):
        out, err = io.StringIO(), io.StringIO()
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": ""}),
        ):
            code = S.main(
                [
                    "--store",
                    cls.store,
                    "--index",
                    cls.index_dir,
                    "--backend",
                    str(BACKEND),
                    *args,
                ]
            )
        return code, out.getvalue(), err.getvalue()

    def query(self, *extra, query="heron"):
        code, out, err = self.cli(
            "search", query, "--group-by", "file", "--json", *extra
        )
        self.assertEqual(code, 0, err)
        return json.loads(out)

    @staticmethod
    def refs(result):
        return [h["ref"] for h in result["hits"]]

    def sessions(self, *extra, query="heron"):
        """A search under the default grouping, one hit per session. Each session here is one file."""
        code, out, err = self.cli("search", query, "--json", *extra)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    @staticmethod
    def cursor_state(cursor):
        return json.loads(S.base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))

    def test_sessions_stand_where_their_best_file_stands_and_pages_keep_that_order(
        self,
    ):
        files = self.refs(self.query("--limit", "0"))
        baseline = ["claude" + f"/{i:03d}.jsonl:1" for i in reversed(range(137))]
        self.assertNotEqual(files[:10], baseline[:10])  # the cards move a file up
        first = self.sessions("--robot-meta", "--limit", "9")
        self.assertEqual(
            (
                first["_meta"]["group_by"],
                first["_meta"]["session_order"],
                first["_meta"]["ranking_order"],
            ),
            ("session", "best-file", "card"),
        )
        state = self.cursor_state(first["next_cursor"])
        self.assertEqual((state["session_order"], state["order"]), ("best-file", "card"))
        page = self.sessions("--cursor", first["next_cursor"])
        self.assertEqual(self.refs(first) + self.refs(page), files[:18])
        named = self.sessions("--session-order", "best-file", "--limit", "9")
        self.assertEqual(
            (self.refs(named), named["next_cursor"]),
            (self.refs(first), first["next_cursor"]),
        )

        base = self.sessions(
            "--session-order", "baseline", "--robot-meta", "--limit", "9"
        )
        self.assertEqual(
            (base["_meta"]["session_order"], base["_meta"]["ranking_order"]),
            ("baseline", "baseline"),
        )
        self.assertEqual(self.refs(base), baseline[:9])
        self.assertEqual(
            self.cursor_state(base["next_cursor"]),
            {"offset": 9, "limit": 9, "order": "baseline", "session_order": "baseline"},
        )
        self.assertEqual(
            self.refs(self.sessions("--cursor", base["next_cursor"])), baseline[9:18]
        )
        # A cursor printed before sessions had a choice of order names none: baseline order.
        legacy = (
            S.base64.urlsafe_b64encode(
                json.dumps({"offset": 9, "limit": 9, "order": "baseline"}).encode()
            )
            .decode()
            .rstrip("=")
        )
        old = self.sessions("--cursor", legacy, "--robot-meta")
        self.assertEqual(
            (self.refs(old), old["_meta"]["session_order"]),
            (baseline[9:18], "baseline"),
        )
        self.assertEqual(
            self.cursor_state(old["next_cursor"])["session_order"], "baseline"
        )
        for args, said in (
            (("--cursor", legacy, "--session-order", "best-file"), "baseline session"),
            (
                ("--cursor", first["next_cursor"], "--session-order", "baseline"),
                "best-file session",
            ),
            (("--cursor", first["next_cursor"], "--group-by", "file"), "--group-by"),
            (("--session-order", "best-file", "--group-by", "file"), "--group-by"),
            (("--session-order", "baseline", "--group-by", "file"), "--group-by"),
            # --dry-run runs no search, and is refused all the same.
            (
                ("--session-order", "baseline", "--group-by", "file", "--dry-run"),
                "--group-by",
            ),
        ):
            with self.subTest(args=args):
                with self.assertRaises(SystemExit) as stop:
                    self.sessions(*args)
                self.assertIn(said, str(stop.exception))

    def test_best_file_pages_reach_the_sessions_past_one_with_many_files(self):
        # 135 files of one session stand before two other sessions: more files than the cards
        # rank. The eligibility cursors, the cards and the paging are the real ones.
        with tempfile.TemporaryDirectory(prefix="best-file-window-") as tmp:
            backend = Path(tmp, "backend.py")
            calls = Path(tmp, "calls")
            backend.write_text(
                "import json, sys\n"
                f"with open({str(calls)!r}, 'a') as fh: fh.write(' '.join(sys.argv[3:]) + '\\n')\n"
                # As the real backend does: the first row of each file, or of each session.
                "by_file, seen, left = '--group-by' in sys.argv, set(), int(sys.argv[3])\n"
                "for i in range(137):\n"
                " session = ['family', 'second', 'third'][max(0, i - 134)]\n"
                " if left and (by_file or session not in seen):\n"
                "  seen.add(session); left -= 1\n"
                "  print(json.dumps({'id': 'claude' + '/%03d.jsonl:1:0' % i, "
                "'session': session, 'preview': str(i)}))\n"
            )

            def run(*args):
                calls.write_text("")
                code, out, err = self.cli(
                    "--backend", str(backend), "search", "heron", "--json", *args
                )
                self.assertEqual(code, 0, err)
                return json.loads(out)

            full = run("--limit", "0")
            self.assertEqual(
                [h["session"] for h in full["hits"]], ["family", "second", "third"]
            )
            self.assertEqual([h["preview"] for h in full["hits"]][1:], ["135", "136"])
            # Every hit takes the same two asks: the files the cards rank, then every session.
            self.assertEqual(
                calls.read_text().splitlines(),
                ["120 heron --group-by file", f"{S.BIG_ASK:d} heron"],
            )
            first = run("--limit", "2")
            # 120 files hold one session, so the backend is asked once more, for the sessions
            # the page needs. The file ask does not grow.
            self.assertEqual(
                calls.read_text().splitlines(),
                ["120 heron --group-by file", "3 heron"],
            )
            self.assertEqual(
                self.refs(first) + self.refs(run("--cursor", first["next_cursor"])),
                self.refs(full),
            )
            self.assertEqual(self.refs(run("--offset", "2")), self.refs(full)[2:])
            self.assertEqual(
                self.refs(run("--exclude-session", "family")), self.refs(full)[1:]
            )
            # A first page that timed out, or whose cards went pending under it, leaves a cursor of
            # best-file sessions over the baseline file order. Its pages keep one file per session.
            state = {
                "offset": 1,
                "limit": 1,
                "order": "baseline",
                "session_order": "best-file",
            }
            fallen = (
                S.base64.urlsafe_b64encode(json.dumps(state).encode())
                .decode()
                .rstrip("=")
            )
            second = run("--cursor", fallen, "--robot-meta")
            self.assertEqual(
                calls.read_text().splitlines(),
                ["120 heron --group-by file", "3 heron"],
            )
            self.assertEqual(
                (
                    [h["session"] for h in second["hits"]],
                    second["_meta"]["session_order"],
                    second["_meta"]["ranking_order"],
                ),
                (["second"], "best-file", "baseline"),
            )
            self.assertEqual(
                self.cursor_state(second["next_cursor"]), {**state, "offset": 2}
            )
            third = run("--cursor", second["next_cursor"])
            self.assertEqual([h["session"] for h in third["hits"]], ["third"])
            self.assertNotIn("next_cursor", third)

    def test_best_file_asks_for_other_sessions_only_past_the_files_the_cards_rank(self):
        files = self.refs(self.query("--limit", "0"))
        seen = []
        real = S.Index.run_backend

        def spy(index, *call, timeout=None):
            if call[0] == "query":
                seen.append((int(call[2]), "--group-by" in call))
            return real(index, *call, timeout=timeout)

        with mock.patch.object(S.Index, "run_backend", spy):
            # The 120 files are 120 sessions here: a page of 9 is theirs alone.
            short = self.sessions("--limit", "9")
            self.assertEqual(seen, [(120, True)])
            del seen[:]
            # A page past them: the same 120 files, then one ask for the sessions it needs.
            deep = self.sessions("--limit", "130")
            self.assertEqual(seen, [(120, True), (131, False)])
            del seen[:]
            page = self.sessions("--cursor", deep["next_cursor"])
            self.assertEqual(seen, [(120, True), (261, False)])
            del seen[:]
            everything = self.sessions("--limit", "0")
            self.assertEqual(seen, [(120, True), (S.BIG_ASK, False)])
        # The sessions past the 120 files follow in the backend's order, each listed once.
        self.assertEqual(self.refs(short), files[:9])
        self.assertEqual(self.refs(deep), files[:130])
        self.assertEqual(self.refs(page), files[130:])
        self.assertEqual(self.refs(everything), files)
        self.assertEqual(len(set(files)), 137)

    def test_sessions_by_best_file_under_aggregate_and_an_any_word_retry(self):
        counts = self.sessions("--aggregate", "agent", "--limit", "9")
        by_file = self.query("--aggregate", "agent", "--limit", "9")
        self.assertEqual(counts["total_matches"], by_file["total_matches"])
        self.assertEqual(counts["aggregations"], by_file["aggregations"])
        self.assertEqual(self.refs(counts), self.refs(by_file))
        asked = "heron absentword"
        full = self.refs(self.query("--limit", "18", query=asked))
        first = self.sessions("--limit", "9", query=asked)
        self.assertEqual(first["or_retry_of"], asked)
        page = self.sessions("--cursor", first["next_cursor"], query=asked)
        self.assertEqual(self.refs(first) + self.refs(page), full)
        skipped = self.sessions("--offset", "9", "--limit", "9", query=asked)
        self.assertEqual((skipped["or_retry_of"], self.refs(skipped)), (asked, full[9:]))

    def test_a_best_file_cursor_is_refused_once_the_cards_are_unavailable(self):
        baseline = ["claude" + f"/{i:03d}.jsonl:1" for i in reversed(range(137))]
        page = self.sessions("--robot-meta", "--limit", "1")
        with mock.patch.object(S.CARDS.Store, "status", return_value="backfilling"):
            # A first page falls back to baseline order, and its cursor says so.
            first = self.sessions("--robot-meta", "--limit", "1")
            self.assertEqual(
                (first["_meta"]["session_order"], first["_meta"]["ranking_order"]),
                ("baseline", "baseline"),
            )
            self.assertEqual(self.refs(first), baseline[:1])
            self.assertEqual(
                self.cursor_state(first["next_cursor"])["session_order"], "baseline"
            )
            rejected = self.sessions("--robot-meta", "--cursor", page["next_cursor"])
            self.assertTrue(rejected["ranking_unavailable"])
            self.assertEqual(rejected["hits"], [])
            self.assertIsNone(rejected["_meta"]["ranking_order"])
            self.assertIsNone(rejected["_meta"]["session_order"])
            self.assertNotIn("next_cursor", rejected)
        # The fallback's pages keep its order after the cards are back.
        self.assertEqual(
            self.refs(self.sessions("--cursor", first["next_cursor"])), baseline[1:2]
        )

    def test_robot_metadata_reports_selected_order_without_cursor(self):
        with tempfile.TemporaryDirectory(prefix="card-meta-") as tmp:
            target = str(Path(tmp, "index"))
            shutil.copytree(self.index_dir, target)
            with mock.patch.object(self.__class__, "index_dir", target):
                for usable in (True, False):
                    if not usable:
                        with sqlite3.connect(Path(target, "driver.sqlite3")) as db:
                            db.execute("UPDATE card_meta SET version=0")
                    for grouping in ("file", "session"):
                        for query, count in (("heron", 137), ("absentword", 0)):
                            with self.subTest(
                                usable=usable, grouping=grouping, query=query
                            ):
                                # No excerpts: reading them has a time limit, so two runs can differ in them.
                                args = ("--group-by", grouping, "--limit", "200", "--fields", "summary")
                                plain = self.query(*args, query=query)
                                result = self.query(*args, "--robot-meta", query=query)
                                meta = result.pop("_meta")
                                self.assertEqual(result, plain)
                                self.assertEqual(result["count"], count)
                                self.assertNotIn("next_cursor", result)
                                self.assertEqual(meta["group_by"], grouping)
                                self.assertEqual(
                                    meta["ranking_order"],
                                    "card" if usable else "baseline",
                                )
                                # Sessions fall back to baseline order with the cards; files have no session order.
                                if grouping == "file":
                                    self.assertNotIn("session_order", meta)
                                else:
                                    self.assertEqual(
                                        meta["session_order"],
                                        "best-file" if usable else "baseline",
                                    )

    def test_card_only_revision_requires_restart(self):
        with tempfile.TemporaryDirectory(prefix="card-revision-") as tmp:
            source = Path(tmp, "source")
            store = str(Path(tmp, "store"))
            target = str(Path(tmp, "index"))
            shutil.copytree(self.source, source)
            shutil.copytree(self.store, store)
            shutil.copytree(self.index_dir, target)
            with mock.patch.object(self.__class__, "index_dir", target):
                first = self.query("--limit", "10")
                with Path(source, "120.jsonl").open("a") as fh:
                    fh.write(
                        json.dumps(
                            {
                                "type": "assistant",
                                "message": {
                                    "role": "assistant",
                                    "content": "heron " * 100,
                                },
                            }
                        )
                    )
                archive = A.Archive(store, [A.Root("claude", str(source), 0)])
                try:
                    archive.capture()
                finally:
                    archive.close()
                with mock.patch.object(self.__class__, "store", store):
                    code, out, err = self.cli(
                        "index", "--json", "--max-seconds", "0", "--max-bytes", "0"
                    )
                self.assertEqual(code, 0, err)
                summary = json.loads(out)
                self.assertEqual((summary["docs"], summary["backend_calls"]), (0, 0))
                page = self.query("--cursor", first["next_cursor"], "--robot-meta")
                self.assertTrue(page.get("ranking_unavailable"), page)
                self.assertEqual(page["_meta"]["group_by"], "file")
                self.assertIsNone(page["_meta"]["ranking_order"])
                self.assertNotIn("next_cursor", page)
                self.assertEqual(page["hits"], [])
                self.assertIn("first page", page["error"])
                state = json.loads(
                    S.base64.urlsafe_b64decode(first["next_cursor"] + "==")
                )
                self.assertIn("card_revision", state)
                del state["card_revision"]
                legacy = S.base64.urlsafe_b64encode(json.dumps(state).encode()).decode()
                old_page = self.query("--cursor", legacy)
                self.assertNotIn("ranking_unavailable", old_page)
                self.assertEqual(len(old_page["hits"]), 10)

    def test_flushed_timeout_hits_survive_with_filters_and_no_scoring(self):
        with tempfile.TemporaryDirectory(prefix="card-timeout-") as tmp:
            backend = Path(tmp, "backend.py")
            calls = Path(tmp, "calls")
            backend.write_text(
                "import json, sys, time\n"
                f"with open({str(calls)!r}, 'a') as fh: fh.write(sys.argv[1] + '\\n')\n"
                "for i in (136, 135):\n"
                " print(json.dumps({'id': 'claude' + '/%03d.jsonl:1:0' % i, "
                "'session': 'claude' + '/%03d' % i, 'preview': 'heron'}), flush=True)\n"
                "print('{broken', flush=True)\n"
                "print('{', end='', flush=True)\n"
                "time.sleep(10)\n"
            )
            keep = Path(tmp, "keep")
            keep.write_text("claude" + "/135.jsonl\n")
            for grouping in ("session", "file"):
                with (
                    self.subTest(grouping=grouping),
                    mock.patch.object(
                        S.CARDS.Store,
                        "scores",
                        side_effect=AssertionError("late scoring"),
                    ),
                ):
                    started = time.monotonic()
                    code, out, err = self.cli(
                        "--backend",
                        str(backend),
                        "search",
                        "heron absent",
                        "--group-by",
                        grouping,
                        "--json",
                        "--timeout",
                        "3000",  # the backend has to start in it: 100 ms failed on busy runners
                        "--sessions-from",
                        str(keep),
                    )
                    self.assertEqual(code, 0, err)
                    result = json.loads(out)
                    self.assertTrue(result["timed_out"])
                    self.assertEqual(self.refs(result), ["claude" + "/135.jsonl:1"])
                    self.assertNotIn("or_retry_of", result)
                    self.assertLess(time.monotonic() - started, 9)
            self.assertEqual(calls.read_text().splitlines(), ["query", "query"])

    def test_overfetch_timeout_retains_previous_eligible_hits(self):
        with tempfile.TemporaryDirectory(prefix="overfetch-timeout-") as tmp:
            backend = Path(tmp, "backend.py")
            calls = Path(tmp, "calls")
            # The first ask is answered in full; the larger one that follows it never returns in time.
            backend.write_text(
                "import json, sys, time\n"
                f"with open({str(calls)!r}, 'a') as fh: fh.write(sys.argv[3] + '\\n')\n"
                f"if open({str(calls)!r}).read().count('\\n') > 1: time.sleep(10)\n"
                "sys.stdout.write(''.join(json.dumps({'id': 'claude' + '/%03d.jsonl:1:0' % i, "
                "'session': str(i), 'preview': 'heron'}) + '\\n' for i in range(int(sys.argv[3]))))\n"
            )
            keep = Path(tmp, "keep")
            keep.write_text("claude" + "/000.jsonl\n")
            for order, asks, allowed in (
                (("--session-order", "baseline"), ["20", "80"], "3000"),
                # Sessions by their best file ask for the files the cards rank: 60 times
                # the rows to read before the allowance ends, so it gets a longer one.
                ((), ["1200", "4800"], "5000"),
            ):
                with self.subTest(order=order):
                    calls.write_text("")
                    started = time.monotonic()
                    code, out, err = self.cli(
                        "--backend",
                        str(backend),
                        "search",
                        "heron absent",
                        "--json",
                        "--robot-meta",
                        "--limit",
                        "1",
                        "--timeout",
                        allowed,
                        "--sessions-from",
                        str(keep),
                        *order,
                    )
                    self.assertEqual(code, 0, err)
                    result = json.loads(out)
                    self.assertTrue(result["timed_out"])
                    self.assertEqual(self.refs(result), ["claude" + "/000.jsonl:1"])
                    self.assertEqual(calls.read_text().splitlines(), asks)
                    self.assertNotIn("or_retry_of", result)
                    self.assertEqual(result["_meta"]["ranking_order"], "baseline")
                    self.assertLess(time.monotonic() - started, 9)

    def test_successful_backend_accepts_final_json_without_newline(self):
        with tempfile.TemporaryDirectory(prefix="query-final-json-") as tmp:
            backend = Path(tmp, "backend.py")
            backend.write_text(
                "import json, sys\n"
                "sys.stdout.write(json.dumps({'id': 'claude' + '/135.jsonl:1:0', "
                "'session': '135', 'preview': 'heron'}))\n"
            )
            for grouping in ("session", "file"):
                with self.subTest(grouping=grouping):
                    code, out, err = self.cli(
                        "--backend",
                        str(backend),
                        "search",
                        "heron",
                        "--json",
                        "--group-by",
                        grouping,
                        "--timeout",
                        "2000",
                        "--no-or-retry",
                    )
                    self.assertEqual(code, 0, err)
                    result = json.loads(out)
                    self.assertFalse(result.get("timed_out"))
                    self.assertEqual(self.refs(result), ["claude" + "/135.jsonl:1"])

    def test_streaming_drains_pipes_once_and_reaps_descendants(self):
        with tempfile.TemporaryDirectory(prefix="query-drain-") as tmp:
            backend = Path(tmp, "backend.py")
            child_pid = Path(tmp, "child")
            backend.write_text(
                "import json, subprocess, sys\n"
                "sys.stderr.write('x' * 200000); sys.stderr.flush()\n"
                "for i in range(137):\n"
                " print(json.dumps({'id': 'claude' + '/%03d.jsonl:1:0' % i, "
                "'session': str(i), 'preview': 'heron'}), flush=True)\n"
            )
            loaded = []
            real = S.Index.cursor

            def cursor(index, file):
                loaded.append(file)
                return real(index, file)

            # Baseline order makes one ask. Best-file order makes two (120 files, then every
            # session), and reads each row it is handed once.
            for order, reads in ((("--session-order", "baseline"), 137), ((), 120 + 137)):
                with self.subTest(order=order):
                    del loaded[:]
                    with mock.patch.object(S.Index, "cursor", cursor):
                        code, out, err = self.cli(
                            "--backend",
                            str(backend),
                            "search",
                            "heron",
                            "--json",
                            "--limit",
                            "0",
                            "--timeout",
                            "2000",
                            *order,
                        )
                    self.assertEqual(code, 0, err)
                    result = json.loads(out)
                    # Says which way a short result went: the 2 s budget, or the drain itself.
                    self.assertFalse(result.get("timed_out"), "The backend outran the 2 s budget")
                    self.assertEqual(len(result["hits"]), 137)
                    self.assertEqual(len(loaded), reads)
                    self.assertEqual(len(set(loaded)), 137)
            # The PID file appears whole or not at all: a kill between open() and write()
            # would otherwise leave it empty, and Path("/proc", "", "stat") is /proc/stat.
            partial = Path(tmp, "child.partial")
            backend.write_text(
                "import os, subprocess, sys, time\n"
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(10)'])\n"
                f"with open({str(partial)!r}, 'w') as fh: fh.write(str(child.pid))\n"
                f"os.replace({str(partial)!r}, {str(child_pid)!r})\n"
                "time.sleep(10)\n"
            )
            # A timeout before the backend could start its grandchild is not a cleanup test,
            # and a loaded one-core runner occasionally misses that start (1 in 150 at 500 ms
            # under a busy loop, PR 1094). Only that precondition is retried; the timeout
            # assertions hold on every attempt and the cleanup assertion below is not retried.
            for _ in range(3):
                started = time.monotonic()
                code, out, err = self.cli(
                    "--backend",
                    str(backend),
                    "search",
                    "heron",
                    "--json",
                    "--timeout",
                    "500",
                )
                self.assertEqual(code, 0, err)
                self.assertTrue(json.loads(out)["timed_out"])
                self.assertLess(time.monotonic() - started, 1.5)
                if child_pid.is_file():
                    break
            else:
                self.fail("Fixture never recorded its grandchild in 3 attempts")
            # SIGKILL delivery and the transition to zombie are asynchronous.
            status = Path("/proc", child_pid.read_text(), "stat")
            deadline = time.monotonic() + 1.0
            while True:
                try:
                    # The parenthesized command name can contain spaces or parentheses.
                    state = status.read_bytes().rsplit(b")", 1)[1].split()[0]
                except (FileNotFoundError, ProcessLookupError):
                    break
                if state == b"Z":
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.fail(f"Grandchild remained alive after 1 second (state {state!r})")
                time.sleep(min(0.01, remaining))

    def test_full_order_promotion_tail_pages_offsets_and_legacy_cursor(self):
        full = self.query("--limit", "0")
        refs = self.refs(full)
        self.assertEqual(len(refs), 137)
        self.assertEqual(len(set(refs)), 137)
        baseline = ["claude" + f"/{i:03d}.jsonl:1" for i in reversed(range(137))]
        # Equal lexical scores keep insertion order. Card rank 1 moves base rank 20
        # ahead of base rank 20's old position, but never changes the tail.
        self.assertLess(refs.index("claude" + "/117.jsonl:1"), 19)
        self.assertEqual(refs[120:], baseline[120:])
        for size in (3, 10, 125):
            seen = []
            cursor = None
            while True:
                extra = ("--cursor", cursor) if cursor else ("--limit", str(size))
                page = self.query(*extra)
                seen.extend(self.refs(page))
                cursor = page.get("next_cursor")
                if not cursor:
                    break
            self.assertEqual(seen, refs)
        for offset in (119, 120, 121):
            self.assertEqual(
                self.refs(self.query("--offset", str(offset), "--limit", "10")),
                refs[offset : offset + 10],
            )
        legacy = S.base64.urlsafe_b64encode(
            json.dumps({"offset": 0, "limit": 125}).encode()
        ).decode()
        self.assertEqual(self.refs(self.query("--cursor", legacy)), baseline[:125])

    def test_or_retry_scores_original_query_and_remembers_mode(self):
        first = self.query("--limit", "3", "--robot-meta", query="heron absentword")
        self.assertEqual(first["or_retry_of"], "heron absentword")
        self.assertEqual(first["_meta"]["ranking_order"], "card")
        payload = json.loads(S.base64.urlsafe_b64decode(first["next_cursor"] + "=="))
        self.assertEqual(payload["order"], "card")
        full = self.query("--limit", "0", query="heron absentword")
        page = self.query("--cursor", first["next_cursor"], query="heron absentword")
        self.assertEqual(self.refs(page), self.refs(full)[3:6])
        seen = []
        real = S.CARDS.Store.scores

        def scores(store, files, query, expired):
            seen.append(query)
            return real(store, files, query, expired)

        with mock.patch.object(S.CARDS.Store, "scores", scores):
            self.query("--limit", "3", query="heron absentword")
            relaxed_page = self.query(
                "--cursor", first["next_cursor"], query=first["query"]
            )
        self.assertEqual(self.refs(relaxed_page), self.refs(full)[3:6])
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"heron absentword"})

    def test_aggregate_hits_use_shared_order_counts_stay_lexical(self):
        code, out, err = self.cli(
            "search",
            "heron",
            "--group-by",
            "file",
            "--aggregate",
            "agent",
            "--limit",
            "10",
        )
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(
            (result["total_matches"], result["aggregations"]["agent"]),
            (137, {"claude": 137}),
        )
        self.assertEqual(self.refs(result), self.refs(self.query("--limit", "10")))
        code, out, err = self.cli(
            "search", "heron", "--aggregate", "agent", "--limit", "0"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["hits"], [])

    def test_corrupt_card_chain_and_old_schema_fall_back(self):
        # Isolate destructive compatibility fixtures from the shared archive.
        with tempfile.TemporaryDirectory(prefix="file-card-old-") as tmp:
            target = str(Path(tmp, "index"))
            shutil.copytree(self.index_dir, target)
            with mock.patch.object(self.__class__, "index_dir", target):
                first = self.query("--limit", "3")
                by_session = self.sessions("--limit", "9")
                with sqlite3.connect(Path(target, "driver.sqlite3")) as db:
                    db.execute(
                        "UPDATE file_cards SET analyzed=? WHERE file='clau"
                        "de/117.jsonl'",
                        (b"corrupt",),
                    )
                page = self.query("--cursor", first["next_cursor"])
                self.assertTrue(page["ranking_unavailable"])
                self.assertNotIn("next_cursor", page)
                # Sessions by their best file: the status still reads usable, the scoring fails,
                # and the page is refused instead of counting its offset over another order.
                later = self.sessions(
                    "--cursor", by_session["next_cursor"], "--robot-meta"
                )
                self.assertTrue(later["ranking_unavailable"])
                self.assertEqual((later["hits"], later["count"]), ([], 0))
                self.assertNotIn("next_cursor", later)
                self.assertIsNone(later["_meta"]["session_order"])
                # A first page falls back to the old order and says so.
                again = self.sessions("--limit", "9", "--robot-meta")
                self.assertEqual(again["_meta"]["ranking_order"], "baseline")
                self.assertEqual(len(again["hits"]), 9)
                for table in ("file_cards", "card_df", "card_totals", "card_meta"):
                    with sqlite3.connect(Path(target, "driver.sqlite3")) as db:
                        db.execute("DROP TABLE " + table)
                before = Path(target, "driver.sqlite3").read_bytes()
                self.assertEqual(len(self.query("--limit", "0")["hits"]), 137)
                self.assertEqual(Path(target, "driver.sqlite3").read_bytes(), before)

    def test_scoring_deadline_returns_timeout_without_complete_card_cursor(self):
        def expired_scores(store, files, query, expired):
            raise TimeoutError

        with mock.patch.object(S.CARDS.Store, "scores", expired_scores):
            first = self.query("--limit", "3", "--robot-meta")
        self.assertEqual(first["_meta"]["ranking_order"], "baseline")
        payload = json.loads(S.base64.urlsafe_b64decode(first["next_cursor"] + "=="))
        self.assertEqual(payload["order"], "baseline")
        self.assertTrue(first["timed_out"])
        result = self.query("--timeout", "1")
        self.assertTrue(result["timed_out"])

    def test_incomplete_prefix_and_card_chain_are_explicitly_partial(self):
        first = self.query("--limit", "3")
        real = S.Index.run_backend

        def partial(index, *args, timeout=None):
            raw = real(index, *args, timeout=timeout)
            if args[0] == "query":
                index.timed_out = True
                return "\n".join(raw.splitlines()[:8]) + "\n"
            return raw

        with mock.patch.object(S.Index, "run_backend", partial):
            page = self.query("--cursor", first["next_cursor"])
        self.assertTrue(page["timed_out"])
        self.assertTrue(page["ranking_unavailable"])
        self.assertNotIn("next_cursor", page)
        self.assertEqual(
            self.refs(page), ["claude" + f"/{i:03d}.jsonl:1" for i in (133, 132, 131)]
        )

    def test_sqlite_lock_wait_respects_query_deadline(self):
        with tempfile.TemporaryDirectory(prefix="card-locked-") as tmp:
            target = str(Path(tmp, "index"))
            shutil.copytree(self.index_dir, target)
            db = sqlite3.connect(Path(target, "driver.sqlite3"), isolation_level=None)
            try:
                db.execute("PRAGMA journal_mode=DELETE")
                db.execute("BEGIN EXCLUSIVE")
                with mock.patch.object(self.__class__, "index_dir", target):
                    started = time.monotonic()
                    page = self.query("--timeout", "100")
                    elapsed = time.monotonic() - started
                self.assertTrue(page["timed_out"])
                self.assertLess(elapsed, 1.5)
            finally:
                db.execute("ROLLBACK")
                db.close()

    def test_file_filters_operators_robot_shapes_and_session_order(self):
        full = self.query("--limit", "0")
        wanted = {
            "claude" + "/117.jsonl",
            "claude" + "/119.jsonl",
            "claude" + "/136.jsonl",
        }
        with tempfile.TemporaryDirectory(prefix="card-filter-") as tmp:
            keep = Path(tmp, "keep.txt")
            keep.write_text("\n".join(sorted(wanted)))
            for query in (
                '"heron"',
                "her*",
                "heron NOT absentword",
                "heron OR absentword",
            ):
                result = self.query(
                    "--limit", "0", "--sessions-from", str(keep), query=query
                )
                self.assertEqual(
                    {h["ref"].rsplit(":", 1)[0] for h in result["hits"]}, wanted
                )
                self.assertTrue(all(h["preview"] == "heron" for h in result["hits"]))
        for fmt in ("json", "compact", "jsonl", "sessions"):
            code, out, err = self.cli(
                "search",
                "heron",
                "--group-by",
                "file",
                "--limit",
                "3",
                "--robot-format",
                fmt,
            )
            self.assertEqual(code, 0, err)
            if fmt in ("json", "compact"):
                self.assertEqual(self.refs(json.loads(out)), self.refs(full)[:3])
            elif fmt == "jsonl":
                self.assertEqual(
                    [json.loads(line)["ref"] for line in out.splitlines()],
                    self.refs(full)[:3],
                )
            else:
                self.assertEqual(
                    out.splitlines(),
                    [h["ref"].rsplit(":", 1)[0] for h in full["hits"][:3]],
                )
        # Every session here is one file, so sessions by their best file is the file order.
        self.assertEqual(self.refs(self.sessions("--limit", "0")), self.refs(full))
        self.assertEqual(
            self.refs(self.sessions("--limit", "0", "--session-order", "baseline")),
            ["claude" + f"/{i:03d}.jsonl:1" for i in reversed(range(137))],
        )


class OperatorTests(unittest.TestCase):
    tmp: str
    rng: random.Random
    env: dict[str, str]
    idx: str
    live: list[tuple[dict[str, str], list[str]]]
    SEED = 1
    NRAND = 300

    @classmethod
    def setUpClass(cls):
        patcher = clean_environ()
        cls.addClassCleanup(patcher.stop)
        cls.tmp = tempfile.mkdtemp(prefix="session-search-query-ops-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, True)
        cls.rng = random.Random(cls.SEED)
        cls.env = dict(os.environ, SESSION_RANK="bm25")
        cls.idx = os.path.join(cls.tmp, "idx")
        docs: list[tuple[dict[str, str], list[str]]] = []
        files = [f"f{k:02d}.jsonl" for k in range(30)]
        for b in range(26):
            batch = []
            for _ in range(120):
                i = len(docs)
                n = cls.rng.randint(1, 14)
                toks = [
                    BASE[min(int(cls.rng.expovariate(0.09)), len(BASE) - 1)]
                    for _ in range(n)
                ]
                f = files[cls.rng.randrange(len(files))]
                sep = cls.rng.choice([" ", ", ", "-", ". "])
                d = {
                    "id": f"claude:{f}:{i}:0",
                    "session": f"s{cls.rng.randrange(40)}",
                    "file": f,
                    "text": sep.join(toks),
                }
                docs.append((d, toks))
                batch.append(d)
            p = os.path.join(cls.tmp, f"b{b}.jsonl")
            write_docs(p, batch)
            code, _out, err = run_backend(
                "build" if b == 0 else "update", p, cls.idx, env=cls.env
            )
            assert code == 0, err
        removed = {files[3]}
        rm = os.path.join(cls.tmp, "rm.txt")
        Path(rm).write_text("\n".join(removed) + "\n")
        code, _out, err = run_backend("remove", cls.idx, rm, env=cls.env)
        assert code == 0, err
        cls.live = [(d, t) for d, t in docs if d["file"] not in removed]

    @classmethod
    def gen_leaf(cls):
        rng = cls.rng
        r = rng.random()
        if r < 0.45:
            return term(rng.choice(BASE[:30]))
        if r < 0.65:
            return phrase([rng.choice(BASE[:14]) for _ in range(2)])
        pre = rng.choice(BASE[:30])
        k = rng.randint(1, min(4, len(pre)))
        kind = rng.random()
        if kind < 0.6:
            return wc(pre[:k] + "*")
        if kind < 0.8:
            return wc("*" + pre[-k:])
        return wc("*" + pre[:k] + "*")

    @classmethod
    def gen(cls, depth=0):
        rng = cls.rng
        if depth >= 2 or rng.random() < 0.3:
            return cls.gen_leaf()
        r = rng.random()
        xs = [cls.gen(depth + 1) for _ in range(rng.randint(2, 3))]
        if r < 0.4:
            return paren(OR(*xs))
        if r < 0.7:
            return AND(*[paren(x) if " OR " in x[0] else x for x in xs])
        pos = cls.gen(depth + 1)
        neg = (
            cls.gen_leaf()
            if rng.random() < 0.7
            else paren(OR(cls.gen_leaf(), cls.gen_leaf()))
        )
        return AND(paren(pos) if " OR " in pos[0] else pos, NOT(neg))

    def check_cases(self, cases, env=None):
        nonempty = 0
        for q, pred in cases:
            with self.subTest(query=q):
                got, err = query_ids(self.idx, q, env=env or self.env)
                self.assertIsNotNone(got, err[-200:])
                want = {d["id"] for d, t in self.live if pred(t)}
                nonempty += bool(want)
                self.assertEqual(len(got), len(set(got)), "a doc was listed twice")
                self.assertEqual(set(got), want)
        return nonempty

    def test_every_segment_has_a_vocabulary_and_merges_ran(self):
        man = json.loads(Path(self.idx, "manifest.json").read_text())
        self.assertTrue(man["segments"])
        self.assertLess(
            len(man["segments"]),
            26,
            "26 batches were built, so segments must have merged",
        )
        self.assertTrue(all(s.get("o_vocab") for s in man["segments"]))

    def test_fixed_queries(self):
        self.assertEqual(len(FIXED) + len(LOWERCASE), 39)
        nonempty = self.check_cases(FIXED)
        self.assertGreater(
            nonempty,
            len(FIXED) // 2,
            "most reference sets must be non-empty or the test proves little",
        )

    def test_lowercase_operators_in_the_cass_compatible_mode(self):
        env = dict(self.env, SESSION_OPS_UPPERCASE_ONLY="0")
        self.check_cases(LOWERCASE, env=env)
        self.check_cases(FIXED, env=env)

    def test_fixed_queries_under_default_proximity_rank(self):
        env = {k: v for k, v in self.env.items() if k != "SESSION_RANK"}
        self.check_cases(FIXED, env=env)

    def test_random_queries(self):
        # generated after the corpus, from the same seeded generator, so the set is the same on every run
        cases = [self.gen() for _ in range(self.NRAND)]
        nonempty = self.check_cases(cases)
        self.assertGreater(nonempty, self.NRAND // 2)

    def test_top_level_or_keeps_the_full_evaluation_order(self):
        # Its own generator, so the shared one's sequence (and test_random_queries' set) is unchanged. Each backend
        # process gets its own random hash seed (-I ignores PYTHONHASHSEED): an order that hung on hashing would
        # show here as a mismatch.
        rng = random.Random(7)

        def pair():
            return f'"{rng.choice(BASE[:14])} {rng.choice(BASE[:14])}"'

        def child():
            r = rng.random()
            if r < 0.5:
                return rng.choice(BASE[:30])
            if r < 0.75:
                return pair()
            return f"{rng.choice(BASE[:30])} {rng.choice(BASE[:30]) if rng.random() < 0.7 else pair()}"

        queries = [
            " OR ".join(child() for _ in range(rng.randint(2, 4))) for _ in range(16)
        ]
        everything = "100000000"
        # (limit, group_by, first-round K, rank): every limit and grouping at the default K, and K of 1 and 5,
        # which make FastOr cut candidates and come back for more rounds, on a run that stops early and on a full one.
        shapes = [
            (lim, g, "", "bm25")
            for lim in ("1", "10", everything)
            for g in ("session", "file", "doc")
        ]
        shapes += [
            (lim, g, k, "bm25")
            for k in ("1", "5")
            for lim, g in (("10", "session"), (everything, "doc"))
        ]
        shapes += [("10", "session", "", "prox")]
        small_k = rounds = cut = 0
        for q in queries:
            for lim, g, k, rank in shapes:
                with self.subTest(query=q, limit=lim, group_by=g, k=k, rank=rank):
                    env = dict(self.env, SESSION_RANK=rank)
                    want = run_backend(
                        "query",
                        self.idx,
                        lim,
                        q,
                        "--group-by",
                        g,
                        env=dict(env, SESSION_GEN_SHIPPED="1"),
                    )
                    got = run_backend(
                        "query",
                        self.idx,
                        lim,
                        q,
                        "--group-by",
                        g,
                        env=dict(env, SESSION_GEN_K=k, SESSION_PROX_STATS="1"),
                    )
                    self.assertEqual(want[0], 0, want[2][-200:])
                    self.assertEqual(got[:2], want[:2])
                    stats = [
                        json.loads(line)
                        for line in got[2].splitlines()
                        if line.startswith("{")
                    ]
                    self.assertEqual(
                        len(stats), 1, "the query did not take the FastOr path"
                    )
                    if k:
                        small_k += 1
                        rounds += stats[0]["rounds"] >= 2
                        cut += stats[0]["survivors"] < stats[0]["enumerated"]
        # Without pruning this test would prove nothing about the bounds; most small-K runs must cut and go again.
        self.assertGreater(rounds, small_k // 2)
        self.assertGreater(cut, small_k // 2)


class FormatTests(unittest.TestCase):
    def setUp(self):
        patcher = clean_environ()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.mkdtemp(prefix="session-search-query-fmt-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.index = os.path.join(self.tmp, "index")
        os.makedirs(self.index)

    def build(self, docs, env=None):
        path = os.path.join(self.tmp, "docs.jsonl")
        write_docs(path, docs)
        code, _out, err = run_backend("build", path, self.index, env=env)
        self.assertEqual(code, 0, err)

    def manifest(self):
        return json.loads(Path(self.index, "manifest.json").read_text())

    def test_fresh_index_is_format_3_with_two_byte_fingerprints_and_vocabularies(self):
        self.build(
            [
                doc_row(1, "the heron waits by the weir"),
                doc_row(2, "a kingfisher dives at dusk"),
            ]
        )
        man = self.manifest()
        self.assertEqual(man["fmt"], 3)
        self.assertEqual(man["fpw"], 2)
        self.assertTrue(man["segments"])
        for seg in man["segments"]:
            self.assertTrue(seg.get("o_vocab"), seg)
        self.assertEqual(run_backend("check", self.index)[0], 0)

    def test_one_byte_fingerprints_at_first_build_still_answer_phrases(self):
        env = dict(os.environ, SESSION_FWD_BYTES="1")
        self.build(
            [
                doc_row(1, "alpha beta gamma"),
                doc_row(2, "beta alpha gamma"),
                doc_row(3, "gamma alpha"),
            ],
            env=env,
        )
        self.assertEqual(self.manifest()["fpw"], 1)
        # the build's byte width is recorded, so a later query without the variable still reads it
        for e in (env, dict(os.environ)):
            got, err = query_ids(self.index, '"alpha beta"', env=e)
            self.assertEqual(got, ["claude:f.jsonl:1:0"], err)
            got, err = query_ids(self.index, '"beta alpha"', env=e)
            self.assertEqual(got, ["claude:f.jsonl:2:0"], err)

    def test_format_2_folder_is_stale_and_index_rebuilds_it(self):
        self.build([doc_row(1, "the heron waits")])
        man = self.manifest()
        man["fmt"] = 2
        Path(self.index, "manifest.json").write_text(json.dumps(man))
        code, _out, err = run_backend("check", self.index)
        self.assertEqual(code, 4, err)

        store = os.path.join(self.tmp, "store")
        src = {
            a: os.path.join(self.tmp, "src-" + a)
            for a in ("claude", "codex", "pi", "factory")
        }
        for d in src.values():
            os.makedirs(d)
        line = {
            "type": "user",
            "timestamp": "2026-11-20T10:00:00.000Z",
            "cwd": "/work/alpha",
            "message": {"role": "user", "content": "how do we rotate the heron key"},
        }
        Path(src["claude"], "proj").mkdir()
        Path(
            src["claude"], "proj", "11111111-1111-4111-8111-111111111111.jsonl"
        ).write_text(json.dumps(line) + "\n")
        roots = [
            A.Root("claude", src["claude"], 1),
            A.Root("codex", src["codex"], 0),
            A.Root("pi", src["pi"], 1),
            A.Root("factory", src["factory"], 1),
        ]
        arch = A.Archive(store, roots)
        try:
            arch.capture()
        finally:
            arch.close()
        front = os.path.join(self.tmp, "front")

        def cli(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = S.main(
                    [
                        "--store",
                        store,
                        "--index",
                        front,
                        "--backend",
                        str(BACKEND),
                        *args,
                    ]
                )
            return code, out.getvalue(), err.getvalue()

        code, out, err = cli("index", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["rebuilt"], 0)
        manifest_path = Path(front, "backend", "manifest.json")
        man = json.loads(manifest_path.read_text())
        self.assertEqual(man["fmt"], 3)
        man["fmt"] = 2
        manifest_path.write_text(json.dumps(man))
        self.assertEqual(run_backend("check", os.path.join(front, "backend"))[0], 4)
        code, out, err = cli("index", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["rebuilt"], 1)
        self.assertEqual(json.loads(manifest_path.read_text())["fmt"], 3)
        code, out, err = cli("search", "heron", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["count"], 1)

    def test_default_rank_is_proximity_and_bm25_is_selectable(self):
        # NEAR has the two words adjacent but sits in a long doc; FAR has them 45 tokens apart in a short one.
        # BM25 prefers the shorter doc; proximity must put the adjacent pair first.
        filler = " ".join(f"pad{n}" for n in range(120))
        near = "lantern ember " + filler
        far = "lantern " + " ".join(f"fill{n}" for n in range(45)) + " ember"
        docs = [doc_row(1, near, session="near"), doc_row(2, far, session="far")]
        docs += [doc_row(10 + n, f"lantern lamp{n}", session=f"x{n}") for n in range(6)]
        docs += [doc_row(30 + n, f"ember coal{n}", session=f"y{n}") for n in range(6)]
        self.build(docs)
        prox, err = query_ids(self.index, "lantern ember")
        self.assertIsNotNone(prox, err)
        bm25, err = query_ids(
            self.index, "lantern ember", env=dict(os.environ, SESSION_RANK="bm25")
        )
        self.assertIsNotNone(bm25, err)
        near_id, far_id = "claude:f.jsonl:1:0", "claude:f.jsonl:2:0"
        self.assertEqual(set(prox), {near_id, far_id})
        self.assertEqual(
            prox[0], near_id, "default ranking puts the adjacent pair first"
        )
        self.assertEqual(bm25[0], far_id, "BM25 ranks the shorter doc first")
        self.assertNotEqual(prox, bm25)
        explicit, _ = query_ids(
            self.index, "lantern ember", env=dict(os.environ, SESSION_RANK="prox")
        )
        self.assertEqual(explicit, prox)

    def test_lowercase_and_or_not_are_words_by_default(self):
        self.build(
            [
                doc_row(1, "salt or pepper"),
                doc_row(2, "salt pepper"),
                doc_row(3, "pepper and salt"),
                doc_row(4, "salt"),
                doc_row(5, "pepper"),
                doc_row(6, "not salt or pepper"),
            ]
        )

        def ids(q, **env):
            got, err = query_ids(self.index, q, env=dict(os.environ, **env))
            self.assertIsNotNone(got, err)
            return {int(i.split(":")[2]) for i in got}

        self.assertEqual(
            ids("salt or pepper"),
            {1, 6},
            "or is a word that must be in the doc, with salt and pepper",
        )
        self.assertEqual(ids("salt OR pepper"), {1, 2, 3, 4, 5, 6})
        self.assertEqual(ids("pepper and salt"), {3})
        self.assertEqual(ids("salt AND pepper"), {1, 2, 3, 6})
        self.assertEqual(ids("not salt"), {6})
        self.assertEqual(ids("salt NOT pepper"), {4})
        self.assertEqual(
            ids("salt or pepper", SESSION_OPS_UPPERCASE_ONLY="0"), {1, 2, 3, 4, 5, 6}
        )
        self.assertEqual(ids("salt not pepper", SESSION_OPS_UPPERCASE_ONLY="0"), {4})

    def test_default_index_folder(self):
        with mock.patch.dict(
            os.environ,
            {"HOME": "/tmp/home-for-test", "XDG_DATA_HOME": "/tmp/xdg-data-for-test"},
        ), mock.patch.object(S, "find_tantivy_bin", return_value=None):
            os.environ.pop("SESSION_SEARCH_DIR", None)
            os.environ.pop("SESSION_SEARCH_BACKEND", None)
            got = S.default_index()
            self.assertEqual(got, "/tmp/xdg-data-for-test/session-search-fmt3")
            self.assertTrue(got.endswith("session-search-fmt3"))
            os.environ.pop("XDG_DATA_HOME")
            self.assertTrue(
                S.default_index().endswith("/.local/share/session-search-fmt3")
            )
            os.environ["SESSION_SEARCH_DIR"] = "/tmp/elsewhere-for-test"
            self.assertEqual(S.default_index(), "/tmp/elsewhere-for-test")

    def test_help_names_the_default_index_folder(self):
        base = "${XDG_DATA_HOME:-~/.local/share}/session-search-"
        self.assertIsNotNone(S.__doc__)
        assert S.__doc__ is not None
        self.assertIn(
            f"else {base}tantivy (the one hov-search reads) where hov-search is installed, else {base}fmt3.",
            " ".join(S.__doc__.split()),
        )
        index_help = next(
            a.help for a in S.build_parser()._actions if a.dest == "index"
        )
        self.assertIn(f"{base}tantivy where hov-search is installed, else {base}fmt3)", index_help)


if __name__ == "__main__":
    unittest.main()
