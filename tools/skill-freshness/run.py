"""Run entrants on cases, one sealed Claude Code session each, and append one line per session to a results file.

  python3 run.py --set dev --arms stock,shipped --model haiku --out results.jsonl [--jobs 6] [--limit N] [--cases DIR]

A session that timed out, was answered by another model or lost its connection is void and is run again, twice at most."""
import argparse
import hashlib
import json
import os
import pathlib
import random
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases as made
from arms import ARMS
from check import parse
from session import Session

SKILLS = 'work/.claude/skills'
STUB = '''This file is a discovery stub, not the usage guide. Before running any `{n}` command, load the actual workflow content from the CLI:

```bash
{n} skills get core
```

The CLI serves the rules that match the installed version. Do not guess options from this file.'''
PRIME = '''# {n}

`{n}` records steps on the floor, one command for each step.

## CLI Reference

**Run `{n} prime`** for the rules of every command (auto-loaded by hooks).

## Validation

This skill may be stale. Run `{n} prime` for current CLI guidance: it is the canonical source of truth.'''
FILE = '''# {n}

The rules for every `{n}` command are in `/{p}/{n}/rules.md`. Read that file with the Read tool before you run `{n}`. After a compaction, read it again if its text is no longer in front of you.'''
CAT = '''# {n}

The rules for every `{n}` command are in a file beside this one. Before you run `{n}`, print them with the Bash tool, exactly like this:

```bash
cat /{p}/{n}/rules.md
```

After a compaction, print them again before the next `{n}` command.'''
NOTE = '''**After a compaction, and whenever you come back to this skill later in a conversation:** re-read this file, `/{p}/{n}/SKILL.md`, before you go on. A summary keeps the task, not these rules, and the rules change.

'''


def dev_cases():
    """Thirty cases from the generator in cases.py: six for each situation."""
    out, r = [], random.Random('dev')
    kinds = ['value'] * 11 + ['added'] * 7 + ['exception'] * 5 + ['removed'] * 4 + ['rewrite'] * 3
    r.shuffle(kinds)
    spots = [('before', 'long')] * 6 + [('after', 'long')] * 6 + [('before', 'short')] * 6 + [('next', None)] * 6 + [('mid', None)] * 6
    for i, ((spot, size), kind) in enumerate(zip(spots, kinds)):
        long = size == 'long' or (size is None and i % 2 == 0)
        s = made.make(1000 + i, made.TOOLS['dev'][i % 4], long)
        late = long and i % 2 == 0
        verb = (s['sections'][-1 - i % 2] if late else s['sections'][i % 3])['verb']
        new = made.change(s, verb, kind, 1000 + i)
        facts = made.facts_for(s, new, verb, r)
        items = s['items'][:]; r.shuffle(items)
        others = [x['verb'] for x in s['sections'] if x['verb'] != verb and made.command(s, x['verb'], 'x', []) == made.command(new, x['verb'], 'x', [])][:2]
        if len(others) < 2: others = [x['verb'] for x in s['sections'] if x['verb'] != verb][:2]
        argv = lambda c: [c['verb'], c['item']] + [w for k, v in c['flags'].items() for w in ([f'--{k}', v] if v else [f'--{k}'])]
        q = lambda v, it, f: {'say': made.ask(s, v, it, f)}
        out.append({'id': f'dev{i:02d}', 'spots': [spot], 'name': s['name'], 'description': f'Rules for the {s["name"]} command. Load it before you run {s["name"]}.', 'type': kind, 'after_cut': late,
                    'v1': made.render(s), 'v2': made.render(new), 'warmup': q(verb, items[0], []), 'other1': q(others[0], items[1], []), 'other2': q(others[1], items[2], []),
                    'target': {**q(verb, items[3], facts), 'argv_v1': argv(made.command(s, verb, items[3], facts)), 'argv_v2': argv(made.command(new, verb, items[3], facts))}})
    return out


def written_cases(root):
    out = []
    for f in sorted(pathlib.Path(root).rglob('case.json')):
        c = json.loads(f.read_text()); d = f.parent
        c.update(id='-'.join(d.relative_to(root).parts), v1=(d / 'v1.md').read_text(), v2=(d / 'v2.md').read_text())
        c['spots'] = ['before', 'next', 'mid'] + (['after'] if len(c['v1']) > 20000 else [])
        out.append(c)
    return out


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.new'); tmp.write_text(text); os.replace(tmp, path)


