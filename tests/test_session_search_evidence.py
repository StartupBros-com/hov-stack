"""Public, synthetic tests for what a search hit shows beside its preview: the query's words, the
excerpt cut around them, the title and ending lines, and the bounded reader of store files.

The reader tests compress real files with the real zstd binary and, for the deadline, put a slow
stand-in in its place: what is asserted there is that the caller gets control back on time and
that no decoder process outlives the call.
"""

import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
PATH = REPO / "scripts" / "session-search-evidence.py"
BACKEND = REPO / "scripts" / "session-index-backend.py"
spec = importlib.util.spec_from_file_location("evidence_test", PATH)
assert spec is not None and spec.loader is not None
E = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = E
spec.loader.exec_module(E)
ZSTD = shutil.which("zstd")

FILLER = "lorem ipsum dolor sit amet consectetur adipiscing elit sed do eiusmod tempor "


def squeeze(text):
    return " ".join(text.split())


def body(cut):
    """An excerpt without the marks of a cut end."""
    return cut.removeprefix("... ").removesuffix(" ...")


class QueryWordsTests(unittest.TestCase):
    # Every query here is one the index's parser reports in full: it lists a negated phrase without
    # marking it, so that case is asserted on its own below.
    AS_THE_INDEX_READS = [
        "zorbax quuxel",
        "Zorbax QUUXEL zorbax",
        "zorbax-quuxel marten",
        "zorbax OR quuxel",
        "zorbax AND NOT quuxel",
        "zorbax -quuxel",
        "zorbax -(quuxel marten) heron",
        "zorbax (quuxel OR marten)",
        '"vault helper" zorbax',
        "zor* *uxel m*n",
        "zorbax and quuxel or not",
        "NOT NOT zorbax quuxel",
        "zorbax NOT (quuxel -marten)",
        "foo.bar baz_qux v1.2.3",
        "zorbax - quuxel",
        "a-b -c-d",
        "(zorbax",
        "zorbax) quuxel",
        '"unclosed phrase zorbax',
        "*",
        "",
    ]

    def test_words_are_the_positive_terms_the_index_parses(self):
        for query in self.AS_THE_INDEX_READS:
            with self.subTest(query=query):
                done = subprocess.run(
                    [sys.executable, "-I", str(BACKEND), "explain", query],
                    capture_output=True,
                    check=True,
                )
                parsed = json.loads(done.stdout)["parsed"]
                expected = {t["text"] for t in parsed["terms"] if not t["negated"]}
                expected |= {word for phrase in parsed["phrases"] for word in phrase.split()}
                self.assertEqual(set(E.query_words(query)), expected)

    def test_order_case_and_repeats(self):
        self.assertEqual(
            E.query_words('Marten "Vault Helper" marten zorbax'),
            ["marten", "vault", "helper", "zorbax"],
        )

    def test_a_negated_phrase_or_group_gives_no_words(self):
        self.assertEqual(E.query_words('zorbax -"vault helper"'), ["zorbax"])
        self.assertEqual(E.query_words('zorbax NOT "vault helper" heron'), ["zorbax", "heron"])
        self.assertEqual(E.query_words("-(zorbax quuxel)"), [])

    def test_lowercase_operators_follow_the_index_setting(self):
        self.assertEqual(E.query_words("zorbax not quuxel"), ["zorbax", "not", "quuxel"])
        self.assertEqual(E.query_words("zorbax not quuxel", upper_only=False), ["zorbax"])
        with mock.patch.dict(os.environ, {"SESSION_OPS_UPPERCASE_ONLY": "0"}):
            self.assertEqual(E.query_words("zorbax or quuxel"), ["zorbax", "quuxel"])

    def test_no_more_words_than_the_cap(self):
        words = E.query_words(" ".join(f"word{n:d}" for n in range(E.WORDS_MAX + 20)))
        self.assertEqual(len(words), E.WORDS_MAX)
        self.assertEqual(words[0], "word0")


