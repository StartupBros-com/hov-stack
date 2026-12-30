#!/usr/bin/env python3
"""Tests for session-search.py, the indexer behind hov-search.

The failures that matter for an index over an append-only store are a transcript
line that is in the store and not in the index, a line that is in the index
twice, and a line indexed under the wrong number. Every test here captures real
files into a real store with session-archive.py and the real zstd binary.

The index backend is a ledger: a stand-in for hov-search that keeps every doc it
was given, refuses a doc id it already holds, and records each call. It is
stricter than a search engine, which would hide a doc indexed twice behind one
hit. test_session_search_path1.py runs the indexer against the real program.

The ledger has no `check` command (it exits 1, as any backend without one
does) until a test drops an `old-format` file into its folder; then `check`
exits 4, the way hov-search answers for an index in another format.
"""

import contextlib
import fcntl
import importlib.util
import io
import itertools
import json
import os
import resource
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest
import weakref
from pathlib import Path
from typing import Any
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "session-search.py"

_spec = importlib.util.spec_from_file_location("session_search_module", SCRIPT)
assert _spec is not None and _spec.loader is not None
S = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = S
_spec.loader.exec_module(S)
A = S.load_archive()

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"
U4 = "44444444-4444-4444-8444-444444444444"


def claude_file(key, version=1):
    """A Claude Code stream's name in the index, as the driver writes it."""
    return S.file_name("claude", key, version)


LEDGER = r"""
import json, os, sys

def path(d):
    return os.path.join(d, "ledger.jsonl")

def load(d):
    docs = {}
    if os.path.exists(path(d)):
        with open(path(d), encoding="utf-8") as fh:
            for line in fh:
                doc = json.loads(line)
                docs[doc["id"]] = doc
    return docs

def save(d, docs):
    with open(path(d), "w", encoding="utf-8") as fh:
        for doc in docs.values():
            fh.write(json.dumps(doc) + "\n")

def note(d, what):
    with open(os.path.join(os.path.dirname(d), "calls.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps(what) + "\n")

cmd = sys.argv[1]
if cmd in ("build", "update"):
    src, d = sys.argv[2], sys.argv[3]
    if cmd == "build" and os.listdir(d):
        sys.exit("build into a folder that is not empty")
    if cmd == "update" and not os.path.exists(path(d)):
        sys.exit("update with no index")
    docs = load(d)
    with open(src, encoding="utf-8") as fh:
        new = [json.loads(line) for line in fh]
    flag = os.path.join(os.path.dirname(d), "fail-next")
    failing = os.path.exists(flag)
    if failing:
        os.unlink(flag)
        new = new[:max(1, len(new) // 2)]
    for doc in new:
        if doc["id"] in docs:
            sys.exit("doc %s is already in the index" % doc["id"])
        docs[doc["id"]] = doc
    save(d, docs)
    if failing:
        sys.exit("told to fail after writing half of the batch")
    note(d, [cmd, len(new)])
elif cmd == "remove":
    d, files = sys.argv[2], sys.argv[3]
    with open(files, encoding="utf-8") as fh:
        names = set(line.rstrip("\n") for line in fh)
    docs = load(d)
    kept = dict((k, v) for k, v in docs.items() if v["file"] not in names)
    save(d, kept)
    note(d, ["remove", len(docs) - len(kept)])
elif cmd == "check" and os.path.exists(os.path.join(sys.argv[2], "old-format")):
    sys.exit(4)
else:
    sys.exit("unknown command")
"""


def setUpModule():
    # A missing compressor must fail this suite, never skip it: the store cannot be read without zstd.
    if A.ZSTD is None:
        raise RuntimeError(
            "zstd is not installed; session-search cannot be tested or run without it"
        )


class FileCardLifecycleTests(unittest.TestCase):
    def test_frontend_loads_card_module(self):
        self.assertEqual(S.CARDS.FIELDS[0], "title")


class Crash(BaseException):
    """Stands in for a kill: nothing in the tool catches it."""


def say(text, who="user", ts="2026-11-20T10:00:00.000Z", cwd="/work/alpha"):
    """One Claude Code transcript line holding one message."""
    record = {
        "type": who,
        "timestamp": ts,
        "cwd": cwd,
        "message": {"role": who, "content": text},
    }
    return json.dumps(record).encode() + b"\n"


def jsonl(*records):
    return b"".join(json.dumps(r).encode() + b"\n" for r in records)


def said(content, who="user", ts="2026-11-20T10:00:00.000Z", cwd="/work/alpha"):
    """One Claude Code transcript record: a message with string or block-list content."""
    return {
        "type": who,
        "timestamp": ts,
        "cwd": cwd,
        "message": {"role": who, "content": content},
    }


def bash_call(call_id, command, cwd="/work/alpha"):
    return said(
        [
            {
                "type": "tool_use",
                "id": call_id,
                "name": "Bash",
                "input": {"command": command, "description": "run it"},
            }
        ],
        "assistant",
        cwd=cwd,
    )


def bash_result(call_id, text, cwd="/work/alpha"):
    return said(
        [{"type": "tool_result", "tool_use_id": call_id, "content": text}], cwd=cwd
    )


def lines(prefix, count, **kwargs):
    return b"".join(say(f"{prefix}-{n:d}", **kwargs) for n in range(count))


def simple_docs(file, data):
    """{doc id: text} for a transcript of say() lines, from the source bytes alone."""
    out = {}
    for number, line in enumerate(data.split(b"\n")[:-1], 1):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("type") in ("user", "assistant"):
            content = record.get("message", {}).get("content")
            if isinstance(content, str) and content.strip():
                out[f"{file}:{number:d}:0"] = content
    return out


