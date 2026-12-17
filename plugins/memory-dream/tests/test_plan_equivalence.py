"""Exercise both exact comparison paths and the single-read collector."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memory_dream import assemble, audit, config


def flagged(index: int, body: str) -> dict:
    return {"project": "p", "path": f"{index:02}.md", "body": body, "score": 1}


class PlanEquivalence(unittest.TestCase):
    def test_sensitive_component_before_both_caps(self):
        for n in (3, 32):
            with self.subTest(n=n), patch.object(config, "MERGE_JACCARD", 0.5):
                notes = [
                    flagged(0, "alpha bravo"),
                    flagged(1, "alpha bravo charlie delta"),
                    flagged(2, "charlie delta"),
                ]
                notes.extend(flagged(i, f"other{i}") for i in range(3, n))
                _, _, manual = assemble.build_clusters(
                    notes[::-1], {("p", "02.md")}, 1, 1
                )
                self.assertEqual(
                    manual,
                    [
                        {"project": "p", "path": f"{i:02}.md", "reason": "sensitive"}
                        for i in range(3)
                    ],
                )

    def test_singletons_contribute_to_union_and_rounding_matters(self):
        notes = [flagged(0, "alpha bravo"), flagged(1, "ALPHA alpha charlie")]
        notes.extend(flagged(i, "") for i in range(2, 32))
        for threshold, count in [
            (1 / 3, 31),
            (math.nextafter(1 / 3, 1.0), 32),
            (0.5, 32),
        ]:
            with (
                self.subTest(threshold=threshold),
                patch.object(config, "MERGE_JACCARD", threshold),
            ):
                groups, _, _ = assemble.build_clusters(notes, set(), 32, 32)
                self.assertEqual(len(groups), count)

    def test_mask_path_matches_fallback_including_cap_order(self):
        notes = [flagged(i, f"common group{i // 5} single{i}") for i in range(32)]
        masks = assemble._shared_masks([assemble.body_tokens(n["body"]) for n in notes])
        self.assertIsNotNone(masks)
        assert masks is not None
        self.assertEqual((masks[0] & masks[1]).bit_count(), 2)
        self.assertEqual((masks[0] & masks[5]).bit_count(), 1)
        args = (notes[::-1], {("p", "04.md")}, 2, 3)
        with patch.object(config, "MERGE_JACCARD", 0.5):
            with patch.object(assemble, "_shared_masks", return_value=masks) as encode:
                actual = assemble.build_clusters(*args)
            encode.assert_called_once()
            with patch.object(assemble, "_shared_masks", return_value=None):
                self.assertEqual(actual, assemble.build_clusters(*args))

    def test_many_distinct_words_bound_temporary_vocabulary(self):
        rows = [{f"note{i}word{j}" for j in range(1025)} for i in range(32)]
        self.assertIsNone(assemble._shared_masks(rows))

    def test_zero_threshold_requires_nonempty_union(self):
        with patch.object(config, "MERGE_JACCARD", 0.0):
            notes = [flagged(i, "!") for i in range(32)]
            self.assertEqual(len(assemble.build_clusters(notes, set(), 40, 40)[0]), 32)
            notes.append(flagged(32, "word"))
            self.assertEqual(len(assemble.build_clusters(notes, set(), 40, 40)[0]), 1)

    def test_very_wide_vocabulary_uses_sets_not_unbounded_masks(self):
        words = {f"word{i}" for i in range(16_385)}
        self.assertIsNone(
            assemble._shared_masks([words, words] + [set() for _ in range(30)])
        )
        notes = [flagged(i, " ".join(words) if i < 2 else "") for i in range(32)]
        with patch.object(config, "MERGE_JACCARD", 1.0):
            groups, _, _ = assemble.build_clusters(notes, set(), 32, 32)
            self.assertEqual([len(c["notes"]) for c in groups].count(2), 1)
            self.assertEqual(len(groups), 31)

    def test_shared_limit_independent_of_temporary_vocabulary(self):
        left = {f"left{i}" for i in range(8192)}
        right = {f"right{i}" for i in range(8192)}
        rows = [left, left, right, right] + [set() for _ in range(28)]
        self.assertIsNotNone(assemble._shared_masks(rows))
        right.add("extra")
        self.assertIsNone(assemble._shared_masks(rows))

    def test_plan_checks_the_collected_copy_and_the_live_copy(self):
        plain = "---\nname: note\ndescription: tiny\n---\noriginal\n"
        marked = plain.replace("name: note", "name: note\nprivate_key: marker")
        content = plain + "api_key: " + "x" * 20
        for before, after in (
            (marked, None),
            (marked, plain),
            (content, plain),
            (plain, marked),
        ):
            with self.subTest(before=before, after=after):
                self._check_changed_note(before, after)

    def _check_changed_note(self, before: str, after: str | None) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "live" / "p" / "memory"
            folder.mkdir(parents=True)
            note = folder / "a.md"
            note.write_text(before, encoding="utf-8")
            args = argparse.Namespace(
                live_root=root / "live",
                mirror_root=None,
                now=dt.date.today(),
                max_clusters=12,
                max_notes=8,
                shards_dir=root / "shards",
                out_file=str(root / "plan.json"),
            )
            original_scan = audit.scan_project_notes

            def scan_then_change(*args, **kwargs):
                records = original_scan(*args, **kwargs)
                if after is None:
                    note.rename(root / "moved.md")
                else:
                    note.write_text(after, encoding="utf-8")
                return records

            with (
                patch.object(
                    audit, "scan_project_notes", side_effect=scan_then_change
                ) as scan,
                patch.object(config, "pass_root", return_value=root / "passes"),
            ):
                self.assertEqual(assemble.run_plan(args), 0)
            scan.assert_called_once()
            plan = json.loads(Path(args.out_file).read_text(encoding="utf-8"))
            self.assertEqual(plan["clusters"], [])
            self.assertEqual(list(args.shards_dir.iterdir()), [])
            self.assertEqual(
                plan["manual_review"],
                [{"project": "p", "path": "a.md", "reason": "sensitive"}],
            )

    def test_collector_scores_the_same_records_it_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "p" / "memory"
            folder.mkdir(parents=True)
            (folder / "a.md").write_text(
                "---\nname: note\ndescription: tiny\n---\noriginal\n", encoding="utf-8"
            )
            with (
                patch.object(
                    audit, "scan_project_notes", wraps=audit.scan_project_notes
                ) as scan,
                patch.object(config, "pass_root", return_value=Path(tmp) / "passes"),
            ):
                rows = assemble.collect_flagged(Path(tmp), dt.date.today())
            scan.assert_called_once_with(folder)
            self.assertEqual([row["body"].strip() for row in rows], ["original"])
