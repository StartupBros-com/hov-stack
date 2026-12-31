"""Match a rental's checked output to its latest posted charges, never a pooled score."""

import contextlib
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


def validate_instance(instance):
    if not re.fullmatch('[1-9][0-9]{0,29}', str(instance)):
        raise ValueError('expected the numeric Vast instance ID')


def filename(sets, instance):
    validate_instance(instance)
    return sets.root().parent / 'outcomes' / f'{instance}.json'


def validate_since(since, today):
    if date.fromisoformat(since).isoformat() != since or since > today:
        raise ValueError('--since must be the rental start date in UTC (YYYY-MM-DD)')


def record(sets, args, today):
    """A home check supersedes the worker's estimate. Repeating it replaces, never adds."""
    path = filename(sets, args.instance)
    validate_since(args.since, today)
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


@contextlib.contextmanager
def collecting(sets, instance, since, target, build, source):
    """One outstanding byte per attempt. Never hold the keeper lock across a transfer."""
    path = filename(sets, instance)
    marker = path.with_suffix('.lock')
    with sets.held(marker) as lock:
        pending = (sets.read_json(path) or {}).get('source') != 'local'
        if pending:
            lock.truncate(os.fstat(lock.fileno()).st_size + 1)

    def commit(scores):
        nonlocal pending
        if not pending or scores is None:
            return False
        pending = False  # one successful return must never clear another attempt's gap
        with sets.held(marker) as lock:
            result = sets.read_json(path) or {}
            count = os.fstat(lock.fileno()).st_size
            if not count or result and (result['source'], result['target'], result['build']) != (source, target, build):
                return False  # includes a local snapshot recorded while the copy ran
            best = result.get('best', {})
            for case, value in scores.items():
                key = digest(case)
                best[key] = max(best.get(key, 0), value)
            first = min(since, result.get('since', since))
            sets.write_json(path, dict(checked(best), best=best, target=target, build=build, since=first, source=source))
            lock.truncate(count - 1)
            return count == 1

    yield commit


def collect(sets, instance, since, target, build, scores):
    with collecting(sets, instance, since, target, build, 'worker') as commit:
        return commit(scores)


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
                if not result or result['source'] not in ('local', 'worker', 'pull'):
                    continue
                if result['source'] != 'local' and os.fstat(lock.fileno()).st_size:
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