class Case(unittest.TestCase):
    backend = None  # the ledger, unless a test class says otherwise

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="session-search-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sources = {}
        for agent in ("claude", "codex", "pi", "factory", "antigravity"):
            self.sources[agent] = os.path.join(self.tmp, agent)
            os.makedirs(self.sources[agent])
        self.roots = [
            A.Root("claude", self.sources["claude"], 1),
            A.Root("codex", self.sources["codex"], 0),
            A.Root("pi", self.sources["pi"], 1),
            A.Root("factory", self.sources["factory"], 1),
            A.Root("antigravity", self.sources["antigravity"], 0),
        ]
        self.store = os.path.join(self.tmp, "store")
        self.index_dir = os.path.join(self.tmp, "index")
        self.clock = 1_700_000_000_000_000_000
        # The same environment locally as in CI: an agent shell names its own session, which search filters, and
        # this host's Antigravity summaries database would give the test sessions workspaces CI never sees.
        env = mock.patch.dict(
            os.environ,
            {
                "CLAUDE_CODE_SESSION_ID": "",
                "ANTIGRAVITY_CONVERSATION_ID": "",
                "SESSION_SEARCH_AGY_DB": os.path.join(self.tmp, "no-antigravity-summaries.db"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        if self.backend is None:
            self.backend = os.path.join(self.tmp, "ledger.py")
            Path(self.backend).write_text(LEDGER, encoding="utf-8")

    # ---- sources and the store -------------------------------------------------

    def put(self, rel, data, agent="claude", mode="wb"):
        path = os.path.join(self.sources[agent], rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, mode) as fh:
            fh.write(data)
        self.clock += 1_000_000_000
        os.utime(path, ns=(self.clock, self.clock))
        return path

    def add(self, rel, data, agent="claude"):
        return self.put(rel, data, agent, "ab")

    def capture(self):
        archive = A.Archive(self.store, self.roots)
        try:
            summary = archive.capture()
        finally:
            archive.close()
        self.assertEqual(summary["store_errors"] + summary["source_errors"], 0, summary)
        return summary

    def store_path(self, agent, key, version=1):
        return os.path.join(
            self.store,
            "data",
            agent,
            key[:2],
            key + (".zst" if version == 1 else f".v{version:d}.zst"),
        )

    def store_row(self, agent, key, version=1):
        con = sqlite3.connect(os.path.join(self.store, "state.sqlite3"))
        try:
            return con.execute(
                "SELECT store_bytes, content_bytes FROM streams WHERE agent=? AND key=? AND version=?",
                (agent, key, version),
            ).fetchone()
        finally:
            con.close()

    # ---- the index -------------------------------------------------------------

    def run_index(self, seams=None, **kwargs):
        index = S.Index(self.index_dir, self.backend)
        indexer = S.Indexer(A, self.store, index, **kwargs)
        for name, hook in (seams or {}).items():
            setattr(indexer, name, hook)
        try:
            return indexer.run()
        finally:
            indexer.close()
            index.close()

    def ledger_docs(self):
        """{doc id: doc} of everything the ledger backend holds."""
        path = os.path.join(self.index_dir, "backend", "ledger.jsonl")
        if not os.path.exists(path):
            return {}
        with open(path, encoding="utf-8") as fh:
            return {doc["id"]: doc for doc in map(json.loads, fh)}

    def ledger(self):
        return {name: doc["text"] for name, doc in self.ledger_docs().items()}

    def streams(self):
        """{(agent, session, folder)} of every indexed transcript."""
        con = sqlite3.connect(os.path.join(self.index_dir, "driver.sqlite3"))
        try:
            return set(con.execute("SELECT agent, session, cwd FROM streams"))
        finally:
            con.close()

    def calls(self):
        path = os.path.join(self.index_dir, "calls.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [tuple(json.loads(line)) for line in fh]

    def cursor(self, file):
        con = sqlite3.connect(os.path.join(self.index_dir, "driver.sqlite3"))
        try:
            return con.execute(
                "SELECT store_off, content_off, lines, docs, carry FROM streams WHERE file=?",
                (file,),
            ).fetchone()
        finally:
            con.close()

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = S.main(
                [
                    "--store",
                    self.store,
                    "--index",
                    self.index_dir,
                    "--backend",
                    self.backend,
                    *args,
                ]
            )
        return code, out.getvalue(), err.getvalue()


# ---- records to docs -------------------------------------------------------------


class CardIntegrationTests(Case):
    def open_index(self):
        index = S.Index(self.index_dir, self.backend)
        self.addCleanup(index.close)
        return index

    def erase_cards(self):
        index = self.open_index()
        S.CARDS.Store(index.db).clear()

    def legacy_cards(self):
        """Leave the lexical index and cursors as a pre-card writer did."""
        driver = Path(self.index_dir, "driver.sqlite3")
        with contextlib.closing(sqlite3.connect(driver, isolation_level=None)) as db:
            triggers = db.execute(
                "SELECT name FROM sqlite_schema WHERE type='trigger' AND name LIKE 'card_%'"
            ).fetchall()
            for (name,) in triggers:
                db.execute(f'DROP TRIGGER "{name}"')
            for table in (
                "card_state",
                "card_completion",
                "file_cards",
                "card_df",
                "card_totals",
                "card_meta",
            ):
                db.execute("DROP TABLE " + table)

    def card(self, key):
        index = self.open_index()
        row = S.CARDS.Store(index.db).row(claude_file(key))
        return S.CARDS.Accumulator.loads(row[0]), S.CARDS.unpack(*row[:3])

    def test_legacy_readiness_waits_for_admission_and_backfills_once(self):
        for key in (U1, U2):
            self.put("proj/" + key + ".jsonl", say("heron singleton"))
        self.capture()
        self.run_index()
        folder = Path(self.index_dir, "backend")
        backend = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
        self.legacy_cards()
        index = self.open_index()
        db = index.db
        cursors = db.execute("SELECT * FROM streams ORDER BY file").fetchall()
        self.assertEqual(S.CARDS.Store(db).status(), "unavailable")
        self.assertIsNone(
            db.execute("SELECT 1 FROM card_completion WHERE id=1").fetchone()
        )
        self.assertIsNone(
            db.execute("SELECT 1 FROM sqlite_schema WHERE name='card_state'").fetchone()
        )

        attempts = (
            ({"min_free": 1 << 62}, contextlib.nullcontext(), "low_disk"),
            (
                {"busy_check": [sys.executable, "-c", "raise SystemExit(1)"]},
                contextlib.nullcontext(),
                "busy",
            ),
            (
                {"max_seconds": 1},
                mock.patch.object(S.time, "monotonic", side_effect=range(100)),
                None,
            ),
            ({"max_bytes": 1}, contextlib.nullcontext(), None),
        )
        statements: list[str] = []
        for kwargs, timer, counter in attempts:
            with self.subTest(kwargs=kwargs), timer:
                indexer = S.Indexer(A, self.store, index, **kwargs)
                # Model the byte budget already spent before maintenance admission.
                if "max_bytes" in kwargs:
                    indexer.n["bytes_decoded"] = 1
                db.set_trace_callback(statements.append)
                try:
                    summary = indexer.run()
                finally:
                    db.set_trace_callback(None)
                    indexer.close()
                if counter:
                    self.assertEqual(summary[counter], 1)
                self.assertEqual(summary["file_cards"], "unavailable")
                self.assertEqual(summary["card_backfilled"], 0)
                self.assertIsNone(
                    db.execute("SELECT 1 FROM card_completion WHERE id=1").fetchone()
                )
        self.assertFalse(any("INSERT INTO card_state" in sql for sql in statements))
        self.assertFalse(any("LEFT JOIN file_cards" in sql for sql in statements))

        statements.clear()
        db.set_trace_callback(statements.append)
        indexer = S.Indexer(A, self.store, index)
        try:
            summary = indexer.run()
        finally:
            db.set_trace_callback(None)
            indexer.close()
        self.assertEqual(
            (summary["indexed"], summary["bytes_decoded"], summary["card_backfilled"]),
            (0, 0, 2),
        )
        self.assertEqual(summary["file_cards"], "usable")
        self.assertEqual(
            sum(sql.startswith("CREATE TABLE card_state(") for sql in statements),
            1,
        )
        self.assertTrue(
            any("INSERT INTO card_state SELECT" in sql for sql in statements)
        )
        self.assertEqual(
            db.execute("SELECT * FROM streams ORDER BY file").fetchall(), cursors
        )
        self.assertEqual(
            {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}, backend
        )
        statements.clear()
        db.set_trace_callback(statements.append)
        indexer = S.Indexer(
            A,
            self.store,
            index,
            busy_check=[sys.executable, "-c", "raise SystemExit(1)"],
        )
        try:
            summary = indexer.run()
        finally:
            db.set_trace_callback(None)
            indexer.close()
        self.assertEqual((summary["busy"], summary["card_backfilled"]), (0, 0))
        self.assertFalse(any("INSERT INTO card_state" in sql for sql in statements))
        self.assertFalse(any("LEFT JOIN file_cards" in sql for sql in statements))

    def test_first_build_bootstraps_before_card_commit(self):
        self.put("proj/" + U1 + ".jsonl", say("heron"))
        self.capture()
        index = self.open_index()
        self.assertEqual(S.CARDS.Store(index.db).status(), "unavailable")
        commits = []

        def check_completion():
            commits.append(
                index.db.execute("SELECT cards, dirty FROM card_completion").fetchone()
            )
            self.assertEqual(S.CARDS.Store(index.db).status(), "usable")

        indexer = S.Indexer(A, self.store, index)
        indexer.before_driver_commit = check_completion
        try:
            summary = indexer.run()
        finally:
            indexer.close()
        self.assertEqual(commits, [(1, 0)])
        self.assertEqual(
            (summary["indexed"], summary["card_backfilled"], summary["file_cards"]),
            (1, 0, "usable"),
        )

    def test_legacy_bootstrap_rechecks_time_before_session_index_stream_or_backfill(
        self,
    ):
        key = U1 + ".jsonl"
        self.put("proj/" + key, say("heron"))
        self.capture()
        self.run_index()
        self.legacy_cards()
        self.add("proj/" + key, say("appended", "assistant"))
        self.capture()
        index = self.open_index()
        index.db.execute("DROP INDEX streams_session")
        cursor = self.cursor(claude_file(key))
        calls, ledger = self.calls(), self.ledger()
        indexer = S.Indexer(A, self.store, index, max_seconds=1)
        try:
            # Start and first admission fit; initialization consumes the budget.
            with mock.patch.object(S.time, "monotonic", side_effect=[0, 0, 2, 2, 2]):
                summary = indexer.run()
        finally:
            indexer.close()
        self.assertEqual(
            (summary["indexed"], summary["card_backfilled"], summary["deferred"]),
            (0, 0, 1),
        )
        self.assertEqual(summary["file_cards"], "backfilling")
        self.assertIsNone(
            index.db.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='streams_session'"
            ).fetchone()
        )
        self.assertEqual(self.cursor(claude_file(key)), cursor)
        self.assertEqual((self.calls(), self.ledger()), (calls, ledger))
        self.assertEqual(self.run_index()["file_cards"], "usable")
        self.assertEqual(self.card(key)[1]["last_assistant"], {"appended": 1})

    def test_eof_projection_and_newline_completion_do_not_double_count(self):
        key = U1 + ".jsonl"
        data = say("first") + say("last", "assistant").rstrip(b"\n")
        self.put("proj/" + key, data)
        self.capture()
        self.run_index()
        state, fields = self.card(key)
        self.assertEqual(state.assistant.n, 0)
        self.assertEqual(fields["assistant"], {"last": 1})
        self.assertEqual(len(self.ledger()), 1)
        self.add("proj/" + key, b"\n")
        self.capture()
        summary = self.run_index()
        state, fields = self.card(key)
        self.assertEqual((state.assistant.n, fields["assistant"]), (1, {"last": 1}))
        self.assertEqual(
            (summary["bytes_decoded"], summary["card_bytes_decoded"]), (1, 0)
        )

    def test_arbitrary_archive_appends_match_full_card_and_ignore_invalid_carry(self):
        key = U1 + ".jsonl"
        data = (
            say("first title\nquestion")
            + say("answer", "assistant")
            + say("second user")
        )
        data += b"{broken}\n[]\n" + say("latest", "assistant").rstrip(b"\n")
        cuts = [9, len(say("first title\nquestion")) - 1, len(data) - 23, len(data)]
        start = 0
        for cut in cuts:
            appended_bytes = cut - start
            self.add("proj/" + key, data[start:cut])
            start = cut
            self.capture()
            summary = self.run_index()
            self.assertEqual(summary["bytes_decoded"], appended_bytes)
            if cut == 9:
                state, fields = self.card(key)
                self.assertIsNone(state.first)
                self.assertEqual(fields["first_user"], {})
        state, fields = self.card(key)
        self.assertEqual(
            (state.first, state.users, state.assistant.n),
            ("first title\nquestion", ["second user"], 1),
        )
        self.assertEqual(fields["title"], {"first": 1, "title": 1})
        self.assertEqual(fields["assistant"], {"answer": 1, "latest": 1})
        self.assertEqual(fields["last_assistant"], {"latest": 1})

    def test_cards_reuse_each_frontend_parser_and_ignore_ai_title(self):
        examples: dict[str, list[dict]] = {
            "claude": [
                {"type": "ai-title", "aiTitle": "wrong"},
                {"type": "api-request", "message": {"content": "wrong"}},
                {"type": "user", "message": {"role": "user", "content": "real title"}},
            ],
            "codex": [
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": "<environment_context> ignored",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": "real title",
                    },
                },
            ],
            "pi": [
                {
                    "type": "message",
                    "message": {"role": "user", "content": "real title"},
                }
            ],
            "factory": [
                {
                    "type": "message",
                    "message": {"role": "user", "content": "<INSTRUCTIONS> ignored"},
                },
                {
                    "type": "message",
                    "message": {"role": "user", "content": "real title"},
                },
            ],
        }
        for agent, records in examples.items():
            state = S.CARDS.Accumulator()
            for record in records:
                S.card_line(state, agent, json.dumps(record).encode())
            self.assertEqual((state.fields()["title"], state.users), ("real title", []))

    def test_backfill_has_no_lexical_effect_and_resumes_with_budgets(self):
        data = say("cat singleton")
        for key in (U1 + ".jsonl", U2 + ".jsonl"):
            self.put("proj/" + key, data)
        self.capture()
        self.run_index()
        cursors = [self.cursor(claude_file(k + ".jsonl")) for k in (U1, U2)]
        calls, ledger = self.calls(), self.ledger()
        self.erase_cards()
        summary = self.run_index(max_bytes=1)
        self.assertEqual(
            (summary["indexed"], summary["card_backfilled"], summary["card_deferred"]),
            (0, 1, 1),
        )
        self.assertEqual(
            (summary["bytes_decoded"], summary["card_bytes_decoded"]), (0, len(data))
        )
        self.assertEqual(summary["file_cards"], "backfilling")
        self.assertEqual(self.run_index()["file_cards"], "usable")
        self.assertEqual(self.calls(), calls)
        self.assertEqual(self.ledger(), ledger)
        self.assertEqual(
            [self.cursor(claude_file(k + ".jsonl")) for k in (U1, U2)], cursors
        )
        self.assertEqual(self.run_index()["card_bytes_decoded"], 0)

    def test_old_stream_append_runs_lexical_first_then_card_only_full_prefix(self):
        key = U1 + ".jsonl"
        initial, appended = say("cat singleton"), say("dog", "assistant")
        self.put("proj/" + key, initial)
        self.capture()
        self.run_index()
        self.erase_cards()
        self.add("proj/" + key, appended)
        self.capture()
        summary = self.run_index(max_bytes=1)
        self.assertEqual(
            (summary["grown"], summary["bytes_decoded"], summary["card_bytes_decoded"]),
            (1, len(appended), 0),
        )
        self.assertEqual(summary["file_cards"], "backfilling")
        calls = self.calls()
        summary = self.run_index()
        self.assertEqual(
            (summary["indexed"], summary["card_bytes_decoded"]),
            (0, len(initial + appended)),
        )
        self.assertEqual(self.calls(), calls)
        state, fields = self.card(key)
        self.assertEqual(
            (state.first, fields["last_assistant"]), ("cat singleton", {"dog": 1})
        )

    def test_corrupt_accumulator_append_refills_coherently(self):
        key = U1 + ".jsonl"
        self.put("proj/" + key, say("cat singleton"))
        self.capture()
        self.run_index()
        index = self.open_index()
        index.db.execute("UPDATE file_cards SET accumulator='broken'")
        self.add("proj/" + key, say("dog", "assistant"))
        self.capture()
        summary = self.run_index()
        self.assertEqual(summary["file_cards"], "usable")
        self.assertEqual(
            dict(index.db.execute("SELECT * FROM card_df")),
            {"cat": 1, "singleton": 1, "dog": 1},
        )
        self.assertEqual(index.db.execute("SELECT n FROM card_meta").fetchone()[0], 1)

    def test_blocked_backfill_does_not_load_corpus_carries(self):
        for i in range(30):
            self.put(f"proj/legacy-{i}.jsonl", say("heron") + b"x" * 100000)
        self.capture()
        self.run_index()
        self.erase_cards()
        real = S.Index.cursor
        loaded = []

        def cursor(index, file):
            loaded.append(file)
            return real(index, file)

        with mock.patch.object(S.Index, "cursor", cursor):
            summary = self.run_index(min_free=1 << 62)
        self.assertEqual(summary["card_backfilled"], 0)
        self.assertEqual(loaded, [])
        self.assertEqual(summary["card_waiting"], 30)
        self.assertEqual(summary["card_deferred"], 30)

        references: list[weakref.ReferenceType[Any]] = []

        def one_cursor(index, file):
            self.assertFalse(any(ref() is not None for ref in references))
            value = real(index, file)
            self.assertIsNotNone(value)
            references.append(weakref.ref(value))
            return value

        calls, ledger = self.calls(), self.ledger()
        with mock.patch.object(S.Index, "cursor", one_cursor):
            summary = self.run_index(max_bytes=1)
        self.assertEqual((summary["card_backfilled"], summary["card_deferred"]), (1, 29))
        self.assertEqual(len(references), 1)
        self.assertEqual(summary["card_bytes_decoded"], len(say("heron")) + 100000)
        with mock.patch.object(S.Index, "cursor", one_cursor):
            summary = self.run_index()
        self.assertEqual(summary["card_backfilled"], 29)
        self.assertEqual(len(references), 30)
        self.assertEqual((self.calls(), self.ledger()), (calls, ledger))

    def test_backfill_busy_disk_and_time_admission(self):
        self.put("proj/" + U1 + ".jsonl", say("first"))
        self.capture()
        self.run_index()
        self.erase_cards()
        self.assertEqual(self.run_index(min_free=1 << 62)["card_backfilled"], 0)
        self.assertEqual(
            self.run_index(busy_check=[sys.executable, "-c", "raise SystemExit(1)"])[
                "busy"
            ],
            1,
        )
        with mock.patch.object(S.time, "monotonic", side_effect=range(100)):
            self.assertEqual(self.run_index(max_seconds=1)["card_backfilled"], 0)
        self.assertEqual(self.run_index()["card_backfilled"], 1)

    def test_backfill_decode_and_concurrent_prefix_failures(self):
        key = U1 + ".jsonl"
        self.put("proj/" + key, say("first"))
        self.capture()
        self.run_index()
        self.erase_cards()
        with mock.patch.object(
            S, "decode_from", side_effect=A.StoreError("synthetic decode failure")
        ):
            self.assertEqual(self.run_index()["card_errors"], 1)
        self.assertEqual(
            self.open_index()
            .db.execute("SELECT count(*) FROM file_cards")
            .fetchone()[0],
            0,
        )

        def truncate():
            Path(self.store_path("claude", key)).write_bytes(b"")

        self.assertEqual(
            self.run_index(seams={"after_decode": truncate})["card_errors"], 1
        )
        self.assertEqual(
            self.open_index()
            .db.execute("SELECT count(*) FROM file_cards")
            .fetchone()[0],
            0,
        )

    def test_crash_recovery_keeps_df_exact_at_each_commit_boundary(self):
        key = U1 + ".jsonl"
        self.put("proj/" + key, say("cat singleton"))
        self.capture()
        self.run_index()
        for hook in ("after_backend", "before_driver_commit", "after_driver_commit"):
            self.add("proj/" + key, say("dog", "assistant"))
            self.capture()

            def kill():
                raise Crash()

            with self.assertRaises(Crash):
                self.run_index(seams={hook: kill})
            self.assertEqual(self.run_index()["file_cards"], "usable")
            db = self.open_index().db
            self.assertEqual(
                dict(db.execute("SELECT * FROM card_df")),
                {"cat": 1, "singleton": 1, "dog": 1},
            )
            self.assertEqual(db.execute("SELECT n FROM card_meta").fetchone()[0], 1)

    def test_backfill_crash_never_creates_lexical_pending(self):
        self.put("proj/" + U1 + ".jsonl", say("cat"))
        self.capture()
        self.run_index()
        self.erase_cards()
        calls = self.calls()

        def kill():
            raise Crash()

        with self.assertRaises(Crash):
            self.run_index(seams={"before_driver_commit": kill})
        self.assertFalse(Path(self.index_dir, "pending.json").exists())
        self.assertEqual(self.run_index()["card_backfilled"], 1)
        self.assertEqual(self.calls(), calls)

    def test_installed_style_symlink_loads_sibling_under_isolated_python(self):
        link = Path(self.tmp, "session-search")
        link.symlink_to(SCRIPT)
        done = subprocess.run(
            [sys.executable, "-I", str(link), "index", "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--max-seconds", done.stdout)

    def test_backfill_leaves_the_backend_untouched(self):
        self.put("proj/" + U1 + ".jsonl", say("heron singleton"))
        self.capture()
        self.run_index()
        folder = Path(self.index_dir, "backend")
        before = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
        self.erase_cards()
        summary = self.run_index()
        self.assertEqual(summary["card_backfilled"], 1)
        self.assertEqual(
            {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}, before
        )

    def test_rebuild_clears_old_singletons_and_restores_exact_cards(self):
        self.put("proj/" + U1 + ".jsonl", say("cat singleton"))
        self.capture()
        self.run_index()
        Path(self.index_dir, "backend", "old-format").write_text("")
        self.assertEqual(self.run_index()["rebuilt"], 1)
        db = self.open_index().db
        self.assertEqual(
            dict(db.execute("SELECT * FROM card_df")), {"cat": 1, "singleton": 1}
        )
        self.assertEqual(db.execute("SELECT n FROM card_meta").fetchone()[0], 1)

    def test_backfill_rejects_mismatched_decoded_bytes(self):
        self.put("proj/" + U1 + ".jsonl", say("cat"))
        self.capture()
        self.run_index()
        self.erase_cards()
        with mock.patch.object(S, "decode_from", return_value=iter([b"{}\n"])):
            summary = self.run_index()
        self.assertEqual(
            (summary["card_errors"], summary["card_bytes_decoded"]), (1, 3)
        )
        self.assertEqual(self.run_index()["card_backfilled"], 1)

    def test_synthetic_resource_measurements(self):
        for i in range(24):
            self.put(
                f"proj/{i:03d}.jsonl",
                say(f"heron singleton{i}")
                + lines("assistant prose", 40, who="assistant"),
            )
        self.capture()
        self.run_index()
        measurements = {}

        def measure(name, action):
            # Warm filesystem cache, fresh SQLite connections. CPU includes
            # completed backend/zstd children; Python peak excludes children.
            cpu = time.process_time()
            children = resource.getrusage(resource.RUSAGE_CHILDREN)
            wall = time.perf_counter()
            tracemalloc.start()
            try:
                result = action()
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            after_children = resource.getrusage(resource.RUSAGE_CHILDREN)
            measurements[name] = {
                "wall_ms": round((time.perf_counter() - wall) * 1000, 2),
                "cpu_ms_including_children": round(
                    (
                        time.process_time()
                        - cpu
                        + after_children.ru_utime
                        + after_children.ru_stime
                        - children.ru_utime
                        - children.ru_stime
                    )
                    * 1000,
                    2,
                ),
                "python_peak_bytes": peak,
                "child_max_rss_kib_cumulative": after_children.ru_maxrss,
            }
            return result

        unchanged = measure("no_change", self.run_index)
        self.assertEqual(
            (unchanged["bytes_decoded"], unchanged["card_bytes_decoded"]), (0, 0)
        )
        added = say("heron appended", "assistant")
        self.add("proj/000.jsonl", added)
        self.capture()
        appended = measure("append", self.run_index)
        self.assertEqual(
            (appended["bytes_decoded"], appended["card_bytes_decoded"]), (len(added), 0)
        )
        self.erase_cards()
        filled = measure("backfill", self.run_index)
        self.assertEqual((filled["card_backfilled"], filled["bytes_decoded"]), (24, 0))
        db = self.open_index().db
        accumulator, analyzed = db.execute(
            "SELECT sum(length(accumulator)), sum(length(analyzed)) FROM file_cards"
        ).fetchone()
        df_count, singleton_count, term_bytes = db.execute(
            "SELECT count(*), sum(files=1), sum(length(term)) FROM card_df"
        ).fetchone()
        self.assertEqual(singleton_count, 25)  # 24 first prompts plus appended.
        measurements["storage"] = {
            "accumulator_bytes": accumulator,
            "compressed_analyzed_bytes": analyzed,
            "df_rows": df_count,
            "singleton_df_rows": singleton_count,
            "df_term_bytes": term_bytes,
            "driver_bytes_including_wal": sum(
                p.stat().st_size for p in Path(self.index_dir).glob("driver.sqlite3*")
            ),
        }
        print(
            "synthetic_card_resources warm_cache "
            + json.dumps(measurements, sort_keys=True),
            file=sys.stderr,
        )


class DocTests(unittest.TestCase):
    def test_claude_blocks_become_docs_in_block_order(self):
        record = {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "weighing it"},
                    {"type": "text", "text": "the answer"},
                    {"type": "text", "text": "   "},
                    {
                        "type": "tool_use",
                        "name": "Bash",
                        "input": {"command": "ls -la"},
                    },
                    {
                        "type": "server_tool_use",
                        "name": "web_search",
                        "input": {"query": "zstd frames"},
                    },
                    {"type": "image", "source": {"data": "AAAA"}},
                ],
            },
        }
        self.assertEqual(
            list(S.claude_docs(record)),
            [
                ("assistant", "thinking", "weighing it"),
                ("assistant", "assistant_text", "the answer"),
                ("assistant", "tool_input", 'Bash {"command": "ls -la"}'),
                ("assistant", "tool_input", 'web_search {"query": "zstd frames"}'),
            ],
        )

    def test_claude_tool_results_and_plain_strings(self):
        record = {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": "plain output",
                    },
                    {
                        "type": "tool_result",
                        "tool_use_id": "t2",
                        "content": [
                            {"type": "text", "text": "first part"},
                            {"type": "image", "source": {}},
                            {"type": "text", "text": "second part"},
                        ],
                    },
                    {
                        "type": "advisor_tool_result",
                        "content": {"type": "text", "text": "advice"},
                    },
                    {"type": "mcp_tool_result", "content": [{"stdout": "from a tool"}]},
                ],
            },
        }
        self.assertEqual(
            list(S.claude_docs(record)),
            [
                ("user", "tool_output", "plain output"),
                ("user", "tool_output", "first part\nsecond part"),
                ("user", "tool_output", "advice"),
                ("user", "tool_output", "from a tool"),
            ],
        )
        self.assertEqual(
            list(
                S.claude_docs(
                    {
                        "type": "user",
                        "message": {"role": "user", "content": "a question"},
                    }
                )
            ),
            [("user", "user_prompt", "a question")],
        )
        self.assertEqual(
            list(
                S.claude_docs(
                    {"type": "assistant", "message": {"content": "an answer"}}
                )
            ),
            [("assistant", "assistant_text", "an answer")],
        )

    def test_claude_records_that_are_not_messages_yield_nothing(self):
        for record in (
            {"type": "summary", "summary": "text"},
            {"type": "user"},
            {"type": "user", "message": "x"},
            {"type": "system", "message": {"content": "x"}},
            {"type": "user", "message": {"content": 7}},
            {"type": "file-history-snapshot", "snapshot": {}},
        ):
            self.assertEqual(list(S.claude_docs(record)), [], record)

    def test_codex_response_items(self):
        def item(payload):
            return {
                "type": "response_item",
                "timestamp": "2026-11-20T10:00:00.000Z",
                "payload": payload,
            }

        cases = [
            (
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "do the thing"}],
                },
                [("user", "user_prompt", "do the thing")],
            ),
            (
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {"type": "output_text", "text": "done"},
                        {"type": "input_image", "image_url": "x"},
                    ],
                },
                [("assistant", "assistant_text", "done")],
            ),
            (
                {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "thinking it over"}],
                },
                [("assistant", "thinking", "thinking it over")],
            ),
            (
                {
                    "type": "function_call",
                    "name": "shell",
                    "arguments": '{"command": ["ls"]}',
                },
                [("assistant", "tool_input", 'shell {"command": ["ls"]}')],
            ),
            (
                {
                    "type": "custom_tool_call",
                    "name": "apply_patch",
                    "input": "*** Begin Patch",
                },
                [("assistant", "tool_input", "apply_patch *** Begin Patch")],
            ),
            (
                {"type": "local_shell_call", "action": {"command": ["pwd"]}},
                [("assistant", "tool_input", 'local_shell_call {"command": ["pwd"]}')],
            ),
            (
                {"type": "function_call_output", "output": "exit 0"},
                [("tool", "tool_output", "exit 0")],
            ),
            (
                {
                    "type": "custom_tool_call_output",
                    "output": {"output": "patched", "metadata": {}},
                },
                [("tool", "tool_output", "patched")],
            ),
            ({"type": "reasoning", "summary": []}, []),
            ({"type": "ghost_snapshot"}, []),
        ]
        for payload, want in cases:
            self.assertEqual(list(S.codex_docs(item(payload))), want, payload)
        self.assertEqual(
            list(
                S.codex_docs(
                    {
                        "type": "event_msg",
                        "payload": {"type": "message", "content": "x"},
                    }
                )
            ),
            [],
        )
        self.assertEqual(
            list(S.codex_docs({"type": "response_item", "payload": "x"})), []
        )

    def test_pi_messages(self):
        # Shapes read from ~/.pi/agent/sessions on 2026-11-25; no frozen corpus covers this agent.
        user = {
            "type": "message",
            "id": "a",
            "parentId": None,
            "timestamp": "2026-11-20T09:00:01.000Z",
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": "pi user asks"}],
                "timestamp": 1,
            },
        }
        assistant = {
            "type": "message",
            "id": "b",
            "parentId": "a",
            "timestamp": "2026-11-20T09:00:02.000Z",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "thinking",
                        "thinking": "pi ponders",
                        "thinkingSignature": "sig",
                    },
                    {
                        "type": "toolCall",
                        "id": "c1",
                        "name": "bash",
                        "arguments": {"command": "ls"},
                    },
                    {"type": "text", "text": "pi answers", "textSignature": "sig"},
                ],
            },
        }
        result = {
            "type": "message",
            "id": "c",
            "parentId": "b",
            "timestamp": "2026-11-20T09:00:03.000Z",
            "message": {
                "role": "toolResult",
                "content": [
                    {"type": "text", "text": "tool says"},
                    {"type": "image", "data": "AAAA", "mimeType": "image/png"},
                ],
            },
        }
        self.assertEqual(
            list(S.pi_docs(user)), [("user", "user_prompt", "pi user asks")]
        )
        self.assertEqual(
            list(S.pi_docs(assistant)),
            [
                ("assistant", "thinking", "pi ponders"),
                ("assistant", "tool_input", 'bash {"command": "ls"}'),
                ("assistant", "assistant_text", "pi answers"),
            ],
        )
        self.assertEqual(
            list(S.pi_docs(result)), [("tool", "tool_output", "tool says")]
        )
        for record in (
            {"type": "session", "cwd": "/w", "id": "s", "version": 3},
            {"type": "model_change", "modelId": "m"},
            {"type": "thinking_level_change"},
            {"type": "compaction", "summary": "a summary"},
            {"type": "message", "message": {"role": "bashExecution", "content": "x"}},
        ):
            self.assertEqual(list(S.pi_docs(record)), [], record)

    def test_factory_messages(self):
        # Shapes read from ~/.factory/sessions on 2026-11-25; no frozen corpus covers this agent.
        user = {
            "type": "message",
            "id": "m1",
            "parentId": None,
            "seq": 1,
            "timestamp": "2026-11-21T08:00:00.000Z",
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": "factory user asks"}],
            },
        }
        assistant = {
            "type": "message",
            "id": "m2",
            "parentId": "m1",
            "seq": 2,
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "thinking",
                        "thinking": "factory ponders",
                        "signature": "s",
                    },
                    {
                        "type": "tool_use",
                        "id": "t1",
                        "name": "Execute",
                        "input": {"command": "echo hi"},
                    },
                    {"type": "text", "text": "factory answers"},
                ],
            },
        }
        results = {
            "type": "message",
            "id": "m3",
            "parentId": "m2",
            "seq": 3,
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "t1",
                        "content": "result one",
                    },
                    {
                        "type": "tool_result",
                        "tool_use_id": "t2",
                        "content": [{"type": "text", "text": "result two"}],
                    },
                ],
            },
        }
        self.assertEqual(
            list(S.factory_docs(user)), [("user", "user_prompt", "factory user asks")]
        )
        self.assertEqual(
            list(S.factory_docs(assistant)),
            [
                ("assistant", "thinking", "factory ponders"),
                ("assistant", "tool_input", 'Execute {"command": "echo hi"}'),
                ("assistant", "assistant_text", "factory answers"),
            ],
        )
        self.assertEqual(
            list(S.factory_docs(results)),
            [
                ("user", "tool_output", "result one"),
                ("user", "tool_output", "result two"),
            ],
        )
        for record in (
            {"type": "session_start", "cwd": "/w", "title": "t"},
            {"type": "todo_state", "todos": "x"},
            {"type": "compaction_state", "summaryText": "a summary"},
            {"type": "agent_turn_outcome"},
            {"type": "message", "message": {"role": "system", "content": "x"}},
        ):
            self.assertEqual(list(S.factory_docs(record)), [], record)

    def test_flat_text(self):
        self.assertEqual(S.flat_text(None), "")
        self.assertEqual(S.flat_text(12), "12")
        self.assertEqual(
            S.flat_text(["a", "", {"type": "text", "text": "b"}, {"type": "image"}]),
            "a\nb",
        )
        self.assertEqual(S.flat_text({"content": [{"output": "deep"}]}), "deep")
        self.assertEqual(S.flat_text({"unknown": "shape"}), '{"unknown": "shape"}')
        nested: str | list[Any] = "x"
        for _ in range(9):
            nested = [nested]
        self.assertEqual(S.flat_text(nested), "")

    def test_which_streams_are_indexed_and_what_session_they_belong_to(self):
        self.assertTrue(S.indexed("claude", U1 + ".jsonl"))
        self.assertTrue(S.indexed("claude", U1 + "/subagents/agent-a1.jsonl"))
        self.assertTrue(S.indexed("pi", "ab12/run-0/session.jsonl"))
        self.assertFalse(S.indexed("claude", U1 + "/subagents/agent-a1.meta.json"))
        self.assertFalse(S.indexed("claude", U1 + "/tool-results/toolu_1.txt"))
        self.assertFalse(S.indexed("claude", U1 + "/workflows/wf_1/journal.jsonl"))
        self.assertFalse(S.indexed("claude", U1 + "/workflows/wf_1.json"))
        self.assertTrue(
            S.indexed("pi-runtime", "runs/2026-03-29T10-00-00_" + U4 + ".jsonl")
        )
        self.assertFalse(S.indexed("pi-runtime", "runs/state.json"))
        self.assertFalse(S.indexed("elsewhere", "x.jsonl"))
        self.assertFalse(S.indexed("elsewhere-pi", "x.jsonl"))
        self.assertEqual(
            S.session_of(
                "pi-runtime", "runs/topic/2026-03-29T10-00-00_" + U4 + ".jsonl"
            ),
            U4,
        )
        self.assertEqual(
            S.session_of(
                "codex-old", "2026/01/02/rollout-2026-01-02T10-00-00-" + U2 + ".jsonl"
            ),
            U2,
        )
        self.assertEqual(S.session_of("claude", U1 + ".jsonl"), U1)
        self.assertEqual(S.session_of("claude", U1 + "/subagents/agent-a1.jsonl"), U1)
        self.assertEqual(
            S.session_of(
                "codex", "2026/11/20/rollout-2026-11-20T10-00-00-" + U2 + ".jsonl"
            ),
            U2,
        )
        self.assertEqual(S.session_of("factory", U3 + ".jsonl"), U3)
        self.assertEqual(
            S.session_of(
                "pi", "2026-11-20T10-00-00_" + U4 + "/ab12/run-0/session.jsonl"
            ),
            U4,
        )
        self.assertEqual(S.session_of("pi", "ab12/run-0/session.jsonl"), "ab12")
        self.assertEqual(S.session_of("claude", "notes.jsonl"), "notes")
        self.assertEqual(S.file_name("codex", "k.jsonl", 1), "codex/k.jsonl")
        self.assertEqual(S.file_name("codex", "k.jsonl", 3), "codex/k.jsonl@v3")

    def test_timestamps(self):
        self.assertEqual(S.parse_ts("1970-01-02T00:00:00.000Z"), 86400)
        self.assertEqual(
            S.parse_ts("2026-11-20T10:00:00Z"),
            S.parse_ts("2026-11-20T10:00:00.123+00:00"),
        )
        for bad in (None, 1700000000, "", "yesterday", "2026-13-40T99:00:00"):
            self.assertEqual(S.parse_ts(bad), 0, bad)


