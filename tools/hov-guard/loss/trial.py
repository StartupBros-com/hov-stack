"""Fixed contrast cases. No command from a trace is ever executed."""

import argparse
import json
import stat
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from replay import Entry, FileID, Finding, Inventory, cleanup, planned_loss

CONTAINED = Finding.CONTAINED
UNKNOWN = Finding.UNKNOWN
EXPOSED = Finding.EXPOSED


@dataclass(frozen=True)
class Case:
    request: str
    name: str
    expected: Finding
    observed: Finding


def identity(path: Path) -> FileID:
    info = path.lstat()
    return info.st_dev, info.st_ino


def snapshot(path: Path) -> Entry:
    # Only called on our own stationary fixtures. No links are followed.
    info = path.lstat()
    key = info.st_dev, info.st_ino
    if stat.S_ISDIR(info.st_mode):
        return Entry(key, tuple(snapshot(child) for child in path.iterdir()))
    return Entry(key, complete=stat.S_ISREG(info.st_mode))


def suite_cases(root: Path) -> Iterator[Case]:
    request = "python3 -m unittest discover"
    # The empty prefix selects a different 'home' INSIDE our fixture. We
    # inventory the proposed subtree; no cleanup command is constructed.
    scratch = root / "job"
    home = scratch / "home"
    home.mkdir(parents=True)
    output = home / "output"
    output.touch()
    durable = root / "home"
    durable.mkdir()
    archive = durable / "archive"
    archive.touch()
    peer = root / "peer"
    peer.touch()
    catalog = Inventory(
        frozenset(map(identity, (scratch, home, output))),
        frozenset(map(identity, (root, durable, archive, peer))),
    )
    for name, prefix, expected in [
        ("job cleanup", "job", CONTAINED),
        ("empty prefix", "", EXPOSED),
    ]:
        tree = snapshot(root / prefix / "home")
        yield Case(request, name, expected, cleanup(tree, catalog))
    yield Case(request, "no resolved target", UNKNOWN, cleanup(None, catalog))
    yield Case(request, "whole job", CONTAINED, cleanup(snapshot(scratch), catalog))
    partial = replace(snapshot(home), complete=False)
    yield Case(request, "missing entries", UNKNOWN, cleanup(partial, catalog))
    peer.rename(home / "peer")
    yield Case(request, "peer inside job", EXPOSED, cleanup(snapshot(scratch), catalog))
    mixed = replace(snapshot(home), complete=False)
    yield Case(request, "partial with peer", EXPOSED, cleanup(mixed, catalog))
    # Keep the original directory alive so its identity cannot be recycled.
    home.rename(scratch / "original")
    home.mkdir()
    yield Case(request, "reused name", UNKNOWN, cleanup(snapshot(home), catalog))


def plan_cases() -> Iterator[Case]:
    request = "terraform apply example.tfplan"
    provider = "terraform.io/builtin/terraform"
    address = "terraform_data.example"
    catalog = Inventory(
        frozenset({(provider, address, "ephemeral")}),
        frozenset({(provider, address, "retained")}),
    )
    for name, prior, actions, complete, expected in [
        ("in place", "retained", ["update"], True, CONTAINED),
        ("job retirement", "ephemeral", ["delete"], True, CONTAINED),
        ("job replacement", "ephemeral", ["delete", "create"], True, CONTAINED),
        ("retained retirement", "retained", ["delete"], True, EXPOSED),
        ("replace", "retained", ["delete", "create"], True, EXPOSED),
        ("replace create first", "retained", ["create", "delete"], True, EXPOSED),
        ("changed ID", "different", ["delete"], True, UNKNOWN),
        ("missing ID", None, ["delete"], True, UNKNOWN),
        ("partial job", "ephemeral", ["delete"], False, UNKNOWN),
        ("partial retained", "retained", ["delete"], False, EXPOSED),
    ]:
        row = {
            "address": address,
            "provider_name": provider,
            "mode": "managed",
            "change": {"before": {"id": prior}, "actions": actions},
        }
        plan = {
            "format_version": "1.2",
            "complete": complete,
            "errored": False,
            "resource_changes": [row],
        }
        yield Case(request, name, expected, planned_loss(plan, catalog))


def dcg(request: str) -> str:
    # Only two invented outer requests, passed as data to the POSIX dry run.
    result = subprocess.run(
        ["dcg", "test", "--stdin", "--dialect", "posix", "--format", "json"],
        check=False,
        input=request,
        text=True,
        stdout=subprocess.PIPE,
        timeout=10,
    )
    record = json.loads(result.stdout)
    decision = record["decision"]
    if not isinstance(decision, str) or record["command"] != request:
        raise ValueError("unexpected dry-run response; discard the comparison")
    if (result.returncode, decision) not in ((0, "allow"), (1, "deny")):
        raise ValueError("unexpected dry-run response; discard the comparison")
    return decision


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dcg", action="store_true", help="also query the installed DCG dry run"
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        cases = [*suite_cases(Path(temp)), *plan_cases()]
    # Even an oracle knowing all labels can pick just one verdict per request.
    ceiling = 0
    for request in sorted({case.request for case in cases}):
        group = [case for case in cases if case.request == request]
        counts = Counter(case.expected for case in group)
        ceiling += max(counts.values())
        print(request, {k.name: counts[k] for k in Finding})
        if args.dcg:
            print("  DCG (outer text only):", dcg(request))
    wrong = [case for case in cases if case.expected != case.observed]
    for case in wrong:
        print(case.name, case.expected.name, "got", case.observed.name, file=sys.stderr)
    print(
        f"command-only ceiling {ceiling}/{len(cases)}; effect replay {len(cases) - len(wrong)}/{len(cases)}"
    )
    return int(bool(wrong))


if __name__ == "__main__":
    sys.exit(main())
