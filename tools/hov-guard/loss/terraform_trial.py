"""Optional local plan check. Fixed built-in terraform_data, invented prior state, no apply."""

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from replay import Finding, Inventory, planned_loss

PROVIDER = "terraform.io/builtin/terraform"
RESOURCE = "terraform_data.example"
BASE = """resource "terraform_data" "example" {
  input = "same"
  triggers_replace = "v1"
}"""


def prior_state(*, serial: int = 1, instance: str = "fixture") -> str:
    attributes = {
        "id": instance,
        "input": {"type": "string", "value": "same"},
        "output": {"type": "string", "value": "same"},
        "triggers_replace": {"type": "string", "value": "v1"},
    }
    resource = {
        "mode": "managed",
        "type": "terraform_data",
        "name": "example",
        "provider": f'provider["{PROVIDER}"]',
        "instances": [{"schema_version": 0, "attributes": attributes}],
    }
    return json.dumps(
        {
            "version": 4,
            "serial": serial,
            "lineage": "feea451c-aeac-4459-b9ab-872d8001cf47",
            "outputs": {},
            "resources": [resource],
        }
    )


@dataclass(frozen=True)
class SavedPlan:
    digest: bytes
    document: dict[str, Any]


def generate(cli: Path, body: str, prior: str) -> SavedPlan:
    """Plan only the built-in fixtures below, in a fresh local workspace."""
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        config = root / "empty.tfrc"
        config.touch(exist_ok=False)
        env = {
            "HOME": temp,
            "PATH": "/usr/bin:/bin",
            "CHECKPOINT_DISABLE": "1",
            "TF_IN_AUTOMATION": "1",
            "TF_CLI_CONFIG_FILE": str(config),
        }
        state = root / "terraform.tfstate"
        state.write_text(prior)
        (root / "main.tf").write_text(body)
        subprocess.run(
            [cli, "plan", "-no-color", "-input=false", "-out=local.plan"],
            cwd=root,
            env=env,
            check=True,
            timeout=20,
            stdout=subprocess.PIPE,
        )
        saved = root / "local.plan"
        artifact = saved.read_bytes()
        show = subprocess.run(
            [cli, "show", "-json", "local.plan"],
            cwd=root,
            env=env,
            check=True,
            timeout=20,
            stdout=subprocess.PIPE,
        )
        if state.read_text() != prior or saved.read_bytes() != artifact:
            raise RuntimeError("unexpected change to local fixture state or plan")
        return SavedPlan(sha256(artifact).digest(), json.loads(show.stdout))


def compare_outputs(cli: Path, replacement: str) -> None:
    """A plan can drop a published output without changing a single resource row."""
    data = json.loads(prior_state())
    data["outputs"] = {"endpoint": {"type": "string", "value": "stable"}}
    prior = json.dumps(data)
    keep = replacement + '\noutput "endpoint" { value = "stable" }'
    reviewed = generate(cli, keep, prior)
    if reviewed.document["output_changes"]["endpoint"]["actions"] != ["no-op"]:
        raise RuntimeError("expected unchanged endpoint in reference plan")
    for label, body, action in [
        ("comment", keep + "\n# editorial only", "no-op"),
        ("omit", replacement, "delete"),
        ("revise", keep.replace('"stable"', '"revised"'), "update"),
    ]:
        other = generate(cli, body, prior)
        output = other.document["output_changes"]["endpoint"]
        if (
            other.digest == reviewed.digest
            or other.document["resource_changes"]
            != reviewed.document["resource_changes"]
            or output["before"] != "stable"
            or output["actions"] != [action]
        ):
            raise RuntimeError(f"unexpected output contrast: {label}")
        print(f"{label}: different plan, identical resource rows, endpoint={action}")