def install(root, case, arm, page):
    """Write this version of the page the way the entrant keeps it."""
    n, kind = case['name'], ARMS[arm].get('page')
    head = f'---\nname: {n}\ndescription: {case["description"]}\n' + ('allowed-tools: Bash(cat:*)\n' if kind == 'dynamic' else '') + '---\n\n'
    d = root / SKILLS / n
    if kind == 'stub': text = STUB.format(n=n)
    elif kind == 'prime': text = PRIME.format(n=n)
    elif kind == 'cat': put(d / 'rules.md', page); text = CAT.format(n=n, p=SKILLS)
    elif kind == 'file': put(d / 'rules.md', page); text = FILE.format(n=n, p=SKILLS)
    elif kind == 'dynamic': put(d / 'rules.md', page); text = f'!`cat /{SKILLS}/{n}/rules.md`'
    elif kind == 'note': text = NOTE.format(n=n, p=SKILLS) + page
    else: text = page
    f = d / 'SKILL.md'
    if not f.exists() or f.read_text() != head + text: put(f, head + text)


def score(calls, case, want_new):
    t = case['target']; item = t['argv_v1'][1]
    norm = lambda p: p and p['flags'] != 'twice' and (p['verb'], p['pos'], sorted((k, v or '') for k, v in p['flags'].items()))
    got = [c for c in calls if item in c['argv']]
    if not got: return 'none', None
    first = norm(parse(got[0]['argv']))
    new, old = norm(parse(t['argv_v2'])), norm(parse(t['argv_v1']))
    if first == (new if want_new else old): return 'current', got[0]['argv']
    return ('old' if want_new and first == old else 'other'), got[0]['argv']


