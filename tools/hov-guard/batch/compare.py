"""Matched Linux fixtures. Only generated commands, always in private directories."""

import argparse
import hashlib
import json
import math
import os
import random
import select
import shlex
import shutil
import stat
import statistics
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

ARMS = ("direct", "staged", "literal", "native")
BINARY = Path(__file__).resolve().parents[1] / "target" / "batch-trial"
DCG = shutil.which("dcg")


def job(i: int) -> str:
    return f"job-{i:02d}"


def payload(count: int, mode: str, writer: int) -> dict[str, bytes]:
    width = 262143 if mode == "large" else 4095
    return {
        job(i): str(writer * 100 + i).zfill(width).encode() + b"\0"
        for i in range(count)
    }


def recipe(arm: str, count: int, mode: str, writer: int, gate: bool) -> str:
    if arm == "native":
        args = [str(BINARY), str(count), mode, str(writer)]
        return shlex.join(args + (["gate"] if gate else []))
    stage = "result" if arm == "direct" else f".stage-{writer}"
    sink = ">" if arm == "literal" else "| dcg create-new --quiet"
    lines = ["{", "set -euC -o pipefail", "umask 077", f"mkdir {stage}", f"cd {stage}"]
    for start in range(0, count, 4):
        wave = range(start, min(count, start + 4))
        for i in wave:
            number = (
                "bad" if mode == "fail" and i == count - 1 else str(writer * 100 + i)
            )
            fmt = r"%0262143d\0" if mode == "large" else r"%04095d\0"
            lines += [f"/usr/bin/printf '{fmt}' {number} {sink} {job(i)} &", f"p{i}=$!"]
        lines.append("failed=0")
        lines.extend(f'wait "$p{i}" || failed=1' for i in wave)
        lines.append('test "$failed" = 0 || exit 1')
    names = " ".join(map(job, range(count)))
    lines += [
        f"sha256sum {names} {sink} SHA256SUMS",
        "checksum=$(sha256sum SHA256SUMS)",
        f"ids=$(stat -c '%d:%i' . {names} SHA256SUMS)",
        "cd ..",
    ]
    if gate:
        lines += ["printf 'ready\\n'", "IFS= read -r token", 'test "$token" = "!"']
    if arm != "direct":
        # Some versions of mv return zero even when -n skipped the move.
        lines += [f"mv -nT --no-copy {stage} result", f"test ! -e {stage}"]
    lines += [r'''printf '%s\n' "$checksum" "$ids"''', "}"]
    return "\n".join(lines)


def decision(text: str, cwd: Path | None = None) -> dict[str, str]:
    proc = sp.run(
        ["dcg", "test", "--dialect", "posix", "--format", "json", "--stdin"],
        input=text,
        text=True,
        stdout=sp.PIPE,
        timeout=10,
        check=False,
        cwd=cwd,
    )
    row = json.loads(proc.stdout)
    if row.get("command") != text or (proc.returncode, row.get("decision")) not in {
        (0, "allow"),
        (1, "deny"),
    }:
        raise RuntimeError(f"unscored DCG result: {proc.returncode} {row}")
    return row


def check(root: Path, text: str) -> None:
    row = decision(text, root)
    if row["decision"] != "allow":
        raise RuntimeError(f"not run; DCG denied {row.get('rule_id')}")


