"""One fresh authority process per request, fixed publishers, no agent hooks."""

import fcntl
import hashlib
import json
import os
import select
import shutil
import signal
import sqlite3
import subprocess as sp
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

from recovery import BINARY, ENV, validate

GUARD = BINARY.parent / "release" / "hov-guard"
Record = dict[str, Any]


class AuthorityTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "work"
        self.work.mkdir()
        self.db = self.root / "grants"
        self.witness = self.root / "witness"
        self.gen = self.call("init")["generation"]
        stat = self.work.stat()
        self.action = {
            "workspace": {"device": stat.st_dev, "inode": stat.st_ino},
            "count": 2,
            "mode": "ok",
            "writer": 1,
        }
        self.ref = {"generation": self.gen, "grant": "a" * 32}
        self.approval = {
            **self.ref,
            "approval_id": "f" * 32,
            "action": self.action,
            "until": int(time.time()) + 300,
        }
        self.request = {**self.ref, "action": self.action, "policy": "clear"}
        self.assertEqual(self.call("confirm", self.approval)["outcome"], "confirmed")

    def invoke(
        self,
        verb: str,
        data: Record | None = None,
        observer: Path | None = None,
        *,
        bad: bool = False,
    ) -> sp.CompletedProcess[bytes]:
        cmd: list[str | Path] = [GUARD, "authority", verb, self.db, self.witness]
        if observer:
            cmd.extend(["--observer", observer])
        result = sp.run(
            cmd,
            cwd=self.work,
            env=ENV,
            timeout=15,
            capture_output=True,
            check=False,
            input=json.dumps(data).encode() if data is not None else b"",
        )
        if bad:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            self.assertFalse(result.stdout)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def call(
        self, verb: str, data: Record | None = None, observer: Path | None = None
    ) -> Record:
        response = dict(json.loads(self.invoke(verb, data, observer).stdout))
        self.assertIs(response["advisory"], True)
        return response

    def test_revoked_cannot_be_replayed(self) -> None:
        self.assertEqual(self.call("revoke", self.ref)["outcome"], "revoked")
        self.assertEqual(
            self.call("confirm", self.approval)["outcome"], "duplicate_grant"
        )
        self.assertEqual(self.call("reserve", self.request)["outcome"], "revoked")
        self.invoke("reserve", {**self.request, "checkpoint": {}}, bad=True)
        self.invoke("reserve", {**self.request, "now": 0}, bad=True)
        self.assertEqual(list(self.work.iterdir()), [])

    def reserve(self) -> Record:
        reply = self.call("reserve", self.request)
        self.assertEqual(reply["outcome"], "reserved_once")
        self.assertNotIn("reservation", self.call("status", self.ref))
        return {**self.request, "reservation": reply["reservation"]}

    def args(self) -> list[str]:
        s = self.work.stat()
        prefix = f"authority-v1 {self.gen} {self.ref['grant']}"
        stream = hashlib.sha256(prefix.encode()).hexdigest()[:32]
        scope = f"batch-v1 {stream} {s.st_dev} {s.st_ino} 1 2 2 ok 1"
        key = hashlib.sha256(scope.encode()).hexdigest()[:32]
        self.assertEqual(self.call("status", self.ref)["operation_id"], key)
        return [key, "2", "ok", "1"]

    def stage(self) -> sp.Popen[bytes]:
        args = self.args()
        child = sp.Popen(
            [BINARY, "attempt", *args, "sealed"],
            cwd=self.work,
            env=ENV,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=sp.PIPE,
        )
        self.addCleanup(self.finish, child)
        assert child.stdout
        self.assertTrue(select.select([child.stdout], [], [], 10)[0])
        self.assertEqual(child.stdout.readline(), b"ready\n")
        self.assertFalse(os.path.lexists(self.work / "result"))
        [origin] = list(self.work.glob(".stage-*/ORIGIN"))
        self.assertTrue(origin.samefile(self.work / f".claim-{args[0]}/proof"))
        return child

    @staticmethod
    def finish(child: sp.Popen[bytes]) -> None:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=5)

    def guarded(self, args: list[str]) -> sp.Popen[bytes]:
        child = sp.Popen(
            [BINARY, "guarded", *args, GUARD, self.db, self.witness],
            cwd=self.work,
            env=ENV,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=sp.PIPE,
        )
        self.addCleanup(self.finish, child)
        assert child.stdout
        self.assertTrue(select.select([child.stdout], [], [], 10)[0])
        self.assertEqual(child.stdout.readline(), b"ready\n")
        self.assertFalse(os.path.lexists(self.work / "result"))
        return child

    def test_native_publication(self) -> None:
        data = self.reserve()
        child = self.guarded(self.args())
        _, err = child.communicate(json.dumps(data).encode(), timeout=15)
        self.assertEqual(child.returncode, 0, err)
        self.assertEqual(self.call("status", self.ref)["outcome"], "dispatched")
        validate(self.work, self.args())
        evidence = {**self.ref, "action": self.action}
        self.assertEqual(self.call("settle", evidence, BINARY)["outcome"], "settled")

    def test_native_publisher_stops_after_revoke(self) -> None:
        data = self.reserve()
        child = self.guarded(self.args())
        self.assertEqual(self.call("revoke", self.ref)["outcome"], "revoked")
        _, err = child.communicate(json.dumps(data).encode(), timeout=15)
        self.assertEqual(child.returncode, 1)
        self.assertIn(b"revoked", err)
        self.assertFalse(os.path.lexists(self.work / "result"))

    def test_native_publisher_binds_dispatch_to_candidate(self) -> None:
        data = self.reserve()
        original = self.stage()
        other = self.guarded(["0" * 32, "2", "ok", "1"])
        _, err = other.communicate(json.dumps(data).encode(), timeout=15)
        self.assertEqual(other.returncode, 1, err)
        self.assertFalse(os.path.lexists(self.work / "result"))
        self.assertEqual(self.call("status", self.ref)["outcome"], "reserved")
        original.communicate(b"?", timeout=5)

    def test_expiry_while_preparing_blocks_publication(self) -> None:
        self.ref["grant"] = "9" * 32
        deadline = int(time.time()) + 3
        approval = {
            **self.approval,
            **self.ref,
            "approval_id": "3" * 32,
            "until": deadline,
        }
        self.assertEqual(self.call("confirm", approval)["outcome"], "confirmed")
        self.request.update(self.ref)
        data = self.reserve()
        child = self.guarded(self.args())
        time.sleep(max(0, deadline - time.time()))
        _, err = child.communicate(json.dumps(data).encode(), timeout=15)
        self.assertEqual(child.returncode, 1)
        self.assertIn(b"expired", err)
        self.assertFalse(os.path.lexists(self.work / "result"))
        self.assertEqual(self.call("status", self.ref)["outcome"], "reserved")

    def test_native_publisher_rejects_barrier_token(self) -> None:
        self.reserve()
        child = self.guarded(self.args())
        child.communicate(b"!", timeout=15)
        self.assertEqual(child.returncode, 1)
        self.assertFalse(os.path.lexists(self.work / "result"))
        self.assertEqual(self.call("status", self.ref)["outcome"], "reserved")

    def test_publisher_honors_cancellation(self) -> None:
        dispatch = self.reserve()
        child = self.stage()
        self.assertEqual(self.call("revoke", self.ref)["outcome"], "revoked")
        decision = self.call("dispatch", dispatch, BINARY)["outcome"]
        _, err = child.communicate(
            b"!" if decision == "dispatch_once" else b"?", timeout=5
        )
        self.assertEqual(decision, "revoked")
        self.assertEqual(child.returncode, 1)
        self.assertIn(b"publication cancelled", err)
        self.assertFalse(os.path.lexists(self.work / "result"))

    def test_final_checks_and_lost_publication_reply(self) -> None:
        data = self.reserve()
        self.assertEqual(self.call("dispatch", data, BINARY)["outcome"], "not_prepared")
        child = self.stage()
        invalid: list[tuple[Record, str]] = [
            ({"policy": "blocked"}, "policy_blocked"),
            ({"policy": "unknown"}, "policy_unknown"),
            ({"action": {**self.action, "writer": 2}}, "scope_changed"),
            ({"reservation": "0" * 32}, "wrong_reservation"),
        ]
        for changes, reason in invalid:
            self.assertEqual(
                self.call("dispatch", {**data, **changes}, BINARY)["outcome"], reason
            )
        self.assertEqual(
            self.call("dispatch", data, self.root / "missing")["outcome"],
            "not_prepared",
        )
        (self.work / "result").symlink_to("missing")
        self.assertEqual(
            self.call("dispatch", data, BINARY)["outcome"], "claim_and_result_present"
        )
        (self.work / "result").rename(self.work / "prior")
        self.assertEqual(
            self.call("dispatch", data, BINARY)["outcome"], "dispatch_once"
        )
        self.assertEqual(self.call("revoke", self.ref)["outcome"], "too_late")
        self.assertEqual(self.call("dispatch", data, BINARY)["outcome"], "dispatched")
        evidence = {**self.ref, "action": self.action}
        self.assertEqual(self.call("settle", evidence, BINARY)["outcome"], "unresolved")
        child.communicate(b"!", timeout=5)  # Discard the entire publisher response.
        self.assertEqual(child.returncode, 0)
        validate(self.work, self.args())
        result = self.work / "result"
        result.rename(self.work / "original")
        shutil.copytree(self.work / "original", result)
        self.assertEqual(self.call("settle", evidence, BINARY)["outcome"], "unresolved")
        result.rename(self.work / "copy")
        (self.work / "original").rename(result)
        self.assertEqual(self.call("settle", evidence, BINARY)["outcome"], "settled")
        result.rename(self.work / "saved")
        (self.work / f".claim-{self.args()[0]}").rename(self.work / "proof")
        self.assertEqual(self.call("reserve", self.request)["outcome"], "spent")
        self.assertEqual(self.call("settle", evidence, BINARY)["outcome"], "spent")

    def test_no_inferred_success_on_corrupt_stage(self) -> None:
        data = self.reserve()
        child = self.stage()
        [job] = list(self.work.glob(".stage-*/job-00"))
        with job.open("r+b") as f:
            f.write(b"X")
        self.assertEqual(self.call("dispatch", data, BINARY)["outcome"], "not_prepared")
        self.assertEqual(self.call("status", self.ref)["outcome"], "reserved")
        child.communicate(b"?", timeout=5)
        self.assertFalse((self.work / "result").exists())

    def race(self, verbs: list[str], data: Record) -> list[Record]:
        barrier = Barrier(len(verbs), timeout=10)

        def worker(verb: str) -> Record:
            barrier.wait()
            if verb == "revoke":
                return self.call(verb, self.ref)
            return self.call(verb, data, BINARY if verb == "dispatch" else None)

        with ThreadPoolExecutor(max_workers=len(verbs)) as pool:
            return list(pool.map(worker, verbs))

    def test_competing_reservations_and_dispatch(self) -> None:
        results = self.race(["reserve"] * 8, self.request)
        self.assertCountEqual(
            [v["outcome"] for v in results], ["reserved_once"] + ["reserved"] * 7
        )
        [token] = [r["reservation"] for r in results if "reservation" in r]
        child = self.stage()
        outcomes = [
            r["outcome"]
            for r in self.race(["dispatch"] * 8, {**self.request, "reservation": token})
        ]
        self.assertCountEqual(outcomes, ["dispatch_once"] + ["dispatched"] * 7)
        child.communicate(b"!", timeout=5)
        self.assertEqual(child.returncode, 0)
        validate(self.work, self.args())

    def test_cancel_and_dispatch_race(self) -> None:
        data = self.reserve()
        child = self.stage()
        decisions = self.race(["dispatch", "revoke"], data)
        pair = tuple(r["outcome"] for r in decisions)
        self.assertIn(pair, [("dispatch_once", "too_late"), ("revoked", "revoked")])
        if pair[0] == "dispatch_once":
            child.communicate(b"!", timeout=5)
            validate(self.work, self.args())
        else:
            child.communicate(b"?", timeout=5)
            self.assertFalse(os.path.lexists(self.work / "result"))

    def test_one_approval_cannot_mint_two_grants(self) -> None:
        source = {**self.approval, "approval_id": "e" * 32}
        gate = Barrier(2, timeout=10)

        def resume(grant: str) -> str:
            gate.wait()
            return str(self.call("confirm", {**source, "grant": grant})["outcome"])

        grants = ["b" * 32, "c" * 32]
        with ThreadPoolExecutor(max_workers=2) as pool:
            answers = list(pool.map(resume, grants))
        self.assertCountEqual(answers, ["confirmed", "duplicate_approval"])
        reservations = [
            self.call("reserve", {**self.request, "grant": g})["outcome"]
            for g in grants
        ]
        self.assertCountEqual(reservations, ["reserved_once", "no_grant"])
        self.assertEqual(
            self.call(
                "confirm",
                {**source, "grant": "d" * 32, "action": {**self.action, "writer": 2}},
            )["outcome"],
            "duplicate_approval",
        )

    def test_rollback_and_explicit_rotation(self) -> None:
        saved = self.root / "snapshot"
        shutil.copy2(self.db, saved)
        self.assertEqual(self.call("revoke", self.ref)["outcome"], "revoked")
        self.db.rename(self.root / "latest")
        saved.rename(self.db)
        self.assertEqual(self.call("current")["outcome"], "restore_required")
        self.assertEqual(
            self.call("reserve", self.request)["outcome"], "restore_required"
        )
        rotated = self.call("rotate", {"generation": self.gen})
        self.assertEqual(rotated["outcome"], "rotated")
        self.assertNotEqual(rotated["generation"], self.gen)
        self.assertEqual(
            self.call("confirm", self.approval)["outcome"], "stale_generation"
        )
        self.assertEqual(
            self.call("reserve", self.request)["outcome"], "stale_generation"
        )
        new = {"generation": rotated["generation"]}
        self.assertEqual(
            self.call("reserve", {**self.request, **new})["outcome"], "no_grant"
        )
        self.assertEqual(
            self.call("confirm", {**self.approval, **new})["outcome"],
            "duplicate_approval",
        )
        self.assertEqual(
            self.call("confirm", {**self.approval, **new, "approval_id": "b" * 32})[
                "outcome"
            ],
            "confirmed",
        )
        self.assertEqual(
            self.call("reserve", {**self.request, **new})["outcome"], "reserved_once"
        )

    def test_old_or_missing_witness_fails_closed(self) -> None:
        saved = self.root / "old"
        shutil.copy2(self.witness, saved)
        data = self.reserve()
        self.witness.rename(self.root / "anchor")
        self.invoke("reserve", self.request, bad=True)
        self.assertFalse(self.witness.exists())
        saved.rename(self.witness)
        self.assertEqual(
            self.call("dispatch", data, BINARY)["outcome"], "restore_required"
        )
        self.assertEqual(self.call("revoke", self.ref)["outcome"], "restore_required")
        self.invoke("init", bad=True)

    def test_witness_rollback_takes_priority_over_stale_client(self) -> None:
        old = self.root / "pre-rotation"
        shutil.copy2(self.witness, old)
        rotated = self.call("rotate", {"generation": self.gen})
        active = {**self.ref, "generation": rotated["generation"]}
        self.witness.rename(self.root / "newer")
        old.rename(self.witness)
        for ref in (active, self.ref):
            self.assertEqual(self.call("status", ref)["outcome"], "restore_required")
        self.assertEqual(
            self.call("rotate", {"generation": rotated["generation"]})["outcome"],
            "stale_generation",
        )
        self.assertEqual(
            self.call("rotate", {"generation": self.gen})["outcome"], "rotated"
        )

    def test_bad_witness_does_not_strand_a_new_database(self) -> None:
        original = self.witness
        snapshot = original.read_bytes()
        self.db = self.root / "fresh"
        for witness in (
            original,
            self.db,
            Path("relative"),
            self.root / "missing" / "witness",
        ):
            self.witness = witness
            self.invoke("init", bad=True)
            self.assertFalse(os.path.lexists(self.db), witness)
            self.assertEqual(original.read_bytes(), snapshot)
        self.witness = self.root / "fresh-witness"
        self.assertEqual(self.call("init")["outcome"], "current")

    def test_rotating_matched_pair_discards_pending_authority(self) -> None:
        data = self.reserve()
        child = self.stage()
        self.assertEqual(
            self.call("rotate", {"generation": self.gen})["outcome"], "rotated"
        )
        self.assertEqual(
            self.call("dispatch", data, BINARY)["outcome"], "stale_generation"
        )
        child.communicate(b"?", timeout=5)
        self.assertFalse(os.path.lexists(self.work / "result"))

    def interrupt(self, verb: str, data: Record, *, committed: bool) -> None:
        # Hold a reader across the write to prevent commit, or fill the response
        # pipe to stop the real binary after commit. No production fault switches.
        conn = sqlite3.connect(self.db, timeout=3, isolation_level=None)
        self.addCleanup(conn.close)
        if not committed:
            conn.execute("BEGIN")
        query = "SELECT stamp FROM head"
        before = conn.execute(query).fetchone()
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        capacity = fcntl.fcntl(w, fcntl.F_GETPIPE_SZ)
        self.assertEqual(os.write(w, bytes(capacity)), capacity)
        args: list[str | Path] = [GUARD, "authority", verb, self.db, self.witness]
        if verb in ("dispatch", "settle"):
            args.extend(["--observer", BINARY])
        with sp.Popen(args, stdin=sp.PIPE, stdout=w, cwd=self.work, env=ENV) as proc:
            try:
                assert proc.stdin
                proc.stdin.write(json.dumps(data).encode())
                proc.stdin.close()
                deadline = time.monotonic() + 5
                while True:
                    self.assertIsNone(proc.poll())
                    if committed:
                        if conn.execute(query).fetchone() != before:
                            break
                    elif (self.root / "witness-journal").exists():
                        break
                    self.assertLess(time.monotonic(), deadline, verb)
                    time.sleep(0.002)
            finally:
                proc.kill()
                conn.close()
            self.assertEqual(proc.wait(timeout=5), -signal.SIGKILL)

    def test_reservation_crash_cuts(self) -> None:
        self.interrupt("reserve", self.request, committed=False)
        self.assertEqual(self.call("status", self.ref)["outcome"], "ready")
        self.interrupt("reserve", self.request, committed=True)
        self.assertEqual(self.call("reserve", self.request)["outcome"], "reserved")
        self.assertNotIn("reservation", self.call("status", self.ref))
        self.interrupt("revoke", self.ref, committed=False)
        self.assertEqual(self.call("status", self.ref)["outcome"], "reserved")
        self.interrupt("revoke", self.ref, committed=True)
        self.assertEqual(self.call("reserve", self.request)["outcome"], "revoked")

    def test_dispatch_reply_lost(self) -> None:
        data = self.reserve()
        child = self.stage()
        self.interrupt("dispatch", data, committed=False)
        self.assertEqual(self.call("status", self.ref)["outcome"], "reserved")
        self.interrupt("dispatch", data, committed=True)
        self.assertEqual(self.call("dispatch", data, BINARY)["outcome"], "dispatched")
        child.communicate(b"?", timeout=5)
        evidence = {**self.ref, "action": self.action}
        self.assertEqual(self.call("settle", evidence, BINARY)["outcome"], "unresolved")
        self.assertFalse(os.path.lexists(self.work / "result"))

    def test_settlement_crash_cuts(self) -> None:
        data = self.reserve()
        child = self.stage()
        self.assertEqual(
            self.call("dispatch", data, BINARY)["outcome"], "dispatch_once"
        )
        child.communicate(b"!", timeout=5)
        validate(self.work, self.args())
        evidence = {**self.ref, "action": self.action}
        self.interrupt("settle", evidence, committed=False)
        self.assertEqual(self.call("status", self.ref)["outcome"], "dispatched")
        self.interrupt("settle", evidence, committed=True)
        self.assertEqual(self.call("status", self.ref)["outcome"], "spent")

    def test_approval_survives_either_single_file_restore(self) -> None:
        approval = {**self.approval, "approval_id": "1" * 32, "grant": "2" * 32}
        paths = [self.db, self.witness]
        for path in paths:
            shutil.copy2(path, self.root / f"old-{path.name}")
        self.assertEqual(self.call("confirm", approval)["outcome"], "confirmed")
        for path in paths:
            path.rename(self.root / f"saved-{path.name}")
            (self.root / f"old-{path.name}").rename(path)
            current = self.call("current")
            self.assertEqual(current["outcome"], "restore_required")
            new = self.call("rotate", {"generation": current["generation"]})
            self.assertEqual(new["outcome"], "rotated")
            approval["generation"] = new["generation"]
            self.assertEqual(
                self.call("confirm", approval)["outcome"], "duplicate_approval"
            )

    def test_failed_witness_update_rolls_back_primary(self) -> None:
        db = sqlite3.connect(self.witness)
        self.addCleanup(db.close)
        db.execute(
            "CREATE TRIGGER fail BEFORE UPDATE ON anchor BEGIN SELECT RAISE(ABORT,'witness failed'); END"
        )
        error = self.invoke("reserve", self.request, bad=True)
        self.assertIn(b"witness failed", error.stderr)
        self.assertEqual(self.call("status", self.ref)["outcome"], "ready")
        db.execute("DROP TRIGGER fail")
        self.reserve()

    def test_expired_and_changed_workspace(self) -> None:
        expired = {**self.approval, "grant": "b" * 32, "until": int(time.time())}
        self.assertEqual(self.call("confirm", expired)["outcome"], "expired")
        self.work.rename(self.root / "other")
        self.work.mkdir()
        self.assertEqual(
            self.call("reserve", self.request)["outcome"], "workspace_changed"
        )
        self.assertEqual(self.call("status", self.ref)["outcome"], "ready")
