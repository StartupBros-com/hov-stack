#!/usr/bin/env python3
"""docker_mounts — which Docker containers bind-mount a path.

WHY (hov-stack#1413)
  A container runs as root in its own mount namespace, so proc_liveness.py's
  procfs walk never sees what it holds. reclaim-sweep.py has asked docker itself
  since 2026-10-25 (exited Supabase stacks mounted /tmp/sbl-stacks/*). The
  worktree removers did not: on 2026-12-14 wt-sweep removed a project's worktree
  that a running Supabase stack bind-mounted. The stack ran on the deleted
  inodes until its next start, when docker re-created each source as an empty
  root-owned directory and Kong exited 127. This module is now the one place
  both kinds of sweeper ask.

FAILURE DIRECTION
  Docker not installed, or no daemon to ask, means no container can start
  against the path, so nothing holds it. Any other failure (permission denied,
  a timeout, output that does not parse) is "cannot say", and callers keep the
  path. Every container counts, running or exited: an exited one comes back on
  `docker start` or through its restart policy. An inspect that stops early
  (killed, an unexplained non-zero exit, a container `ps` listed that it never
  answers for) is "cannot say" too: a partial inventory cannot clear a path.

CLI (lib/wt-preserve.sh's wt_container_hold):
    docker_mounts.py [--docker BIN] -- PATH [PATH...]
  exit 0  a container bind-mounts a source at or inside a PATH; one line per
          hold: "<container> (<state>) mounts <source>"
  exit 1  no container does
  exit 2  docker could not answer, or bad usage: treat as held
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Iterable, Sequence
from typing import NamedTuple

DOCKER = "docker"
TIMEOUT_S = 30
# One JSON object per container. `docker inspect` prints a container's name
# with a leading "/". The id lets every id `ps` listed be accounted for.
INSPECT_FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"state":{{json .State.Status}},'
    '"mounts":{{json .Mounts}}}'
)
# docker 29.7.2 writes "error: no such object: <id>", one line per id it
# could not find; older clients capitalise it.
GONE = "no such object:"


class Mount(NamedTuple):
    container: str
    state: str
    source: str


def bind_mounts(docker: str = DOCKER, timeout: float = TIMEOUT_S) -> tuple:
    """(the bind mounts of every container, running or exited, as Mount tuples;
    what docker said). The mounts are None when docker could not say."""
    def run(*args):
        return subprocess.run([docker, *args], capture_output=True, text=True, check=False,
                              stdin=subprocess.DEVNULL, timeout=timeout)

    try:
        ps = run("ps", "-aq", "--no-trunc")
        if ps.returncode != 0:
            if "Cannot connect to the Docker daemon" in ps.stderr:
                return [], "no daemon"
            return None, f"unknown: docker ps exited {ps.returncode}: {ps.stderr.strip()[-200:]}"
        ids = ps.stdout.split()
        if not ids:
            return [], "0 container(s) asked"
        inspect = run("inspect", "--format", INSPECT_FORMAT, *ids)
    except FileNotFoundError:
        return [], "not installed"
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"unknown: {e}"
    # A container removed between the two calls is reported gone, exit 1, and the
    # rest still answer. Nothing else excuses a non-zero exit: a signal (rc < 0) or
    # a bare failure can come after only some of the records were printed.
    gone, errors = set(), []
    for ln in inspect.stderr.splitlines():
        if GONE in ln.lower():
            gone.add(ln.rsplit(":", 1)[1].strip())
        elif ln.strip():
            errors.append(ln.strip())
    rc = inspect.returncode
    if errors or rc < 0 or (rc != 0 and not gone):
        return None, f"unknown: docker inspect exited {rc}: {' '.join(errors)[-200:]}"
    mounts, seen = [], set()
    try:
        for line in inspect.stdout.splitlines():
            if not line.strip():
                continue
            c = json.loads(line)
            seen.add(str(c["id"]))
            name = str(c.get("name") or "?").lstrip("/")
            state = str(c.get("state") or "?")
            for m in c.get("mounts") or ():
                if m.get("Type") == "bind" and m.get("Source"):
                    mounts.append(Mount(name, state, str(m["Source"])))
    except (ValueError, TypeError, AttributeError, KeyError):
        return None, "unknown: docker inspect printed something other than mounts"
    missing = [i for i in ids if i not in seen and i not in gone]
    if missing:
        return None, f"unknown: docker inspect answered for {len(ids) - len(missing)} of {len(ids)} container(s)"
    return mounts, f"{len(ids)} container(s) asked"


def _spellings(path: str) -> set:
    """`path` as written (absolute, normalised) and with its symlinks resolved."""
    out = {os.path.normpath(os.path.abspath(path))}
    try:
        out.add(os.path.realpath(path))
    except (OSError, ValueError):
        pass
    return out


def holds(mounts: Iterable, paths: Sequence) -> list:
    """(path, Mount) for each mount whose source is `path` or inside it. A mount
    of a directory above `path` does not count: removing `path` leaves that
    mount's own source in place."""
    found = []
    mounts = list(mounts)
    for p in paths:
        targets = _spellings(p)
        for m in mounts:
            sources = _spellings(m.source)
            if any(s == t or s.startswith(t.rstrip("/") + "/") for s in sources for t in targets):
                found.append((p, m))
    return found


def main(argv: Sequence | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0].split(" — ", 1)[1])
    ap.add_argument("--docker", default=DOCKER, metavar="BIN", help="docker CLI to ask (tests)")
    ap.add_argument("paths", nargs="+", metavar="PATH")
    a = ap.parse_args(argv)
    mounts, said = bind_mounts(a.docker)
    if mounts is None:
        print(f"docker could not say ({said})")
        return 2
    found = holds(mounts, a.paths)
    for _, m in found:
        print(f"{m.container} ({m.state}) mounts {m.source}")
    return 0 if found else 1


if __name__ == "__main__":
    sys.exit(main())
