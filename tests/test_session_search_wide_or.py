"""Regression tests for wide positive OR evaluation in session-index-backend."""

import importlib.util
import json
import os
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from test_session_search_query import BACKEND, clean_environ, doc_row, run_backend, write_docs


def load_backend():
    spec = importlib.util.spec_from_file_location("wide_or_backend", BACKEND)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CountingBounds(list):
    def __init__(self, values):
        super().__init__(values)
        self.reads = 0

    def __getitem__(self, index):
        self.reads += 1
        return super().__getitem__(index)


class WideOrTests(unittest.TestCase):
    def test_bounds_round_outward_in_enumeration_order(self):
        backend = load_backend()
        tiny = 2.0 ** -54
        bounds = [tiny, 0.0, 1.0, 0.0, tiny]
        order = [2, 4, 0, 1, 3]
        suffix = backend._upper_bound_suffixes(bounds, order)
        self.assertEqual(suffix[-3:], [0.0, 0.0, 0.0])
        self.assertEqual(backend._upper_bound_suffixes([0.0, 1.0], [1, 0]), [1.0, 0.0, 0.0])
        exact = Fraction()
        for i in range(len(order) - 1, -1, -1):
            exact += Fraction.from_float(bounds[order[i]])
            self.assertGreaterEqual(Fraction.from_float(suffix[i]), exact)

    def test_survivors_reads_linear_number_of_child_bounds(self):
        backend = load_backend()
        kids = [("t", f"absent{i}") for i in range(512)]
        # No postings: theta stays unset and the loop has to visit every child.
        ranker = backend.FastOr(backend.Gen([], 2, 65535), [], kids, 2, 65535)
        ranker.ubs = CountingBounds(ranker.ubs)
        self.assertEqual(ranker.survivors(1)[0], [])
        self.assertLessEqual(ranker.ubs.reads, 2 * len(kids))

    def test_wide_mixed_query_keeps_generic_output_bytes(self):
        self.addCleanup(clean_environ().stop)
        env = dict(os.environ, SESSION_RANK="bm25")
        rows = [
            doc_row(i, text)
            for i, text in enumerate(["alpha beta anchor", "alpha x beta", "gamma delta", "anchor anchor"] * 8)
        ]
        query = " OR ".join(['"alpha beta"', "(gamma AND delta)", "anchor"] + [f"absent{i}" for i in range(497)])
        with tempfile.TemporaryDirectory(prefix="session-search-wide-or-") as tmp:
            docs, index = Path(tmp, "docs.jsonl"), str(Path(tmp, "index"))
            write_docs(docs, rows)
            code, _, err = run_backend("build", str(docs), index, env=env)
            self.assertEqual(code, 0, err)
            args = ("query", index, "10", query, "--group-by", "doc")
            want = run_backend(*args, env=dict(env, SESSION_GEN_SHIPPED="1"))
            got = run_backend(*args, env=dict(env, SESSION_GEN_K="2", SESSION_PROX_STATS="1"))
        self.assertEqual(want[0], 0, want[2])
        self.assertEqual(got[:2], want[:2], got[2])
        self.assertEqual(len(got[1]), 10)
        self.assertNotIn("alpha x beta", "\n".join(got[1]))
        self.assertTrue(any("rounds" in json.loads(line) for line in got[2].splitlines() if line.startswith("{")))


if __name__ == "__main__":
    unittest.main()
