"""Match a rental's checked output to its latest posted charges, never a pooled score."""

import hashlib
import json
import math
import os
import re
import sys
from datetime import date
from pathlib import Path


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(',', ':')).encode()).hexdigest()[:24]


def checked(scores):
    if not isinstance(scores, dict) or not scores:
        raise ValueError('expected a nonempty JSON object of case names and nonnegative gains')
    for case, work in scores.items():
        if not isinstance(case, str) or not case.strip() or type(work) not in (int, float) or work < 0 or not math.isfinite(work):
            raise ValueError('each case needs a name and one finite nonnegative gain')
    return {'work': math.fsum(scores.values()), 'cases': len(scores), 'improved': sum(v > 0 for v in scores.values())}


def filename(sets, instance):
    if not re.fullmatch('[1-9][0-9]{0,29}', str(instance)):
        raise ValueError('expected the numeric Vast instance ID')
    return sets.root().parent / 'outcomes' / f'{instance}.json'


def record(sets, args, today):
    """A home check supersedes the worker's estimate. Repeating it replaces, never adds."""
    path = filename(sets, args.instance)
    if date.fromisoformat(args.since).isoformat() != args.since or args.since > today:
        raise ValueError('--since must be the rental start date in UTC (YYYY-MM-DD)')
    for tag in (args.target, args.build):
        if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}', tag):
            raise ValueError('use a short tag or digest for --build and --target')
    text = sys.stdin.read() if args.scores == '-' else Path(args.scores).read_text(encoding='utf-8')
    result = dict(checked(json.loads(text)), target=args.target, build=args.build, since=args.since, source='local')
    with sets.held(path.with_suffix('.lock')) as lock:
        sets.write_json(path, result)
        lock.truncate(0)
    return result


def worker_report(folder):
    # This is rental output. Never follow a returned link, run a checker from it,
    # or let its contents choose a local file, instance or command.
    root = folder / 'split'
    path = root / 'report.json'
    if folder.is_symlink() or root.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 16 << 20:
        raise ValueError('missing or unsafe split report')
    report = json.loads(path.read_text(encoding='utf-8'))
    if report['complete'] is not True:
        raise ValueError('incomplete split report')
    scores = {r['case']: r['work'] for r in report['best']}
    checked(scores)
    if len(scores) != len(report['best']):
        raise ValueError('duplicate case in split report')
    return report, scores


def collect(sets, instance, since, target, build, scores):
    path = filename(sets, instance)
    with sets.held(path.with_suffix('.lock')) as lock:
        result = sets.read_json(path) or {}
        if result.get('source') == 'local' or os.fstat(lock.fileno()).st_size:
            return  # only a local snapshot can repair a gap
        # A nonempty lock marks an incomplete bill. Set it *before* writing so
        # even a failed replacement cannot leave the old partial score priced.
        lock.truncate(1)
        if scores is None or result and (result['target'], result['build']) != (target, build):
            return
        best = result.get('best', {})
        for case, value in scores.items():
            key = digest(case)
            best[key] = max(best.get(key, 0), value)
        sets.write_json(path, dict(checked(best), best=best, target=target, build=build, since=since, source='worker'))
        lock.truncate(0)


def join(sets, owners, first):
    """No unit rate for a partial window, split ownership, refunds or no progress."""
    seen, shared = set(), set()
    for owner in owners:
        bills = owner.get('instance_usd', {})
        shared.update(seen.intersection(bills))
        seen.update(bills)
    for owner in owners:
        for instance, usd in owner.get('instance_usd', {}).items():
            path = filename(sets, instance)
            if not path.is_file():
                continue
            with sets.held(path.with_suffix('.lock'), wait=False) as lock:
                if not lock:
                    continue
                result = sets.read_json(path)
                if not result or result['source'] not in ('local', 'worker'):
                    continue
                if result['source'] == 'worker' and os.fstat(lock.fileno()).st_size:
                    continue
            result.pop('best', None)
            work = result['work']
            price = usd / work if work and usd > 0 and first <= result['since'] and instance not in shared else None
            result['usd_per_work'] = price if price is not None and math.isfinite(price) else None
            owner.setdefault('outcomes', {})[instance] = result


def describe(instance, result):
    rate = result['usd_per_work']
    price = f'${rate:.6g} per unit' if rate is not None else ('no gain' if not result['work'] else 'unit price unknown')
    return (f"{instance} {result['target']} / {result['build']} ({result['source']}): "
            f"{result['work']:g} work, {result['improved']}/{result['cases']} improved; {price}")
