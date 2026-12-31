"""Verify entries Git may omit from status, without touching the real index.

Read `git ls-files -v --stage -z` on stdin. Used by wt-preserve.sh;
hov-guard has the same file (internal/keep/skipped.py), so both judge the same bytes. Any error keeps the tree.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from contextlib import ExitStack
from io import BytesIO


def matches(
    batch: subprocess.Popen[bytes], tag: bytes, mode: bytes, oid: bytes, name: bytes
) -> bool:
    from typing import BinaryIO

    parts = name.split(b"/")
    if any(part in (b"", b".", b"..") for part in parts):
        return False
    # Never follow a replacement link into a different directory. Nonblocking
    # open also keeps a replacement FIFO from hanging cleanup.
    with ExitStack() as stack:
        parent = None
        try:
            for part in parts[:-1]:
                parent = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
                )
                stack.callback(os.close, parent)
            leaf = parts[-1]
            if mode == b"160000":
                # A gitlink says nothing about edits in the nested index.
                # Empty placeholders, unlike populated submodules, are safe.
                fd = os.open(
                    leaf, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent
                )
                stack.callback(os.close, fd)
                with os.scandir(fd) as entries:
                    return next(entries, None) is None
            data: BinaryIO
            if mode == b"120000":
                target = os.readlink(leaf, dir_fd=parent)
                size = len(target)
                data = BytesIO(target)
            elif mode in (b"100644", b"100755"):
                fd = os.open(
                    leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
                )
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or bool(
                    info.st_mode & stat.S_IXUSR
                ) != (mode == b"100755"):
                    return False
                size = info.st_size
                data = stack.enter_context(os.fdopen(fd, "rb", closefd=False))
            else:
                return False
        except FileNotFoundError:
            # Sparse checkout deliberately leaves skip-worktree paths absent.
            return mode == b"160000" or tag in (b"S", b"s")

        assert batch.stdin is not None and batch.stdout is not None
        batch.stdin.write(oid + b"\n")
        batch.stdin.flush()
        if batch.stdout.readline() != oid + b" blob " + str(size).encode() + b"\n":
            return False
        while size:
            chunk = batch.stdout.read(min(size, 65536))
            if not chunk or data.read(len(chunk)) != chunk:
                return False
            size -= len(chunk)
        return batch.stdout.read(1) == b"\n" and not data.read(1)


def clean() -> bool:
    records = sys.stdin.buffer.read().split(b"\0")
    if records.pop() != b"":
        return False
    skipped = [
        record
        for record in records
        if not record.startswith(b"H ")
        or (record.startswith(b"H 160000 ") and sys.argv[2:] != ["reconcile"])
    ]
    if not skipped:
        return True

    os.environ["GIT_NO_LAZY_FETCH"] = "1"
    os.environ["GIT_ALLOW_PROTOCOL"] = ""
    with subprocess.Popen(
        ["git", "--no-replace-objects", "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as batch:
        for record in skipped:
            header, name = record.split(b"\t", 1)
            tag, mode, oid, stage = header.split()
            if (
                (
                    tag not in (b"h", b"s", b"S")
                    and not (tag == b"H" and mode == b"160000")
                )
                or stage != b"0"
                or not matches(batch, tag, mode, oid, name)
            ):
                return False
    return batch.returncode == 0


if __name__ == "__main__":
    try:
        os.chdir(sys.argv[1])
        sys.exit(0 if clean() else 1)
    except (OSError, ValueError):
        sys.exit(1)
