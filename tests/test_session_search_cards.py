"""Public, synthetic characterization of the bounded file-card kernel."""

import importlib.util
import json
import math
import sqlite3
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace

PATH = Path(__file__).resolve().parents[1] / "scripts" / "session-search-cards.py"
spec = importlib.util.spec_from_file_location("cards_test", PATH)
assert spec is not None and spec.loader is not None
C = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = C
spec.loader.exec_module(C)


class KernelTests(unittest.TestCase):
    def test_tokens(self):
        self.assertEqual(
            list(C.tokens("É X-y x-y " + "a" * 257)), ["x-y", "x", "y", "x-y", "x", "y"]
        )

    def test_empty_first_caps_and_context(self):
        a = C.Accumulator()
        a.add("user", "user_prompt", " # AGENTS.md instructions ignore", "codex")
        a.add("user", "user_prompt", "", "codex")
        for _ in range(9):
            a.add("user", "user_prompt", "x" * 2000, "codex")
        self.assertEqual(a.fields()["first_user"], "")
        self.assertEqual(a.fields()["title"], "")
        self.assertEqual(a.fields()["users"], "\n".join(["x" * 1000] * 6))
        b = C.Accumulator()
        b.add("user", "user_prompt", "hello\nworld" + "z" * 7000, "claude")
        self.assertEqual(b.fields()["title"], "hello")
        self.assertEqual(len(b.fields()["first_user"]), 6000)

    def test_thin_boundaries_and_resume(self):
        a = C.Thin(16)
        for i in range(17):
            a.add(str(i))
        self.assertEqual(a.kept, [str(i) for i in range(0, 17, 2)])
        self.assertEqual((a.stride, a.n), (2, 17))
        for i in range(17, 33):
            a.add(str(i))
        self.assertEqual(a.kept, [str(i) for i in range(0, 33, 4)])
        b = C.Thin(10)
        for i in range(21):
            b.add(str(i))
        self.assertEqual(b.kept, [str(i) for i in range(0, 21, 4)])
        a = C.Accumulator()
        for i in range(100):
            a.add("assistant", "assistant_text", str(i) * 1000, "pi")
            a = C.Accumulator.loads(a.dumps())
        self.assertEqual(a.assistant.n, 100)
        self.assertLessEqual(len(a.assistant.kept), 16)
        self.assertEqual(len(a.fields()["last_assistant"]), 2000)

    def test_hand_score_and_ties(self):
        fields = {f: "" for f in C.FIELDS}
        fields["title"] = "cat"
        analyzed = C.analyze(fields)
        totals = {f: int(f == "title") for f in C.FIELDS}
        expected = math.log(1 + 0.5 / 1.5) * 3 / 4.2
        self.assertAlmostEqual(
            C.score(analyzed, ["cat"], 1, {"cat": 1}, totals), expected
        )
        self.assertEqual(C.fuse(list(range(125)), [0.0] * 120), list(range(125)))
        scores = [0.0] * 120
        scores[1] = 1
        self.assertEqual(C.fuse(list(range(125)), scores)[:2], [0, 1])
        scores = [0.0] * 120
        scores[19] = 1
        self.assertLess(C.fuse(list(range(125)), scores).index(19), 19)
        self.assertEqual(C.fuse(list(range(125)), scores)[120:], list(range(120, 125)))
        # The card's rank counts as much as the engine's (#1083). The engine lists 0, 1, 2 and the
        # cards rank them 2, 1, 0: the two ends tie and the middle falls behind both. With the card
        # counted half, the engine's order stood.
        scores = [1.0, 2.0, 3.0] + [0.0] * 117
        self.assertEqual(C.fuse(list(range(125)), scores)[:3], [0, 2, 1])

    def test_query_terms_have_prototype_order(self):
        self.assertEqual(C.query_terms("z b-a z"), ["a", "b", "b-a", "z"])

    def test_every_context_prefix_and_sample_caps(self):
        for agent in ("codex", "factory"):
            for prefix in C.CONTEXT:
                a = C.Accumulator()
                a.add("user", "user_prompt", " \n" + prefix + " ignored", agent)
                a.add("user", "user_prompt", "real", agent)
                self.assertEqual(a.fields()["title"], "real")
        a = C.Accumulator()
        a.add("user", "assistant_text", "wrong role", "claude")
        a.add("assistant", "thinking", "private reasoning", "claude")
        a.add("assistant", "assistant_text", "a" * 5000, "claude")
        a.add("tool", "tool_output", "t" * 1000, "claude")
        self.assertEqual(a.fields()["assistant"], "a" * 800)
        self.assertEqual(a.fields()["last_assistant"], "a" * 4000)
        self.assertEqual(a.fields()["tool"], "t" * 400)
        a.add("user", "user_prompt", "x" * 110 + "\nrest", "claude")
        self.assertEqual(a.fields()["title"], "x" * 100)

    def test_arbitrary_serialization_boundaries_preserve_thin(self):
        full = C.Accumulator()
        blocks = [("assistant", "assistant_text", str(i)) for i in range(143)]
        blocks += [("tool", "tool_output", str(i)) for i in range(87)]
        for block in blocks:
            full.add(*block, "pi")
        for width in (1, 2, 7, 16, 31, 70):
            resumed = C.Accumulator()
            for i, block in enumerate(blocks):
                resumed.add(*block, "pi")
                if i % width == 0:
                    resumed = C.Accumulator.loads(resumed.dumps())
            self.assertEqual(resumed.dumps(), full.dumps())

    def test_invalid_persisted_sampler_is_rejected(self):
        value = json.loads(C.Accumulator().dumps())
        value["assistant"]["stride"] = 0
        with self.assertRaisesRegex(ValueError, "invalid card sampler"):
            C.Accumulator.loads(json.dumps(value))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute(
            "CREATE TABLE streams(file TEXT PRIMARY KEY, store_off INTEGER, content_off INTEGER, guard BLOB)"
        )
        self.store = C.Store(self.db)
        self.store.create()

    def put(self, name, text):
        cursor = SimpleNamespace(file=name, store_off=1, content_off=2, guard=b"guard")
        a = C.Accumulator()
        a.add("user", "user_prompt", text, "claude")
        self.store.replace(cursor, a, a)

    def test_compressed_state_is_lossless_at_full_unicode_caps(self):
        cursor = SimpleNamespace(file="one", store_off=1, content_off=2, guard=b"guard")
        a = C.Accumulator()
        for _ in range(7):
            a.add("user", "user_prompt", "anchor " + "🌿" * 7000, "claude")
        for _ in range(16):
            a.add("assistant", "assistant_text", "🌿" * 5000, "claude")
        for _ in range(10):
            a.add("tool", "tool_output", "🌿" * 500, "claude")
        self.db.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
        self.store.replace(cursor, a, a)
        stored = self.db.execute("SELECT accumulator FROM file_cards").fetchone()[0]
        self.assertIs(type(stored), bytes)
        self.assertLess(len(stored), len(a.dumps().encode()) // 4)
        self.assertEqual(self.store.row("one")[0], a.dumps())
        self.assertEqual(self.store.accumulator(cursor).dumps(), a.dumps())
        self.assertEqual(C.unpack(*self.store.row("one")[:3]), C.analyze(a.fields()))
        before = self.store.scores(["one"], "anchor", lambda: False)
        # An older uncompressed row remains readable without a migration.
        self.db.execute("UPDATE file_cards SET accumulator=?", (a.dumps(),))
        self.assertEqual(self.store.accumulator(cursor).dumps(), a.dumps())
        self.assertEqual(self.store.scores(["one"], "anchor", lambda: False), before)

    def test_invalid_compressed_state_falls_back_and_can_be_replaced(self):
        cursor = SimpleNamespace(file="one", store_off=1, content_off=2, guard=b"guard")
        self.db.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
        invalid = (
            b"invalid",
            zlib.compress(b"{}")[0:-1],
            zlib.compress(b"{}") + b"trailing bytes",
            zlib.compress(b"\xff"),
            zlib.compress(b"x" * (512 * 1024 + 1)),
        )
        for blob in invalid:
            with self.subTest(size=len(blob)):
                self.put("one", "cat")
                self.db.execute("UPDATE file_cards SET accumulator=?", (blob,))
                with self.assertRaises(C.InvalidCard):
                    self.store.scores(["one"], "cat", lambda: False)
                self.assertIsNone(self.store.accumulator(cursor))
                self.store.remove("one")
                self.assertEqual(
                    self.db.execute("SELECT n FROM card_meta").fetchone()[0], 0
                )
                self.assertEqual(self.store.status(), "backfilling")
        self.put("one", "cat")
        self.assertEqual(self.store.status(), "usable")
        self.assertGreater(self.store.scores(["one"], "cat", lambda: False)[0], 0)

    def vm_steps(self, action):
        steps = 0

        def tick():
            nonlocal steps
            steps += 1
            return 0

        self.db.set_progress_handler(tick, 1)
        try:
            action()
        finally:
            self.db.set_progress_handler(None, 0)
        return steps

    def test_ready_backfill_check_has_bounded_cost(self):
        front_spec = importlib.util.spec_from_file_location(
            "cards_test_front", PATH.with_name("session-search.py")
        )
        assert front_spec is not None and front_spec.loader is not None
        front = importlib.util.module_from_spec(front_spec)
        sys.modules[front_spec.name] = front
        front_spec.loader.exec_module(front)
        indexer = SimpleNamespace(cards=self.store, index=SimpleNamespace(db=self.db))
        costs = []
        for size in (100, 1000, 5000):
            self.db.execute("BEGIN")
            for i in range(
                self.db.execute("SELECT n FROM card_meta").fetchone()[0], size
            ):
                self.put(str(i), "cat")
                self.db.execute(
                    "INSERT INTO streams VALUES (?,1,2,?)", (str(i), b"guard")
                )
            self.db.execute("COMMIT")
            self.assertEqual(self.store.status(), "usable")
            costs.append(
                self.vm_steps(lambda: front.Indexer.backfill_cards(indexer, 0))
            )
        self.assertLessEqual(max(costs) - min(costs), 100, costs)

    def test_readiness_and_fixed_candidates_have_bounded_cost(self):
        costs = []
        writes = []
        appends = []
        for size in (100, 1000, 5000):
            self.db.execute("BEGIN")
            for i in range(
                self.db.execute("SELECT n FROM card_meta").fetchone()[0], size
            ):
                self.put(str(i), "cat")
                self.db.execute(
                    "INSERT INTO streams VALUES (?,1,2,?)", (str(i), b"guard")
                )
            self.db.execute("COMMIT")

            def read():
                self.assertEqual(self.store.status(), "usable")
                self.assertGreater(self.store.scores(["0"], "cat", lambda: False)[0], 0)

            costs.append(self.vm_steps(read))
            writes.append(self.vm_steps(lambda: self.put("0", "cat")))
            self.db.execute("BEGIN")

            def append(size=size):
                self.put(str(size), "cat")
                self.db.execute(
                    "INSERT INTO streams VALUES (?,1,2,?)", (str(size), b"guard")
                )

            appends.append(self.vm_steps(append))
            self.assertEqual(self.store.status(), "usable")
            self.db.execute("ROLLBACK")
        self.assertLessEqual(max(costs) - min(costs), 100, costs)
        self.assertLessEqual(max(writes) - min(writes), 100, writes)
        self.assertLessEqual(max(appends) - min(appends), 100, appends)

    def test_writer_bootstraps_once_and_readers_never_scan_old_cursors(self):
        old = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(old.close)
        old.execute(
            "CREATE TABLE streams(file TEXT PRIMARY KEY, store_off, content_off, guard)"
        )
        old.execute("INSERT INTO streams VALUES ('old',1,2,?)", (b"guard",))
        store = C.Store(old)
        self.assertEqual(store.status(), "unavailable")
        store.create()
        self.assertEqual(store.status(), "backfilling")
        cursor = SimpleNamespace(file="old", store_off=1, content_off=2, guard=b"guard")
        a = C.Accumulator()
        store.replace(cursor, a, a)
        self.assertEqual(store.status(), "usable")
        statements: list[str] = []
        old.set_trace_callback(statements.append)
        store.create()
        old.set_trace_callback(None)
        self.assertFalse(any("FROM streams" in sql for sql in statements), statements)
        old.execute("UPDATE streams SET content_off=3 WHERE file='old'")
        self.assertEqual(store.status(), "backfilling")

    def test_legacy_cards_need_writer_bootstrap_before_readiness(self):
        old = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(old.close)
        old.execute(
            "CREATE TABLE streams(file TEXT PRIMARY KEY, store_off, content_off, guard)"
        )
        old.executescript(C.SCHEMA)
        old.executemany(
            "INSERT INTO card_totals VALUES (?,0)", [(f,) for f in C.FIELDS]
        )
        store = C.Store(old)
        # Even a complete old card corpus lacks the transactional completion proof.
        self.assertEqual(store.status(), "unavailable")
        old.execute("BEGIN")
        store.create()
        self.assertEqual(store.status(), "usable")
        old.execute("ROLLBACK")
        self.assertEqual(store.status(), "unavailable")
        store.create()
        self.assertEqual(store.status(), "usable")

    def test_deferred_bootstrap_failure_rolls_back_completion_and_retries(self):
        old = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(old.close)
        old.execute(
            "CREATE TABLE streams(file TEXT PRIMARY KEY, store_off, content_off, guard)"
        )
        old.execute("INSERT INTO streams VALUES ('old',1,2,?)", (b"guard",))
        store = C.Store(old)
        store.create(bootstrap=False)
        self.assertEqual(store.status(), "unavailable")

        def deny_scan(action, table, column, database, trigger):
            return (
                sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_READ and table == "streams"
                else sqlite3.SQLITE_OK
            )

        old.set_authorizer(deny_scan)
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                store.create()
        finally:
            old.set_authorizer(None)
        self.assertFalse(old.in_transaction)
        self.assertEqual(store.status(), "unavailable")
        self.assertEqual(old.execute("SELECT * FROM card_completion").fetchall(), [])
        self.assertIsNone(
            old.execute(
                "SELECT 1 FROM sqlite_schema WHERE name='card_state'"
            ).fetchone()
        )
        self.assertEqual(
            old.execute(
                "SELECT name FROM sqlite_schema WHERE type='trigger'"
            ).fetchall(),
            [],
        )
        # A cursor-only writer can still advance before the retry takes its snapshot.
        old.execute("UPDATE streams SET content_off=3 WHERE file='old'")
        store.create()
        self.assertEqual(store.status(), "backfilling")
        self.assertEqual(
            old.execute("SELECT * FROM card_state").fetchall(), [("old", 0, 1)]
        )
        a = C.Accumulator()
        cursor = SimpleNamespace(file="old", store_off=1, content_off=3, guard=b"guard")
        old.execute("BEGIN")
        store.replace(cursor, a, a)
        self.assertEqual(store.status(), "usable")
        old.execute("ROLLBACK")
        self.assertEqual(store.status(), "backfilling")
        store.replace(cursor, a, a)
        self.assertEqual(store.status(), "usable")

    def test_bootstrap_existing_matched_missing_stale_and_orphan_cards(self):
        old = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(old.close)
        old.execute(
            "CREATE TABLE streams(file TEXT PRIMARY KEY, store_off, content_off, guard)"
        )
        old.executescript(C.SCHEMA)
        old.executemany(
            "INSERT INTO card_totals VALUES (?,0)", [(f,) for f in C.FIELDS]
        )
        store = C.Store(old)
        a = C.Accumulator()
        a.add("user", "user_prompt", "cat", "claude")
        for name in ("matched", "stale", "orphan"):
            cursor = SimpleNamespace(
                file=name, store_off=1, content_off=2, guard=b"guard"
            )
            store.replace(cursor, a, a)
        for name in ("matched", "stale", "missing"):
            old.execute("INSERT INTO streams VALUES (?,1,2,?)", (name, b"guard"))
        old.execute("UPDATE streams SET guard=? WHERE file='stale'", (b"new",))
        self.assertEqual(store.status(), "unavailable")
        store.create()
        self.assertEqual(store.status(), "backfilling")
        store.remove("orphan")
        self.assertEqual(store.status(), "backfilling")
        for name, guard in (("stale", b"new"), ("missing", b"guard")):
            cursor = SimpleNamespace(file=name, store_off=1, content_off=2, guard=guard)
            store.replace(cursor, a, a)
        self.assertEqual(store.status(), "usable")
        self.assertEqual(dict(old.execute("SELECT * FROM card_df")), {"cat": 3})
        self.assertEqual(dict(old.execute("SELECT * FROM card_totals"))["title"], 3)

    def test_replacement_and_renames_with_recursive_triggers_on_and_off(self):
        for recursive in (0, 1):
            self.db.execute(f"PRAGMA recursive_triggers={recursive}")
            self.db.execute("BEGIN")
            self.put("one", "cat")
            self.db.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
            self.db.execute(
                "INSERT OR REPLACE INTO streams VALUES ('one',1,2,?)", (b"guard",)
            )
            self.assertEqual(self.store.status(), "usable")
            self.db.execute(
                "INSERT OR REPLACE INTO file_cards SELECT * FROM file_cards WHERE file='one'"
            )
            self.assertEqual(self.store.status(), "usable")
            self.db.execute("UPDATE streams SET file='two' WHERE file='one'")
            self.assertEqual(self.store.status(), "backfilling")
            self.db.execute("UPDATE file_cards SET file='two' WHERE file='one'")
            self.assertEqual(self.store.status(), "usable")
            self.db.execute("DELETE FROM streams")
            self.assertEqual(self.store.status(), "backfilling")
            self.store.remove("two")
            self.assertEqual(self.store.status(), "usable")
            self.db.execute("ROLLBACK")

    def test_completion_does_not_mask_missing_schema(self):
        for table in ("streams", "file_cards", "card_state", "card_completion"):
            self.db.execute("BEGIN")
            self.db.execute(f"DROP TABLE {table}")
            self.assertEqual(self.store.status(), "unavailable", table)
            self.db.execute("ROLLBACK")

    def test_ready_and_legacy_reads_need_no_writes(self):
        self.put("one", "cat")
        self.db.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
        self.db.execute("PRAGMA query_only=ON")
        self.assertEqual(self.store.status(), "usable")
        self.assertGreater(self.store.scores(["one"], "cat", lambda: False)[0], 0)
        old = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(old.close)
        old.execute(
            "CREATE TABLE streams(file TEXT PRIMARY KEY, store_off, content_off, guard)"
        )
        old.executescript(C.SCHEMA)
        old.execute("PRAGMA query_only=ON")
        self.assertEqual(C.Store(old).status(), "unavailable")

    def test_missing_stale_orphan_rollback_recovery_clear_and_replacement(self):
        self.put("one", "cat")
        self.assertEqual(self.store.status(), "backfilling")  # orphan
        self.db.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
        self.assertEqual(self.store.status(), "usable")
        for column, value in (("store_off", 3), ("content_off", 4), ("guard", b"new")):
            self.db.execute("BEGIN")
            self.db.execute(f"UPDATE streams SET {column}=? WHERE file='one'", (value,))
            self.assertEqual(self.store.status(), "backfilling")
            self.db.execute("ROLLBACK")
            self.assertEqual(self.store.status(), "usable")
        self.db.execute(
            "INSERT OR REPLACE INTO streams VALUES ('one',5,6,?)", (b"next",)
        )
        self.assertEqual(self.store.status(), "backfilling")  # old cursor-only writer
        cursor = SimpleNamespace(file="one", store_off=5, content_off=6, guard=b"next")
        a = C.Accumulator()
        a.add("user", "user_prompt", "dog", "claude")
        self.db.execute("BEGIN")
        self.store.replace(cursor, a, a)
        self.assertEqual(self.store.status(), "usable")
        self.db.execute("ROLLBACK")
        self.assertEqual(self.store.status(), "backfilling")
        self.store.replace(cursor, a, a)
        self.assertEqual(self.store.status(), "usable")
        self.assertEqual(dict(self.db.execute("SELECT * FROM card_df")), {"dog": 1})
        self.db.execute("BEGIN")
        self.store.remove("one")
        self.assertEqual(self.store.status(), "backfilling")
        self.db.execute("DELETE FROM streams WHERE file='one'")
        self.assertEqual(self.store.status(), "usable")
        self.db.execute("ROLLBACK")
        self.assertEqual(self.store.status(), "usable")
        self.store.clear()
        self.assertEqual(self.store.status(), "backfilling")
        self.db.execute("DELETE FROM streams")
        self.assertEqual(self.store.status(), "usable")

    def test_card_deletion_rename_replacement_and_count_cannot_hide_incompleteness(
        self,
    ):
        self.put("one", "cat")
        self.db.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
        self.db.execute("BEGIN")
        self.db.execute("UPDATE file_cards SET file='other'")
        self.assertEqual(self.store.status(), "backfilling")
        self.db.execute("ROLLBACK")
        self.db.execute(
            "INSERT OR REPLACE INTO file_cards SELECT * FROM file_cards WHERE file='one'"
        )
        self.assertEqual(self.store.status(), "usable")
        self.db.execute("BEGIN")
        self.db.execute("DELETE FROM file_cards")
        self.db.execute("DELETE FROM streams")
        self.assertEqual(
            self.store.status(), "backfilling"
        )  # statistics still describe a card
        self.db.execute("ROLLBACK")
        self.assertEqual(self.store.status(), "usable")

    def test_exact_full_df_totals_replace_remove_and_rollback(self):
        self.put("one", "cat cat singleton")
        self.put("two", "cat dog")
        self.assertEqual(
            dict(self.db.execute("SELECT * FROM card_df")),
            {"cat": 2, "singleton": 1, "dog": 1},
        )
        totals = dict(self.db.execute("SELECT * FROM card_totals"))
        self.assertEqual(
            totals,
            {
                "title": 5,
                "first_user": 5,
                "users": 0,
                "assistant": 0,
                "last_assistant": 0,
                "tool": 0,
            },
        )
        self.put("one", "bird")
        self.assertEqual(
            dict(self.db.execute("SELECT * FROM card_df")),
            {"cat": 1, "dog": 1, "bird": 1},
        )
        self.db.execute("BEGIN")
        self.store.remove("two")
        self.db.execute("ROLLBACK")
        self.assertEqual(self.db.execute("SELECT n FROM card_meta").fetchone()[0], 2)
        self.store.remove("two")
        self.assertEqual(dict(self.db.execute("SELECT * FROM card_df")), {"bird": 1})
        self.assertEqual(dict(self.db.execute("SELECT * FROM card_totals"))["title"], 1)

    def test_readonly_old_schema_and_corruption(self):
        self.assertEqual(self.store.status(), "usable")
        self.put("one", "singleton")
        self.db.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
        self.assertEqual(self.store.status(), "usable")
        self.db.execute("UPDATE file_cards SET analyzed=?", (b"broken",))
        with self.assertRaises(C.InvalidCard):
            self.store.scores(["one"], "singleton", lambda: False)
        self.store.remove("one")
        self.assertEqual(self.store.status(), "backfilling")

    def test_statistics_and_candidates_remain_in_one_readonly_snapshot(self):
        with tempfile.TemporaryDirectory(prefix="card-snapshot-") as tmp:
            path = Path(tmp, "driver.sqlite3")
            writer = sqlite3.connect(path, isolation_level=None)
            reader = None
            try:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute(
                    "CREATE TABLE streams(file TEXT PRIMARY KEY, store_off INTEGER, content_off INTEGER, guard BLOB)"
                )
                store = C.Store(writer)
                store.create()
                cursor = SimpleNamespace(
                    file="one", store_off=1, content_off=2, guard=b"guard"
                )
                a = C.Accumulator()
                a.add("user", "user_prompt", "cat", "claude")
                store.replace(cursor, a, a)
                writer.execute("INSERT INTO streams VALUES ('one',1,2,?)", (b"guard",))
                reader = sqlite3.connect(
                    f"file:{path}?mode=ro", uri=True, isolation_level=None
                )
                reader.execute("BEGIN")
                snapshot = C.Store(reader)
                self.assertEqual(snapshot.status(), "usable")
                b = C.Accumulator()
                b.add("user", "user_prompt", "dog", "claude")
                writer.execute("BEGIN")
                store.replace(cursor, b, b)
                writer.execute("COMMIT")
                # title tf=3 and first_user tf=2; both length/average=1.
                expected = math.log(1 + 0.5 / 1.5) * 5 / 6.2
                self.assertAlmostEqual(
                    snapshot.scores(["one"], "cat", lambda: False)[0], expected
                )
                reader.execute("ROLLBACK")
                self.assertEqual(snapshot.scores(["one"], "cat", lambda: False), [0.0])
            finally:
                if reader is not None:
                    reader.close()
                writer.close()


if __name__ == "__main__":
    unittest.main()
