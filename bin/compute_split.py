"""One CPU share, one matched trial, then finish the list. Also runs alone in a kit."""

import argparse
import hashlib
import json
import math
import os
import random
import shutil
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
    parser.add_argument('--challenger', help='alternate executable taking the same arguments; try on a no-gain pilot')
    parser.add_argument('--cold', action='store_true', help='ignore past trials and do not update them')
    parser.add_argument("--out", required=True, type=Path, help="new folder for all attempts and report.json")
    parser.add_argument("--hourly", type=float, help="optional dollars per hour for this CPU share, for estimates only")
    parser.add_argument("--json", action="store_true", help="print the full report")
    parser.set_defaults(command=[], fn=run)


def read_cases(path):
    cases = [s.strip() for s in path.read_text(encoding="utf-8").splitlines() if s.strip()]
    if not cases or len(set(cases)) != len(cases) or any("\0" in s for s in cases):
        raise ValueError(f"{path}: need distinct case names, one per line")
    return cases


def local_build(args):
    # Wrappers may depend on untracked inputs, so even an exact hit needs fresh controls.
    key = hashlib.sha256(json.dumps([str(Path.cwd()), args.command, args.check, args.challenger,
                                     args.cores, args.split]).encode())
    for word in (args.command[0], args.check, args.challenger):
        if word:
            path = Path(shutil.which(word) or word)
            if not path.is_file():
                raise OSError('not a regular executable')
            key.update(str(path.stat().st_size).encode() + b'\0')
            with path.open('rb') as f:
                for block in iter(lambda: f.read(1 << 20), b''):
                    key.update(block)
    return key.hexdigest()[:24]


def history(build, model):
    base = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    key = hashlib.sha256(json.dumps([build, model]).encode()).hexdigest()
    return base / 'compute-pool' / 'trials' / key


def prior(path):
    try:
        if 0 <= time.time() - path.stat().st_mtime < 7 * 86400:
            choice = path.read_text(encoding='ascii')
            if choice == 'split':
                return choice
    except (OSError, ValueError):
        pass
    return None


def remember(path, report):
    # A shortened trial cannot renew its own evidence. A full one needs
    # positive work on the unseen remainder as well as both pilot wins.
    if not report.get('pairs'):
        return
    winner = report.get('selected')
    if (not report.get('complete') or winner != 'split'
            or len(report['pairs']) != 2 or not report.get('remainder_work')):
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(winner.encode('ascii'))
    os.replace(f.name, path)


def attempt(args, arm, index, threads, case):
    folder = args.out / arm / str(index)
    folder.mkdir(parents=True)
    row = {"case": case, "path": str(folder.relative_to(args.out)), "threads": threads, "work": None}
    env = dict(os.environ, OUT=str(folder.absolute()), OMP_NUM_THREADS=str(threads))
    cmd = [case if word == "{}" else word for word in args.command]
    if arm == 'challenger':
        cmd[0] = args.challenger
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