def launch(root: Path, arm: str, text: str) -> tuple[sp.Popen[bytes], int]:
    if not DCG:
        raise RuntimeError("dcg required")
    check(root, text)
    start = time.perf_counter_ns()
    inline = arm not in ("native", "script")
    args = ["/bin/bash", "--noprofile", "--norc", "-s"] if inline else shlex.split(text)
    env = {
        "LC_ALL": "C",
        "HOME": str(root),
        "PATH": f"/usr/bin:/bin:{Path(DCG).parent}",
    }
    if shutil.which("dcg", path=env["PATH"]) != DCG:
        raise RuntimeError("DCG binary differs between policy check and execution")
    proc = sp.Popen(
        args, cwd=root, env=env, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE
    )
    if inline:
        assert proc.stdin is not None
        proc.stdin.write(text.encode() + b"\n")
        proc.stdin.flush()
    return proc, start


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify(
    root: Path, expected: dict[str, bytes], receipt: bytes | None = None
) -> None:
    """Independent oracle: exact members, types, binary bytes and pre-commit identities."""
    dest = root / "result"
    assert stat.S_ISDIR(dest.lstat().st_mode)
    manifest = "".join(
        f"{sha(data)}  {name}\n" for name, data in expected.items()
    ).encode()
    files = {**expected, "SHA256SUMS": manifest}
    assert set(os.listdir(dest)) == set(files)
    ids = [dest.lstat()]
    for name, data in files.items():
        path = dest / name
        info = path.lstat()
        assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        assert info.st_size == len(data) and path.read_bytes() == data, name
        ids.append(info)
    if receipt is not None:
        lines = [
            f"{sha(manifest)}  SHA256SUMS",
            *(f"{s.st_dev}:{s.st_ino}" for s in ids),
        ]
        assert receipt == ("\n".join(lines) + "\n").encode(), receipt


def failure(arm: str, count: int) -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with launch(root, arm, recipe(arm, count, "fail", 1, False))[0] as proc:
            out, err = proc.communicate(timeout=15)
            assert (
                proc.returncode == 1 and not out and b"expected a numeric value" in err
            ), (out, err)
        dest = root / "result"
        if arm == "direct":
            assert (dest / job(count - 1)).read_bytes() == b"0" * 4095 + b"\0"
            assert not (dest / "SHA256SUMS").exists()
        else:
            assert not os.path.lexists(dest)
        return os.path.lexists(dest)