# ---- reading the store from an offset ----------------------------------------------


class EchoRuleTests(unittest.TestCase):
    def test_a_search_is_a_command_that_runs_one_not_one_that_names_it(self):
        runs = [
            "hov-search search osprey --limit 5",
            "~/.local/bin/hov-search --index-dir /p show codex/abc:12",
            "hov-search export sess-123 --format markdown",
            "~/.claude/scripts/session-search.py search osprey --limit 5",
            "python3 -I ~/.claude/scripts/session-search.py search x",
            "timeout 60s cass search 'x' --robot",
            "cd /tmp && session-search search x | head",
            "FOO=1 cass-rerank x",
            "echo $(session-search search x)",
            "echo `session-search search x`",
            "session-search.py --store /p search x",
            "cd x\nsession-search search y",
            "uv run session-search search y 2>&1 | tail",
            "~/.claude/scripts/session-search.py show codex/abc:12",
            "python3 ~/.claude/scripts/session-handoff.py pack --agent codex",
            "session-handoff list --all",
            "cass view /x/y.jsonl -n 4",
            "env -u X cass-vec search q",
            "if true; then cass search x; fi",
        ]
        names = [
            "hov-search status",
            "hov-search doctor --json",
            "grep -n search scripts/session-search.py",
            "sed -n 1,40p ~/.claude/scripts/session-search.py",
            "echo 'session-search search x'",
            'echo "a; session-search search x"',
            "session-search.py status",
            "session-search.py index --json",
            "# session-search search x",
            "cat session-search.py | head",
            "cass index --full",
            "rg -F 'cass search' docs",
            "git commit -m 'session-search search fix'",
            "echo 'session-handoff pack --agent codex'",
        ]
        self.assertEqual([c for c in runs if not S.runs_search(c)], [])
        self.assertEqual([c for c in names if S.runs_search(c)], [])
        self.assertEqual(S.call_command({"command": "cass search x"}), "cass search x")
        self.assertEqual(
            S.call_command('{"command": ["bash", "-lc", "session-search search q"]}'),
            "session-search search q",
        )
        self.assertEqual(S.call_command({"cmd": "cass search z"}), "cass search z")
        self.assertIsNone(S.call_command("*** Begin Patch"))

    def test_each_doc_names_its_call_and_the_call_it_answers(self):
        codex_call = {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "name": "shell",
                "arguments": json.dumps(
                    {"command": ["bash", "-lc", "session-search search q"]}
                ),
                "call_id": "c1",
            },
        }
        codex_output = {
            "type": "response_item",
            "payload": {"type": "function_call_output", "call_id": "c1", "output": "hits"},
        }
        pi_call = {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "looking"},
                    {
                        "type": "toolCall",
                        "id": "p1",
                        "name": "bash",
                        "arguments": {"command": "cass search x"},
                    },
                ],
            },
        }
        pi_result = {
            "type": "message",
            "message": {"role": "toolResult", "toolCallId": "p1", "content": "hits"},
        }
        factory_call = {
            "type": "message",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "f1",
                        "name": "Execute",
                        "input": {"command": "heron --check"},
                    }
                ],
            },
        }
        # An empty text block makes no doc, so the call is doc 0, as the parser numbers it.
        claude_call = said(
            [
                {"type": "text", "text": "  "},
                {
                    "type": "tool_use",
                    "id": "t9",
                    "name": "Bash",
                    "input": {"command": "cass search x"},
                },
            ],
            "assistant",
        )
        agy_call = {
            "type": "PLANNER_RESPONSE",
            "thinking": "check prior sessions",
            "content": "running search",
            "tool_calls": [
                {"name": "run_command", "args": {"CommandLine": "session-search.py search x"}},
                {"name": "read_file", "args": {"Path": "/tmp/a.txt"}},
            ],
        }
        agy_user = {
            "type": "USER_INPUT",
            "content": "<USER_REQUEST>\nFix the router\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\ntime\n</ADDITIONAL_METADATA>",
        }
        for agent, record, links in (
            ("codex", codex_call, [("tool_input", "c1", None, True)]),
            ("codex", codex_output, [("tool_output", None, "c1", False)]),
            (
                "pi",
                pi_call,
                [("assistant_text", None, None, False), ("tool_input", "p1", None, True)],
            ),
            ("pi", pi_result, [("tool_output", None, "p1", False)]),
            ("factory", factory_call, [("tool_input", "f1", None, False)]),
            ("claude", claude_call, [("tool_input", "t9", None, True)]),
            (
                "antigravity",
                agy_call,
                [
                    ("thinking", None, None, False),
                    ("assistant_text", None, None, False),
                    ("tool_input", None, None, True),
                    ("tool_input", None, None, False),
                ],
            ),
            ("antigravity", agy_user, [("user_prompt", None, None, False)]),
        ):
            self.assertEqual(S.doc_links(agent, record), links, (agent, record))
            self.assertEqual(
                len(S.doc_links(agent, record)), len(list(S.PARSERS[agent](record)))
            )