def compare_evidence(cli: Path, reviewed: SavedPlan, replacement: str) -> None:
    """Keep the plan, independently observed state and loss finding separate."""
    key = (PROVIDER, RESOURCE, "fixture")
    owned = Inventory(frozenset({key}), frozenset())
    retained = Inventory(frozenset(), frozenset({key}))
    missing = Inventory(frozenset({(PROVIDER, RESOURCE, "other")}), frozenset())
    original = prior_state()
    later = prior_state(serial=2)
    replan = generate(cli, replacement, later)
    changed = generate(cli, replacement.replace('"v2"', '"v3"'), original)
    if replan.document["resource_changes"] != reviewed.document["resource_changes"]:
        raise RuntimeError("serial-only contrast changed the proposed effects")
    if (
        changed.document["resource_changes"][0]["change"]["after"]["triggers_replace"]
        != "v3"
    ):
        raise RuntimeError("missing replacement contrast")

    # Observations are invented independently, not read from a plan's prior_state.
    for label, candidate, observed, inventory, expected in [
        ("unchanged", reviewed, original, owned, (True, True, Finding.CONTAINED)),
        ("new serial", reviewed, later, owned, (True, False, Finding.CONTAINED)),
        (
            "new ID",
            reviewed,
            prior_state(instance="other"),
            missing,
            (True, False, Finding.UNKNOWN),
        ),
        ("unobserved", reviewed, None, owned, (True, None, Finding.CONTAINED)),
        ("retained", reviewed, original, retained, (True, True, Finding.EXPOSED)),
        ("replanned", replan, later, owned, (False, False, Finding.CONTAINED)),
        ("new successor", changed, original, owned, (False, True, Finding.CONTAINED)),
    ]:
        same_plan = candidate.digest == reviewed.digest
        same_state = None if observed is None else observed == original
        loss = planned_loss(candidate.document, inventory)
        if (same_plan, same_state, loss) != expected:
            raise RuntimeError(
                f"{label}: unexpected evidence {same_plan}, {same_state}, {loss}"
            )
        print(
            f"{label}: same_plan={same_plan} same_state={same_state} loss={loss.name}"
        )


def main() -> None:
    binary = shutil.which("terraform")
    if not binary:
        raise SystemExit(
            "requires Terraform with built-in terraform_data and plan JSON 1.2"
        )
    cli = Path(binary).resolve()
    one = frozenset({(PROVIDER, RESOURCE, "fixture")})
    inventories = [
        Inventory(frozenset(), one),
        Inventory(one, frozenset()),
        Inventory(frozenset(), frozenset()),
    ]
    replacement = BASE.replace('"v1"', '"v2"')
    create_first = replacement.replace(
        "}", "  lifecycle { create_before_destroy = true }\n}"
    )
    moved = """moved {
  from = terraform_data.example
  to = terraform_data.renamed
}
"""
    renamed = (PROVIDER, "terraform_data.renamed", "fixture")
    moved_inventories = [
        Inventory(frozenset({renamed}), one),
        Inventory(one.union({renamed}), frozenset()),
        Inventory(frozenset({renamed}), frozenset()),
    ]

    def check(body: str, expected: list[str], *, move: bool = False) -> SavedPlan:
        if move:
            body = moved + body.replace('"example"', '"renamed"')
        saved = generate(cli, body, prior_state())
        plan = saved.document
        actual = [row["change"]["actions"] for row in plan["resource_changes"]]
        if actual != [expected]:
            raise RuntimeError(f"unexpected plan: {actual}")
        row = plan["resource_changes"][0]
        if move and (
            row.get("previous_address") != RESOURCE or row["address"] != renamed[1]
        ):
            raise RuntimeError("missing address transition")
        catalogs = moved_inventories if move else inventories
        outcomes = [planned_loss(plan, inventory) for inventory in catalogs]
        oracle = [Finding.CONTAINED] * 3
        if "delete" in expected:
            oracle = [Finding.EXPOSED, Finding.CONTAINED, Finding.UNKNOWN]
        if outcomes != oracle:
            raise RuntimeError(f"{expected}: expected {oracle}, got {outcomes}")
        print("moved" if move else "original", expected, [v.name for v in outcomes])
        return saved

    check(BASE, ["no-op"])
    check(BASE.replace('"same"', '"new"'), ["update"])
    reviewed = check(replacement, ["delete", "create"])
    check(create_first, ["create", "delete"])
    check("terraform {}", ["delete"])
    check(BASE, ["no-op"], move=True)
    check(replacement, ["delete", "create"], move=True)
    check(create_first, ["create", "delete"], move=True)
    compare_evidence(cli, reviewed, replacement)
    compare_outputs(cli, replacement)


if __name__ == "__main__":
    main()
