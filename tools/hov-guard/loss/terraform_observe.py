"""Trusted observer for local Terraform 1.17.0 built-in terraform_data plans only."""

import json
import os
import stat
import subprocess
import sys
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

# The native driver launches this trusted script with -I, never from the candidate.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from replay import DELETIONS, Finding, Inventory, Resource, planned_loss

PROVIDER = "terraform.io/builtin/terraform"
VERSION = "1.17.0"
LIMIT = 4 * 1024 * 1024
Object = dict[str, Any]


class Refusal(Exception):
    pass


def require(condition: bool, reason: str = "unsupported") -> None:
    if not condition:
        raise Refusal(reason)


def unique(pairs: list[tuple[str, Any]]) -> Object:
    result = dict(pairs)
    require(len(result) == len(pairs), "unobserved")
    return result


def reject_constant(_: str) -> None:
    raise Refusal("unobserved")


def decode(data: bytes) -> Object:
    obj: Object = json.loads(
        data,
        object_pairs_hook=unique,
        parse_float=Decimal,
        parse_constant=reject_constant,
    )
    require(isinstance(obj, dict), "unobserved")
    return obj


def snapshot(path: str) -> bytes:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= LIMIT, "unobserved")
        data = stream.read(LIMIT + 1)
        require(len(data) == info.st_size, "unobserved")
        return data


def render(cli: str, artifact: bytes) -> Object:
    # No provider directory, project, network or inherited CLI settings. Render
    # the bytes we fingerprinted, not another open of the supplied pathname.
    with os.fdopen(os.memfd_create("render"), "w+b") as output:
        subprocess.run(
            [
                "/usr/bin/prlimit",
                "--fsize=16777216",
                "--as=2147483648",
                "--",
                "/usr/bin/bwrap",
                "--unshare-all",
                "--die-with-parent",
                "--new-session",
                "--cap-drop",
                "ALL",
                "--ro-bind",
                cli,
                "/terraform",
                "--ro-bind-data",
                "0",
                "/saved",
                "--size",
                "16777216",
                "--tmpfs",
                "/tmp",
                "--dev",
                "/dev",
                "--remount-ro",
                "/",
                "--chdir",
                "/tmp",
                "--",
                "/terraform",
                "show",
                "-json",
                "/saved",
            ],
            env={"HOME": "/tmp", "CHECKPOINT_DISABLE": "1", "TF_IN_AUTOMATION": "1"},
            input=artifact,
            stdout=output,
            stderr=subprocess.PIPE,
            check=True,
            timeout=15,
        )
        output.seek(0)
        return decode(output.read())


def inventory(data: bytes) -> Inventory[Resource]:
    obj = decode(data)
    require(set(obj) == {"disposable", "protected"})

    def keys(name: str) -> frozenset[Resource]:
        rows = obj[name]
        require(isinstance(rows, list))
        result = set()
        for pair in rows:
            require(
                isinstance(pair, list)
                and len(pair) == 2
                and all(isinstance(s, str) and s for s in pair)
            )
            result.add((PROVIDER, pair[0], pair[1]))
        return frozenset(result)

    return Inventory(keys("disposable"), keys("protected"))


def saved_state(artifact: bytes) -> Object:
    # Only this Terraform version's private tfstate member carries both the
    # lineage and serial. tfstate-prev may contain an empty lineage and zero.
    with ZipFile(BytesIO(artifact)) as z:
        names = z.namelist()
        require(
            len(set(names)) == len(names) and {"tfplan", "tfstate"} <= set(names),
            "unobserved",
        )
        remaining = 4 * LIMIT
        require(
            len(names) <= 256
            and sum(entry.file_size for entry in z.infolist()) <= remaining
        )

        def member(name: str) -> bytes:
            nonlocal remaining
            entry = z.getinfo(name)
            require(entry.compress_type in (ZIP_STORED, ZIP_DEFLATED))
            with z.open(entry) as stream:
                data = stream.read(remaining + 1)
            require(len(data) == entry.file_size and len(data) <= remaining)
            remaining -= len(data)
            return data

        # Terraform's rendered configuration omits removed-block provisioners.
        # Accept only native root HCL. Even a keyword in a comment can withhold.
        for name in names:
            if name.startswith("tfconfig/") and name != "tfconfig/modules.json":
                require(name.startswith("tfconfig/m-/") and name.endswith(".tf"))
                source = member(name)
                require(
                    not any(
                        keyword in source
                        for keyword in (b"provisioner", b"backend", b"cloud")
                    )
                )
        state = decode(member("tfstate"))
    require(state["terraform_version"] == VERSION)
    return state


def same(left: Any, right: Any) -> bool:
    # Plain dict equality treats true as 1; floats can round unlike JSON values together.
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            same(v, right[k]) for k, v in left.items()
        )
    if isinstance(left, list):
        return len(left) == len(right) and all(
            same(a, b) for a, b in zip(left, right, strict=True)
        )
    return bool(left == right)