class OffsetTests(Case):
    def test_decoding_from_a_committed_offset_equals_the_archives_own_read(self):
        key = U1 + ".jsonl"
        parts = [
            lines("first", 400),
            lines("second", 30),
            lines("third", 900),
            b'{"unfinished',
        ]
        marks = [(0, 0)]
        for part in parts:
            self.add("proj/" + key, part)
            self.capture()
            marks.append(self.store_row("claude", key))
        whole = b"".join(parts)
        reader = A.Archive(self.store, [], readonly=True)
        try:
            stream = reader.listed("claude", key)[0][1]
            self.assertEqual(b"".join(reader.read(stream)), whole)
        finally:
            reader.close()
        path = self.store_path("claude", key)
        end = marks[-1][0]
        self.assertEqual(
            len(set(marks)), len(marks), "each capture pass must have added a frame"
        )
        for store_off, content_off in marks:
            got = b"".join(S.decode_from(A, path, store_off, end))
            self.assertEqual(got, whole[content_off:], f"from store byte {store_off:d}")
        for (store_off, content_off), (store_end, content_end) in itertools.pairwise(
            marks
        ):
            got = b"".join(S.decode_from(A, path, store_off, store_end))
            self.assertEqual(got, whole[content_off:content_end])

    def test_an_offset_that_is_not_a_frame_start_is_an_error_not_short_data(self):
        key = U1 + ".jsonl"
        self.put("proj/" + key, lines("only", 300))
        self.capture()
        path = self.store_path("claude", key)
        end = self.store_row("claude", key)[0]
        with self.assertRaises(A.StoreError):
            b"".join(S.decode_from(A, path, 7, end))
        with self.assertRaises(A.StoreError):
            b"".join(S.decode_from(A, path, 0, end - 5))
        with self.assertRaises(A.StoreError):
            b"".join(S.decode_from(A, path + ".gone", 0, end))
        self.assertEqual(b"".join(S.decode_from(A, path, end, end)), b"")


# ---- cursors, against the ledger -----------------------------------------------------


