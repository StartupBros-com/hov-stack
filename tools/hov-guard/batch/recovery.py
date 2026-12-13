"""Interrupt only this test's fixed publisher. Each observation is a fresh process."""

import argparse
import hashlib
import os
import random
import select
import shutil
import signal
import statistics
import subprocess as sp
import tempfile
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
BINARY = HERE.parent / "target" / "batch-trial"
ENV = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}
CUTS = ("claimed", "staged", "sealed", "published")
READERS = ("content", "identity", "native")


def interrupt(root: Path, args: list[str], cut: str) -> None:
    with sp.Popen(
        [BINARY, "attempt", *args, cut],
        cwd=root,
        env=ENV,
        stdin=sp.PIPE,
        stdout=sp.PIPE,
    ) as child:
        assert child.stdout and select.select([child.stdout], [], [], 15)[0]
        assert child.stdout.readline() == b"ready\n"
        child.kill()
        assert child.wait(timeout=5) == -signal.SIGKILL
        assert child.stdout.read() == b""


def observe(root: Path, args: list[str], reader: str) -> str:
    cmd = (
        [str(BINARY), "observe", *args]
        if reader == "native"
        else [
            "/bin/bash",
            "--noprofile",
            "--norc",
            str(HERE / "observe.sh"),
            reader,
            *args,
        ]
    )
    line = sp.check_output(cmd, cwd=root, env=ENV, timeout=5, text=True)
    assert line in ("applied\n", "unknown\n"), line
    return line.strip()


def validate(root: Path, args: list[str]) -> None:
    """Check the fixture without trusting the producer, either reader or their receipt."""
    op, count, mode, writer = args
    result = root / "result"
    expected = {}
    size = 262144 if mode == "large" else 4096
    for i in range(int(count)):
        expected[f"job-{i:02d}"] = (
            str(int(writer) * 100 + i).zfill(size - 1).encode() + b"\0"
        )
    assert set(os.listdir(result)) == {*expected, "SHA256SUMS", "ORIGIN"}
    for name, data in expected.items():
        assert (result / name).read_bytes() == data
    manifest = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n"
        for name, data in expected.items()
    )
    assert (result / "SHA256SUMS").read_bytes() == manifest.encode()
    assert (result / "ORIGIN").samefile(root / f".claim-{op}" / "proof")


def retry(root: Path, args: list[str]) -> None:
    # Traversal itself can update directory atime. Finish reading before
    # sampling metadata, and check metadata before any second traversal.
    paths = set(root.rglob("*")) | {root}
    data = {p: p.read_bytes() for p in paths if p.is_file()}
    before = {p: p.lstat() for p in paths}
    proc = sp.run(
        [BINARY, "attempt", *args],
        cwd=root,
        env=ENV,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 1 and not proc.stdout and b"file exists" in proc.stderr, (
        proc
    )
    for path, info in before.items():
        assert path.lstat() == info, path
    assert set(root.rglob("*")) | {root} == paths
    for path, contents in data.items():
        assert path.read_bytes() == contents, path


def main() -> None:
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=3, choices=range(1, 32))
    rounds = parser.parse_args().rounds
    rng = random.Random(1327)
    counts: Counter[str] = Counter()
    applied: Counter[tuple[str, str]] = Counter()
    timings: dict[str, list[float]] = {r: [] for r in READERS}

    def score(label: str, root: Path, args: list[str], owned: bool) -> None:
        counts[label] += 1
        for reader in rng.sample(READERS, len(READERS)):
            start = time.perf_counter_ns()
            status = observe(root, args, reader)
            if label == "published":
                timings[reader].append((time.perf_counter_ns() - start) / 1e6)
            if status == "applied":
                applied[label, reader] += 1
            if reader != "content" or owned:
                assert (status == "applied") == owned, (label, reader, status)

    for _ in range(rounds):
        for n, mode in [(1, "ok"), (4, "ok"), (20, "ok"), (4, "large")]:
            for cut in CUTS:
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    args = [rng.randbytes(16).hex(), str(n), mode, "1"]
                    result = root / "result"
                    interrupt(root, args, cut)
                    if cut == "published":
                        validate(root, args)
                    else:
                        assert not os.path.lexists(result)
                    score(cut, root, args, cut == "published")
                    retry(root, args)
                    if cut != "published":
                        continue

                    # A valid publication can disappear. Absence is not proof
                    # the operation never took effect. Keep originals alive.
                    result.rename(root / "kept")
                    score("moved", root, args, False)
                    retry(root, args)
                    shutil.copytree(root / "kept", result)
                    score("copy", root, args, False)
                    retry(root, args)
                    result.rename(root / "copy")
                    rival = [rng.randbytes(16).hex(), *args[1:]]
                    interrupt(root, rival, "published")
                    validate(root, rival)
                    score("rival", root, args, False)
                    score("winner", root, rival, True)
                    retry(root, args)
    print("case observations | applied: content identity native")
    for label, count in counts.items():
        print(label, count, *(applied[label, r] for r in READERS))
    for reader, times in timings.items():
        print(
            reader,
            "intact readback median ms",
            round(statistics.median(times), 3),
            "n",
            len(times),
        )
    print(
        "interruptions",
        sum(counts[k] for k in (*CUTS, "winner")),
        "rejected retries",
        sum(counts.values()) - counts["winner"],
    )


if __name__ == "__main__":
    main()