def normalize(state: Object, moves: dict[str, str]) -> Object:
    # Compare the full v4 fixture state, undoing only known planner defaults
    # and address moves. Do not collapse instances sharing a resource address.
    require(
        state["version"] == 4 and type(state["serial"]) is int and state["serial"] >= 0
    )
    require(isinstance(state["lineage"], str) and bool(state["lineage"]))
    require(
        state.pop("terraform_version", VERSION) == VERSION
        and state.pop("check_results", None) is None
    )
    resources = state["resources"]
    require(isinstance(resources, list))
    for resource in resources:
        require(
            resource["provider"] == f'provider["{PROVIDER}"]'
            and resource["type"] == "terraform_data"
            and resource["mode"] == "managed"
            and "module" not in resource
        )
        resource["name"] = moves.get(resource["name"], resource["name"])
        for instance in resource["instances"]:
            require(
                instance.pop("sensitive_attributes", []) == []
                and instance.pop("identity_schema_version", 0) == 0
            )
            require(
                instance["attributes"].pop("store", None) is None
                and "index_key" not in instance
            )
            # Refresh copies lifecycle policy even on in-place updates. We still
            # bind the original state bytes and check replacement order separately.
            require(isinstance(instance.pop("create_before_destroy", False), bool))
        resource["instances"].sort(key=lambda obj: obj.get("deposed", ""))
    resources.sort(key=lambda obj: obj["name"])
    return state


def effects(doc: Object, saved: Object, current: Object) -> list[Object]:
    require(doc["format_version"] == "1.2" and doc["terraform_version"] == VERSION)
    require(
        doc["complete"] is True
        and doc["errored"] is False
        and not any(
            doc.get(k)
            for k in (
                "deferred_changes",
                "resource_drift",
                "action_invocations",
                "checks",
            )
        )
    )
    require(
        all(v["actions"] == ["no-op"] for v in doc.get("output_changes", {}).values())
    )
    root = doc["configuration"]["root_module"]
    require(
        not root.get("module_calls")
        and all(
            resource["type"] == "terraform_data" and not resource.get("provisioners")
            for resource in root.get("resources", [])
        )
    )
    rows = doc["resource_changes"]
    require(isinstance(rows, list) and len(rows) <= 256)
    prior = {}
    for resource in saved["resources"]:
        for instance in resource["instances"]:
            key = (resource["name"], instance.get("deposed"))
            require(key not in prior)
            prior[key] = instance
    moves: dict[str, str] = {}
    identities = set()
    result = []
    for row in rows:
        change = row["change"]
        actions = tuple(change["actions"])
        name = row["name"]
        require(
            row["provider_name"] == PROVIDER
            and row["mode"] == "managed"
            and row["type"] == "terraform_data"
            and row["address"] == "terraform_data." + name
        )
        require(
            actions in (*DELETIONS, ("create",), ("update",), ("no-op",))
            and "importing" not in change
            and "generated_config" not in change
        )
        previous = row.get("previous_address")
        origin = name
        if previous is not None:
            require(
                previous.startswith("terraform_data.") and previous != row["address"]
            )
            origin = previous.removeprefix("terraform_data.")
        # All instances (including deposed ones) must agree on the move.
        require(moves.setdefault(name, origin) == origin)
        deposed = row.get("deposed")
        instance = prior.pop((name, deposed), None)
        identity = None
        if actions == ("create",):
            require(instance is None and change["before"] is None and deposed is None)
        else:
            require(instance is not None)
            identity = change["before"]["id"]
            require(
                isinstance(identity, str)
                and 0 < len(identity) <= 256
                and identity == instance["attributes"]["id"]
            )
            require(identity not in identities)
            identities.add(identity)
            if actions == ("create", "delete"):
                require(instance.get("create_before_destroy") is True)
        result.append(
            {
                "address": row["address"],
                "previous_address": previous,
                "prior_id": identity,
                "deposed": deposed,
                "actions": list(actions),
            }
        )
    require(not prior and len(set(moves.values())) == len(moves))
    require(same(normalize(saved, moves), normalize(current, {})), "state_changed")
    require(doc["applyable"] is True, "no_changes")
    return result


def observe(cli: str, plan: str, state: str, policy: str) -> Object:
    require(Path(state).absolute() == Path.cwd() / "terraform.tfstate", "scope_changed")
    artifact, current, rules = map(snapshot, (plan, state, policy))
    saved = saved_state(artifact)
    doc = render(cli, artifact)
    changes = effects(doc, saved, decode(current))
    catalog = inventory(rules)
    # The replay classifier covers deletes and replacements. A retained object
    # must also be protected against in-place updates and address-only moves.
    edits = catalog.assess(
        (
            (PROVIDER, name, row["prior_id"])
            for row in changes
            if row["actions"] == ["update"] or row["previous_address"] is not None
            for name in (row["address"], row["previous_address"])
            if name is not None
        ),
        complete=True,
    )
    findings = (planned_loss(doc, catalog), edits)
    require(Finding.EXPOSED not in findings, "protected")
    require(Finding.UNKNOWN not in findings, "unknown")
    return {
        "outcome": "reviewable",
        "plan_sha256": sha256(artifact).hexdigest(),
        "state_sha256": sha256(current).hexdigest(),
        "inventory_sha256": sha256(rules).hexdigest(),
        "provider": PROVIDER,
        "effects": changes,
    }


if __name__ == "__main__":
    try:
        result = observe(*sys.argv[1:])
    except Refusal as exc:
        result = {"outcome": str(exc)}
    except (
        BadZipFile,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        result = {"outcome": "unobserved"}
    print(json.dumps(result, sort_keys=True))