class RunTests(Case):
    def test_torn_line_keeps_complete_messages_at_their_physical_line(self):
        key = U1 + ".jsonl"
        file = claude_file(key)
        torn = b'{"text":"lost' + say("first").rstrip() + say("second", "assistant")
        self.put("proj/" + key, say("before") + torn[:-1])
        self.capture()
        self.run_index()
        self.assertEqual(self.ledger(), {file + ":1:0": "before"})
        self.add("proj/" + key, b"\n" + say("after"))
        self.capture()
        self.assertEqual(self.run_index()["bad_lines"], 1)
        self.assertEqual(
            self.ledger(),
            {
                file + ":1:0": "before",
                file + ":2:0": "first",
                file + ":2:1": "second",
                file + ":3:0": "after",
            },
        )
        self.assertEqual(self.cursor(file)[2:], (3, 4, b""))
        self.assertEqual(self.run_index()["docs"], 0)

    def test_torn_records_must_be_readable_by_both_parsers(self):
        key = U1 + ".jsonl"
        invalid = say([{"type": "text", "text": 1}])
        overflow = say("first").rstrip().replace(b"{", b'{"num":1e999,', 1)
        self.put(
            "proj/" + key,
            b"torn" + invalid + b"torn" + overflow + say("second") + say("after"),
        )
        self.capture()
        self.assertEqual(self.run_index()["bad_lines"], 2)
        file = claude_file(key)
        self.assertEqual(self.ledger(), {file + ":2:0": "second", file + ":3:0": "after"})
        # Private request bodies are never parsed for conversation history.
        self.assertFalse(S.line_records("claude", b'{"type":"api-request","body":"' + say("no")))

    def test_recovery_rejects_nested_unknown_dirty_and_over_budget_records(self):
        msg = say("not evidence").rstrip()
        bad = [
            b'{"body":   ' + msg,
            b"[ " + msg,
            b"[1, " + msg,
            b"tear" + msg + b"junk",
            b'tear{"type":"text","text":"x"}',
            b'{"' * 64 + msg,
            msg * 1025,
        ]
        self.put("proj/" + U1 + ".jsonl", b"\n".join(bad) + b"\n")
        self.capture()
        self.assertEqual(self.run_index()["bad_lines"], len(bad))
        self.assertEqual(self.ledger(), {})

    def test_first_run_indexes_every_whole_line_once_with_its_line_number(self):
        key = U1 + ".jsonl"
        data = (
            say("alpha one")
            + b'{"type":"api-request","body":"alpha hidden"}\n'
            + b"not json\n"
            + b"\n"
            + say("alpha two", "assistant")
            + b"[1, 2]\n"
            + say("   ")
            + say("alpha three")
        )
        self.put("proj/" + key, data)
        sub = self.put("proj/" + U1 + "/subagents/agent-x.jsonl", lines("sub", 3))
        rollout = "2026/11/20/rollout-2026-11-20T10-00-00-" + U2 + ".jsonl"
        codex = (
            json.dumps(
                {
                    "type": "response_item",
                    "timestamp": "2026-11-20T10:00:00.000Z",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": "codex asks",
                    },
                }
            ).encode()
            + b"\n"
        )
        self.put(rollout, codex, "codex")
        self.capture()
        summary = self.run_index()
        file = claude_file(key)
        self.assertEqual(
            self.ledger(),
            {
                file + ":1:0": "alpha one",
                file + ":5:0": "alpha two",
                file + ":8:0": "alpha three",
                **simple_docs(
                    claude_file(U1 + "/subagents/agent-x.jsonl"), Path(sub).read_bytes()
                ),
                "codex/" + rollout + ":1:0": "codex asks",
            },
        )
        self.assertEqual(
            (summary["indexed"], summary["new"], summary["docs"], summary["bad_lines"]),
            (3, 3, 7, 1),
        )
        self.assertEqual(self.calls(), [("build", 7)])
        self.assertEqual(self.cursor(file)[2:], (8, 3, b""))
        again = self.run_index()
        self.assertEqual(
            (again["waiting"], again["indexed"], again["backend_calls"]), (0, 0, 0)
        )
        self.assertEqual(self.calls(), [("build", 7)])

    def test_docs_carry_session_agent_role_kind_and_time(self):
        key = U1 + "/subagents/agent-x.jsonl"
        self.put(
            "proj/" + key,
            say("with fields", "assistant", ts="2026-03-04T05:06:07.000Z"),
        )
        self.capture()
        self.run_index()
        with open(
            os.path.join(self.index_dir, "backend", "ledger.jsonl"), encoding="utf-8"
        ) as fh:
            docs = [json.loads(line) for line in fh]
        self.assertEqual(
            docs,
            [
                {
                    "id": claude_file(key) + ":1:0",
                    "session": U1,
                    "file": claude_file(key),
                    "agent": "claude",
                    "role": "assistant",
                    "kind": "assistant_text",
                    "ts": S.parse_ts("2026-03-04T05:06:07"),
                    "text": "with fields",
                }
            ],
        )

    def test_growth_is_decoded_from_the_cursor_and_only_new_docs_reach_the_backend(
        self,
    ):
        key = U1 + ".jsonl"
        first, more = lines("first", 200), lines("more", 40)
        self.put("proj/" + key, first)
        self.capture()
        self.run_index()
        self.add("proj/" + key, more)
        self.capture()
        summary = self.run_index()
        self.assertEqual(summary["bytes_decoded"], len(more))
        self.assertEqual(
            (summary["grown"], summary["new"], summary["restarted"], summary["docs"]),
            (1, 0, 0, 40),
        )
        self.assertEqual(self.calls(), [("build", 200), ("update", 40)])
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), first + more))
        self.assertEqual(
            self.cursor(claude_file(key))[:4],
            (*self.store_row("claude", key), 240, 240),
        )

    def test_an_unfinished_last_line_waits_for_its_newline_across_runs(self):
        key = U1 + ".jsonl"
        whole = (
            say("the quick brown fox")
            + say("jumps over the lazy dog")
            + say("and rests")
        )
        cuts = [
            len(say("the quick brown fox")) + 20,
            len(whole) - 30,
            len(whole) - 1,
            len(whole),
        ]
        seen, start = [], 0
        for cut in cuts:
            self.add("proj/" + key, whole[start:cut])
            start = cut
            self.capture()
            self.run_index()
            seen.append(sorted(self.ledger().values()))
        self.assertEqual(
            seen,
            [
                ["the quick brown fox"],
                ["jumps over the lazy dog", "the quick brown fox"],
                ["jumps over the lazy dog", "the quick brown fox"],
                ["and rests", "jumps over the lazy dog", "the quick brown fox"],
            ],
        )
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), whole))
        self.assertEqual(self.cursor(claude_file(key))[2:], (3, 3, b""))

    def test_a_line_longer_than_a_decode_chunk_is_one_doc(self):
        key = U1 + ".jsonl"
        big = "x" * (2 * A.CHUNK + 4321)
        data = say("before") + say(big) + say("after")
        self.put("proj/" + key, data)
        self.capture()
        self.run_index()
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), data))
        self.assertEqual(len(self.ledger()[claude_file(key) + ":2:0"]), len(big))

    def test_only_a_newline_ends_a_line(self):
        # str.splitlines would also cut at these; the line numbers must be the transcript's.
        key = U1 + ".jsonl"
        odd = "left middle\u0085right end"
        record = {"type": "user", "message": {"role": "user", "content": odd}}
        data = json.dumps(record, ensure_ascii=False).encode() + b"\n" + say("next")
        self.put("proj/" + key, data)
        self.capture()
        self.run_index()
        self.assertEqual(
            self.ledger(),
            {claude_file(key) + ":1:0": odd, claude_file(key) + ":2:0": "next"},
        )

    def test_files_that_are_not_transcripts_are_not_indexed(self):
        self.put("proj/" + U1 + ".jsonl", say("a transcript"))
        self.put("proj/" + U1 + "/workflows/wf_1/journal.jsonl", say("journal text"))
        self.put("proj/" + U1 + "/tool-results/toolu_1.txt", b"tool result text\n")
        self.put("proj/" + U1 + "/subagents/agent-x.meta.json", b'{"agentType": "x"}\n')
        self.assertEqual(self.capture()["appended"], 4)
        summary = self.run_index()
        self.assertEqual(sorted(self.ledger().values()), ["a transcript"])
        self.assertEqual((summary["streams"], summary["indexed"]), (1, 1))

    def test_a_rewritten_transcript_is_indexed_as_its_own_version(self):
        key = U1 + ".jsonl"
        old = lines("old", 50)
        self.put("proj/" + key, old)
        self.capture()
        self.run_index()
        new = lines("new", 50)
        self.assertEqual(len(new), len(old))
        self.put("proj/" + key, new, mode="r+b")
        self.capture()
        self.assertIsNotNone(
            self.store_row("claude", key, 2),
            "the archive must have kept the rewrite as version 2",
        )
        summary = self.run_index()
        self.assertEqual((summary["new"], summary["restarted"]), (1, 0))
        self.assertEqual(
            self.ledger(),
            {
                **simple_docs(claude_file(key), old),
                **simple_docs(claude_file(key, 2), new),
            },
        )

    def test_a_store_file_the_archive_stored_again_is_indexed_again_from_zero(self):
        key = U1 + ".jsonl"
        other = U2 + ".jsonl"
        first, more = lines("first", 300), lines("more", 20)
        self.put("proj/" + key, first)
        self.put("proj/" + other, lines("other", 10))
        self.capture()
        self.run_index()
        self.add("proj/" + key, more)
        self.capture()
        self.run_index()
        before = self.cursor(claude_file(key))
        os.unlink(self.store_path("claude", key))
        archive = A.Archive(self.store, self.roots)
        try:
            archive.capture()  # reports the lost file and stores the transcript again
        finally:
            archive.close()
        after = self.store_row("claude", key)
        self.assertEqual(after[1], len(first + more))
        self.assertNotEqual(
            after[0],
            before[0],
            "one frame must differ in size from the two it replaces",
        )
        summary = self.run_index()
        self.assertEqual(
            (
                summary["restarted"],
                summary["removed"],
                summary["grown"],
                summary["new"],
                summary["shrank"],
            ),
            (1, 1, 0, 0, 0),
        )
        self.assertEqual(self.calls()[-2:], [("remove", 320), ("update", 320)])
        self.assertEqual(
            self.ledger(),
            {
                **simple_docs(claude_file(key), first + more),
                **simple_docs(claude_file(other), lines("other", 10)),
            },
        )

    def test_a_store_file_rewritten_under_the_cursor_is_caught_by_the_guard(self):
        # The archive's cursor is past the index's, so only the bytes before the index's cursor tell.
        key = U1 + ".jsonl"
        first, more, later = (
            lines("first", 300),
            lines("more", 20),
            lines("later", 2000),
        )
        self.put("proj/" + key, first)
        self.capture()
        self.add("proj/" + key, more)
        self.capture()
        self.run_index()
        before = self.cursor(claude_file(key))
        os.unlink(self.store_path("claude", key))
        archive = A.Archive(self.store, self.roots)
        try:
            archive.capture()
        finally:
            archive.close()
        self.add("proj/" + key, later)
        self.capture()
        after = self.store_row("claude", key)
        self.assertGreater(
            after[0],
            before[0],
            "this case needs the new store file to be longer than the old cursor",
        )
        self.assertGreater(after[1], before[1])
        summary = self.run_index()
        self.assertEqual(
            (summary["restarted"], summary["removed"], summary["shrank"]), (1, 1, 0)
        )
        self.assertEqual(
            self.ledger(), simple_docs(claude_file(key), first + more + later)
        )

    def test_a_kill_after_the_backend_call_never_leaves_a_doc_twice(self):
        key, other = U1 + ".jsonl", U2 + ".jsonl"
        first, more = lines("first", 60), lines("more", 15)
        self.put("proj/" + key, first)
        self.put("proj/" + other, lines("other", 5))
        self.capture()
        self.run_index()
        self.add("proj/" + key, more)
        self.put("proj/" + U3 + ".jsonl", lines("third", 7))
        self.capture()

        def kill():
            raise Crash()

        with self.assertRaises(Crash):
            self.run_index(seams={"after_backend": kill})
        self.assertTrue(os.path.exists(os.path.join(self.index_dir, "pending.json")))
        self.assertEqual(
            len(self.ledger()),
            60 + 5 + 15 + 7,
            "the killed run's docs are in the backend",
        )
        self.assertEqual(
            self.cursor(claude_file(key))[3], 60, "and its cursors are not committed"
        )
        summary = self.run_index()
        self.assertEqual((summary["recovered"], summary["shrank"]), (2, 0))
        self.assertFalse(os.path.exists(os.path.join(self.index_dir, "pending.json")))
        want = {
            **simple_docs(claude_file(key), first + more),
            **simple_docs(claude_file(other), lines("other", 5)),
            **simple_docs(claude_file(U3 + ".jsonl"), lines("third", 7)),
        }
        self.assertEqual(self.ledger(), want)
        self.assertEqual(
            self.calls()[-2:], [("remove", 60 + 15 + 7), ("update", 60 + 15 + 7)]
        )
        self.assertEqual(self.run_index()["waiting"], 0)

    def test_a_kill_during_the_call_that_created_the_index_starts_it_over(self):
        key = U1 + ".jsonl"
        data = lines("first", 40)
        self.put("proj/" + key, data)
        self.capture()

        def kill():
            raise Crash()

        with self.assertRaises(Crash):
            self.run_index(seams={"after_backend": kill})
        with open(os.path.join(self.index_dir, "pending.json"), encoding="utf-8") as fh:
            self.assertEqual(
                json.load(fh), {"files": [claude_file(key)], "created": True}
            )
        # What a kill mid-build can leave: a file the backend cannot open.
        Path(self.index_dir, "backend", "ledger.jsonl").write_bytes(
            b"\x00 not an index"
        )
        summary = self.run_index()
        self.assertEqual(
            (summary["recovered"], summary["new"], summary["shrank"]), (1, 1, 0)
        )
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), data))
        self.assertEqual(self.calls(), [("build", 40), ("build", 40)])

    def test_a_backend_that_fails_half_way_is_undone_by_the_next_run(self):
        key = U1 + ".jsonl"
        first, more = lines("first", 30), lines("more", 30)
        self.put("proj/" + key, first)
        self.capture()
        self.assertEqual(self.cli("index")[0], 0)
        self.add("proj/" + key, more)
        self.capture()
        Path(self.index_dir, "fail-next").write_text("")
        code, _out, err = self.cli("index")
        self.assertEqual(code, 1)
        self.assertIn("backend update exited 1", err)
        self.assertEqual(
            len(self.ledger()), 45, "half of the failed batch is in the backend"
        )
        code, out, _err = self.cli("index", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["recovered"], 1)
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), first + more))

    def test_an_index_the_backend_no_longer_reads_is_emptied_and_built_again(self):
        key, other = U1 + ".jsonl", U2 + ".jsonl"
        first, second = lines("first", 30), lines("second", 8)
        self.put("proj/" + key, first)
        self.put("proj/" + other, second)
        self.capture()
        self.assertEqual(self.run_index()["rebuilt"], 0)
        Path(self.index_dir, "backend", "old-format").write_text("")
        summary = self.run_index()
        self.assertEqual(
            (summary["rebuilt"], summary["new"], summary["docs"]), (1, 2, 38)
        )
        self.assertEqual(
            self.ledger(),
            {
                **simple_docs(claude_file(key), first),
                **simple_docs(claude_file(other), second),
            },
        )
        # The ledger refuses a build into a folder that is not empty and a doc id it already holds.
        self.assertEqual(self.calls(), [("build", 38), ("build", 38)])
        again = self.run_index()
        self.assertEqual((again["rebuilt"], again["waiting"]), (0, 0))

    def test_a_kill_before_a_stale_index_is_emptied_leaves_it_stale_for_the_next_run(
        self,
    ):
        key = U1 + ".jsonl"
        data = lines("first", 25)
        self.put("proj/" + key, data)
        self.capture()
        self.run_index()
        Path(self.index_dir, "backend", "old-format").write_text("")
        with (
            mock.patch.object(S.Index, "reset_backend", side_effect=Crash()),
            self.assertRaises(Crash),
        ):
            self.run_index()
        self.assertIsNone(
            self.cursor(claude_file(key)), "the cursors go before the folder"
        )
        self.assertEqual(len(self.ledger()), 25, "and the old index is still there")
        summary = self.run_index()
        self.assertEqual((summary["rebuilt"], summary["new"]), (1, 1))
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), data))

    def test_a_kill_right_after_a_stale_index_is_emptied_never_leaves_cursors_over_nothing(
        self,
    ):
        key = U1 + ".jsonl"
        data = lines("first", 25)
        self.put("proj/" + key, data)
        self.capture()
        self.run_index()
        Path(self.index_dir, "backend", "old-format").write_text("")
        emptied = S.Index.reset_backend

        def emptied_then_killed(index):
            emptied(index)
            raise Crash()

        with (
            mock.patch.object(S.Index, "reset_backend", emptied_then_killed),
            self.assertRaises(Crash),
        ):
            self.run_index()
        self.assertEqual(self.ledger(), {})
        summary = self.run_index()
        self.assertEqual((summary["new"], summary["docs"]), (1, 25))
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), data))

    def test_a_half_applied_batch_on_a_stale_index_goes_with_it(self):
        key = U1 + ".jsonl"
        first, more = lines("first", 20), lines("more", 6)
        self.put("proj/" + key, first)
        self.capture()
        self.run_index()
        self.add("proj/" + key, more)
        self.capture()

        def kill():
            raise Crash()

        with self.assertRaises(Crash):
            self.run_index(seams={"after_backend": kill})
        self.assertTrue(os.path.exists(os.path.join(self.index_dir, "pending.json")))
        Path(self.index_dir, "backend", "old-format").write_text("")
        summary = self.run_index()
        self.assertEqual(
            (summary["rebuilt"], summary["recovered"], summary["new"]), (1, 0, 1)
        )
        self.assertFalse(os.path.exists(os.path.join(self.index_dir, "pending.json")))
        self.assertEqual(self.ledger(), simple_docs(claude_file(key), first + more))

    def test_a_backend_with_no_check_command_is_never_taken_for_stale(self):
        key = U1 + ".jsonl"
        self.put("proj/" + key, lines("first", 5))
        self.capture()
        self.run_index()
        folder = os.path.join(self.index_dir, "backend")
        assert self.backend is not None
        asked = subprocess.run(
            [sys.executable, "-I", self.backend, "check", folder],
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(
            (asked.returncode, asked.stderr.decode().strip()), (1, "unknown command")
        )
        self.add("proj/" + key, lines("more", 3))
        self.capture()
        summary = self.run_index()
        self.assertEqual((summary["rebuilt"], summary["grown"]), (0, 1))
        self.assertEqual(self.calls(), [("build", 5), ("update", 3)])

    def test_a_stream_that_does_not_decode_is_left_and_the_rest_is_indexed(self):
        bad, good = U1 + ".jsonl", U2 + ".jsonl"
        first, more = lines("first", 50), lines("more", 50)
        self.put("proj/" + bad, first)
        self.put("proj/" + good, lines("good", 5))
        self.capture()
        self.run_index()
        before = self.cursor(claude_file(bad))
        self.add("proj/" + bad, more)
        self.add("proj/" + good, lines("good-more", 5))
        self.capture()
        path = self.store_path("claude", bad)
        size = os.path.getsize(path)
        with open(path, "r+b") as fh:
            fh.seek(before[0] + 6)
            fh.write(b"\xff" * (size - before[0] - 6))
        summary = self.run_index()
        self.assertEqual(
            (summary["store_errors"], summary["indexed"], summary["grown"]), (1, 1, 1)
        )
        self.assertEqual(self.cursor(claude_file(bad)), before)
        self.assertEqual(
            self.ledger(),
            {
                **simple_docs(claude_file(bad), first),
                **simple_docs(
                    claude_file(good), lines("good", 5) + lines("good-more", 5)
                ),
            },
        )
        self.assertEqual(
            self.cli("index")[0], 1, "a stream that cannot be read must fail the run"
        )
        os.unlink(path)
        archive = A.Archive(self.store, self.roots)
        try:
            archive.capture()
        finally:
            archive.close()
        code, out, _err = self.cli("index", "--json")
        self.assertEqual((code, json.loads(out)["store_errors"]), (0, 0))
        self.assertEqual(
            self.ledger(),
            {
                **simple_docs(claude_file(bad), first + more),
                **simple_docs(
                    claude_file(good), lines("good", 5) + lines("good-more", 5)
                ),
            },
        )

    def test_a_capture_pass_during_a_run_is_picked_up_by_the_next_run(self):
        key = U1 + ".jsonl"
        first, during, later = (
            lines("first", 80),
            lines("during", 20),
            lines("later", 10),
        )
        others = {}
        for uuid in (U2, U3):
            self.put(f"proj/{uuid}.jsonl", lines(uuid[:4], 3))
            others.update(simple_docs(claude_file(uuid + ".jsonl"), lines(uuid[:4], 3)))
        self.capture()
        self.put(
            "proj/" + key, first
        )  # captured last, so the run (newest first) decodes it first
        self.capture()
        state = os.path.join(self.store, "state.sqlite3")
        checked: list[int] = []

        def capture_now():
            if checked:
                return
            self.add("proj/" + key, during)
            self.capture()
            # The run must hold no read on the archive's state while it decodes: a read left open
            # keeps the capture pass from ever emptying its write-ahead log. The control shows
            # this probe does see a held read.
            con = sqlite3.connect(state)
            try:
                checked.append(
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
                )
                held = sqlite3.connect(state)
                reading = held.execute("SELECT id FROM streams")
                reading.fetchone()  # two rows are still to come, so this read stays open
                con.execute("UPDATE streams SET version=version")
                con.commit()
                checked.append(
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
                )
                reading.close()
                held.close()
            finally:
                con.close()

        summary = self.run_index(seams={"before_decode": capture_now})
        self.assertEqual(
            checked,
            [0, 1],
            "first: the run blocks no checkpoint; second: a held read does",
        )
        self.assertEqual((summary["docs"], summary["left_for_next_run"]), (86, 0))
        self.assertEqual(
            self.ledger(), {**simple_docs(claude_file(key), first), **others}
        )
        self.add("proj/" + key, later)
        self.capture()
        summary = self.run_index()
        self.assertEqual((summary["grown"], summary["docs"]), (1, 30))
        self.assertEqual(
            self.ledger(),
            {**simple_docs(claude_file(key), first + during + later), **others},
        )

    def test_a_stream_the_archive_cut_back_during_a_run_is_left_for_the_next_run(self):
        key = U1 + ".jsonl"
        data = lines("first", 500)
        self.put("proj/" + key, data)
        self.capture()
        state = os.path.join(self.store, "state.sqlite3")

        def cut_back():
            con = sqlite3.connect(state)
            con.execute(
                "UPDATE streams SET store_bytes=0, content_bytes=0 WHERE key=?", (key,)
            )
            con.commit()
            con.close()

        summary = self.run_index(seams={"after_decode": cut_back})
        self.assertEqual(
            (summary["left_for_next_run"], summary["indexed"], summary["docs"]),
            (1, 0, 0),
        )
        self.assertEqual(self.ledger(), {})
        self.assertIsNone(self.cursor(claude_file(key)))

    def test_a_run_stops_taking_streams_at_its_byte_budget_and_the_next_runs_finish(
        self,
    ):
        want = {}
        for number, uuid in enumerate((U1, U2, U3)):
            data = lines(f"s{number:d}", 20)
            self.put(f"proj/{uuid}.jsonl", data)
            want.update(simple_docs(claude_file(uuid + ".jsonl"), data))
        self.capture()
        seen = []
        for _ in range(4):
            summary = self.run_index(max_bytes=1)
            seen.append(
                (
                    summary["waiting"],
                    summary["indexed"],
                    summary["deferred"],
                    summary["shrank"],
                )
            )
        self.assertEqual(seen, [(3, 1, 2, 0), (2, 1, 1, 0), (1, 1, 0, 0), (0, 0, 0, 0)])
        self.assertEqual(self.ledger(), want)
        self.assertEqual(self.calls(), [("build", 20), ("update", 20), ("update", 20)])

    def test_a_run_short_of_budget_takes_the_newest_capture_first(self):
        # A first build or a rebuild takes hours; the stream row created last goes first.
        for number, uuid in enumerate((U1, U2, U3)):
            self.put(f"proj/{uuid}.jsonl", lines(f"s{number:d}", 20))
            self.capture()
        summary = self.run_index(max_bytes=1)
        self.assertEqual((summary["indexed"], summary["deferred"]), (1, 2))
        self.assertIsNotNone(self.cursor(claude_file(U3 + ".jsonl")))
        self.assertIsNone(self.cursor(claude_file(U1 + ".jsonl")))
        self.assertIsNone(self.cursor(claude_file(U2 + ".jsonl")))

    def test_a_small_batch_size_means_several_backend_calls_and_the_same_index(self):
        want = {}
        for number, uuid in enumerate((U1, U2, U3, U4)):
            data = lines(f"s{number:d}", 25)
            self.put(f"proj/{uuid}.jsonl", data)
            want.update(simple_docs(claude_file(uuid + ".jsonl"), data))
        self.capture()
        summary = self.run_index(batch_bytes=1)
        self.assertEqual(summary["backend_calls"], 4)
        self.assertEqual(self.calls(), [("build", 25)] + [("update", 25)] * 3)
        self.assertEqual(self.ledger(), want)

    def test_below_the_free_space_floor_nothing_is_indexed_and_the_run_fails(self):
        self.put("proj/" + U1 + ".jsonl", lines("first", 5))
        self.capture()
        summary = self.run_index(min_free=1 << 62)
        self.assertEqual(
            (summary["low_disk"], summary["indexed"], summary["deferred"]), (1, 0, 1)
        )
        self.assertEqual(self.cli("index", "--min-free-bytes", str(1 << 62))[0], 1)
        self.assertEqual(self.ledger(), {})

    def test_a_run_that_leaves_the_index_holding_less_than_it_found_fails(self):
        key, other = U1 + ".jsonl", U2 + ".jsonl"
        self.put("proj/" + key, lines("first", 5))
        self.put("proj/" + other, lines("second", 5))
        self.capture()
        self.assertEqual(self.run_index()["shrank"], 0)
        self.add("proj/" + key, lines("more", 3))
        self.capture()

        def lose_a_cursor():  # a fault that drops another stream from the index while this batch goes in
            con = sqlite3.connect(os.path.join(self.index_dir, "driver.sqlite3"))
            try:
                con.execute("DELETE FROM streams WHERE file=?", (claude_file(other),))
                con.commit()
            finally:
                con.close()

        summary = self.run_index(seams={"after_backend": lose_a_cursor})
        self.assertEqual(
            (summary["grown"], summary["store_errors"], summary["shrank"]), (1, 0, 1)
        )

    def test_cursors_over_an_emptied_backend_fail_every_run_until_the_index_is_deleted(
        self,
    ):
        self.put("proj/" + U1 + ".jsonl", lines("first", 5))
        self.capture()
        code, out, _err = self.cli("index")
        self.assertEqual(code, 0)
        self.assertIn("shrank=0", out)
        os.unlink(os.path.join(self.index_dir, "backend", "ledger.jsonl"))
        code, out, err = self.cli("index")
        self.assertEqual(
            code, 1
        )  # nothing failed to decode, yet searches would find nothing
        self.assertIn("shrank=1", out)
        self.assertIn("is empty, so searches find nothing", err)
        shutil.rmtree(self.index_dir)
        code, out, _err = self.cli("index")
        self.assertEqual(code, 0)
        self.assertIn("new=1", out)
        self.assertIn("shrank=0", out)

    def test_emptying_a_stale_index_and_undoing_a_half_applied_batch_are_not_counted_as_shrinking(
        self,
    ):
        self.put("proj/" + U1 + ".jsonl", lines("first", 30))
        self.put("proj/" + U2 + ".jsonl", lines("second", 8))
        self.capture()
        self.run_index()
        Path(self.index_dir, "backend", "old-format").write_text("")
        summary = self.run_index(
            max_bytes=1
        )  # empties the index, then stops after one stream
        self.assertEqual(
            (
                summary["rebuilt"],
                summary["new"],
                summary["deferred"],
                summary["shrank"],
            ),
            (1, 1, 1, 0),
        )

    def check_script(self, body):
        path = os.path.join(self.tmp, f"check-{len(os.listdir(self.tmp)):d}.sh")
        Path(path).write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        os.chmod(path, 0o700)
        return path

    def test_a_busy_host_holds_the_run_back_and_a_later_run_takes_the_rest(self):
        for number, uuid in enumerate((U1, U2)):
            self.put(f"proj/{uuid}.jsonl", lines(f"s{number:d}", 5))
        self.capture()
        busy = self.check_script("echo player is behind; exit 1")
        summary = self.run_index(busy_check=[busy])
        self.assertEqual(
            (
                summary["busy"],
                summary["indexed"],
                summary["deferred"],
                summary["shrank"],
            ),
            (1, 0, 2, 0),
        )
        self.assertEqual(self.ledger(), {})
        code, out, err = self.cli("index", "--busy-check", busy)
        self.assertEqual(code, 0)  # waiting on a busy host is not a failure that pages
        self.assertIn("busy=1", out)
        self.assertIn("player is behind", err)
        summary = self.run_index(busy_check=[self.check_script("exit 0")])
        self.assertEqual(
            (summary["busy"], summary["indexed"], summary["deferred"]), (0, 2, 0)
        )

    def test_a_busy_check_that_cannot_answer_counts_as_busy(self):
        self.put("proj/" + U1 + ".jsonl", lines("first", 5))
        self.capture()
        missing = os.path.join(self.tmp, "no-such-check")
        self.assertEqual(self.run_index(busy_check=[missing])["busy"], 1)
        started = time.monotonic()
        with mock.patch.object(
            S, "BUSY_TIMEOUT", 0.2
        ):  # its child holds the pipes open for 30 s
            self.assertEqual(
                self.run_index(busy_check=[self.check_script("sleep 30; exit 0")])[
                    "busy"
                ],
                1,
            )
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(self.ledger(), {})

    def test_the_busy_check_is_asked_again_as_the_run_goes_on_and_never_when_nothing_waits(
        self,
    ):
        for number, uuid in enumerate((U1, U2, U3)):
            self.put(f"proj/{uuid}.jsonl", lines(f"s{number:d}", 5))
        self.capture()
        asks = os.path.join(self.tmp, "asks")
        # Quiet for the first two asks, busy from the third: with no spacing, one ask per stream.
        check = self.check_script(
            f'echo x >> "{asks}"; [ "$(wc -l < "{asks}")" -le 2 ]'
        )
        with mock.patch.object(S, "BUSY_EVERY", 0):
            summary = self.run_index(busy_check=[check])
        self.assertEqual(
            (
                summary["indexed"],
                summary["deferred"],
                summary["busy"],
                summary["shrank"],
            ),
            (2, 1, 1, 0),
        )
        self.assertEqual(Path(asks).read_text().count("x"), 3)
        Path(asks).unlink()
        summary = self.run_index(
            busy_check=[check], max_bytes=0
        )  # spaced 30 s: asked once, before the first stream
        self.assertEqual((summary["indexed"], summary["busy"]), (1, 0))
        self.assertEqual(Path(asks).read_text().count("x"), 1)
        self.assertEqual(self.run_index(busy_check=[check])["waiting"], 0)
        self.assertEqual(
            Path(asks).read_text().count("x"), 1
        )  # nothing waited, so nothing was asked

    def test_a_missing_session_index_waits_for_disk_and_busy_guards_without_new_streams(
        self,
    ):
        self.put("proj/" + U1 + ".jsonl", lines("first", 5))
        self.capture()
        self.assertEqual(self.run_index()["indexed"], 1)
        driver = os.path.join(self.index_dir, "driver.sqlite3")
        with contextlib.closing(sqlite3.connect(driver, isolation_level=None)) as con:
            con.execute("DROP INDEX streams_session")

            def has_session_index():
                return bool(
                    con.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='streams_session'"
                    ).fetchone()
                )

            blocked = self.check_script("echo host busy; exit 1")
            summary = self.run_index(min_free=1 << 62)
            self.assertEqual((summary["waiting"], summary["low_disk"]), (0, 1))
            self.assertFalse(has_session_index())
            summary = self.run_index(busy_check=[blocked])
            self.assertEqual((summary["waiting"], summary["busy"]), (0, 1))
            self.assertFalse(has_session_index())

            self.assertEqual(
                self.run_index(busy_check=[self.check_script("exit 0")])["waiting"], 0
            )
            self.assertTrue(has_session_index())
            self.assertEqual(self.run_index(busy_check=[blocked])["busy"], 0)

    def test_a_session_index_build_rechecks_disk_before_the_next_stream(self):
        self.put("proj/" + U1 + ".jsonl", lines("first", 5))
        self.capture()
        self.run_index()
        self.put("proj/" + U2 + ".jsonl", lines("second", 5))
        self.capture()
        driver = os.path.join(self.index_dir, "driver.sqlite3")
        with contextlib.closing(sqlite3.connect(driver, isolation_level=None)) as con:
            con.execute("DROP INDEX streams_session")
            checks = []

            def low_disk():
                checks.append(
                    bool(
                        con.execute(
                            "SELECT 1 FROM sqlite_schema WHERE name='streams_session'"
                        ).fetchone()
                    )
                )
                return checks[-1]

            summary = self.run_index(seams={"low_disk": low_disk})
            self.assertIs(checks[0], False)
            self.assertIn(True, checks[1:])
            self.assertEqual(
                (summary["low_disk"], summary["indexed"], summary["deferred"]),
                (1, 0, 1),
            )

    def test_a_second_run_at_the_same_time_does_nothing(self):
        self.put("proj/" + U1 + ".jsonl", lines("first", 5))
        self.capture()
        os.makedirs(self.index_dir)
        held = os.open(
            os.path.join(self.index_dir, "lock"), os.O_WRONLY | os.O_CREAT, 0o600
        )
        try:
            fcntl.flock(held, fcntl.LOCK_EX)
            code, _out, err = self.cli("index")
        finally:
            os.close(held)
        self.assertEqual(code, 0)
        self.assertIn("another index run holds the lock", err)
        self.assertEqual(self.ledger(), {})

    def test_without_zstd_the_tool_says_so(self):
        with mock.patch.object(A, "ZSTD", None):
            code, _out, err = self.cli("index")
        self.assertEqual(code, 3)
        self.assertIn("zstd is not on PATH", err)

    def test_a_store_file_cut_from_outside_fails_the_run_that_reindexes_it(self):
        key = U1 + ".jsonl"
        self.put("proj/" + key, lines("gannet", 200))
        self.capture()
        self.assertEqual(self.cli("index")[0], 0)
        self.put("proj/" + key, lines("gannet", 50))
        os.unlink(self.store_path("claude", key))
        archive = A.Archive(self.store, self.roots)
        try:
            self.assertEqual(
                archive.capture()["store_errors"], 1
            )  # the archive pass pages for the cut file
        finally:
            archive.close()
        code, out, err = self.cli("index", "--json")
        summary = json.loads(out)
        self.assertEqual(
            (code, summary["restarted"], summary["shrank"]), (1, 1, 1), err
        )
        self.assertIn("docs after the run", err)

    def test_a_root_followed_by_hand_is_read_as_its_agents_transcripts(self):
        folder = os.path.join(self.tmp, "pi-runtime")
        os.makedirs(os.path.join(folder, "runs", "topic"))
        self.sources["pi-runtime"] = folder
        self.roots.append(A.Root("pi-runtime", folder, 0))
        key = "runs/topic/2026-03-29T10-00-00_" + U4 + ".jsonl"
        records = [
            {
                "type": "session",
                "version": 3,
                "id": "p",
                "timestamp": "2026-03-29T10:00:00.000Z",
                "cwd": "/work/fox",
            },
            {
                "type": "message",
                "id": "a",
                "parentId": None,
                "timestamp": "2026-03-29T10:00:01.000Z",
                "message": {
                    "role": "toolResult",
                    "content": [{"type": "text", "text": "the bittern report"}],
                },
            },
        ]
        self.put(
            key, b"".join(json.dumps(r).encode() + b"\n" for r in records), "pi-runtime"
        )
        plain = {
            "type": "message",
            "id": "b",
            "parentId": None,
            "timestamp": "2026-06-11T09:00:01.000Z",
            "message": {
                "role": "user",
                "content": [
                    {"type": "text", "text": "an ordinary pi line about a bittern"}
                ],
            },
        }
        self.put(
            "enc-cwd/ab12cd/run-0/session.jsonl",
            json.dumps(plain).encode() + b"\n",
            "pi",
        )
        self.capture()
        self.assertEqual(self.cli("index")[0], 0)
        self.assertEqual(
            self.ledger(),
            {
                f"pi-runtime/{key}:2:0": "the bittern report",
                "pi/ab12cd/run-0/session.jsonl:1:0": "an ordinary pi line about a bittern",
            },
        )
        self.assertEqual(
            self.streams(),
            {("pi-runtime", U4, "/work/fox"), ("pi", "ab12cd", None)},
        )


