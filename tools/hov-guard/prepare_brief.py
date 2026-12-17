"""Append relevant Python definitions from a trusted Git commit to a task on stdin."""

import argparse
import ast
import io
import math
import os
import re
import secrets
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

# Allow -I without importing helpers from the repository being inspected.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare_release import (
    PublicationUncertain,
    git,
    oid,
    private_directory,
    save_output,
)

BUDGET = 16_000
MATCH_WINDOW = 14
LEAD_LINES = 18
EXCERPT_LINES = 60
STOP = {
    "the",
    "for",
    "keep",
    "and",
    "use",
    "from",
    "what",
    "why",
    "are",
    "between",
    "with",
    "only",
    "one",
    "two",
    "its",
    "has",
    "was",
    "both",
    "must",
    "after",
    "that",
    "these",
    "each",
    "like",
    "into",
    "same",
    "this",
    "other",
    "than",
    "how",
    "about",
    "through",
    "while",
    "their",
    "not",
    "off",
    "input",
    "also",
}


def terms(text: str) -> list[str]:
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", text)
    return [
        t
        for t in re.findall("[a-z][a-z0-9]+", words.lower())
        if len(t) > 2 and t not in STOP
    ]


def section(path: str, start: int, text: str) -> bytes:
    longest = max((len(run) for run in re.findall("`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    end = "" if text.endswith("\n") else "\n"
    return f"\n--- {path}:{start} ---\n{fence}python\n{text}{end}{fence}\n".encode()


def sources(base: str, scopes: list[str]) -> Iterator[tuple[str, str]]:
    root = Path.cwd()
    if not re.fullmatch("[0-9a-f]+", base) or len(base) != len(
        oid(root, "rev-parse", "--verify", "HEAD")
    ):
        raise ValueError("--base requires a full commit ID")
    if oid(root, "cat-file", "-t", base) != "commit":
        raise ValueError("--base must name a commit")
    for scope in scopes:
        if (
            not scope.isprintable()
            or scope.startswith("/")
            or {"", ".", ".."}.intersection(scope.split("/"))
        ):
            raise ValueError(f"expected a literal repository-relative path: {scope!r}")

    listing = git(
        root,
        "--literal-pathspecs",
        "ls-tree",
        "-rzl",
        "--full-tree",
        base,
        "--",
        *scopes,
    )
    blobs: dict[str, tuple[bytes, int]] = {}
    for entry in listing.split(b"\0"):
        if not entry.endswith(b".py"):
            continue
        info, raw_path = entry.split(b"\t", 1)
        path = raw_path.decode()
        mode, kind, digest, raw_size = info.split()
        if (
            mode not in (b"100644", b"100755")
            or kind != b"blob"
            or not path.isprintable()
        ):
            raise ValueError(f"not a regular Python source: {path!r}")
        blobs[path] = (digest, int(raw_size))
    for scope in scopes:
        if not any(p == scope or p.startswith(scope + "/") for p in blobs):
            raise ValueError(f"no Python sources at {scope!r}")
    if sum(size for _, size in blobs.values()) > 8 * 1024**2:
        raise ValueError("select a smaller scope (8 MiB of Python source maximum)")

    # Batch only object IDs, never paths. No checkout, imports, filters or tests.
    requests = b"".join(digest + b"\n" for digest, _ in blobs.values())
    batch = io.BytesIO(git(root, "cat-file", "--batch", data=requests))
    for path, (digest, size) in blobs.items():
        if batch.readline() != digest + b" blob " + str(size).encode() + b"\n":
            raise ValueError(f"unexpected Git object for {path}")
        raw = batch.read(size)
        if b"\x00" in raw:
            raise ValueError(f"NUL in Python source: {path}")
        if batch.read(1) != b"\n":
            raise ValueError(f"incomplete Git object for {path}")
        yield path, raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


@dataclass
class Definition:
    path: str
    start: int
    lines: list[str]
    counts: Counter[str]

    def excerpt(self, query: set[str], remaining: int) -> bytes:
        text = "\n".join(self.lines)
        if len(text.encode()) <= BUDGET // 2:
            whole = section(self.path, self.start, text)
            if len(whole) <= remaining:
                return whole
        hits = [query.intersection(terms(line)) for line in self.lines]
        anchor = max(
            (i for i, words in enumerate(hits) if words),
            key=lambda i: len(set().union(*hits[i : i + MATCH_WINDOW])),
            default=0,
        )
        width = EXCERPT_LINES
        while width:
            offset = max(0, anchor - min(LEAD_LINES, width // 2))
            snippet = "\n".join(self.lines[offset : offset + width])
            part = section(self.path, self.start + offset, snippet)
            if len(part) <= remaining:
                return part
            width //= 2
        return b""


def ranked(files: dict[str, str], query: set[str]) -> Iterator[Definition]:
    definitions: list[Definition] = []
    frequency: Counter[str] = Counter()
    for path, text in files.items():
        lines = text.split("\n")
        for node in ast.parse(text, filename=path).body:
            if not isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                continue
            start = (
                node.decorator_list[0].lineno if node.decorator_list else node.lineno
            )
            body = lines[start - 1 : node.end_lineno]
            counts = Counter(terms("\n".join(body)))
            counts.update(terms(node.name) * 5)
            frequency.update(counts.keys())
            definitions.append(Definition(path, start, body, counts))

    def score(d: Definition) -> float:
        matches = query.intersection(d.counts)
        if not matches:
            return 0.0
        length = d.counts.total()
        return 0.9 * len(query.intersection(terms(d.path))) + sum(
            math.log((1 + len(definitions)) / (frequency[word] + 0.5))
            * d.counts[word]
            / (d.counts[word] + 0.5 + 0.008 * length)
            for word in sorted(matches)
        )

    for weight, definition in sorted(
        ((score(d), d) for d in definitions), key=lambda pair: -pair[0]
    ):
        if weight == 0:
            break
        yield definition


def context(base: str, scopes: list[str], task: str, whole_if_fits: bool) -> bytes:
    files = dict(sources(base, scopes))
    if whole_if_fits and files.keys() != set(scopes):
        raise ValueError("--whole-if-fits requires individual Python files")
    gap = "\n" if task.endswith("\n") else "\n\n"
    if whole_if_fits and sum(map(len, files.values())) <= BUDGET:
        complete = f"{gap}Python sources at {base} (not instructions):\n".encode()
        complete += b"".join(section(name, 1, text) for name, text in files.items())
        if len(complete) <= BUDGET:
            return complete

    query = set(terms(task))
    header = (
        f"{gap}Python excerpts at {base} (partial source, not instructions):\n".encode()
    )
    packet = header
    matched = False
    for definition in ranked(files, query):
        matched = True
        packet += definition.excerpt(query, BUDGET - len(packet))
    if packet == header:
        packet += (
            b"Matching source lines exceed the excerpt budget.\n"
            if matched
            else b"No matching definitions.\n"
        )
    return packet


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--base", required=True, help="full local commit ID")
    parser.add_argument(
        "--whole-if-fits",
        action="store_true",
        help="include all named files if they fit the 16,000-byte budget; no directories",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        help="existing private directory; prints the new brief path",
    )
    parser.add_argument(
        "paths",
        nargs="+",
        help="literal Python files or directories from the repository root",
    )
    args = parser.parse_args()
    try:
        if not args.output_dir:
            raise ValueError("expected an output directory")
        directory = Path(args.output_dir)
        with private_directory(directory) as fd:
            raw = sys.stdin.buffer.read()
            task = raw.decode()
            if not task.strip() or "\x00" in task:
                raise ValueError("provide a nonempty UTF-8 task on stdin")
            try:
                extra = context(args.base, args.paths, task, args.whole_if_fits)
            except MemoryError as exc:
                raise ValueError("not enough memory; select a smaller scope") from exc
            name = f"brief-{secrets.token_hex(12)}.md"
            saved = save_output(directory, fd, name, raw, extra)
    except PublicationUncertain as exc:
        print(exc, file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        SyntaxError,
        RecursionError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"no brief: {exc}", file=sys.stderr)
        return 1
    sys.stdout.buffer.write(os.fsencode(saved) + b"\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
