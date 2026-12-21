"""Verify entries Git may omit from status, without touching the real index.

Read `git ls-files -v --stage -z` on stdin. Used by wt-preserve.sh and
embedded in hov-rm so both judge the same bytes. Any error keeps the tree.
"""

import os
import stat
import subprocess
import sys
from contextlib import ExitStack
from io import BytesIO
from typing import BinaryIO


def matches(tag: bytes, mode: bytes, oid: bytes, name: bytes) -> bool:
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
            data: BinaryIO
            if mode == b"120000":
                data = BytesIO(os.readlink(leaf, dir_fd=parent))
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
                data = stack.enter_context(os.fdopen(fd, "rb", closefd=False))
            else:
                return False
        except FileNotFoundError:
            # Sparse checkout deliberately leaves skip-worktree paths absent.
            return tag in (b"S", b"s")

        # Compare raw bytes, not filter output. Do not accept a replacement
        # object or fetch a missing blob from a remote while judging removal.
        with subprocess.Popen(
            ["git", "--no-replace-objects", "cat-file", "blob", oid],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        ) as reader:
            assert reader.stdout is not None
            while chunk := reader.stdout.read(65536):
                if data.read(len(chunk)) != chunk:
                    return False
            return reader.wait() == 0 and not data.read(1)


def clean() -> bool:
    os.environ["GIT_NO_LAZY_FETCH"] = "1"
    os.environ["GIT_ALLOW_PROTOCOL"] = ""
    records = sys.stdin.buffer.read().split(b"\0")
    if records.pop() != b"":
        return False
    for record in records:
        if record.startswith(b"H "):
            continue
        header, name = record.split(b"\t", 1)
        tag, mode, oid, stage = header.split()
        if (
            tag not in (b"h", b"s", b"S")
            or stage != b"0"
            or not matches(tag, mode, oid, name)
        ):
            return False
    return True


if __name__ == "__main__":
    try:
        os.chdir(sys.argv[1])
        sys.exit(0 if clean() else 1)
    except (OSError, ValueError):
        sys.exit(1)