class AntigravityTests(Case):
    def test_antigravity_transcripts_are_indexed_with_their_title_and_time(self):
        sid = "11111111-2222-3333-4444-555555555555"
        key = f"{sid}/.system_generated/logs/transcript_full.jsonl"
        recs = [
            {
                "type": "USER_INPUT",
                "created_at": "2026-12-09T07:06:17Z",
                "content": (
                    "<USER_REQUEST>\nUnify antigravity zebraforge hooks cleanly\n</USER_REQUEST>\n"
                    "<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>"
                ),
            },
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-12-09T07:06:20Z",
                "thinking": "Inspect zebraforge hook schema first",
                "content": "Checking zebraforge layout now.",
                "tool_calls": [
                    {"name": "run_command", "args": {"CommandLine": "session-search.py search zebraforge"}}
                ],
            },
            {
                "type": "GENERIC",
                "created_at": "2026-12-09T07:06:25Z",
                "content": "Command exited with code 0\nzebraforge verified",
            },
            {
                "type": "CHECKPOINT",
                "created_at": "2026-12-09T07:07:00Z",
                "content": "Compaction summary: verified quartzbeacon checkpoint state.",
            },
        ]
        self.put(key, b"".join((json.dumps(r) + "\n").encode() for r in recs), agent="antigravity")
        # Truncated twin must not be archived or indexed.
        self.put(
            f"{sid}/.system_generated/logs/transcript.jsonl",
            (json.dumps({"type": "USER_INPUT", "created_at": "2026-12-09T07:06:17Z", "content": "zebraforge truncated"}) + "\n").encode(),
            agent="antigravity",
        )
        self.capture()
        self.assertEqual(self.cli("index")[0], 0)
        file = S.file_name("antigravity", key, 1)
        self.assertEqual(self.streams(), {("antigravity", sid, None)})
        docs = self.ledger_docs()
        # The truncated twin is not here, and the compaction summary counts as something the assistant said.
        self.assertEqual({doc["file"] for doc in docs.values()}, {file})
        self.assertEqual(docs[f"{file}:4:0"]["kind"], "assistant_text")
        self.assertIn("quartzbeacon", docs[f"{file}:4:0"]["text"])
        self.assertEqual(docs[f"{file}:1:0"]["ts"], 1796799977)  # 2026-12-09T07:06:17Z
        db = sqlite3.connect(os.path.join(self.index_dir, "driver.sqlite3"))
        try:
            title = S.CARDS.Store(db).row(file)
            echoes = db.execute("SELECT DISTINCT line FROM echo_blocks").fetchall()
        finally:
            db.close()
        # The card unwraps <USER_REQUEST>, and the transcript's own search is marked as an echo.
        self.assertIn("Unify antigravity zebraforge hooks cleanly", title[0])
        self.assertEqual(echoes, [(2,)])

    AGY_SID = "11111111-2222-3333-4444-555555555555"

    def agy_fixture(self, uris=None, db_bytes=None):
        """An indexed-able agy transcript plus (optionally) a summaries DB with one row for it."""
        key = f"{self.AGY_SID}/.system_generated/logs/transcript_full.jsonl"
        rec = {"type": "USER_INPUT", "created_at": "2026-12-09T07:06:17Z", "content": "<USER_REQUEST>\nfind the wombatquill plan\n</USER_REQUEST>"}
        self.put(key, (json.dumps(rec) + "\n").encode(), agent="antigravity")
        self.capture()
        db = os.path.join(self.tmp, "summaries.db")
        if os.path.exists(db):
            os.remove(db)
        if db_bytes is not None:
            Path(db).write_bytes(db_bytes)
        elif uris is not None:
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE conversation_summaries (conversation_id text PRIMARY KEY, workspace_uris text NOT NULL)")
            con.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (self.AGY_SID, json.dumps(uris)))
            con.commit()
            con.close()
        env = mock.patch.dict(os.environ, {"SESSION_SEARCH_AGY_DB": db})
        env.start()
        self.addCleanup(env.stop)
        S.agy_workspace.__globals__["_agy_workspace"].cache_clear()
        return db

    def test_antigravity_workspace_comes_from_the_summaries_db(self):
        for uris, folder in (
            (["file:///x/hov-stack", "file:///x/other"], "/x/hov-stack"),
            (["file:///x/my%20proj"], "/x/my proj"),
        ):
            with self.subTest(uris=uris):
                self.agy_fixture(uris=uris)
                self.assertEqual(S.agy_workspace(self.AGY_SID), folder)
        self.assertEqual(self.cli("index")[0], 0)
        self.assertEqual(self.streams(), {("antigravity", self.AGY_SID, "/x/my proj")})

    def test_antigravity_workspace_stays_null_without_a_row_or_a_readable_db(self):
        self.agy_fixture(db_bytes=b"this is not a sqlite database" * 50)
        self.assertIsNone(S.agy_workspace(self.AGY_SID))
        self.agy_fixture(uris=None)  # no database at all
        self.assertEqual(self.cli("index")[0], 0)
        self.assertEqual(self.streams(), {("antigravity", self.AGY_SID, None)})

    def test_antigravity_workspace_ignores_empty_and_non_file_uris(self):
        for uris in ([], ["https://example.com/x"], [""], "nope"):
            with self.subTest(uris=uris):
                self.agy_fixture(uris=uris)
                self.assertIsNone(S.agy_workspace(self.AGY_SID))

    def test_antigravity_streams_indexed_before_the_db_knew_them_are_backfilled(self):
        db = self.agy_fixture(uris=None)
        self.assertEqual(self.cli("index")[0], 0)
        self.assertEqual(self.streams(), {("antigravity", self.AGY_SID, None)})
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE conversation_summaries (conversation_id text PRIMARY KEY, workspace_uris text NOT NULL)")
        con.execute("INSERT INTO conversation_summaries VALUES (?, ?)", (self.AGY_SID, '["file:///x/hov-stack"]'))
        con.commit()
        con.close()
        S.agy_workspace.__globals__["_agy_workspace"].cache_clear()
        self.assertEqual(self.cli("index")[0], 0)  # nothing new to index: the backfill alone fills it
        filled = {("antigravity", self.AGY_SID, "/x/hov-stack")}
        self.assertEqual(self.streams(), filled)
        self.assertEqual(self.cli("index")[0], 0)  # idempotent
        self.assertEqual(self.streams(), filled)


