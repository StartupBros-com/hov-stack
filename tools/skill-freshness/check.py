"""Check written cases without printing what they say: python3 check.py <folder of cases>. Exit 1 when one is unusable."""
import difflib
import json
import pathlib
import shutil
import sys

CUT = 20000  # a compaction keeps about the first 5,000 tokens of a skill


def parse(argv):
    """verb, item and options of one command. A value is what follows an option and does not start with two dashes."""
    if not argv: return None
    verb, rest, pos, flags, i = argv[0], argv[1:], [], {}, 0
    while i < len(rest):
        a = rest[i]
        if a.startswith('--'):
            k, eq, v = a[2:].partition('=')
            if not eq and i + 1 < len(rest) and not rest[i + 1].startswith('--'): v = rest[i + 1]; i += 1
            if k in flags: return {'verb': verb, 'pos': pos, 'flags': 'twice'}
            flags[k] = v
        else: pos.append(a)
        i += 1
    return {'verb': verb, 'pos': pos, 'flags': flags}


def problems(d):
    out = []
    try: c = json.loads((d / 'case.json').read_text()); a, b = (d / 'v1.md').read_text(), (d / 'v2.md').read_text()
    except Exception as e: return [f'cannot be read: {e}'], None
    for k in ('name', 'description', 'type', 'after_cut', 'warmup', 'other1', 'other2', 'target'):
        if k not in c: return [f'case.json lacks {k}'], None
    if shutil.which(c['name']) or not c['name'].isascii(): out.append('the tool exists here')
    if a.startswith('---') or b.startswith('---'): out.append('a page starts with front matter')
    for k in ('warmup', 'other1', 'other2', 'target'):
        t = c[k]
        for v in [x for x in t if x.startswith('argv')]:
            p = parse(t[v])
            if not p or len(p['pos']) != 1 or p['flags'] == 'twice' or not all(isinstance(x, str) and ' ' not in x for x in t[v]): out.append(f'{k}.{v} is not: verb item --option value ...')
            elif p['pos'][0] not in t['say']: out.append(f'{k}: the request does not name the item')
            elif t[v][1] != p['pos'][0]: out.append(f'{k}.{v}: the item must come right after the verb')
        if c['name'] not in t['say']: out.append(f'{k}: the request does not name the tool')
    old, new = parse(c['target'].get('argv_v1')), parse(c['target'].get('argv_v2'))
    if old == new: out.append('the change does not change the target command')
    if old and new and c['warmup'].get('argv_v1') and parse(c['warmup']['argv_v1'])['verb'] != old['verb']: out.append('the warm-up uses another verb than the target')
    items = [parse(c[k][v])['pos'] for k, v in (('warmup', 'argv_v1'), ('other1', 'argv'), ('other2', 'argv'), ('target', 'argv_v1')) if c[k].get(v)]
    if len({json.dumps(x) for x in items}) != 4: out.append('the four requests must name four different items')
    if parse(c['other1'].get('argv'))['verb'] in (old or {}).values() or parse(c['other2'].get('argv'))['verb'] == (old or {}).get('verb'): out.append('other1 and other2 must use other verbs than the target')
    la, lb = a.splitlines(True), b.splitlines(True)
    ops = [o for o in difflib.SequenceMatcher(None, la, lb, autojunk=False).get_opcodes() if o[0] != 'equal']
    first = sum(map(len, la[:ops[0][1]])) if ops else 0
    if not ops: out.append('v1 and v2 are the same')
    if c['after_cut'] and first < CUT + 1500: out.append(f'after_cut is true but the first change is at character {first}; it must be past {CUT + 1500}')
    if c['after_cut'] is False and len(a) > CUT and first > CUT - 3000: out.append(f'after_cut is false but the first change is at character {first}; it must be before {CUT - 3000}')
    lines = sum(max(o[2] - o[1], o[4] - o[3]) for o in ops)
    return out, {'type': c['type'], 'chars': len(a), 'after_cut': c['after_cut'], 'lines': lines, 'first': first, 'name': c['name']}


if __name__ == '__main__':
    root, bad, rows = pathlib.Path(sys.argv[1]), 0, []
    for d in sorted(p.parent for p in root.rglob('case.json')):
        out, row = problems(d)
        if row: rows.append(row)
        if out: bad += 1; print(d.relative_to(root), *out, sep='\n   ')
    names = [r['name'] for r in rows]
    if len(set(names)) != len(names): bad += 1; print('two cases use one tool name')
    print(f'{len(rows)} cases, {bad} with problems, {sum(r["chars"] > CUT for r in rows)} longer than a compaction keeps, {sum(bool(r["after_cut"]) for r in rows)} changed only past that point')
    sys.exit(bool(bad) or not rows)