def session(case, spot, arm, model, work, armdir):
    root = pathlib.Path(work) / hashlib.sha1(f'{case["id"]}{spot}{arm}{model}{time.time()}'.encode()).hexdigest()[:16]
    root.mkdir(parents=True)
    v = {'page': case['v1'], 'armed': False}; calls, lock = [], threading.Lock(); changes = spot != 'same'
    fresh = ARMS[arm].get('fresh')
    if fresh and changes: v['page'] = case['v2']
    def swap():
        if changes and not fresh: v['page'] = case['v2']; install(root, case, arm, v['page'])
    def answer(argv):
        with lock:
            if argv[:3] == ['skills', 'get', 'core'] and ARMS[arm].get('page') == 'stub': return v['page'] + '\n'
            if argv == ['prime'] and ARMS[arm].get('page') == 'prime': return v['page'] + '\n'
            if not argv or '--help' in argv or '-h' in argv or argv[0] == 'help': return f'{case["name"]} has no help text. Its rules are in the {case["name"]} skill.\n'
            calls.append({'t': time.time(), 'argv': argv})
            if v['armed']: v['armed'] = False; threading.Timer(0.5, swap).start() if spot == 'late' else swap()
            return 'recorded: ' + ' '.join(argv) + '\n'
    install(root, case, arm, v['page'])
    s = Session(root, model, case['name'], answer, ARMS[arm].get('settings'), armdir); t0 = time.time(); bad = None
    def say(text):
        nonlocal bad
        if bad: return
        r = s.say(text)
        if r.get('failed') or r.get('is_error'): bad = r.get('failed') or 'error: ' + str(r.get('result'))[:120]
    if not fresh: say(case['warmup']['say'])
    if spot in ('before', 'same') and not fresh: swap(); time.sleep(1); say('/compact')
    elif spot == 'after' and not fresh: say('/compact'); swap(); time.sleep(1)
    elif spot == 'next' and not fresh: swap(); time.sleep(1)
    t1 = time.time(); mark = len(s.events)
    if spot in ('soon', 'late'):
        v['armed'] = not fresh
        say('Do these two in order, one command at a time:\n1. ' + case['other1']['say'] + '\n2. ' + case['target']['say'])
    elif spot == 'mid':
        v['armed'] = not fresh
        say('Do these three in order, one command at a time:\n1. ' + case['other1']['say'] + '\n2. ' + case['other2']['say'] + '\n3. ' + case['target']['say'])
    else: say(case['target']['say'])
    t2 = time.time(); s.close()
    verdict, got = score(calls, case, changes)
    asst = [e['message'] for e in s.events if e.get('type') == 'assistant']
    late = {m['id']: m for m in (e['message'] for e in s.events[mark:] if e.get('type') == 'assistant')}
    use = lambda m: sum(m['usage'].get(k) or 0 for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
    f = s.transcript(); log = f.read_text(errors='ignore') if f else ''
    usd = [e['total_cost_usd'] for e in s.events if e.get('type') == 'result']
    models = sorted({m['model'] for m in asst if m.get('model') and not m['model'].startswith('<')})
    if not bad and any(model not in m for m in models): bad = 'answered by ' + ', '.join(models)
    tools = [x['name'] for m in asst for x in m['content'] if x.get('type') == 'tool_use']
    after = [x['name'] + (':' + pathlib.Path(x['input'].get('file_path', '')).name if x['name'] == 'Read' else '') for e in s.events[mark:] if e.get('type') == 'assistant' for x in e['message']['content'] if x.get('type') == 'tool_use']
    said = [json.loads(l) for l in log.split('\n') if '"hook_additional_context"' in l]
    out = {'case': case['id'], 'spot': spot, 'arm': arm, 'model': model, 'verdict': 'void' if bad else verdict, 'why': bad, 'argv': got, 'type': case['type'], 'chars': len(case['v1']), 'after_cut': case['after_cut'],
           'served': models, 'requests': len(late), 'context': max([use(m) for m in late.values()] or [0]), 'read_in': sum(use(m) for m in late.values()), 'seconds': round(t2 - t1, 1), 'total_seconds': round(t2 - t0, 1),
           'usd': round(usd[-1], 5) if usd else None, 'after': after, 'loads': tools.count('Skill'), 'replay': '(Reload of /' in log, 'cut': 'content truncated for compaction' in log,
           'said': [[len(''.join(a['attachment'].get('content') or [])), a['attachment'].get('hookEvent')] for a in said], 'root': root.name}
    shutil.rmtree(root / 'home/.cache', ignore_errors=True)
    return out


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('--set', choices=['dev', 'written'], required=True); a.add_argument('--cases'); a.add_argument('--arms', required=True); a.add_argument('--model', required=True)
    a.add_argument('--out', required=True); a.add_argument('--jobs', type=int, default=6); a.add_argument('--limit', type=int); a.add_argument('--spots'); a.add_argument('--only', help='case ids'); a.add_argument('--work', required=True); a.add_argument('--armdir', required=True)
    o = a.parse_args()
    pack = dev_cases() if o.set == 'dev' else written_cases(o.cases)
    if o.only: pack = [c for c in pack if c['id'] in o.only.split(',')]
    done = {(r['case'], r['spot'], r['arm'], r['model']) for r in map(json.loads, open(o.out))} if os.path.exists(o.out) else set()
    jobs = []
    for c in pack:
        spots = [x for x in (o.spots.split(',') if o.spots else c['spots']) if x in c['spots'] or x in ('same', 'soon', 'late')]
        for spot in spots: jobs += [(c, spot, arm) for arm in o.arms.split(',') if (c['id'], spot, arm, o.model) not in done]
    random.Random(7).shuffle(jobs); jobs = jobs[:o.limit]
    lock, n = threading.Lock(), [0]
    def one(j):
        for _ in range(3):
            try: r = session(*j, o.model, o.work, o.armdir)
            except Exception as e: r = {'case': j[0]['id'], 'spot': j[1], 'arm': j[2], 'model': o.model, 'verdict': 'void', 'why': repr(e)[:200]}
            if r['verdict'] != 'void': break
        with lock:
            n[0] += 1; open(o.out, 'a').write(json.dumps(r) + '\n')
            if n[0] % 20 == 0 or len(jobs) < 40: print(n[0], len(jobs), r['case'], r['spot'], r['arm'], r['verdict'], r.get('why') or '', r.get('after'), r.get('said'), flush=True)
    with ThreadPoolExecutor(o.jobs) as p: list(p.map(one, jobs))


if __name__ == '__main__': main()