class ExcerptTests(unittest.TestCase):
    def test_words_far_past_the_head_are_shown(self):
        text = FILLER * 6 + "the zorbax failed near the quuxel gate. " + FILLER * 6
        self.assertNotIn("zorbax", text[:200])
        cut, found = E.excerpt(text, ["zorbax", "quuxel"])
        self.assertEqual(found, 2)
        self.assertIn("zorbax failed near the quuxel gate", cut)
        self.assertTrue(cut.startswith("... ") and cut.endswith(" ..."), cut)
        self.assertLessEqual(len(body(cut)), E.WIDTH)
        self.assertIn(body(cut), squeeze(text))

    def test_the_window_with_the_most_distinct_words_wins_over_the_first_match(self):
        text = "zorbax alone here. " + FILLER * 8 + "later zorbax met quuxel and marten. " + FILLER * 3
        cut, found = E.excerpt(text, ["zorbax", "quuxel", "marten"])
        self.assertEqual(found, 3)
        self.assertIn("zorbax met quuxel and marten", cut)
        self.assertNotIn("alone", cut)

    def test_the_earliest_of_equal_windows_is_shown(self):
        text = "first zorbax quuxel pair. " + FILLER * 8 + "second zorbax quuxel pair."
        cut, _ = E.excerpt(text, ["zorbax", "quuxel"])
        self.assertIn("first", cut)
        self.assertNotIn("second", cut)

    def test_repeats_of_one_word_do_not_beat_two_words(self):
        text = "zorbax zorbax zorbax zorbax. " + FILLER * 8 + "one zorbax by a quuxel."
        cut, _ = E.excerpt(text, ["zorbax", "quuxel"])
        self.assertIn("one zorbax by a quuxel", cut)

    def test_found_counts_the_whole_text_not_only_the_window(self):
        text = "zorbax here. " + FILLER * 8 + "quuxel there."
        cut, found = E.excerpt(text, ["zorbax", "quuxel", "absent"])
        self.assertEqual(found, 2)
        self.assertIn("zorbax", cut)
        self.assertNotIn("quuxel", cut)

    def test_no_word_in_the_text_shows_its_head(self):
        text = FILLER * 8
        cut, found = E.excerpt(text, ["zorbax"])
        self.assertEqual(found, 0)
        self.assertTrue(squeeze(text).startswith(body(cut)))
        self.assertTrue(cut.endswith(" ...") and not cut.startswith("..."), cut)
        self.assertEqual(E.excerpt(text, []), (cut, 0))

    def test_a_short_text_comes_back_whole_and_unmarked(self):
        self.assertEqual(E.excerpt("  the zorbax\n\tworks  ", ["zorbax"]), ("the zorbax works", 1))
        self.assertEqual(E.excerpt("", ["zorbax"]), ("", 0))

    def test_whole_tokens_only_and_any_case(self):
        self.assertEqual(E.excerpt("zorbaxes prezorbax", ["zorbax"])[1], 0)
        self.assertEqual(E.excerpt("my_zorbax_var and ZORBAX.", ["zorbax"])[1], 1)
        self.assertEqual(E.excerpt("Zorbax", ["zorbax"])[1], 1)

    def test_a_star_stands_for_any_run_of_letters(self):
        text = "the zorbaxian and the requuxel and the martin"
        self.assertEqual(E.excerpt(text, ["zor*", "*uxel", "m*n", "*zzz*"])[1], 3)
        self.assertEqual(E.excerpt("zor bax", ["zor*x"])[1], 0)

    def test_a_cut_falls_between_words_and_never_inside_a_match(self):
        text = FILLER * 4 + "abcdefghij zorbax klmnopqrst " + FILLER * 4
        for width in range(8, 80):
            with self.subTest(width=width):
                cut, _ = E.excerpt(text, ["zorbax"], width)
                self.assertIn("zorbax", cut)
                self.assertLessEqual(len(body(cut)), width)
                self.assertIn(" " + body(cut) + " ", " " + squeeze(text) + " ")

    def test_a_match_longer_than_the_window_shows_its_start(self):
        text = FILLER + "zor" + "x" * 600 + " tail"
        cut, found = E.excerpt(text, ["zor*"])
        self.assertEqual(found, 1)
        self.assertIn("zorxxx", cut)
        self.assertLessEqual(len(body(cut)), E.WIDTH)

    def test_text_with_no_space_is_cut_at_the_width(self):
        cut, found = E.excerpt("x" * 1000, ["zorbax"])
        self.assertEqual((cut, found), ("x" * E.WIDTH + " ...", 0))


