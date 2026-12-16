"""Compare serial and grouped authority for N competing candidates, one publication."""

import argparse
import json
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from recovery import BINARY, ENV, validate

Record = dict[str, Any]
GUARD = BINARY.parent / "release" / "hov-guard"


def trial(binary: Path, width: int, group: bool) -> tuple[float, float]:
    """One trusted harness with the entire queue ready. No batch formation delay."""
    start = time.perf_counter_ns()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work = root / "work"
        work.mkdir()
        pair = [root / "grants", root / "witness"]

        def invoke(args: list[str | Path], body: Record | None) -> bytes:
            return subprocess.check_output(
                args,
                cwd=work,
                env=ENV,
                timeout=20,
                input=json.dumps(body).encode() if body else b"",
            )

        def run(verb: str, records: list[Record], expected: str) -> list[Record]:
            args: list[str | Path] = [binary, "authority", verb, *pair]
            if verb == "settle":
                args.extend(["--observer", BINARY])
            if group and len(records) > 1:
                output = invoke([*args, "--group"], {"requests": records})
                replies = json.loads(output)["replies"]
            else:
                replies = [json.loads(invoke(args, item)) for item in records]
            assert [r["outcome"] for r in replies] == [expected] * len(records)
            return list(replies)

        generation = json.loads(invoke([binary, "authority", "init", *pair], None))[
            "generation"
        ]
        stat = work.stat()
        workspace = {"device": stat.st_dev, "inode": stat.st_ino}
        refs = [{"generation": generation, "grant": f"{i:032x}"} for i in range(width)]
        items = [
            {
                **ref,
                "action": {
                    "workspace": workspace,
                    "count": 2,
                    "mode": "ok",
                    "writer": i % 8 + 1,
                },
            }
            for i, ref in enumerate(refs)
        ]
        until = int(time.time()) + 120
        run(
            "confirm",
            [
                {**item, "until": until, "approval_id": f"{i + 100:032x}"}
                for i, item in enumerate(items)
            ],
            "confirmed",
        )
        requests = [{**item, "policy": "clear"} for item in items]
        before = time.perf_counter_ns()
        reservations = run("reserve", requests, "reserved_once")
        queue_ms = (time.perf_counter_ns() - before) / 1e6
        assert len({r["reservation"] for r in reservations}) == width
        assert all("reservation" not in r for r in run("reserve", requests, "reserved"))
        statuses = run("status", refs, "reserved")
        assert [r["operation_id"] for r in reservations] == [
            s["operation_id"] for s in statuses
        ]
        if width > 1:
            run("revoke", refs[1:], "revoked")
        winner = reservations[0]
        args = [winner["operation_id"], "2", "ok", "1"]
        invoke(
            [BINARY, "guarded", *args, binary, *pair],
            {**requests[0], "reservation": winner["reservation"]},
        )
        run("settle", items[:1], "settled")
        validate(work, args)
        elapsed_ms = (time.perf_counter_ns() - start) / 1e6
    return queue_ms, elapsed_ms


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reference",
        type=Path,
        default=GUARD,
        help="trusted single-request guard binary",
    )
    parser.add_argument("--width", type=int, choices=range(1, 17), default=8)
    parser.add_argument("--pairs", type=int, default=10)
    args = parser.parse_args()
    if args.pairs < 1 or not __debug__:
        parser.error("positive --pairs and enabled assertions required")
    print("pair arm width reserve_queue_ms through_verified_result_ms", flush=True)
    times: dict[str, list[float]] = {"serial": [], "group": []}
    for i in range(args.pairs):
        for arm in list(times) if i % 2 == 0 else list(reversed(times)):
            binary = GUARD if arm == "group" else args.reference.resolve()
            queue, elapsed = trial(binary, args.width, arm == "group")
            times[arm].append(elapsed)
            print(i, arm, args.width, round(queue, 3), round(elapsed, 3), flush=True)
    ratios = [a / b for a, b in zip(times["serial"], times["group"], strict=True)]
    print("median paired total ratio", round(statistics.median(ratios), 3))


if __name__ == "__main__":
    main()
