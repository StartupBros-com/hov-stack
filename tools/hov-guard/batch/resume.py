"""Linux restart trial. Count producer work and wrong candidates, not tracing time."""

import argparse
import hashlib
import os
import random
import re
import select
import signal
import subprocess as sp
import tempfile
from collections import Counter
from pathlib import Path

BINARY = Path(__file__).resolve().parents[1] / "target" / "batch-trial"
PRINTF = "/usr/bin/printf"
ENV = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}


def interrupt(root: Path, args: list[str], cut: str) -> None:
    with sp.Popen(
        [BINARY, "start", *args, cut],
        cwd=root,
        env=ENV,
        stdin=sp.PIPE,
        stdout=sp.PIPE,
    ) as child:
        assert child.stdout and select.select([child.stdout], [], [], 15)[0]
        assert child.stdout.readline() == b"ready\n"
        child.kill()
        assert child.wait(timeout=5) == -signal.SIGKILL
    assert os.path.lexists(root / "result") == (cut == "published")


def traced_resume(root: Path, args: list[str], conflict: bool) -> tuple[list[int], int]:
    trace = root / "trace"
    proc = sp.run(
        [
            "strace",
            "-ff",
            "-qq",
            "-s",
            "256",
            "-o",
            trace,
            "-e",
            "trace=execve,renameat2",
            BINARY,
            "resume",
            *args,
        ],
        cwd=root,
        env=ENV,
        capture_output=True,
        timeout=20,
        check=False,
    )
    if conflict:
        assert (proc.returncode, proc.stdout, proc.stderr) == (
            1,
            b"",
            b"missing or conflicting request\n",
        ), proc
    else:
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, b"applied\n", b""), (
            proc
        )
    launches = []
    roots = publishes = 0
    for path in root.glob("trace.*"):
        for line in path.read_text().splitlines():
            if line.startswith("execve("):
                assert line.endswith("= 0"), line
                if line.startswith(f'execve("{BINARY}",'):
                    roots += 1
                else:
                    assert line.startswith(f'execve("{PRINTF}",'), line
                    match = re.search(r'"([0-9]+)"\],', line)
                    assert match, line
                    launches.append(int(match[1]))
            if line.startswith("renameat2("):
                assert line.endswith("= 0"), line
                if ', AT_FDCWD, "result", RENAME_NOREPLACE)' in line:
                    publishes += 1
    assert roots == 1
    return sorted(launches), publishes


def expected(mode: str, value: int) -> bytes:
    return format(value, "04095d" if mode == "dec" else "04095x").encode() + b"\0"


def check_result(root: Path, claim: Path, wanted: list[bytes]) -> None:
    dest = root / "result"
    jobs = {f"job-{i:02d}": data for i, data in enumerate(wanted)}
    assert set(os.listdir(dest)) == {*jobs, "SHA256SUMS", "ORIGIN"}
    for name, data in jobs.items():
        assert (dest / name).read_bytes() == data
    manifest = "".join(
        f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in jobs.items()
    )
    assert (dest / "SHA256SUMS").read_bytes() == manifest.encode()
    assert (dest / "ORIGIN").samefile(claim / "sealed" / "proof")


def trial(
    root: Path, rng: random.Random, mode: str, cut: str, change: str
) -> dict[str, tuple[int, int]]:
    op = rng.randbytes(16).hex()
    inputs = "".join(rng.choices("12345678", k=20))
    interrupt(root, [op, mode, inputs], cut)
    claim = root / f".claim-{op}"
    prefix = int(cut) if cut.isdigit() else len(inputs)
    files = sorted(claim.glob("job-*"))
    assert len(files) == prefix
    # Give the controls identical checkpoint bytes. The verified control binds
    # each result to its own action, not to the rest of the batch or its ID.
    binary = hashlib.sha256(Path(PRINTF).read_bytes()).digest()
    cache = {}
    for i, path in enumerate(files):
        value = int(inputs[i]) * 100 + i
        data = path.read_bytes()[:4096]
        assert data == expected(mode, value)
        cache[binary, mode, value] = hashlib.sha256(data).digest()
    missing = list(range(prefix, len(inputs)))
    if change == "corrupt":
        i = rng.randrange(prefix)
        record = files[i].read_bytes()
        files[i].rename(root / "kept")
        files[i].write_bytes(b"!" + record[1:])
        missing.append(i)
    elif change == "input":
        inputs = str(int(inputs[0]) % 8 + 1) + inputs[1:]
    elif change == "producer":
        mode = "dec" if mode == "hex" else "hex"
    values = [int(digit) * 100 + i for i, digit in enumerate(inputs)]
    wanted = [expected(mode, value) for value in values]
    scores = {}
    for arm in ("restart", "filename", "keyed"):
        runs = wrong = 0
        for i, value in enumerate(values):
            hit = i < prefix and arm != "restart"
            if hit:
                data = files[i].read_bytes()[:4096]
                if arm == "keyed":
                    hit = (
                        cache.get((binary, mode, value))
                        == hashlib.sha256(data).digest()
                    )
            if not hit:
                fmt = r"%04095d\0" if mode == "dec" else r"%04095x\0"
                data = sp.check_output(
                    [PRINTF, fmt, str(value)], cwd=root, env={"LC_ALL": "C"}, timeout=5
                )
                runs += 1
            wrong += data != wanted[i]
        assert not wrong or arm == "filename"
        scores[arm] = runs, wrong

    conflict = change in ("input", "producer")
    launches, publishes = traced_resume(root, [op, mode, inputs], conflict)
    if conflict:
        assert not launches and not publishes and not os.path.lexists(root / "result")
    else:
        assert launches == sorted(values[i] for i in missing), (cut, change, launches)
        assert publishes == int(cut != "published")
        check_result(root, claim, wanted)
        scores["resume"] = len(launches), 0
    return scores


def main() -> None:
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 32), default=1)
    rounds = parser.parse_args().rounds
    rng = random.Random(1345)
    cases = [(str(i), "clean") for i in range(21)] + [
        ("17", "corrupt"),
        ("17", "input"),
        ("17", "producer"),
        ("sealed", "clean"),
        ("published", "clean"),
    ]
    runs: Counter[tuple[str, str]] = Counter()
    wrong: Counter[tuple[str, str]] = Counter()
    counts: Counter[str] = Counter()
    for _ in range(rounds):
        for mode in ("dec", "hex"):
            for cut, change in cases:
                label = (
                    change
                    if change != "clean"
                    else cut
                    if cut in ("17", "sealed", "published")
                    else "other prefixes"
                )
                with tempfile.TemporaryDirectory() as tmp:
                    scores = trial(Path(tmp), rng, mode, cut, change)
                counts[label] += 1
                for arm, (calls, errors) in scores.items():
                    runs[label, arm] += calls
                    wrong[label, arm] += errors
    print(
        "case | interruptions | producer starts / wrong jobs: restart filename keyed resume"
    )
    for label, count in counts.items():
        print(
            label,
            count,
            *(
                f"{runs[label, arm]}/{wrong[label, arm]}"
                if (label, arm) in runs
                else "conflict"
                for arm in ("restart", "filename", "keyed", "resume")
            ),
        )


if __name__ == "__main__":
    main()