def measure(args, cases, hint=None):
    start = time.monotonic()
    best, attempts, pairs = {}, [], []
    width = args.split
    controlled = set()

    def run_arm(arm, indices, matched=None):
        slots = 1 if arm == 'control' else width
        pending = iter(indices)
        active, failed = {}, []
        work = 0.0
        progressed = False
        began = time.monotonic()
        with ThreadPoolExecutor(max_workers=slots) as workers:
            while True:
                # Drain in-flight attempts before returning to the full CPU share.
                while not failed and len(active) < slots:
                    i = next(pending, None)
                    if i is None:
                        break
                    future = workers.submit(attempt, args, arm, i, args.cores // slots, cases[i])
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
                    progressed |= row["work"] > 0
                    if arm == "control":
                        controlled.add(i)
                    if i not in best or row["work"] > best[i]["work"]:
                        best[i] = row
                    if matched is None or i in matched:
                        work += row["work"]
        return {"seconds": time.monotonic() - began, "work": finite(work), "failed": failed, "progressed": progressed}

    selected, reason = 'control', 'too few cases for two matched groups and a remainder'
    trial = 'split'
    remainder = None
    if len(cases) >= 4 * width:
        sample = min(width, max(3, (width + 1) // 2))
        reason = 'no consistent 25% saving'
        for pos in (0, width):
            indices = range(pos, pos + width)
            matched = sorted(random.sample(indices, sample))
            order = ['split', 'control'] if pos else ['control', 'split']
            if trial == 'challenger':
                order.insert(0, trial)
            pair = {arm: run_arm(arm, matched if arm == 'control' else indices, matched) for arm in order}
            control = pair['control']
            # A challenger competes only on a fresh stall. Never skip the original
            # split: it can recover even when the full-width control still scores zero.
            if (not pos and args.challenger and not control['failed']
                    and not pair['split']['failed'] and not any(best[i]['work'] for i in indices)):
                trial = 'challenger'
                order.append(trial)
                pair[trial] = run_arm(trial, indices, matched)
            other = pair[trial]
            gain = saving(control, other)
            pair.update(order=order, matched=matched, saving=gain)
            pairs.append(pair)
            if control['failed'] or other['failed']:
                reason = 'control failed verification' if control['failed'] else f'{trial} failed verification'
                break
            if trial == 'challenger' and (pair['split']['failed'] or pair['split']['progressed']):
                reason = 'original split failed or resumed progress; no confirmed stall'
                break
            if trial == 'challenger' and control['work'] == 0 and other['work']:
                continue
            if gain is None or gain < .25 or other['work'] < .9 * control['work']:
                reason = 'no consistent saving with at least 90% of matched work'
                break
            if hint == trial == 'split' and not pos:
                selected, reason = trial, 'previous two wins confirmed on a fresh group'
                break
        else:
            totals = {
                arm: {
                    'seconds': sum(p[arm]['seconds'] for p in pairs),
                    'work': finite(sum(p[arm]['work'] for p in pairs)),
                    'failed': [],
                }
                for arm in ('control', trial)
            }
            overall = saving(totals['control'], totals[trial])
            if trial == 'challenger' and totals['control']['work'] == 0 and totals[trial]['work']:
                selected, reason = trial, 'challenger made progress twice where control made none'
            elif overall is not None and overall >= .25:
                selected, reason = trial, 'at least 25% cheaper per matched unit overall'

    failed = any(p['control']['failed'] for p in pairs)
    if selected != 'control':
        remainder = run_arm(selected, range(len(pairs) * width, len(cases)))
        if remainder['failed']:
            selected, reason = 'control', f'{trial} failed after selection; retried missing cases with control'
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
        'parallel': 1 if selected == 'control' else width,
        'selected': selected,
        'prior': hint,
        'plateau': not failed and work == 0,
        'remainder_work': remainder['work'] if remainder else None,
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
        memory, hint, build = None, None, None
        if getattr(args, 'managed', False):
            build = os.environ.get('POOL_BUILD')
            hint = None if args.cold else os.environ.get('POOL_PRIOR') or None
        elif not args.cold:
            try:
                build = local_build(args)
                with open('/proc/cpuinfo', encoding='utf-8', errors='replace') as cpu:
                    model = next((s.strip() for s in cpu if s.startswith('model name')), None)
                memory = history(build, model or os.uname().nodename)
                hint = prior(memory)
            except OSError:
                pass
        report = measure(args, cases, hint)
        report['build'] = build
        encoded = json.dumps(report, indent=2, allow_nan=False)
        path = args.out / "report.json"
        path.write_text(encoded + "\n", encoding="utf-8")
    except (OSError, ValueError, OverflowError) as exc:
        print(f"compute-pool split: {exc}", file=sys.stderr)
        return 2
    if memory:
        try:
            remember(memory, report)
        except OSError as exc:
            print(f'compute-pool split: history unavailable: {exc}', file=sys.stderr)
    if args.json:
        print(encoded)
    else:
        total = f"{report['work']:g}" if report['work'] is not None else "unknown total"
        print(f"{report['parallel']} at once: {report['reason']}. {total} checked in {report['seconds']:.2f}s. {path}")
        if report['plateau']:
            print('No checked gain in this batch. Try another method before adding machines.')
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
