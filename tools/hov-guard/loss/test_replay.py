"""Run with python3 -B -m unittest discover -s tools/hov-guard/loss."""

import itertools
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from replay import Entry, Finding, Inventory, cleanup, planned_loss
from trial import identity, plan_cases, snapshot, suite_cases


class LossTests(unittest.TestCase):
    def test_contrasts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            cases = [*suite_cases(Path(temp)), *plan_cases()]
        self.assertEqual(len({case.name for case in cases}), 18)
        for request in {case.request for case in cases}:
            group = [case for case in cases if case.request == request]
            self.assertEqual({case.expected for case in group}, set(Finding))
            for case in group:
                with self.subTest(case=case.name):
                    self.assertEqual(case.observed, case.expected)

    def test_link_is_opaque(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            link = root / "loop"
            link.symlink_to(root)
            inventory = Inventory(frozenset(map(identity, [root, link])), frozenset())
            self.assertEqual(cleanup(snapshot(root), inventory), Finding.UNKNOWN)

    def test_all_descendants_matter(self) -> None:
        owned = (1, 1)
        peer = (1, 2)
        unknown = (2, 1)
        inventory = Inventory(frozenset({owned}), frozenset({peer}))
        branch = Entry(owned, (Entry(unknown),))
        self.assertEqual(cleanup(branch, inventory), Finding.UNKNOWN)
        hidden = replace(branch, children=(Entry(unknown, (Entry(peer),)),))
        self.assertEqual(cleanup(hidden, inventory), Finding.EXPOSED)

    def test_replacement_checks_both_names_of_moved_object(self) -> None:
        old = ("p", "old", "id")
        new = ("p", "new", "id")
        row = {
            "provider_name": "p",
            "mode": "managed",
            "address": "new",
            "previous_address": "old",
        }
        base = {"format_version": "1.2", "complete": True, "errored": False}
        for actions in (["delete", "create"], ["create", "delete"]):
            moved = dict(row, change={"actions": actions, "before": {"id": "id"}})
            plan = dict(base, resource_changes=[moved])
            for owned, saved, expected in [
                ((new,), (old,), Finding.EXPOSED),
                ((old,), (new,), Finding.EXPOSED),
                ((new,), (), Finding.UNKNOWN),
                ((old,), (), Finding.UNKNOWN),
                ((new, old), (), Finding.CONTAINED),
                ((new,), (("p", "old", "other"),), Finding.UNKNOWN),
            ]:
                inventory = Inventory(frozenset(owned), frozenset(saved))
                with self.subTest(actions=actions, inventory=inventory):
                    self.assertEqual(planned_loss(plan, inventory), expected)
            for key in ("address", "previous_address"):
                for value in (None, "", ["bad"]):
                    partial = dict(base, resource_changes=[moved | {key: value}])
                    both = frozenset((old, new))
                    self.assertEqual(
                        planned_loss(partial, Inventory(both, frozenset())),
                        Finding.UNKNOWN,
                    )
                    self.assertEqual(
                        planned_loss(partial, Inventory(frozenset(), both)),
                        Finding.EXPOSED,
                    )

    def test_mixed_plan_cannot_hide_protected_delete(self) -> None:
        inventory = Inventory(
            frozenset({("p", "worker", "id")}), frozenset({("p", "saved", "id")})
        )
        row = {
            "provider_name": "p",
            "mode": "managed",
            "address": "worker",
            "change": {"actions": ["delete"], "before": {"id": "id"}},
        }
        base = {"format_version": "1.2", "complete": True, "errored": False}
        protected = dict(row, address="saved")
        for rows in itertools.permutations([None, row, protected]):
            plan = dict(base, resource_changes=list(rows))
            self.assertEqual(planned_loss(plan, inventory), Finding.EXPOSED)
            self.assertEqual(
                planned_loss(dict(plan, complete=False), inventory), Finding.EXPOSED
            )
        plan = dict(base, resource_changes=[row])
        self.assertEqual(planned_loss(plan, inventory), Finding.CONTAINED)
        malformed: list[dict[str, object]] = [
            {"format_version": "2.0"},
            {"complete": 1},
            {"errored": True},
            {"deferred_changes": [row]},
            {"resource_changes": None},
            {"resource_changes": [row, None]},
            {"resource_changes": [dict(row, provider_name="elsewhere")]},
            {"resource_changes": [dict(row, change={"actions": ["forget"]})]},
            {"resource_changes": [dict(row, change={"actions": "delete"})]},
            {
                "resource_changes": [
                    dict(row, change={"actions": ["delete"], "before": {"id": []}})
                ]
            },
        ]
        for change in malformed:
            with self.subTest(change=change):
                self.assertEqual(
                    planned_loss(plan | change, inventory), Finding.UNKNOWN
                )


if __name__ == "__main__":
    unittest.main()
