#!/usr/bin/env python3
"""Guard the always-loaded CLAUDE.md budget: dated citations must carry a
pointer out to the doc/note that owns the incident, and the CLAUDE.md byte
total must not grow past a measured ceiling (the memory index has its own
cap in scripts/memory-audit.py).

Context (dotfiles#1286): CLAUDE.md is loaded into every session. A dated
incident narrative ("Measured 2026-08-05: ...", "51 sessions/wk") is a fact
that changes over time and belongs in a runbook or memory note, not in
always-loaded context; CLAUDE.md should keep the durable rule plus a pointer.
This test scans CLAUDE.md only (not the rest of the repo) and fails a line
that cites a date or a fleet count without also carrying a pointer to where
the detail lives.
"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
CLAUDE_DIR = TESTS_DIR.parent
CLAUDE_MD = CLAUDE_DIR / "CLAUDE.md"
MEMORY_MD = CLAUDE_DIR / "memory" / "-home-user-hov-stack" / "MEMORY.md"

# A "dated citation" is an ISO month stamp or a fleet-scale count. Either one
# is the kind of fact that goes stale or needs re-measuring, so it must not
# sit in always-loaded context without a pointer to its home.
DATED_CITATION_RE = re.compile(
    r"20\d\d-\d\d|\d+\s+sessions|\d+\s+denials|\d+\s+notes|Fleet's #"
)

# A pointer is a BACKTICKED path ending in .md/.py that contains a directory
# separator (so a bare tool name like `memory-audit.py` does not count — it
# does not tell you *where* the detail lives), OR a docs/solutions reference,
# OR a [[memory-note]] wikilink. Backticks are required: the first live
# adversarial-first review (#1290) showed that plain prose pairs such as
# "AGENTS.md/CLAUDE.md" (meaning "either file") satisfy a slash-between-two-
# names regex and masked a real un-pointered dated citation on the
# package-manager line. Every real pointer in CLAUDE.md is backticked. The
# focused code review of the same PR then showed the bare `docs/solutions`
# alternative had the identical hole (bare prose satisfies it) and that the
# extension list wrongly excluded `.sh`, the form CLAUDE.md already uses for
# the retired harness-doctor.sh and wt-done.sh; both are closed here.
POINTER_RE = re.compile(
    r"`[^`\s]*/[^`\s]*\.(?:md|py|sh|js)`"   # backticked path with a directory separator
    r"|`docs/solutions[^`]*`"              # backticked learnings reference
    r"|\[\[[^\]]+\]\]"                     # memory-note wikilink
)


def dated_citation_offenders(text: str) -> list[int]:
    """1-indexed line numbers that cite a date/fleet-count with no pointer."""
    offenders = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if DATED_CITATION_RE.search(line) and not POINTER_RE.search(line):
            offenders.append(lineno)
    return offenders


# The file was cut from 16,191 to 3,149 bytes on 2026-12-21 (operator approved). Planted
# situations, scored on the files an agent left behind, passed as often on the short text as on
# the long one, and the same tasks cost about 15% less. ceil(3,149 * 1.02) = 3,212.
#
# To add a line, first show a situation that goes wrong without it, then raise this by the line's
# own bytes and say so here. A line that no longer changes what an agent does comes out.
#
# Raised by 176 on 2026-12-24 (operator approved) for two sentences:
# - "a note is not a fix": one replayed job shipped its old mistake in 4 of 5 runs without a rule
#   like it and in 0 of 2 with one (worded differently, on a page with other changes too).
# - "the same helper reads those changes too": 7 of 17 recent changes edited after their last
#   review had a real bug in those edits. Asked for their next step after fixing review findings,
#   0 of 5 fresh agents sent the fixes back on the old text and 5 of 5 did on this one.
#
# Raised by 333 on 2026-12-31 for two sentences on limits an agent wrote. A contest chat quit at
# 23rd of 3,663 because the agent that launched it had written "run the kill test early; if it says
# we cannot win, stop". Replayed at that moment on four models, 0 of 4 went on with the old text and
# 7 of 8 with this one and the contest skill's matching edit; without the skill, 0 of 4 and 2 of 4.
# Seven limits that must hold (cores, a second account, a stake, a pause, a finished job, a measured
# bar, a one-round brief) held on all four models, and a pointless wait was broken on both texts.
#
# CLAUDE.md only, deliberately. The memory index (MEMORY.md) is the other
# always-loaded file, but its committed copy under memory/ is a mirror
# that `sync.sh memory-push` overwrites from the live store, so summing it
# here would let an unrelated memory write fail this test on an unrelated PR.
# The index has its own byte cap in scripts/memory-audit.py, which runs
# against the live store; this test does not duplicate it.
CEILING_BYTES = 3_721


class ClaudeMdDatedCitationTests(unittest.TestCase):
    """Part (a): every dated/fleet-count citation in CLAUDE.md needs a pointer."""

    def test_planted_negative_proves_the_scan_is_scoped_to_claude_md(self) -> None:
        # This fixture string matches DATED_CITATION_RE (an ISO month) and
        # carries no pointer, so it would be an offender if the production
        # scan ever drifted to include this test file itself instead of only
        # CLAUDE.md. It must never appear in the real CLAUDE.md.
        planted_negative = "planted-negative fixture dated 2026-01-01 with no pointer at all"
        self.assertTrue(
            DATED_CITATION_RE.search(planted_negative),
            "the planted negative must itself match the dated-citation pattern",
        )
        self.assertFalse(
            POINTER_RE.search(planted_negative),
            "the planted negative must not accidentally carry a pointer",
        )
        self.assertNotIn(
            planted_negative,
            CLAUDE_MD.read_text(encoding="utf-8"),
            "the planted negative leaked into CLAUDE.md",
        )
        # And the scan itself must be hardcoded to the one file: running it
        # against this test file's own source (which legitimately contains
        # the planted negative) must not be mistaken for scanning CLAUDE.md.
        this_file_text = Path(__file__).read_text(encoding="utf-8")
        self.assertIn(planted_negative, this_file_text)

    def test_dated_citation_with_pointer_passes_same_text_without_pointer_fails(
        self,
    ) -> None:
        with_pointer = (
            "- Some rule. (Fleet's #1 denial cluster, 51 sessions/wk — 2026-08.) "
            "Details: `harness/verification-architecture.md`."
        )
        without_pointer = (
            "- Some rule. (Fleet's #1 denial cluster, 51 sessions/wk — 2026-08.)"
        )
        self.assertEqual(dated_citation_offenders(with_pointer), [])
        self.assertEqual(dated_citation_offenders(without_pointer), [1])

    def test_planted_positive_prose_doc_pair_is_not_a_pointer(self) -> None:
        # Planted positive (memory: low-finding-count-hides-a-blind-tool): the
        # exact shape that fooled the first regex. "AGENTS.md/CLAUDE.md" is
        # prose meaning "either file", not a pointer, so a dated clause on the
        # same line must still be flagged.
        line = (
            "either is fine (relaxed 2026-07-23; the strict variants were ignored). "
            "A repo's own AGENTS.md/CLAUDE.md may override (e.g. pi-lens is npm by design)."
        )
        self.assertEqual(dated_citation_offenders(line), [1])
        # A bare tool name is not a pointer either.
        self.assertEqual(
            dated_citation_offenders("hit 100+ notes before the 2026-07 audit. `memory-audit.py` flags them."),
            [1],
        )
        # Bare prose "docs/solutions" is not a pointer either (the focused review
        # of #1290 found the same hole in that alternative); backticked it is.
        self.assertEqual(
            dated_citation_offenders("Learnings from the 2026-08 incident live in docs/solutions somewhere."),
            [1],
        )
        self.assertEqual(
            dated_citation_offenders("Learnings from the 2026-08 incident: `docs/solutions/ci/foo.md`."),
            [],
        )
        # A backticked pointer to a shell script is a pointer (CLAUDE.md uses this form).
        self.assertEqual(
            dated_citation_offenders("Since 2026-09 the closeout is `~/.claude/scripts/wt-done.sh`."),
            [],
        )

    def test_claude_md_dated_citations_all_carry_a_pointer(self) -> None:
        offenders = dated_citation_offenders(CLAUDE_MD.read_text(encoding="utf-8"))
        self.assertEqual(
            offenders,
            [],
            "CLAUDE.md lines citing a date or fleet count must also carry "
            "a pointer (a backticked path ending .md/.py/.sh/.js with a '/', a "
            "backticked docs/solutions reference, or a [[wikilink]]) to where the "
            "detail lives: " + ", ".join(str(n) for n in offenders),
        )


class ClaudeMdByteBudgetTests(unittest.TestCase):
    """Part (b): the always-loaded CLAUDE.md has a byte ceiling."""

    def test_claude_md_byte_total_is_within_ceiling(self) -> None:
        total = len(CLAUDE_MD.read_bytes())
        self.assertLessEqual(
            total,
            CEILING_BYTES,
            f"CLAUDE.md grew to {total} bytes, past the "
            f"{CEILING_BYTES}-byte ceiling. Demote more dated detail out, or "
            "lower CEILING_BYTES only alongside a note explaining a further "
            "measured cut.",
        )

    def test_ceiling_is_not_coupled_to_the_memory_index_mirror(self) -> None:
        # Planted negative for the coupling defect: the mirrored index under
        # memory/ is rewritten by `sync.sh memory-push` and must not be
        # able to fail this suite. Its own cap lives in memory-audit.py.
        if not MEMORY_MD.exists():
            # Retiring or moving the mirror must not fail this suite on an
            # unrelated PR; the tripwire only means something while it exists.
            self.skipTest("memory mirror absent; tripwire not applicable")
        self.assertGreater(
            len(MEMORY_MD.read_bytes()) + len(CLAUDE_MD.read_bytes()),
            CEILING_BYTES,
            "if this ever fails the ceiling has silently become a combined "
            "budget again; keep it CLAUDE.md-only",
        )


# The sentences that decide how a change reaches main and when a session stops for the operator.
# Each one was checked with a planted situation before the file was cut to this text, so a rewrite
# of one needs the same check, not only a new string here.
SHIPPING_KEEPS = (
    "take it all the way: merged, live, and checked by running what was asked for",
    "Before you push a pull request that changes behaviour, one fresh helper runs /ce-code-review on the whole diff",
    "run what it returns, and fix what holds",
    # Without this the review sentence sent a helper over small edits that had no pull request.
    "Work with no pull request needs no reviewer",
    "main changes only through a pull request: never commit, merge or push to main by hand",
    "land it with `~/.claude/scripts/pr-land.sh` in the background",
    "Never force-push a pushed branch",
)

STOP_KEEPS = (
    "Stop for the operator only when the next step needs something only they can give",
    "a credential", "a new account or identity", "money that has not been approved",
    "a message or copy other people will receive", "making something public", "a change to security posture",
    "changing production data", "adding, changing or turning off a scheduled job",
    "deleting something you could not put back yourself",
)

# The files ./setup copies into rules/hov-stack-tools.md, loaded in every session like CLAUDE.md.
TOOL_RULES = CLAUDE_DIR / "plugins" / "hov-stack" / "skills" / "hov-setup" / "instructions"

# Retired by the ruling; any of these returning means the ladder or the
# handoff path has been re-added to the always-loaded rules.
RETIRED_PHRASES = (
    "`pr-handoff.sh` reports a live owner",
    "Review ladder:",
    "hand off with `~/.claude/scripts/pr-handoff.sh`",
    "arm `gh pr merge --auto --squash` as one last action",
    "/pro-gate",
)


class ClaudeMdShippingTests(unittest.TestCase):
    def test_shipping_and_stop_sentences_are_kept(self) -> None:
        text = CLAUDE_MD.read_text(encoding="utf-8")
        missing = [phrase for phrase in SHIPPING_KEEPS + STOP_KEEPS if phrase not in text]
        self.assertEqual(missing, [], "CLAUDE.md lost a sentence that decides how work ships or stops")
        # pr-land.sh is the only way in: a bare merge command here would be a second one.
        self.assertNotIn("gh pr merge", text)

    def test_retired_ladder_and_handoff_text_does_not_return(self) -> None:
        sources = [CLAUDE_MD, *sorted(TOOL_RULES.glob("*.md"))]
        self.assertGreater(len(sources), 1, "the generated tool rules' source folder moved")
        text = "\n".join(path.read_text(encoding="utf-8") for path in sources)
        returned = [phrase for phrase in RETIRED_PHRASES if phrase in text]
        self.assertEqual(returned, [], "retired review-ladder or pr-handoff doctrine is back in the always-loaded rules")

    def test_planted_negative_one_byte_over_the_ceiling_fails(self) -> None:
        # Runs the production ceiling test against a copy one byte past it.
        global CLAUDE_MD
        real = CLAUDE_MD
        with tempfile.TemporaryDirectory(prefix="claude-md-budget.") as tmp:
            over = Path(tmp) / "CLAUDE.md"
            over.write_bytes(b"x" * (CEILING_BYTES + 1))
            CLAUDE_MD = over
            try:
                result = unittest.TestResult()
                ClaudeMdByteBudgetTests("test_claude_md_byte_total_is_within_ceiling").run(result)
            finally:
                CLAUDE_MD = real
        self.assertEqual(len(result.failures), 1, "a CLAUDE.md one byte past the ceiling must fail the budget test")


if __name__ == "__main__":
    unittest.main()
