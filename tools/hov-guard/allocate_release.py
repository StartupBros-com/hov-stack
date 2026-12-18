"""Fold reviewed pending notes into a release tree. Never execute a plugin or edit the checkout."""

import argparse
import re
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare_release import (
    git,
    highlight_block,
    listed,
    markdown_lines,
    oid,
    verify_source,
    version,
    version_edits,
)

ROOT = Path.cwd()
CHECKER = Path(__file__).resolve().parents[2] / "release/scripts/check-release-notes.sh"
NOTE = re.compile(r"[a-z0-9][a-z0-9-]*\.(patch|minor)\.md")


def files(ref: str, path: Path) -> list[Path]:
    entries = git(ROOT, "ls-tree", "-rz", ref, "--", str(path))
    result = []
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        mode, name = entry.split(b"\t", 1)
        if not mode.startswith(b"100644 blob "):
            raise ValueError(f"expected a regular file: {name!r}")
        result.append(Path(name.decode()))
    return result


def blob(ref: str, path: Path) -> bytes:
    return git(ROOT, "cat-file", "blob", f"{ref}:{path}")


def combine(ref: str, pending: Path, notes: list[Path], members: str) -> bytes:
    bullets = []
    sections = []
    for note in notes:
        if note.parent != pending or not NOTE.fullmatch(note.name):
            raise ValueError(
                f"expected {pending}/<slug>.patch.md or <slug>.minor.md: {note}"
            )
        lines = markdown_lines(note, blob(ref, note))
        if not lines or lines[0].strip() != "## Highlights":
            raise ValueError(f"start {note} with ## Highlights (no version title)")
        # Reference definitions are document-wide: another author's [guide]
        # can silently redirect an upgrade link after concatenation.
        if any("]:" in line for line in lines):
            raise ValueError(
                f"use inline links instead of reference definitions in {note}"
            )
        items, end = highlight_block(lines, note.name, fragment=True)
        bullets.extend(items)
        if tail := "".join(lines[end:]).strip():
            sections.append(tail)
    highlights = "## Highlights\n\n" + "\n".join(
        f"- {b}" for b in dict.fromkeys(bullets)
    )
    # Keep a generated bump identifiable if every pending file was withdrawn
    # since it was queued. Git merges two deletions without a conflict.
    content = (
        "\n\n".join(["<!-- queued plugin release -->", highlights, *sections]) + "\n"
    ).encode()
    subprocess.run(
        [str(CHECKER), "-", "--members-version", members],
        input=content,
        stdout=sys.stderr,
        check=True,
        timeout=60,
    )
    return content


def release_tree(
    ref: str, plugin: Path, old: str, new: str, notes: list[Path], content: bytes
) -> str:
    def read(path: Path) -> bytes:
        return blob(ref, path)

    updates = version_edits(plugin, old, new, read)
    for path in updates:
        if files(ref, path) != [path]:
            raise ValueError(f"missing release mirror: {path}")
    target = plugin / f"docs/release-notes/v{new}.md"
    if files(ref, target):
        raise ValueError(f"notes already exist: {target}")
    updates[target] = content
    # Build the tree from blobs. No checkout filters, plugin tests, or caller's index
    # in the writer job. Required plugin CI runs separately on the actual PR and queue.
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        git(ROOT, "read-tree", ref, index=index)
        edits = []
        for path, body in updates.items():
            obj = git(ROOT, "hash-object", "-w", "--stdin", data=body).decode().strip()
            edits.append(f"100644 {obj}\t{path}\0")
        for path in notes:
            edits.append(f"0 {'0' * len(ref)}\t{path}\0")
        git(
            ROOT,
            "update-index",
            "-z",
            "--index-info",
            data="".join(edits).encode(),
            index=index,
        )
        return git(ROOT, "write-tree", index=index).decode().strip()


def plan(
    ref: str, plugin: Path, *, validate_only: bool = False
) -> tuple[str, str] | None:
    pending = plugin / "docs/release-notes/pending"
    notes = files(ref, pending)
    if not notes:
        return None
    old = blob(ref, plugin / "VERSION").decode().strip()
    major, minor, patch = version(old)
    members = listed(ROOT, ref, plugin.name)
    if members is None or version(members) > version(old):
        raise ValueError(f"expected an existing marketplace listing for {plugin.name}")
    content = combine(ref, pending, notes, members)
    if validate_only:
        return None  # A feature PR is not the final squash commit on main.
    if members != old:
        print(f"{plugin.name}: waiting for the {old} marketplace pin", file=sys.stderr)
        return None
    report = runpy.run_path(
        str(CHECKER.parents[2] / "scripts/plugin-delivery-report.py")
    )
    (card,) = report["delivery"](ROOT, ref, plugin.name, None, 0)["cards"]
    if card.get("queued") != [str(path) for path in notes]:
        raise ValueError(
            card.get("reason", "marketplace source does not match queued plugin")
        )
    if card["missing_notes"]:
        raise ValueError(
            "backfill missing notes: "
            + ", ".join(f"{pending}/{sha}.patch.md" for sha in card["missing_notes"])
        )
    if any(p.name.endswith(".minor.md") for p in notes):
        new = f"{major}.{minor + 1}.0"
    else:
        new = f"{major}.{minor}.{patch + 1}"
    version(new)
    return new, release_tree(ref, plugin, old, new, notes, content)


def check(base: str, ref: str, plugin: Path) -> None:
    old = blob(base, plugin / "VERSION")
    if old == blob(ref, plugin / "VERSION"):
        plan(ref, plugin, validate_only=True)
        return
    # A queue merge may inherit notes absent when the PR was authored. Regenerate
    # from its actual base, comparing the entire plugin, including every deletion.
    expected = plan(base, plugin)
    if not expected or oid(ROOT, "rev-parse", f"{expected[1]}:{plugin}") != oid(
        ROOT, "rev-parse", f"{ref}:{plugin}"
    ):
        raise ValueError(
            "stale or incomplete release; let the allocator fold all pending notes"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["plan", "check"])
    parser.add_argument("--base")
    parser.add_argument("plugin")
    args = parser.parse_args()
    if not re.fullmatch("[a-z0-9][a-z0-9-]*", args.plugin):
        parser.error("invalid plugin name")
    try:
        ref = oid(ROOT, "rev-parse", "HEAD^{commit}")
        plugin = Path("plugins") / args.plugin
        if args.command == "check":
            if not args.base:
                parser.error("check requires --base")
            check(
                oid(ROOT, "rev-parse", "--verify", f"{args.base}^{{commit}}"),
                ref,
                plugin,
            )
        elif result := plan(ref, plugin):
            verify_source(ROOT, ref, f"refs/tags/{plugin.name}--v{result[0]}")
            print(*result)
        return 0
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        print(f"{args.plugin}: cannot allocate release: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