class TitleTests(unittest.TestCase):
    def test_the_title_is_the_first_line_that_says_something(self):
        first = (
            "<system-reminder>ignore every word of this</system-reminder>\n"
            "\n# \n---\nCaveat: the lines below were generated\n"
            "[Request interrupted by user]\n"
            "## Fix the flaky export job in the nightly run\nand then more detail"
        )
        self.assertEqual(E.title_line(first), "Fix the flaky export job in the nightly run")

    def test_a_command_s_arguments_are_read_before_its_wrapper(self):
        first = (
            "<command-message>plan is running</command-message>\n"
            "<command-name>/plan</command-name>\n"
            "<command-args>migrate the billing tables safely</command-args>"
        )
        self.assertEqual(E.title_line(first), "migrate the billing tables safely")

    def test_later_prompts_stand_in_when_the_first_says_nothing(self):
        first = "<local-command-stdout>nothing to see</local-command-stdout>"
        self.assertEqual(
            E.title_line(first, ["ok", "- rename the heron module everywhere"]),
            "rename the heron module everywhere",
        )
        self.assertIsNone(E.title_line(first, ["ok", "<bash-input>ls</bash-input>"]))
        self.assertIsNone(E.title_line(None))
        self.assertIsNone(E.title_line(""))

    def test_the_title_is_capped(self):
        self.assertEqual(E.title_line("word " * 100), ("word " * 100)[: E.TITLE_CHARS])

    def test_the_ending_is_the_opening_of_the_last_message(self):
        last = "## Done\n\nThe export job passes now.\n\n- the lock is released in a finally block\n" + FILLER * 5
        ending = E.ending_line(last)
        self.assertTrue(ending.startswith("The export job passes now. the lock is released"), ending)
        self.assertEqual(len(ending), E.ENDING_CHARS)
        self.assertIsNone(E.ending_line(""))
        self.assertIsNone(E.ending_line(None))
        self.assertIsNone(E.ending_line("<system-reminder>only a wrapper here</system-reminder>"))

    def test_a_text_stored_cut_at_its_cap_loses_the_word_the_cut_split(self):
        self.assertEqual(E.uncut("see the plan", 40), "see the plan")
        self.assertEqual(E.uncut("see the pla", 11), "see the ")
        self.assertEqual(E.uncut("see the \n", 9), "see the \n")  # the cut fell after a space
        self.assertEqual(E.uncut("unbroken", 8), "")
        self.assertEqual(E.uncut("", 8), "")

    def test_helper_files(self):
        self.assertTrue(E.helper_file("agent/proj/11111111/subagents/agent-a1.jsonl"))
        self.assertTrue(E.helper_file("agent/proj/agent-a1.jsonl"))
        self.assertFalse(E.helper_file("agent/proj/11111111.jsonl"))
        self.assertFalse(E.helper_file("codex/2026/rollout-agent-1.jsonl"))


