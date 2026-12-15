"""Child-only Linux trial. Run from a trusted checkout; no installation or live units."""

import argparse
import math
import os
import random
import signal
import statistics
import subprocess as sp
import tempfile
from pathlib import Path
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
TEMPLATE = REPO / "systemd-system/zram-swap.service"
ARMS = ("direct", "remove", "scratch")


def build(base: Path) -> Path:
    binary = base / "scope"
    sp.run(
        [
            "cc",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            str(HERE / "scope.c"),
            "-o",
            str(binary),
        ],
        check=True,
        timeout=30,
    )
    return binary


def launch(binary: Path, arm: str, work: Path, command: list[str]) -> sp.Popen[bytes]:
    if arm not in ARMS:
        raise ValueError(arm)
    env = {
        "HOME": str(work),
        "TMPDIR": str(work),
        "PATH": "/usr/bin:/bin",
        "LC_ALL": "C",
    }
    fd = os.open(work, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        prefix = [] if arm == "direct" else [str(binary), arm, str(fd)]
        return sp.Popen(
            [*prefix, *command],
            cwd=work,
            env=env,
            pass_fds=(fd,) if prefix else (),
            start_new_session=True,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
        )
    finally:
        os.close(fd)


def finish(proc: sp.Popen[bytes], data: bytes = b"", *, timeout: float = 30) -> bytes:
    try:
        out, _ = proc.communicate(data, timeout=timeout)
    except sp.TimeoutExpired:
        # A grandchild may still hold stdout after Bash exits. Each trial gets
        # its own process group; never wait for pipe EOF during error cleanup.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)
        raise
    if proc.returncode:
        raise sp.CalledProcessError(proc.returncode, proc.args, output=out)
    return out


def renderer() -> bytes:
    # As in tests/system-unit-render.test.sh, never source the installer.
    source = (REPO / "sync.sh").read_bytes()
    script = b'set -eu\nH="$HOME/.claude"\n'
    for name in (b"render_system_unit", b"unrender_system_unit"):
        start = source.index(b"\n" + name + b"() {") + 1
        end = source.index(b"\n}\n", start) + 3
        script += source[start:end]
    return (
        script
        + b"""render_system_unit "$1" candidate
unrender_system_unit candidate restored
cmp "$1" restored
cat candidate
"""
    )


def publish(dest: Path, received: bytes, expected: bytes) -> None:
    """Only accept verified bytes, never a worker's file or directory entry."""
    if not expected or received != expected:
        raise ValueError("unexpected output")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp) / "report"
        with staged.open("xb") as report:
            report.write(received)
        if staged.read_bytes() != expected:
            raise ValueError("stage mismatch")
        os.link(staged, dest)  # Same filesystem, no overwrite, no fallback.


def render(binary: Path, arm: str, script: bytes, template: bytes) -> float:
    start = perf_counter_ns()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = root / "work"
        work.mkdir(0o700)
        expected = template.replace(b"$HOME/", os.fsencode(work) + b"/")
        dest = root / "accepted"
        with launch(
            binary, arm, work, ["/bin/bash", "-s", "--", str(TEMPLATE)]
        ) as proc:
            received = finish(proc, script)
        if (work / "restored").read_bytes() != template:
            raise ValueError("incorrect round trip")
        publish(dest, received, expected)
        if dest.read_bytes() != expected:
            raise ValueError("incorrect publication")
        if (work / "candidate").samefile(dest):
            raise ValueError("shared worker inode")
    return (perf_counter_ns() - start) / 1e6


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=31)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 1000:
        parser.error("--rounds must be 1..1000")
    with tempfile.TemporaryDirectory() as tmp:
        binary = build(Path(tmp))
        script, template = renderer(), TEMPLATE.read_bytes()
        rng = random.Random(31)
        samples: dict[str, list[float]] = {arm: [] for arm in ARMS}
        for _ in range(args.rounds):
            for arm in rng.sample(ARMS, len(ARMS)):
                samples[arm].append(render(binary, arm, script, template))
        for arm, values in samples.items():
            delta = [a - b for a, b in zip(values, samples["direct"], strict=True)]
            print(
                f"{arm}: {len(values)} verified renders; median {statistics.median(values):.3f} ms; "
                f"paired delta median {statistics.median(delta):+.3f} ms, "
                f"p95 {sorted(delta)[math.ceil(len(delta) * 0.95) - 1]:+.3f} ms"
            )


if __name__ == "__main__":
    main()
