"""Cross-binary checks on fixed local publishers, never on recorded commands."""

import hashlib
import json
import os
import select
import shutil
import subprocess as sp
import tempfile
import unittest
from pathlib import Path
from typing import Any

from recovery import BINARY, CUTS, ENV, interrupt, retry, validate

GUARD = BINARY.parent / "release" / "hov-guard"
STREAM = "0123456789abcdef0123456789abcdef"


class DecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        stat = self.root.stat()
        self.action = {
            "workspace": {"device": stat.st_dev, "inode": stat.st_ino},
            "count": 2,
            "writer": 1,
            "mode": "ok",
        }
        self.confirm = {"confirm": {"action": self.action, "until": 20}}
        self.begin = {"begin": {"grant": 1}}
        self.query: dict[str, Any] = {
            "grant": 1,
            "policy": "clear",
            "now": 10,
            "action": self.action,
        }
        # Independent encoding of the v1 publication key, not the checker's output.
        key = f"batch-v1 {STREAM} {stat.st_dev} {stat.st_ino} 1 2 2 ok 1"
        self.args = [hashlib.sha256(key.encode()).hexdigest()[:32], "2", "ok", "1"]

    def trace(self, *events: object) -> dict[str, Any]:
        return {
            "stream": STREAM,
            "through": len(events),
            "events": [{"seq": i, "event": e} for i, e in enumerate(events, 1)],
            "query": self.query,
        }

    def check(
        self, trace: dict[str, Any], *, observer: Path = BINARY
    ) -> dict[str, Any]:
        data = json.dumps({"version": 1, "publication": trace})
        result = sp.check_output(
            [GUARD, "check", "--observer", observer],
            cwd=self.root,
            env=ENV,
            input=data,
            text=True,
            timeout=10,
        )
        return dict(json.loads(result))

    def test_interrupted_publication(self) -> None:
        first = self.check(self.trace(self.confirm))
        self.assertEqual(first["decision"], "allow")
        self.assertEqual(first["operation_id"], self.args[0])
        self.assertFalse(list(self.root.iterdir()))
        interrupt(self.root, self.args, "published")
        validate(self.root, self.args)
        pending = self.trace(self.confirm, self.begin, {"text": "tool failed"})
        observed = self.check(pending)
        self.assertEqual(observed["decision"], "deny")
        self.assertEqual(observed["reason"], "already_published")
        self.assertEqual(observed["operation_id"], self.args[0])
        self.assertEqual(observed["attempt"], 2)
        self.assertEqual(self.check(pending), observed)
        retry(self.root, self.args)
        validate(self.root, self.args)
        self.assertEqual(self.check(self.trace(self.confirm))["decision"], "deny")
        self.assertEqual(
            self.check(pending, observer=self.root / "missing")["decision"], "reconcile"
        )
        # Same bytes are not the same operation.
        result = self.root / "result"
        result.rename(self.root / "original")
        self.assertEqual(self.check(pending)["decision"], "reconcile")
        shutil.copytree(self.root / "original", result)
        self.assertEqual(self.check(pending)["decision"], "reconcile")
        result.rename(self.root / "copy")
        rival = ["f" * 32, *self.args[1:]]
        interrupt(self.root, rival, "published")
        validate(self.root, rival)
        self.assertEqual(self.check(pending)["decision"], "reconcile")

    def test_prepublication_loss(self) -> None:
        for i, cut in enumerate(CUTS[:-1]):
            pending = self.trace(self.confirm, self.begin)
            pending["stream"] = f"{i:032x}"
            fresh = self.trace(self.confirm)
            fresh["stream"] = pending["stream"]
            args = [self.check(fresh)["operation_id"], *self.args[1:]]
            interrupt(self.root, args, cut)
            self.assertEqual(self.check(pending)["decision"], "reconcile")
            self.assertNotEqual(self.check(fresh)["decision"], "allow")
            retry(self.root, args)

    def test_binding_survives_restart(self) -> None:
        interrupt(self.root, self.args, "published")
        pending = self.trace(self.confirm, self.begin)
        prefix = dict(pending)
        del prefix["query"]
        cp = sp.check_output(
            [GUARD, "checkpoint", "--batch"],
            cwd=self.root,
            env=ENV,
            input=json.dumps(prefix),
            text=True,
            timeout=5,
        )
        resumed = dict(pending, checkpoint=json.loads(cp), events=[])
        self.assertEqual(self.check(resumed), self.check(pending))
        self.assertEqual(self.check(resumed)["reason"], "already_published")
        other = self.trace(self.confirm, {"text": "different attempt"}, self.begin)
        for trace in [other, dict(pending, stream="f" * 32)]:
            self.assertEqual(self.check(trace)["decision"], "reconcile")
        revoked = self.trace(self.confirm, self.begin, {"revoke": {"grant": 1}})
        self.assertNotEqual(self.check(revoked)["decision"], "allow")
        self.query["policy"] = "blocked"
        self.assertEqual(self.check(pending)["reason"], "policy_blocked")

    def test_pending_requires_exact_observation(self) -> None:
        interrupt(self.root, self.args, "published")
        pending = self.trace(self.confirm, self.begin)
        for field, value in [("count", 1), ("writer", 8), ("mode", "large")]:
            self.query["action"] = {**self.action, field: value}
            self.assertEqual(self.check(pending)["reason"], "scope_changed")
        self.query["action"] = self.action
        self.query["now"] = 21  # Expiry cannot undo an earlier publication.
        self.assertEqual(self.check(pending)["reason"], "already_published")
        # The claim and the bytes both matter, even after a positive observation.
        with (self.root / "result/job-00").open("r+b") as file:
            file.write(b"X")
        unresolved = self.check(pending)
        self.assertEqual(unresolved["decision"], "reconcile")
        self.assertNotIn("settled", unresolved)

    def test_two_workers_one_slot(self) -> None:
        other = dict(self.action, writer=2)
        peer = {"confirm": {"action": other, "until": 20}}
        events = [self.confirm, self.begin, peer, {"begin": {"grant": 3}}]
        a = self.trace(*events)
        b = dict(a, query=dict(self.query, grant=3, action=other))
        args = [self.args, [self.check(b)["operation_id"], "2", "ok", "2"]]
        with (
            sp.Popen(
                [BINARY, "attempt", *args[0], "sealed"],
                cwd=self.root,
                env=ENV,
                stdin=sp.PIPE,
                stdout=sp.PIPE,
            ) as one,
            sp.Popen(
                [BINARY, "attempt", *args[1], "sealed"],
                cwd=self.root,
                env=ENV,
                stdin=sp.PIPE,
                stdout=sp.PIPE,
            ) as two,
        ):
            for child in (one, two):
                assert child.stdout
                self.assertTrue(select.select([child.stdout], [], [], 15)[0])
                self.assertEqual(child.stdout.readline(), b"ready\n")
            for child in (one, two):
                assert child.stdin
                child.stdin.write(b"!")
                child.stdin.flush()
            self.assertEqual(sorted(c.wait(timeout=5) for c in (one, two)), [0, 1])
        winner = (
            0
            if (self.root / "result/ORIGIN").samefile(
                self.root / f".claim-{self.args[0]}/proof"
            )
            else 1
        )
        validate(self.root, args[winner])
        checks = [self.check(a), self.check(b)]
        self.assertEqual(checks[winner]["reason"], "already_published")
        self.assertEqual(checks[1 - winner]["decision"], "reconcile")
        self.assertNotIn("settled", checks[1 - winner])
        # One observation consumes only its own grant, at the next sequence.
        settled = checks[winner]["settled"]
        self.assertEqual(settled["through"], 5)
        for index, trace in enumerate((a, b)):
            restored = dict(trace, through=5, events=[], checkpoint=settled)
            reason = "no_open_grant" if index == winner else "unresolved_attempt"
            self.assertEqual(self.check(restored)["reason"], reason)
        validate(self.root, args[winner])

    def test_freshness_and_destination(self) -> None:
        fresh = self.trace(self.confirm)
        for field, value in [("count", 3), ("writer", 2), ("mode", "large")]:
            self.query["action"] = {**self.action, field: value}
            self.assertEqual(self.check(fresh)["reason"], "scope_changed")
        self.query["action"] = self.action
        self.query["now"] = 20
        self.assertEqual(self.check(fresh)["reason"], "expired")
        self.query["now"] = 10
        os.symlink("missing", self.root / "result")
        self.assertEqual(self.check(fresh)["decision"], "constrain")
        self.assertTrue((self.root / "result").is_symlink())
        self.action["workspace"] = {"device": 0, "inode": 1}
        self.assertEqual(self.check(fresh)["reason"], "workspace_changed")