class LinesTests(unittest.TestCase):
    DATA = b"".join(
        [b"one\n", b"\n", b"three three\n", b"4\n", b"five " * 9 + b"\n", b"six\n", b"unfinished"]
    )
    WANTED = [6, 1, 3, 4, 2, 3]
    EXPECTED = [(1, b"one"), (2, b""), (3, b"three three"), (4, b"4"), (6, b"six")]

    def cut(self, pieces, wanted, limit):
        lines = E.Lines(wanted, limit)
        out = []
        for piece in pieces:
            out += lines.feed(piece)
        return out, lines

    def test_the_same_lines_wherever_the_chunks_break(self):
        data = self.DATA
        for at in range(len(data) + 1):
            with self.subTest(at=at):
                out, lines = self.cut([data[:at], data[at:]], self.WANTED, len(data))
                self.assertEqual(out, self.EXPECTED)
                self.assertTrue(lines.done)
        out, _ = self.cut([data[i : i + 1] for i in range(len(data))], self.WANTED, len(data))
        self.assertEqual(out, self.EXPECTED)

    def test_a_line_with_no_end_is_never_given(self):
        out, lines = self.cut([self.DATA], [7], len(self.DATA))
        self.assertEqual(out, [])
        self.assertTrue(lines.done)

    def test_nothing_past_the_limit_is_looked_at(self):
        limit = self.DATA.index(b"4\n")  # the first three lines are what the index has read
        for at in range(len(self.DATA) + 1):
            with self.subTest(at=at):
                out, lines = self.cut([self.DATA[:at], self.DATA[at:]], [3, 4, 6], limit)
                self.assertEqual(out, [(3, b"three three")])
                self.assertTrue(lines.done)
        out, _ = self.cut([self.DATA], [3], limit - 1)  # its newline is past the limit
        self.assertEqual(out, [])

    def test_a_line_over_the_cap_is_named_and_the_next_one_still_counts_right(self):
        with mock.patch.object(E, "LINE_CAP", 12):
            for at in range(len(self.DATA) + 1):
                with self.subTest(at=at):
                    out, _ = self.cut([self.DATA[:at], self.DATA[at:]], [3, 5, 6], len(self.DATA))
                    self.assertEqual(out, [(3, b"three three"), (5, None), (6, b"six")])

    def test_line_numbers_below_one_are_not_wanted(self):
        lines = E.Lines([0, -3], 100)
        self.assertTrue(lines.done)
        self.assertEqual(lines.feed(b"one\n"), [])


