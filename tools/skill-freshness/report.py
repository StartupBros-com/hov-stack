"""Tables and tests from a results file: python3 report.py results.jsonl [--model NAME] [--test A,B,spot+spot ...]"""
import argparse
import collections
import json
import math
import random
import statistics

SPOTS = ['before', 'after', 'next', 'mid', 'soon', 'late', 'same']


def load(path, model=None):
    rows = {}
    for r in map(json.loads, open(path)):
        if model and r['model'] != model: continue
        rows[(r['model'], r['case'], r['spot'], r['arm'], r.get('run', 0))] = r
    return list(rows.values())


def mcnemar(b, c):
    """Exact two-sided p for b wins against c losses among pairs that differ."""
    n = b + c
    return 1.0 if not n else min(1.0, 2 * sum(math.comb(n, k) for k in range(min(b, c) + 1)) / 2 ** n)


def boot(pairs, n=4000):
    """95% interval for the difference in share, drawing whole pages."""
    by = collections.defaultdict(list)
    for case, d in pairs: by[case].append(d)
    pages, r, out = list(by), random.Random(1), []
    for _ in range(n):
        x = [d for p in r.choices(pages, k=len(pages)) for d in by[p]]
        out.append(sum(x) / len(x))
    out.sort()
    return out[int(n * .025)], out[int(n * .975)]


def main():
    a = argparse.ArgumentParser(description=__doc__); a.add_argument('file'); a.add_argument('--model'); a.add_argument('--test', action='append', default=[]); a.add_argument('--drop', default='')
    o = a.parse_args(); rows = [r for r in load(o.file, o.model) if r['case'] not in o.drop.split(',')]
    if len({r['model'] for r in rows}) > 1: a.error('more than one model in this file: choose one with --model')
    seen = collections.defaultdict(list)
    for r in rows:
        if r['arm'] == 'fresh' and r['verdict'] != 'void': seen[r['case']].append(r['verdict'] == 'current')
    faulty = {c for c, v in seen.items() if len(v) > 1 and not any(v)}
    if faulty: print(f'Left out for every entrant, because two fresh chats missed: {", ".join(sorted(faulty))}\n')
    rows = [r for r in rows if r['case'] not in faulty]
    void = [r for r in rows if r['verdict'] == 'void']; rows = [r for r in rows if r['verdict'] != 'void']
    at = {(r['case'], r['spot'], r['arm']): r for r in rows}; arms = list(dict.fromkeys(r['arm'] for r in rows)); spots = [s for s in SPOTS if any(r['spot'] == s for r in rows)]
    def cell(arm, spot):
        x = [r['verdict'] == 'current' for r in rows if r['arm'] == arm and r['spot'] == spot]
        return f'{sum(x)}/{len(x)}' if x else '-'
    share = {m: statistics.mean([r['verdict'] == 'current' for r in rows if r['arm'] == m and r['spot'] != 'same'] or [0]) for m in arms}
    print('| entrant | ' + ' | '.join(spots) + ' | old | other | none | text added | tokens read | requests | seconds |\n|---|' + '---|' * (len(spots) + 7))
    for m in sorted(arms, key=lambda m: -share[m]):
        x = [r for r in rows if r['arm'] == m]; v = collections.Counter(r['verdict'] for r in x)
        d = lambda k: [r[k] - at[(r['case'], r['spot'], 'stock')][k] for r in x if (r['case'], r['spot'], 'stock') in at]
        med = lambda y: f'{statistics.mean(y):+,.0f}' if y else '-'
        print(f'| {m} | ' + ' | '.join(cell(m, s) for s in spots) + f' | {v["old"]} | {v["other"]} | {v["none"]} | {med(d("context"))} | {med(d("read_in"))} | {statistics.mean(r["requests"] for r in x):.1f} | {statistics.mean(r["seconds"] for r in x):.0f} |')
    print(f'\n{len(rows)} sessions, {len(void)} void, ${sum(r.get("usd") or 0 for r in rows):.2f} at list price. Costs are means against stock on the same case.')
    uncut = [r for r in rows if r['spot'] in ('before', 'after') and r['chars'] > 20000 and not r['cut'] and r['arm'] not in ('fresh', 'stub', 'prime', 'dynamic', 'reinject', 'rules-file', 'rules-cat')]
    if uncut: print(f'{len(uncut)} sessions on long pages where the compaction did not cut the page: ' + str(collections.Counter(r['arm'] for r in uncut)))
    for t in o.test:
        x, y, s = t.split(','); keys = [k for k in at if k[2] == x and k[1] in s.split('+') and (k[0], k[1], y) in at]
        d = [(k[0], (at[k]['verdict'] == 'current') - (at[(k[0], k[1], y)]['verdict'] == 'current')) for k in keys]
        b, c = sum(v == 1 for _, v in d), sum(v == -1 for _, v in d); lo, hi = boot(d)
        print(f'{x} against {y} in {s}: {len(d)} pairs, {b} won, {c} lost, difference {100 * (b - c) / len(d):+.0f} points (95% {100 * lo:+.0f} to {100 * hi:+.0f}), p = {mcnemar(b, c):.2g}')


if __name__ == '__main__': main()
