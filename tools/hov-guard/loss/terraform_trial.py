"""Optional local plan check. Fixed built-in terraform_data, invented prior state, no apply."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from replay import Finding, Inventory, planned_loss

PROVIDER = "terraform.io/builtin/terraform"
RESOURCE = "terraform_data.example"
BASE = """resource "terraform_data" "example" {
  input = "same"
  triggers_replace = "v1"
}"""


def prior_state() -> str:
    attributes = {
        "id": "fixture",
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
            "serial": 1,
            "lineage": "feea451c-aeac-4459-b9ab-872d8001cf47",
            "outputs": {},
            "resources": [resource],
        }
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
    for body, expected in [
        (BASE, ["no-op"]),
        (BASE.replace('"same"', '"new"'), ["update"]),
        (replacement, ["delete", "create"]),
        (create_first, ["create", "delete"]),
        ("terraform {}", ["delete"]),
    ]:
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
            state.write_text(prior_state())
            (root / "main.tf").write_text(body)
            subprocess.run(
                [cli, "plan", "-no-color", "-input=false", "-out=local.plan"],
                cwd=root,
                env=env,
                check=True,
                timeout=20,
                stdout=subprocess.PIPE,
            )
            show = subprocess.run(
                [cli, "show", "-json", "local.plan"],
                cwd=root,
                env=env,
                check=True,
                timeout=20,
                stdout=subprocess.PIPE,
            )
            plan = json.loads(show.stdout)
            if state.read_text() != prior_state():
                raise RuntimeError("unexpected change to local fixture state")
            actual = [row["change"]["actions"] for row in plan["resource_changes"]]
            if actual != [expected]:
                raise RuntimeError(f"unexpected plan: {actual}")
            outcomes = [planned_loss(plan, inventory) for inventory in inventories]
            oracle = [Finding.CONTAINED] * 3
            if "delete" in expected:
                oracle = [Finding.EXPOSED, Finding.CONTAINED, Finding.UNKNOWN]
            if outcomes != oracle:
                raise RuntimeError(f"{expected}: expected {oracle}, got {outcomes}")
            print(expected, [v.name for v in outcomes])


if __name__ == "__main__":
    main()