# ---- the shipped backend ---------------------------------------------------------------


# ---- search, show and status, end to end on the shipped backend ---------------------------


KEY_HEADER ="-----BEGIN OPENSSH " + "PRIV" + "ATE KEY-----"
KEY_FOOTER = "-----END OPENSSH " + "PRIV" + "ATE KEY-----"


def fake_secrets():
    """One credential of each family, assembled here so no literal one sits in the repo."""
    return {
        "github": "gh" + "p_" + "Q7f" * 12,
        "github_pat": "github" + "_pat_" + "11ABCDEFG0" + "x" * 30,
        "openai": "s" + "k-proj-" + "Zr4" * 10,
        "anthropic": "s" + "k-ant-api03-" + "Yw9" * 10,
        "aws_id": "AK" + "IA" + "QWERTYUIOPASDFGH",
        "aws_sts": "AS" + "IA" + "ZXCVBNMLKJHGFDSA",
        "slack": "xo" + "xb-" + "1234567890-abcdefghij",
        "stripe": "s" + "k_live_" + "Pq8" * 8,
        "google": "AI" + "za" + "Sy" + "Mn3" * 11,
        "gitlab": "gl" + "pat-" + "Hk2" * 7,
        "jwt": "ey"
        + "JhbGciOiJIUzI1NiJ9."
        + "eyJzdWIiOiIxMjM0In0."
        + "c2lnbmF0dXJlX3ZhbHVl",
        "resend": "re" + "_A1b2C3d4_" + "Zq7" * 8,
        "google_oauth": "GOC" + "SPX-" + "a_B-9" * 6,
        "tailscale": "ts" + "key-auth-k1A2-" + "Rt4" * 8,
        "supabase_secret": "sb_" + "secret_" + "Zq7-_x" * 5,
        "discord_bot": "M" + "Tk5" * 8 + "." + "Gx_1a2" + "." + "Vb8" * 10,
        **{
            start: start + "Zq7" * 8
            for start in (
                "xai-", "gsk_", "hf_", "npm_", "sbp_", "phx_", "whsec_", "r8_", "fc-", "vcp_"
            )
        },
    }


BEARER = "Tk5" * 8
DB_PASSWORD = "Pw7" * 4
WEBHOOK_TOKEN = "Wh6" * 22
PEM_BODY = (
    "b3BlbnNz" + "aC1rZXktdjE"
) * 20  # a fake key block body, assembled at test time


def credential_texts():
    """(text, the credential it holds) in the shapes transcripts carry them."""
    out = []
    for value in fake_secrets().values():
        out += [
            (f"use {value} here", value),
            (f'API_KEY="{value}"', value),
            (
                json.dumps(
                    {"command": f'curl -H "X-Key: {value}" https://api.example.test'}
                ),
                value,
            ),
        ]
    block = f"{KEY_HEADER}\n{PEM_BODY}\n{KEY_FOOTER}"
    github = fake_secrets()["github"]
    out += [
        ("Authorization: Bearer " + BEARER, BEARER),
        (
            json.dumps(
                {
                    "command": f'curl -H "Authorization: Bearer {BEARER}" https://api.example.test'
                }
            ),
            BEARER,
        ),
        (f'export DB_PASSWORD="{DB_PASSWORD}"', DB_PASSWORD),
        (
            json.dumps({"command": f'export DB_PASSWORD="{DB_PASSWORD}" && make'}),
            DB_PASSWORD,
        ),
        (json.dumps({"env": {"password": DB_PASSWORD}}), DB_PASSWORD),
        (f"postgres://app:{DB_PASSWORD}@db.example.test:5432/app", DB_PASSWORD),
        (
            "https://discord.com/api/webhooks/123456789012345678/" + WEBHOOK_TOKEN,
            WEBHOOK_TOKEN,
        ),
        (block, PEM_BODY[:19]),
        (json.dumps(block), PEM_BODY[:19]),
        (
            f"the key: {KEY_HEADER}\n{PEM_BODY[:120]}",
            PEM_BODY[:19],
        ),  # no END line: a cut preview
        ("the old token was " + github[:9], github[4:9]),  # a token cut at the end
        # a URL cut at the end of a preview: inside its password, and right before its @
        ("run it with postgres://app:" + DB_PASSWORD[:7], DB_PASSWORD[:7]),
        ("run it with postgres://app:" + DB_PASSWORD, DB_PASSWORD),
    ]
    return out


class RedactionTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, S, "_rules", None)

    def test_every_family_is_redacted_in_every_shape(self):
        for text, value in credential_texts():
            with self.subTest(text=text[:60]):
                printed = S.redact(text)
                self.assertNotIn(value, printed)
                self.assertIn("<redacted>", printed)

    # Passwords typed in plain words, the same cases as tools/hov-search/src/redact.rs.
    SPOKEN = (
        "sudo pw is {} everywhere", "pw {}", "password: {}&3 ok", "pw: {}", "pw={}",
        "my login password is `{}`", "the password for the demo site is {}",
        "password for me@example.test should be {}", "passphrase is maybe {}?",
        "change the pw to \"{}\"", "{} is sudo pw", "{} is my password.",
        "go. {} is pw everywhere", "password {} is now {}", "**password:** {}",
        "**Password**: {}", "my password's {}", "password: it's {}",
        "the password is actually {}", "use {} as the password",
        "{} is the admin account password", "password for the demo site (staging) is {}",
        "password for bob, the admin, is {}", "password - {}", "password, {}", "pw \u2192 {}",
        "| password | {} |", "password is\n{}", "password\u00a0is {}",
        "the password on the wm box for the root user account is {}",
        "passwords are {} and {}", "pw is abc123\u00e9{}", "pw is x'{}",
        "password is {}\\more9", "\u200dpw {}",
    )
    PLAIN = (
        "password is required for step 2", "the pw is wrong", "run pwd in /srv/x1",
        "v2.1 is password-protected", "a password manager is fine",
    )

    def test_a_password_typed_in_plain_words_is_redacted(self):
        password = "zebra" + "917"
        for text in self.SPOKEN:
            with self.subTest(text=text):
                shown = S.redact(text.replace("{}", password))
                self.assertNotIn(password, shown)
                self.assertIn("<redacted>", shown)
        for text in self.PLAIN:
            with self.subTest(text=text):
                self.assertEqual(S.redact(text), text)

    def test_a_long_run_of_password_words_stays_quick(self):
        for unit in ("pw:", "pw->", "pw ", "password=x"):
            with self.subTest(unit=unit):
                start = time.process_time()
                S.redact(unit * 20_000)
                self.assertLess(time.process_time() - start, 10)

    def test_the_trigger_never_skips_a_text_the_rules_would_change(self):
        benign = [
            *(text.replace("{}", "zebra" + "917") for text in self.SPOKEN),
            *self.PLAIN,
            "how do we rotate the heron signing key",
            "max_tokens: 1000 and tokens = []",
            "the asian market",
            "C:\\repo\\disk-usage-report task-management-dashboard highs_and_lows_total",
            "skip the sk-learn step",
            "pwd",
            "see https://example.test/a:b@c",
            "listening on http://localhost:8080",
            "clone ssh://git@example.test:repo",
            "",
        ]
        fake = "0FAKE" * 6
        escaped = ['{"out": "line\\n' + token + '"}' for token in
                   ("gh" + "p_" + fake, "sk" + "-" + fake, "AI" + "za" + fake,
                    "ey" + "J" + "header." + fake + "." + fake)]
        quoted = ['{"Author' + 'ization": "Basic ' + fake + '"}']
        escaped += ["line" + sep + token for sep in ("\\u000a", "%0A", "\x1b[32m", "\\u001b[1;31m")
                    for token in ("gh" + "p_" + fake, "AS" + "IA" + "0FAKE" * 3 + "0", "sk" + "-" + "0FAKE")]
        escaped += ["Author" + "ization: Bearer " + "a" * 20 + "\\nX-Api-Key: " + fake,
                    "password: a\\napi_key: " + fake]
        escaped += ["{" + q + name + q + ": " + q + "abcd" + gap + "api_key" + eq + fake
                    for q in ('"', '\\"', "'") for gap in ("\\n\\t", "%0A%09", "\\nclient.", "\\n[prod]")
                    for name in ("token", "Author" + "ization") for eq in (": ", " = ", q + ": " + q)]
        for text in escaped + quoted:
            self.assertNotIn("0FAKE", S.redact(text))
        for text in [t for t, _v in credential_texts()] + escaped + quoted + benign:
            with self.subTest(text=text[:60]):
                self.assertEqual(S.redact(text), S.apply_redactions(text))
        self.assertEqual(
            S.redact("how do we rotate the heron signing key"),
            "how do we rotate the heron signing key",
        )

    def test_a_url_cut_before_its_at_sign_loses_its_password_and_a_port_is_kept(self):
        for shown in (DB_PASSWORD[:1], DB_PASSWORD[:7], DB_PASSWORD, "12345a", "123456"):
            with self.subTest(cut_after=shown):
                self.assertEqual(
                    S.redact("run it with postgres://app:" + shown),
                    "run it with postgres://app:<redacted>",
                )
        for text in (
            "listening on http://localhost:8080",
            "open http://localhost:80",
            "see https://example.test:8443/a:b",
            "clone ssh://git@example.test:repo",
            "see https://example.test:",
            # The price of leaving host:port alone: five digits or fewer stay as they are.
            "run it with postgres://app:12345",
            # Only the end of a text is a cut: the same words mid-text are left to the other rules.
            "postgres://app:" + DB_PASSWORD[:7] + " was the old address",
        ):
            with self.subTest(kept=text):
                self.assertEqual(S.redact(text), text)
                self.assertEqual(S.apply_redactions(text), text)

    def test_papercuts_table_alone_leaks_a_key_block_cut_before_its_end(self):
        spec = importlib.util.spec_from_file_location(
            "papercut_for_test", REPO / "bin" / "papercut.py"
        )
        assert spec is not None and spec.loader is not None
        papercut = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(papercut)
        cut = f"the key: {KEY_HEADER}\n{PEM_BODY[:120]}"
        self.assertIn(PEM_BODY[:19], papercut.redact(cut))
        self.assertNotIn(PEM_BODY[:19], S.redact(cut))

    def test_rules_that_do_not_load_withhold_the_text(self):
        with (
            mock.patch.object(S, "_rules", None),
            mock.patch.object(
                S,
                "PAPERCUT_SCRIPT",
                os.path.join(tempfile.gettempdir(), "no-such-papercut.py"),
            ),
        ):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(
                    S.redact("Authorization: Bearer " + BEARER), S.WITHHELD
                )
            self.assertIn("did not load", err.getvalue())
            self.assertEqual(
                S.redact("the heron deploy failed"), "the heron deploy failed"
            )


class OmpTests(Case):
    def setUp(self):
        super().setUp()
        self.sources["omp"] = os.path.join(self.tmp, "omp")
        os.makedirs(self.sources["omp"])
        self.roots.append(A.Root("omp", self.sources["omp"], 1))

    def test_omp_transcripts_are_indexed_with_their_folder_title_and_echo_links(self):
        title_rec = {
            "type": "title",
            "v": 1,
            "title": "Fix omp continuity check",
            "source": "auto",
            "updatedAt": "2026-12-10T10:00:00Z",
            "pad": "   ",
        }
        session_rec = {
            "type": "session",
            "version": 3,
            "id": U1,
            "timestamp": "2026-12-10T10:00:00Z",
            "cwd": "/work/omp-repo",
            "title": "Fallback session title",
            "titleSource": "auto",
        }
        user_rec = {
            "type": "message",
            "timestamp": "2026-12-10T10:00:05Z",
            "message": {"role": "user", "content": "Investigate pelican zstd frame continuity"},
        }
        tool_call_rec = {
            "type": "message",
            "timestamp": "2026-12-10T10:00:10Z",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "Checking session search"},
                    {
                        "type": "toolCall",
                        "id": "tc_1",
                        "name": "bash",
                        "arguments": {"command": "session-search search pelican"},
                    },
                ],
            },
        }
        tool_result_rec = {
            "type": "message",
            "timestamp": "2026-12-10T10:00:12Z",
            "message": {
                "role": "toolResult",
                "toolCallId": "tc_1",
                "content": [{"type": "text", "text": "pelican echo output"}],
            },
        }

        # Verify doc_links links omp toolCall arguments + toolResult toolCallId and flags search echo.
        call_links = S.doc_links("omp", tool_call_rec)
        self.assertEqual(call_links, [("assistant_text", None, None, False), ("tool_input", "tc_1", None, True)])
        res_links = S.doc_links("omp", tool_result_rec)
        self.assertEqual(res_links, [("tool_output", None, "tc_1", False)])

        self.put(
            f"proj/2026-12-10T10-00-00Z_{U1}.jsonl",
            jsonl(title_rec, session_rec, user_rec, tool_call_rec, tool_result_rec),
            agent="omp",
        )
        # Second session with empty title slot falls back to session.title.
        self.put(
            f"proj/2026-12-10T11-00-00Z_{U2}.jsonl",
            jsonl(
                {"type": "title", "v": 1, "title": "", "source": "auto", "pad": "   "},
                {
                    "type": "session",
                    "version": 3,
                    "id": U2,
                    "timestamp": "2026-12-10T11:00:00Z",
                    "cwd": "/work/omp-two",
                    "title": "Session header title",
                },
                {
                    "type": "message",
                    "timestamp": "2026-12-10T11:00:05Z",
                    "message": {"role": "user", "content": "Check albatross parser"},
                },
            ),
            agent="omp",
        )
        self.capture()
        self.run_index()

        self.assertEqual(
            self.streams(), {("omp", U1, "/work/omp-repo"), ("omp", U2, "/work/omp-two")}
        )
        db = sqlite3.connect(os.path.join(self.index_dir, "driver.sqlite3"))
        try:
            cards = S.CARDS.Store(db)
            titles = {
                S.CARDS.Accumulator.loads(cards.row(file)[0]).fields()["title"]
                for (file,) in db.execute("SELECT file FROM streams")
            }
            echoes = db.execute("SELECT DISTINCT line FROM echo_blocks ORDER BY line").fetchall()
        finally:
            db.close()
        # An empty title slot falls back to the session header's title.
        self.assertEqual(titles, {"Fix omp continuity check", "Session header title"})
        self.assertEqual(echoes, [(4,), (5,)])  # its search call and that call's result


class PipelineOptimizationParityTests(Case):
    def test_runs_search_prefilter_preserves_quoted_and_escaped_commands(self):
        tricky_runs = [
            'c"a"ss search osprey',
            "c'a'ss view /tmp/a.jsonl",
            r"c\ass search osprey",
            "'session'-search search osprey",
            r"session-\search show codex/abc:1",
            'session-"handoff" pack --agent codex',
            'hov-"search" export sess-123 --format markdown',
            r"~/.local/bin/hov-\search --index-dir /p show codex/abc:12",
        ]
        tricky_non_runs = [
            'echo "hello world" && rg -n "def foo" src/',
            r"printf '%s\n' 'nothing here' | awk '{print $1}'",
            "git commit -m 'fix parser quotes \"inner\"'",
        ]
        self.assertEqual([c for c in tricky_runs if not S.runs_search(c)], [])
        self.assertEqual([c for c in tricky_non_runs if S.runs_search(c)], [])

    def test_parse_with_links_matches_parsers_and_doc_links_across_agents(self):
        samples = [
            (
                "claude",
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "thinking", "thinking": "plan"},
                            {"type": "text", "text": "checking"},
                            {"type": "tool_use", "id": "c1", "name": "Bash", "input": {"command": "cass search foo"}},
                            {"type": "tool_result", "tool_use_id": "c1", "content": "result body"},
                        ],
                    },
                },
            ),
            (
                "factory",
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "tool_use", "id": "f1", "name": "Bash", "input": {"command": "git status"}},
                        ],
                    },
                },
            ),
            (
                "omp",
                {
                    "type": "message",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "text", "text": "searching"},
                            {"type": "toolCall", "id": "o1", "name": "bash", "arguments": {"command": "session-search search q"}},
                        ],
                    },
                },
            ),
            (
                "omp",
                {
                    "type": "message",
                    "message": {
                        "role": "toolResult",
                        "toolCallId": "o1",
                        "content": [{"type": "text", "text": "hit text"}],
                    },
                },
            ),
            (
                "codex",
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "name": "exec_command",
                        "call_id": "x1",
                        "arguments": json.dumps({"cmd": "cass-vec query"}),
                    },
                },
            ),
            (
                "antigravity",
                {
                    "type": "PLANNER_RESPONSE",
                    "thinking": "check history",
                    "content": "running tool",
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": "session-handoff list"}},
                    ],
                },
            ),
        ]
        for agent, rec in samples:
            with self.subTest(agent=agent, rec=rec):
                unified = S.parse_with_links(agent, rec)
                self.assertEqual(
                    [(r, k, t) for r, k, t, _, _, _ in unified],
                    list(S.PARSERS[agent](rec)),
                )
                self.assertEqual(
                    [(k, cid, ans, srch) for _, k, _, cid, ans, srch in unified],
                    S.doc_links(agent, rec),
                )

    def test_secondary_stream_indexes_are_created_and_rebuilt(self):
        self.put("proj/" + U1 + ".jsonl", lines("plover", 3))
        self.capture()
        self.run_index()
        driver = os.path.join(self.index_dir, "driver.sqlite3")
        with contextlib.closing(sqlite3.connect(driver, isolation_level=None)) as con:
            def idx_names():
                return {
                    r[0]
                    for r in con.execute(
                        "SELECT name FROM sqlite_schema WHERE type='index' "
                        "AND name IN ('streams_session', 'streams_last_ts_file', 'streams_agent')"
                    )
                }

            self.assertEqual(
                idx_names(),
                {"streams_session", "streams_last_ts_file", "streams_agent"},
            )
            con.execute("DROP INDEX streams_last_ts_file")
            con.execute("DROP INDEX streams_agent")
            self.assertEqual(idx_names(), {"streams_session"})
            self.run_index()
            self.assertEqual(
                idx_names(),
                {"streams_session", "streams_last_ts_file", "streams_agent"},
            )


if __name__ == "__main__":
    unittest.main()
