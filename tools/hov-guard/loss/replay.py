"""Offline loss classification. No filesystem access, subprocesses or authorization.

Question: would a proposed recursive cleanup or a planned resource deletion
reach a protected object? Not a safety classification of the entire program.
The ledger and effect observations must be independent of the request text.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Generic, TypeVar


class Finding(Enum):
    # A known protected effect survives a partial observation, in either order.
    CONTAINED = 0
    UNKNOWN = 1
    EXPOSED = 2


Key = TypeVar("Key")


@dataclass(frozen=True)
class Inventory(Generic[Key]):
    disposable: frozenset[Key]  # scoped to this job, not every scratch object
    protected: frozenset[Key]

    def assess(self, affected: Iterable[Key | None], *, complete: bool) -> Finding:
        result = Finding.CONTAINED if complete else Finding.UNKNOWN
        for key in affected:
            if key is not None and key in self.protected:
                return Finding.EXPOSED
            if key is None or key not in self.disposable:
                result = Finding.UNKNOWN
        return result


FileID = tuple[int, int]  # device, inode in a stable fixture snapshot


@dataclass(frozen=True)
class Entry:
    identity: FileID
    children: tuple["Entry", ...] = ()
    complete: bool = True


def cleanup(root: Entry | None, inventory: Inventory[FileID]) -> Finding:
    """Model the entire observed subtree, including the proposed target itself."""
    if root is None:
        return Finding.UNKNOWN

    def affected() -> Iterable[FileID | None]:
        pending = [root]
        while pending:
            entry = pending.pop()
            yield entry.identity
            if not entry.complete:
                yield None
            pending.extend(entry.children)

    return inventory.assess(affected(), complete=True)


Resource = tuple[str, str, str]  # provider, address, prior ID within one workspace
DELETIONS = (("delete",), ("delete", "create"), ("create", "delete"))
NO_DELETE = (("no-op",), ("read",), ("create",), ("update",))


def _deletions(changes: list[object]) -> Iterable[Resource | None]:
    for row in changes:
        if not isinstance(row, dict) or not isinstance(row.get("change"), dict):
            yield None
            continue
        change = row["change"]
        actions = change.get("actions")
        if not isinstance(actions, list):
            yield None
            continue
        if tuple(actions) in NO_DELETE:
            continue
        before = change.get("before")
        if tuple(actions) not in DELETIONS or not isinstance(before, dict):
            yield None
            continue
        provider = row.get("provider_name")
        prior = before.get("id")
        if (
            row.get("mode") != "managed"
            or not isinstance(provider, str)
            or not provider
            or not isinstance(prior, str)
            or not prior
        ):
            yield None
            continue
        # Even prior_state can use the new address. Protection follows either
        # name, but a move never transfers disposable status by itself.
        addresses = [row.get("address")]
        if "previous_address" in row:
            addresses.append(row["previous_address"])
        for address in addresses:
            if isinstance(address, str) and address:
                yield provider, address, prior
            else:
                yield None


def planned_loss(plan: Mapping[str, object], inventory: Inventory[Resource]) -> Finding:
    """Terraform JSON 1.2 projection: explicit managed deletes/replacements only."""
    changes = plan.get("resource_changes")
    if plan.get("format_version") != "1.2" or not isinstance(changes, list):
        return Finding.UNKNOWN
    complete = (
        plan.get("complete") is True
        and plan.get("errored") is False
        and plan.get("deferred_changes", []) == []
    )
    return inventory.assess(_deletions(changes), complete=complete)
