"""One CPU share, one matched trial, then finish the list. Also runs alone in a kit."""

import argparse
import json
import math
import os
import random
import subprocess
import sys
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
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


def finite(value):
    # A sum or unit price can overflow even when every input passed verification.
    return value if math.isfinite(value) else None


def saving(a, b):
    # Same fixed hourly rate. Never promote an incomplete arm or a comparison with no signal.
    if a["failed"] or b["failed"] or not a["work"] or not b["work"]:
        return None
    baseline = a["seconds"] / a["work"]
    if not baseline or not math.isfinite(baseline):
        return None
    ratio = (b["seconds"] / b["work"]) / baseline
    return 1 - ratio if math.isfinite(ratio) else None


def measure(args, cases):
    start = time.monotonic()
    best, attempts, pairs = {}, [], []
    width = args.split
    controlled = set()

    def run_arm(arm, indices, matched=None):
        slots = width if arm == "split" else 1
        pending = iter(indices)
        active, failed = {}, []
        work = 0.0
        began = time.monotonic()
        with ThreadPoolExecutor(max_workers=slots) as workers:
            while True:
                # Drain in-flight attempts before returning to the full CPU share.
                while not failed and len(active) < slots:
                    i = next(pending, None)
                    if i is None:
                        break
                    future = workers.submit(attempt, args, args.out / arm / str(i), args.cores // slots, cases[i])
                    active[future] = i
                if not active:
                    break
                done, _ = wait(active, return_when=FIRST_COMPLETED)
                for future in done:
                    i = active.pop(future)
                    row = future.result()
                    attempts.append(row)
                    if row["work"] is None:
                        failed.append(i)
                        continue
                    if arm == "control":
                        controlled.add(i)
                    if i not in best or row["work"] > best[i]["work"]:
                        best[i] = row
                    if matched is None or i in matched:
                        work += row["work"]
        return {"seconds": time.monotonic() - began, "work": finite(work), "failed": failed}

    parallel, reason = 1, "too few cases for two matched groups and a remainder"
    if len(cases) >= 4 * width:
        # Select before seeing any outcome. Charge the entire split wave, but credit
        # only cases also timed at full width. The other checked answers still count at the end.
        sample = min(width, max(3, (width + 1) // 2))
        for pos, order in ((0, ["control", "split"]), (width, ["split", "control"])):
            indices = range(pos, pos + width)
            matched = sorted(random.sample(indices, sample))
            pair = {arm: run_arm(arm, matched if arm == "control" else indices, matched) for arm in order}
            gain = saving(pair["control"], pair["split"])
            pair.update(order=order, matched=matched, saving=gain)
            pairs.append(pair)
            if pair["control"]["failed"] or pair["split"]["failed"]:
                reason = "control failed verification" if pair["control"]["failed"] else "split failed verification"
                break
            if gain is None or gain < 0.25:
                reason = "no consistent 25% saving"
                break
        else:
            totals = {
                arm: {
                    "seconds": sum(p[arm]["seconds"] for p in pairs),
                    "work": finite(sum(p[arm]["work"] for p in pairs)),
                    "failed": [],
                }
                for arm in order
            }
            overall = saving(totals["control"], totals["split"])
            if overall is not None and overall >= 0.25:
                parallel, reason = width, "at least 25% cheaper per matched unit in both groups and overall"
            else:
                reason = "no consistent 25% saving"

    failed = any(p["control"]["failed"] for p in pairs)
    if parallel > 1:
        if run_arm("split", range(2 * width, len(cases)))["failed"]:
            parallel, reason = 1, "split failed after selection; retried failed cases with control"
            failed = bool(run_arm("control", (i for i in range(len(cases)) if i not in best))["failed"])
    elif not failed:
        # A rejected trial must still give every case its normal full-share attempt.
        failed = bool(run_arm("control", (i for i in range(len(cases)) if i not in controlled))["failed"])
    if failed:
        reason = "control failed verification"

    elapsed = time.monotonic() - start
    work = finite(sum(r["work"] for r in best.values()))
    if work is None:
        failed, reason = True, "total work overflowed; rescale the checker scores"
    usd = finite(args.hourly * (elapsed / 3600)) if args.hourly is not None else None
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
        "estimated_usd_per_work": finite(usd / work) if usd is not None and work else None,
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
        if getattr(args, 'managed', False):
            report['build'] = os.environ.get('POOL_BUILD')
        encoded = json.dumps(report, indent=2, allow_nan=False)
        path = args.out / "report.json"
        path.write_text(encoded + "\n", encoding="utf-8")
    except (OSError, ValueError, OverflowError) as exc:
        print(f"compute-pool split: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(encoded)
    else:
        total = f"{report['work']:g}" if report['work'] is not None else "unknown total"
        print(f"{report['parallel']} at once: {report['reason']}. {total} checked in {report['seconds']:.2f}s. {path}")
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
