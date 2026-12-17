"""Real saved plans, local built-in provider only. Build hov-guard before running."""

import json
import os
import shutil
import sqlite3
import subprocess as sp
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from typing import Any

from terraform_trial import BASE, RESOURCE, prior_state

HERE = Path(__file__).resolve().parent
GUARD = HERE.parent / "target/debug/hov-guard"
REPLACE = BASE.replace('"v1"', '"v2"')
FIRST = REPLACE.replace("}", "  lifecycle { create_before_destroy = true }\n}")
MOVE = "moved {\n from = terraform_data.example\n to = terraform_data.renamed\n}\n"


@unittest.skipUnless(
    shutil.which("terraform") and Path("/usr/bin/bwrap").exists(),
    "needs Terraform and Linux bubblewrap",
)
class TerraformTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.work = root / "work"
        self.work.mkdir()
        self.tf = Path(shutil.which("terraform") or "missing").resolve(strict=True)
        self.files = [root / "db", root / "witness"]
        self.state = self.work / "terraform.tfstate"
        self.plan = self.work / "saved"
        self.policy = root / "inventory"
        self.inputs: list[str | Path] = [
            "--observer",
            HERE / "terraform_observe.py",
            self.tf,
            self.plan,
            self.state,
            self.policy,
        ]
        self.base = {"generation": self.call("init", family="authority")["generation"]}
        self.request = self.base | {"approval_id": "a" * 32}
        self.inventory()

    def inventory(
        self,
        disposable: tuple[tuple[str, str], ...] = ((RESOURCE, "fixture"),),
        protected: tuple[tuple[str, str], ...] = (),
    ) -> None:
        self.policy.write_text(
            json.dumps({"disposable": disposable, "protected": protected})
        )

    def generate(self, body: str = REPLACE, state: str | None = None) -> None:
        (self.work / "main.tf").write_text(body)
        prior = state or prior_state()
        self.state.write_text(prior)
        sp.run(
            [self.tf, "plan", "-no-color", "-input=false", "-out=saved"],
            cwd=self.work,
            env={
                "HOME": str(self.work),
                "CHECKPOINT_DISABLE": "1",
                "TF_IN_AUTOMATION": "1",
            },
            check=True,
            timeout=20,
            stdout=sp.PIPE,
        )
        self.assertEqual(self.state.read_text(), prior)

    def call(
        self,
        verb: str,
        payload: dict[str, Any] | None = None,
        *,
        family: str = "terraform",
        cwd: Path | None = None,
    ) -> dict[str, Any]:
        args: list[str | Path] = [GUARD, family, verb, *self.files]
        if verb in ("review", "check", "confirm"):
            args.extend(self.inputs)
        result = sp.run(
            args,
            check=False,
            cwd=cwd or self.work,
            input=json.dumps(payload).encode() if payload is not None else b"",
            capture_output=True,
            timeout=25,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(b"private-marker", result.stdout + result.stderr)
        reply: dict[str, Any] = json.loads(result.stdout)
        self.assertIs(reply["advisory"], True)
        return reply

    def review(self) -> dict[str, Any]:
        reply = self.call("review", self.base)
        self.assertEqual(reply["outcome"], "reviewable", reply)
        self.assertEqual(
            reply["observation"]["plan_sha256"],
            sha256(self.plan.read_bytes()).hexdigest(),
        )
        self.assertEqual(len(reply["review"]), 64)
        return reply

    def approval(self) -> dict[str, Any]:
        return self.request | {
            "review": self.review()["review"],
            "until": int(time.time()) + 120,
        }

    def confirm(self) -> None:
        self.assertEqual(self.call("confirm", self.approval())["outcome"], "confirmed")

    def test_saved_plan_effects(self) -> None:
        empty = json.loads(prior_state()) | {"resources": []}
        for body, actions in [
            (BASE, ["create"]),
            (BASE.replace("same", "private-marker"), ["update"]),
            ("terraform {}", ["delete"]),
            (REPLACE, ["delete", "create"]),
            (FIRST, ["create", "delete"]),
        ]:
            with self.subTest(actions=actions):
                create = actions == ["create"]
                self.generate(body, json.dumps(empty) if create else None)
                observation = self.review()["observation"]
                self.assertEqual(
                    observation["effects"],
                    [
                        {
                            "address": RESOURCE,
                            "actions": actions,
                            "prior_id": None if create else "fixture",
                            "deposed": None,
                            "previous_address": None,
                        }
                    ],
                )

    def test_exact_recheck_and_single_use(self) -> None:
        self.generate()
        self.confirm()
        saved = self.plan.read_bytes()
        self.generate(REPLACE + "\n# same rows, different artifact")
        self.assertEqual(self.call("check", self.request)["outcome"], "scope_changed")
        self.generate(REPLACE.replace("v2", "private-marker"))
        self.assertEqual(self.call("check", self.request)["outcome"], "scope_changed")
        self.plan.write_bytes(saved)
        self.assertEqual(
            self.call("check", self.request, cwd=self.work.parent)["outcome"],
            "scope_changed",
        )
        with ThreadPoolExecutor(4) as pool:
            outcomes = list(
                pool.map(
                    lambda _: self.call("check", self.request)["outcome"], range(4)
                )
            )
        self.assertCountEqual(outcomes, ["matched_once", "spent", "spent", "spent"])
        self.assertEqual(self.call("status", self.request)["outcome"], "spent")
        self.assertEqual(self.call("check", self.request)["outcome"], "spent")
        self.assertEqual(self.state.read_text(), prior_state())
        self.assertEqual(self.plan.read_bytes(), saved)

    def test_observed_state_and_policy(self) -> None:
        self.generate()
        self.confirm()
        for stale in (
            prior_state(serial=2),
            prior_state(instance="other"),
            prior_state().replace("feea451c", "eeee451c"),
            prior_state().replace("same", "different"),
        ):
            self.state.write_text(stale)
            self.assertEqual(
                self.call("check", self.request)["outcome"], "state_changed"
            )
        self.state.write_text(prior_state())
        self.inventory(())
        self.assertEqual(self.call("check", self.request)["outcome"], "unknown")
        self.inventory(protected=((RESOURCE, "fixture"),))
        self.assertEqual(self.call("check", self.request)["outcome"], "protected")
        self.inventory(protected=((RESOURCE, "another"),))
        self.assertEqual(self.call("check", self.request)["outcome"], "scope_changed")
        self.generate(state=prior_state(instance="other"))
        self.inventory(((RESOURCE, "other"),))
        self.assertEqual(self.call("check", self.request)["outcome"], "scope_changed")
        self.assertEqual(self.call("status", self.request)["outcome"], "ready")

    def test_moved_and_deposed(self) -> None:
        self.generate(MOVE + REPLACE.replace('"example"', '"renamed"'))
        old = (RESOURCE, "fixture")
        new = ("terraform_data.renamed", "fixture")
        self.inventory((new,), (old,))
        self.assertEqual(self.call("review", self.base)["outcome"], "protected")
        self.inventory((old,))
        self.assertEqual(self.call("review", self.base)["outcome"], "unknown")
        self.inventory((old, new))
        self.assertEqual(
            self.review()["observation"]["effects"][0]["previous_address"], RESOURCE
        )
        data = json.loads(prior_state())
        instances = data["resources"][0]["instances"]
        previous = deepcopy(instances[0])
        previous["deposed"] = "deafbeef"
        previous["attributes"]["id"] = "older"
        instances.append(previous)
        self.generate(REPLACE, json.dumps(data))
        self.inventory((old,), ((RESOURCE, "older"),))
        self.assertEqual(self.call("review", self.base)["outcome"], "protected")
        self.inventory((old, (RESOURCE, "older")))
        effects = self.review()["observation"]["effects"]
        self.assertCountEqual(
            [(r["deposed"], r["prior_id"]) for r in effects],
            [(None, "fixture"), ("deafbeef", "older")],
        )
        previous["deposed"] = "abcd1234"
        self.state.write_text(json.dumps(data))
        self.assertEqual(self.call("review", self.base)["outcome"], "state_changed")

    def test_refusals(self) -> None:
        self.generate(BASE)
        self.assertEqual(self.call("review", self.base)["outcome"], "no_changes")
        self.generate(
            "removed {\n from = terraform_data.example\n lifecycle { destroy = false }\n}"
        )
        self.assertEqual(self.call("review", self.base)["outcome"], "unsupported")
        self.generate(REPLACE + '\noutput "endpoint" { value="private-marker" }')
        self.assertEqual(self.call("review", self.base)["outcome"], "unsupported")
        self.generate()
        self.policy.write_text('{"protected":[],"protected":[],"disposable":[]}')
        self.assertEqual(self.call("review", self.base)["outcome"], "unobserved")
        self.inventory()
        self.state.rename(self.work / "other")
        self.assertEqual(self.call("review", self.base)["outcome"], "unobserved")
        self.state.symlink_to(self.work / "other")
        self.assertEqual(self.call("review", self.base)["outcome"], "unobserved")
        self.state.unlink()
        os.mkfifo(self.state)
        self.assertEqual(self.call("review", self.base)["outcome"], "unobserved")
        self.state.unlink()
        self.state.write_text(prior_state())
        self.plan.write_bytes(b"private-marker")
        self.assertEqual(self.call("review", self.base)["outcome"], "unobserved")

    def test_provisioner_and_protected_update(self) -> None:
        self.generate(
            REPLACE.replace("}", '  provisioner "local-exec" { command = "true" }\n}')
        )
        self.assertEqual(self.call("review", self.base)["outcome"], "unsupported")
        self.generate(BASE.replace("same", "changed"))
        self.inventory((), ((RESOURCE, "fixture"),))
        self.assertEqual(self.call("review", self.base)["outcome"], "protected")

    def test_hidden_provisioner_and_state_destination(self) -> None:
        self.generate(
            'removed {\n from = terraform_data.example\n provisioner "local-exec" {\n when = destroy\n command = "true"\n }\n}'
        )
        self.assertEqual(self.call("review", self.base)["outcome"], "unsupported")
        self.generate()
        other = self.work / "second.tfstate"
        other.write_bytes(self.state.read_bytes())
        self.inputs[-2] = other
        self.assertEqual(self.call("review", self.base)["outcome"], "scope_changed")

    def test_numeric_state_comparison_is_exact(self) -> None:
        data = json.loads(prior_state())
        attrs = data["resources"][0]["instances"][0]["attributes"]
        for key in ("input", "output"):
            attrs[key] = {"value": 0.1, "type": "number"}
        prior = json.dumps(data)
        self.generate(REPLACE.replace('"same"', "0.1"), prior)
        self.review()
        self.state.write_text(prior.replace("0.1", "0.100000000000000001"))
        self.assertEqual(self.call("review", self.base)["outcome"], "state_changed")

    def test_ambiguous_deposed_identity(self) -> None:
        data = json.loads(prior_state())
        instances = data["resources"][0]["instances"]
        instances.append(deepcopy(instances[0]) | {"deposed": "deafbeef"})
        self.generate(REPLACE, json.dumps(data))
        self.assertEqual(self.call("review", self.base)["outcome"], "unsupported")

    def test_existing_lifecycle_and_move_past_sibling(self) -> None:
        data = json.loads(prior_state())
        first = data["resources"][0]
        first["instances"][0]["create_before_destroy"] = True
        self.generate(FIRST, json.dumps(data))
        self.review()
        del first["instances"][0]["create_before_destroy"]
        sibling = deepcopy(first)
        sibling["name"] = "middle"
        sibling["instances"][0]["attributes"]["id"] = "sibling"
        data["resources"].append(sibling)
        self.generate(
            MOVE
            + REPLACE.replace("example", "renamed")
            + "\n"
            + BASE.replace("example", "middle"),
            json.dumps(data),
        )
        self.inventory(((RESOURCE, "fixture"), ("terraform_data.renamed", "fixture")))
        self.review()

    def test_archive_budget(self) -> None:
        from zipfile import ZIP_DEFLATED, ZipFile

        self.generate()
        with ZipFile(self.plan, "a") as z:
            for index in range(257):
                z.writestr(f"other/{index}", b"")
        self.assertEqual(self.call("review", self.base)["outcome"], "unsupported")
        self.generate()
        with ZipFile(self.plan, "a", compression=ZIP_DEFLATED) as z:
            z.writestr("tfconfig/m-/large.tf", b" " * (16 * 1024 * 1024))
        self.assertEqual(self.call("review", self.base)["outcome"], "unsupported")

    def test_moved_with_deposed(self) -> None:
        data = json.loads(prior_state())
        instances = data["resources"][0]["instances"]
        old = deepcopy(instances[0])
        old["deposed"] = "deafbeef"
        old["attributes"]["id"] = "older"
        instances.append(old)
        self.generate(MOVE + REPLACE.replace("example", "renamed"), json.dumps(data))
        both = tuple(
            (name, identity)
            for name in (RESOURCE, "terraform_data.renamed")
            for identity in ("fixture", "older")
        )
        self.inventory(both)
        effects = self.review()["observation"]["effects"]
        self.assertEqual(
            [effect["previous_address"] for effect in effects], [RESOURCE, RESOURCE]
        )
        self.inventory(both, ((RESOURCE, "older"),))
        self.assertEqual(self.call("review", self.base)["outcome"], "protected")

    def test_lifecycle_changes_outside_replacement(self) -> None:
        update = BASE.replace("same", "changed")
        self.generate(
            update.replace("}", "  lifecycle { create_before_destroy = true }\n}")
        )
        self.assertEqual(
            self.review()["observation"]["effects"][0]["actions"], ["update"]
        )
        data = json.loads(prior_state())
        data["resources"][0]["instances"][0]["create_before_destroy"] = True
        self.generate(REPLACE, json.dumps(data))
        self.assertEqual(
            self.review()["observation"]["effects"][0]["actions"], ["delete", "create"]
        )

    def test_inputs_rechecked_after_observer(self) -> None:
        self.generate()
        self.confirm()
        args = [GUARD, "terraform", "check", *self.files, *self.inputs]
        lock = sqlite3.connect(self.files[0])
        self.addCleanup(lock.close)
        for path in (self.plan, self.state, self.policy):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                lock.execute("BEGIN IMMEDIATE")
                with sp.Popen(
                    args, cwd=self.work, stdin=sp.PIPE, stdout=sp.PIPE
                ) as child:
                    assert child.stdin is not None and child.stdout is not None
                    child.stdin.write(json.dumps(self.request).encode())
                    child.stdin.close()
                    # The native process opens the DB only after the real observer exits.
                    end = time.monotonic() + 4
                    while not any(
                        fd.resolve() == self.files[0]
                        for fd in Path(f"/proc/{child.pid}/fd").iterdir()
                    ):
                        self.assertIsNone(child.poll())
                        self.assertLess(time.monotonic(), end)
                        time.sleep(0.01)
                    path.write_bytes(original + b" ")
                    lock.rollback()
                    self.assertEqual(child.wait(timeout=8), 0)
                    self.assertEqual(
                        json.load(child.stdout)["outcome"], "inputs_changed"
                    )
                path.write_bytes(original)
                self.assertEqual(self.call("status", self.request)["outcome"], "ready")
        self.assertEqual(self.call("check", self.request)["outcome"], "matched_once")

    def test_expiry_revoke_and_generation(self) -> None:
        self.generate()
        approved = self.approval()
        self.assertEqual(
            self.call("confirm", approved | {"until": 1})["outcome"], "expired"
        )
        self.assertEqual(
            self.call("confirm", approved | {"review": "0" * 64})["outcome"],
            "scope_changed",
        )
        self.assertEqual(self.call("confirm", approved)["outcome"], "confirmed")
        self.assertEqual(
            self.call("confirm", approved)["outcome"], "duplicate_approval"
        )
        self.assertEqual(self.call("revoke", self.request)["outcome"], "revoked")
        self.assertEqual(self.call("check", self.request)["outcome"], "revoked")
        rotated = self.call("rotate", self.base, family="authority")
        self.assertEqual(
            self.call("check", self.request)["outcome"], "stale_generation"
        )
        self.base["generation"] = rotated["generation"]
        self.assertNotEqual(approved["review"], self.review()["review"])
        self.request.update(self.base)
        self.assertEqual(
            self.call("confirm", self.approval())["outcome"], "duplicate_approval"
        )