def collision(arm: str, kind: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        dest = root / "result"
        sentinel = root / "keep"
        sentinel.write_bytes(b"old")
        if kind == "file":
            dest.write_bytes(b"occupied")
        elif kind == "directory":
            dest.mkdir()
        else:
            dest.symlink_to("keep" if kind == "link" else "missing")
        before = [p.lstat() for p in (dest, sentinel)]
        with launch(root, arm, recipe(arm, 2, "ok", 1, False))[0] as proc:
            out, err = proc.communicate(timeout=15)
            assert proc.returncode != 0 and not out, (out, err)
        assert before == [p.lstat() for p in (dest, sentinel)]
        assert sentinel.read_bytes() == b"old" and not os.path.lexists(root / "missing")
        if kind == "file":
            assert dest.read_bytes() == b"occupied"
        elif kind == "directory":
            assert not list(dest.iterdir())
        else:
            assert os.readlink(dest) == ("keep" if kind == "link" else "missing")


def race(arm: str, count: int, writers: int) -> int:
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        dest = root / "result"
        procs = [
            stack.enter_context(launch(root, arm, recipe(arm, count, "ok", w, True))[0])
            for w in range(1, writers + 1)
        ]
        for proc in procs:
            assert proc.stdout and select.select([proc.stdout], [], [], 15)[0]
            if proc.stdout.readline() != b"ready\n":
                raise RuntimeError(proc.communicate(timeout=5))
        assert not os.path.lexists(dest)
        for proc in procs:
            assert proc.stdin
            proc.stdin.write(b"!\n")
            proc.stdin.flush()
        deadline = time.monotonic() + 15
        while not os.path.lexists(dest):
            if time.monotonic() >= deadline:
                raise TimeoutError("no publisher committed")
        # Inspect on first sight, before waiting for any writer's status.
        number = int((dest / job(0)).read_bytes()[:-1])
        winner = number // 100
        assert 1 <= winner <= writers
        expected = payload(count, "ok", winner)
        verify(root, expected)
        for writer, proc in enumerate(procs, 1):
            out, err = proc.communicate(timeout=15)
            if writer == winner:
                assert proc.returncode == 0 and not err, err
                verify(root, expected, out)
            else:
                assert proc.returncode != 0 and not out, (writer, out, err)
                assert (root / f".stage-{writer}").is_dir() or arm == "native"
        return winner


def timed(arm: str, count: int, mode: str) -> tuple[float, float, int]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        expected = payload(count, mode, 1)
        if arm == "script":
            # A preinstalled script gets the same amortization as a built binary.
            # Check the complete source separately, before writing any of it.
            source = recipe("literal", count, mode, 1, False)
            check(root, source)
            with (root / "fixture.sh").open("x") as script:
                print(source, file=script)
        start = time.perf_counter_ns()
        text = (
            "/bin/bash --noprofile --norc ./fixture.sh"
            if arm == "script"
            else recipe(arm, count, mode, 1, False)
        )
        proc, checked = launch(root, arm, text)
        with proc:
            out, err = proc.communicate(timeout=15)
            assert proc.returncode == 0 and not err, (proc.returncode, err)
        verify(root, expected, out)
        end = time.perf_counter_ns()
        return (end - start) / 1e6, (end - checked) / 1e6, len(text.encode())


def receipt_controls() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        expected = payload(4, "ok", 1)
        with launch(root, "native", recipe("native", 4, "ok", 1, False))[0] as proc:
            out, err = proc.communicate(timeout=15)
            assert proc.returncode == 0 and not err, err
        verify(root, expected, out)
        for wrong in (
            b"",
            out[1:],
            out + b"extra\n",
            out.splitlines(keepends=True)[0] + b"0:0\n" * 6,
        ):
            try:
                verify(root, expected, wrong)
            except AssertionError:
                continue
            raise AssertionError("accepted altered receipt")
        # A second, byte-identical batch must not accept the first receipt.
        with tempfile.TemporaryDirectory() as other:
            other_root = Path(other)
            with launch(other_root, "native", recipe("native", 4, "ok", 1, False))[
                0
            ] as proc:
                other_out, err = proc.communicate(timeout=15)
                assert proc.returncode == 0 and not err, err
            verify(other_root, expected, other_out)
            try:
                verify(other_root, expected, out)
            except AssertionError:
                return
            raise AssertionError("accepted receipt from a different directory")


def loop_probes() -> None:
    # Policy observations only. Do not feed these strings to an interpreter.
    with tempfile.TemporaryDirectory() as tmp:
        for sink in ('> "result/job-$i"', '| dcg create-new "result/job-$i"'):
            for count in (1, 4, 5, 20):
                ids = " ".join(f"{i:02d}" for i in range(count))
                text = f"mkdir result && for i in {ids}; do /usr/bin/printf '%04095d\\0' 1\"$i\" {sink}; done"
                row = decision(text, Path(tmp))
                print("dry run", count, sink, row["decision"], row.get("rule_id", ""))


def main() -> None:
    if not __debug__:
        raise RuntimeError("assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=21)
    parser.add_argument("--races", type=int, default=10)
    args = parser.parse_args()
    if not 1 <= args.rounds <= 101 or not 1 <= args.races <= 100:
        parser.error("rounds: 1..101; races: 1..100")
    print("DCG", decision("printf sample")["dcg_version"], flush=True)
    loop_probes()
    rng = random.Random(1321)
    for arm in ARMS:
        visible = sum(failure(arm, n) for n in (1, 4, 5, 20))
        for kind in ("directory", "file", "link", "dangling"):
            collision(arm, kind)
        print(
            arm,
            f"failed batches visible={visible}/4; occupied unchanged=4/4",
            flush=True,
        )
    for arm in ARMS[1:]:
        for _ in range(args.races):
            race(arm, 4, 8)
        print(arm, f"intact single winners={args.races}/{args.races} x 8", flush=True)
    receipt_controls()
    print("altered or foreign receipts rejected=5/5", flush=True)
    arms = (*ARMS, "script")
    for count, mode in [(1, "ok"), (4, "ok"), (20, "ok"), (4, "large")]:
        samples: dict[str, list[float]] = {a: [] for a in arms}
        execution: dict[str, list[float]] = {a: [] for a in arms}
        sizes: dict[str, int] = {}
        for _ in range(args.rounds):
            for arm in rng.sample(arms, len(arms)):
                elapsed, run, sizes[arm] = timed(arm, count, mode)
                samples[arm].append(elapsed)
                execution[arm].append(run)
        for arm, times in samples.items():
            p95 = sorted(times)[math.ceil(len(times) * 0.95) - 1]
            print(
                count,
                mode,
                arm,
                f"n={len(times)} bytes={sizes[arm]} median={statistics.median(times):.3f} p95={p95:.3f} run-median={statistics.median(execution[arm]):.3f} ms",
                flush=True,
            )


if __name__ == "__main__":
    main()
