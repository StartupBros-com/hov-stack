"""One CPU share, one matched trial, then finish the list. Also runs alone in a kit."""

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

EXAMPLE = "compute-pool split cases.txt --cores 16 --split 4 --check ./verify --out results -- ./solve {}"


def arguments(parser):
    parser.description = (
        "Compare one case at a time with several sharing the same CPUs. Runs locally, never rents. "
        "Only for repeatable independent cases. After -- give an executable and its arguments; "
        "a {} argument becomes the case, otherwise the case is appended. Both commands get "
        "$OUT and OMP_NUM_THREADS. Use a new output folder."
    )
    parser.epilog = "Example: " + EXAMPLE
    parser.add_argument("cases", help="file of unique case names, one per line")
    parser.add_argument("--cores", required=True, type=int, help="total assigned threads, not threads per case")
    parser.add_argument("--split", required=True, type=int, help="concurrent cases to try, at least two")
    parser.add_argument(
        "--check", required=True, help="executable given the case: verify $OUT, print nonnegative useful work, exit 0"
    )
    parser.add_argument("--out", required=True, type=Path, help="new folder for all attempts and report.json")
    parser.add_argument("--hourly", type=float, help="optional dollars per hour for this CPU share, for estimates only")
    parser.add_argument("--json", action="store_true", help="print the full report")
    parser.set_defaults(command=[], fn=run)


def read_cases(path):
    cases = [s.strip() for s in path.read_text(encoding="utf-8").splitlines() if s.strip()]
    if not cases or len(set(cases)) != len(cases) or any("\0" in s for s in cases):
        raise ValueError(f"{path}: need distinct case names, one per line")
    return cases


def attempt(args, folder, threads, case):
    folder.mkdir(parents=True)
    row = {"case": case, "path": str(folder.relative_to(args.out)), "threads": threads, "work": None}
    env = dict(os.environ, OUT=str(folder.absolute()), OMP_NUM_THREADS=str(threads))
    cmd = [case if word == "{}" else word for word in args.command]
    if "{}" not in args.command:
        cmd.append(case)
    with (folder / "log").open("wb") as log:
        try:
            subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, check=True)
            with tempfile.TemporaryFile() as output:
                subprocess.run(
                    [args.check, case], env=env, stdin=subprocess.DEVNULL, stdout=output, stderr=log, check=True
                )
                output.seek(0)
                text = output.read(129)
                work = float(text)
                if len(text) > 128 or not math.isfinite(work) or work < 0:
                    raise ValueError("expected one finite nonnegative number")
                row["work"] = work
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            row["error"] = str(exc)
    return row


def saving(a, b):
    # Same fixed hourly rate. Never promote an incomplete arm or a comparison with no signal.
    if not a["failed"] and not b["failed"] and a["work"] and b["work"]:
        return 1 - (b["seconds"] / b["work"]) / (a["seconds"] / a["work"])
    return None


def measure(args, cases):
    start = time.monotonic()
    best, attempts, pairs = {}, [], []
    width = args.split

    def block(arm, indices):
        slots = width if arm == "split" else 1

        def one(i):
            return attempt(args, args.out / arm / str(i), args.cores // slots, cases[i])

        began = time.monotonic()
        with ThreadPoolExecutor(max_workers=slots) as workers:
            rows = list(workers.map(one, indices))
        seconds = time.monotonic() - began
        attempts.extend(rows)
        for i, row in zip(indices, rows):
            if row["work"] is not None and (i not in best or row["work"] > best[i]["work"]):
                best[i] = row
        return {
            "seconds": seconds,
            "work": sum(r["work"] for r in rows if r["work"] is not None),
            "failed": [i for i, row in zip(indices, rows) if row["work"] is None],
        }

    pos, parallel, reason = 0, 1, "too few cases for two matched groups and a remainder"
    if len(cases) >= 4 * width:
        for order in (["control", "split"], ["split", "control"]):
            indices = range(pos, pos + width)
            pair = {arm: block(arm, indices) for arm in order}
            pair.update(order=order, saving=saving(pair["control"], pair["split"]))
            pairs.append(pair)
            pos += width
            if pair["control"]["failed"]:
                reason = "control failed verification"
                break
            if pair["split"]["failed"]:
                reason = "split failed verification"
                break
        else:
            totals = {
                arm: {
                    "seconds": sum(p[arm]["seconds"] for p in pairs),
                    "work": sum(p[arm]["work"] for p in pairs),
                    "failed": [],
                }
                for arm in order
            }
            savings = [p["saving"] for p in pairs] + [saving(totals["control"], totals["split"])]
            if all(s is not None and s >= 0.25 for s in savings):
                parallel, reason = width, "at least 25% cheaper per checked result in both groups and overall"
            else:
                reason = "no consistent 25% saving"

    failed = any(p["control"]["failed"] for p in pairs)
    while not failed and pos < len(cases):
        indices = range(pos, min(len(cases), pos + parallel))
        result = block("split" if parallel > 1 else "control", indices)
        if parallel > 1 and result["failed"]:
            parallel, reason = 1, "split failed after selection; retried failed cases with control"
            result = block("control", result["failed"])
        failed = bool(result["failed"])
        if failed:
            reason = "control failed verification"
        pos += len(indices)

    elapsed = time.monotonic() - start
    work = sum(r["work"] for r in best.values())
    usd = args.hourly * elapsed / 3600 if args.hourly is not None else None
    return {
        "complete": not failed and len(best) == len(cases),
        "parallel": parallel,
        "reason": reason,
        "pairs": pairs,
        "attempts": attempts,
        "best": [best[i] for i in sorted(best)],
        "work": work,
        "seconds": elapsed,
        "estimated_usd": usd,
        "estimated_usd_per_work": usd / work if usd is not None and work else None,
    }


def run(args):
    try:
        if not args.command or args.command[0] == "{}" or not 2 <= args.split <= args.cores:
            raise ValueError("need a command after -- and a --split between 2 and --cores")
        if args.hourly is not None and not 0 <= args.hourly < math.inf:
            raise ValueError("--hourly must be finite and nonnegative")
        cases = read_cases(Path(args.cases))
        if getattr(args, "managed", False) and args.out == Path(os.environ["OUT"]) / "split" and args.out.exists():
            interrupted = tempfile.mkdtemp(prefix="interrupted-", dir=args.out.parent)
            args.out.rename(Path(interrupted) / "split")
        args.out.mkdir(parents=True, mode=0o700)
        report = measure(args, cases)
        encoded = json.dumps(report, indent=2, allow_nan=False)
        path = args.out / "report.json"
        path.write_text(encoded + "\n", encoding="utf-8")
    except (OSError, ValueError, OverflowError) as exc:
        print(f"compute-pool split: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(encoded)
    else:
        print(
            f"{report['parallel']} at once: {report['reason']}. {report['work']:g} checked in {report['seconds']:.2f}s. {path}"
        )
        if report["estimated_usd_per_work"] is not None:
            print(f"Estimated ${report['estimated_usd_per_work']:.6g} per checked unit, including trials")
    return 0 if report["complete"] else 6


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    arguments(parser)
    at = sys.argv.index("--") if "--" in sys.argv else len(sys.argv)
    parser.add_argument("--managed", action="store_true", help=argparse.SUPPRESS)
    parser.set_defaults(hourly=os.environ.get("POOL_SLOT_HOURLY"))
    args = parser.parse_args(sys.argv[1:at])
    args.command = sys.argv[at + 1 :]
    sys.exit(run(args))