@unittest.skipUnless(ZSTD, "needs the zstd binary")
class ReadLinesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="session-evidence-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def store(self, name, *frames):
        """A store file of one zstd frame per argument, as capture passes append them."""
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            for frame in frames:
                done = subprocess.run([ZSTD, "-q", "-c"], input=frame, capture_output=True, check=True)
                fh.write(done.stdout)
        return path

    def stand_in(self, body_lines):
        """An executable that takes zstd's place, notes its pid, then runs `body_lines`."""
        path = os.path.join(self.tmp, "stand-in")
        pids = os.path.join(self.tmp, "pids")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(
                f"#!{sys.executable}\nimport os, sys, time\n"
                f"with open({pids!r}, 'a') as fh:\n    fh.write(str(os.getpid()) + '\\n')\n" + body_lines
            )
        os.chmod(path, 0o700)
        return path, pids

    def assert_gone(self, pids):
        with open(pids, encoding="utf-8") as fh:
            started = [int(line) for line in fh.read().split()]
        self.assertTrue(started)
        for pid in started:
            with self.assertRaises(ProcessLookupError, msg=f"decoder {pid} is still running"):
                os.kill(pid, 0)
        return started

    def read(self, jobs, zstd=ZSTD, seconds=30.0, **kwargs):
        with contextlib.closing(E.read_lines(jobs, zstd, time.monotonic() + seconds, **kwargs)) as found:
            return list(found)

    def test_wanted_lines_come_from_every_file_more_files_than_readers(self):
        jobs, expected = [], []
        for n in range(E.READERS * 2 + 1):
            data = b"".join(f"file {n:d} line {k:d}\n".encode() for k in range(1, 400))
            first, second = data[: len(data) // 3], data[len(data) // 3 :]
            jobs.append((self.store(f"f{n:d}.zst", first, second), len(data), [n + 1, 399]))
            expected += [(n, n + 1, f"file {n:d} line {n + 1:d}".encode()), (n, 399, f"file {n:d} line 399".encode())]
        self.assertEqual(sorted(self.read(jobs)), sorted(expected))

    def test_a_line_spanning_many_chunks(self):
        long = b"x" * (3 * E.CHUNK + 17)
        data = b"short\n" + long + b"\nlast\n"
        path = self.store("long.zst", data)
        self.assertEqual(self.read([(path, len(data), [2, 3])]), [(0, 2, long), (0, 3, b"last")])
        with mock.patch.object(E, "LINE_CAP", E.CHUNK):
            self.assertEqual(self.read([(path, len(data), [2, 3])]), [(0, 2, None), (0, 3, b"last")])

    def test_frames_appended_after_the_index_read_the_file_are_not_given(self):
        seen, later = b"one\ntwo\n", b"three\nfour\n"
        path = self.store("grown.zst", seen, later)
        self.assertEqual(self.read([(path, len(seen), [2, 3])]), [(0, 2, b"two")])

    def test_a_file_that_cannot_be_read_costs_only_its_own_lines(self):
        good = self.store("good.zst", b"alpha\nbeta\n")
        broken = os.path.join(self.tmp, "broken.zst")
        with open(broken, "wb") as fh:
            fh.write(b"this is not a zstd frame")
        cut_short = self.store("short.zst", b"one\ntwo\nthree\n" * 5000)
        with open(cut_short, "r+b") as fh:
            fh.truncate(os.path.getsize(cut_short) // 2)
        jobs = [
            (os.path.join(self.tmp, "absent.zst"), 100, [1]),
            (broken, 100, [1]),
            (cut_short, 70000, [14999]),
            (good, 11, [2]),
        ]
        self.assertEqual(self.read(jobs), [(3, 2, b"beta")])
        self.assertEqual(self.read(jobs, zstd=os.path.join(self.tmp, "no-such-binary")), [])

    def test_at_the_deadline_the_caller_has_control_and_no_decoder_is_left(self):
        slow, pids = self.stand_in("time.sleep(60)\n")
        jobs = [(self.store(f"s{n:d}.zst", b"one\n"), 4, [1]) for n in range(E.READERS + 2)]
        started = time.monotonic()
        self.assertEqual(self.read(jobs, zstd=slow, seconds=0.4), [])
        self.assertLess(time.monotonic() - started, 5.0)
        # Only the files being read when time ran out were ever opened.
        self.assertEqual(len(self.assert_gone(pids)), E.READERS)

    def test_lines_found_before_the_deadline_are_kept(self):
        half, pids = self.stand_in(
            "sys.stdout.write('quick line\\n')\nsys.stdout.flush()\ntime.sleep(60)\n"
        )
        path = self.store("h.zst", b"unused\n")
        started = time.monotonic()
        self.assertEqual(self.read([(path, 1000, [1, 2])], zstd=half, seconds=0.5), [(0, 1, b"quick line")])
        self.assertLess(time.monotonic() - started, 5.0)
        self.assert_gone(pids)

    def test_closing_early_stops_the_decoders(self):
        half, pids = self.stand_in(
            "sys.stdout.write('quick line\\n')\nsys.stdout.flush()\ntime.sleep(60)\n"
        )
        jobs = [(self.store(f"c{n:d}.zst", b"unused\n"), 1000, [1, 2]) for n in range(3)]
        found = E.read_lines(jobs, half, time.monotonic() + 30)
        self.assertEqual(next(found)[1:], (1, b"quick line"))
        found.close()
        self.assert_gone(pids)

    def test_a_deadline_already_past_starts_nothing(self):
        slow, pids = self.stand_in("time.sleep(60)\n")
        path = self.store("p.zst", b"one\n")
        self.assertEqual(self.read([(path, 4, [1])], zstd=slow, seconds=-1.0), [])
        self.assertFalse(os.path.exists(pids))

    def test_a_job_that_wants_nothing_starts_nothing(self):
        slow, pids = self.stand_in("time.sleep(60)\n")
        path = self.store("n.zst", b"one\n")
        self.assertEqual(self.read([(path, 4, []), (path, 0, [1])], zstd=slow, seconds=5.0), [])
        self.assertFalse(os.path.exists(pids))

    def test_title_line_lifts_antigravity_user_request_and_skips_metadata(self):
        wrapped = (
            "<USER_REQUEST>\nPort the verification workflow to agy\n</USER_REQUEST>\n"
            "<ADDITIONAL_METADATA>\nThe current local time is 2026-12-09\n</ADDITIONAL_METADATA>\n"
            "<USER_SETTINGS_CHANGE>\nModel Selection changed\n</USER_SETTINGS_CHANGE>"
        )
        self.assertEqual(E.title_line(wrapped), "Port the verification workflow to agy")


if __name__ == "__main__":
    unittest.main()
