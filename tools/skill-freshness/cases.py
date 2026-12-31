"""Made-up skills for made-up tools. Rules are data: the page is written from them and the right command is computed from
them, so no person or model decides what a version of a skill asks for."""
import copy
import random

# One tool per case family. Nothing here exists, so no model can know the answer from training.
TOOLS = {
    'dev': [('berthctl', 'ship', 'Alder Birch Cedar Dogwood Elder Fir Gorse Hazel'), ('kilnkit', 'batch', 'K12 K19 K27 K33 K41 K58 K63 K70'),
            ('loomly', 'bolt', 'twill satin poplin denim voile crepe tulle chintz'), ('hivectl', 'colony', 'Ash Bramble Clover Dune Ember Fern Glade Heath')],
    'final': [('quarrybot', 'block', 'Q1 Q4 Q9 Q16 Q25 Q36 Q49 Q64'), ('tidepool', 'tank', 'north south east west upper lower inner outer'),
              ('silodesk', 'lot', 'oat rye barley maize millet sorghum teff spelt'), ('glasswork', 'pane', 'P7 P11 P13 P17 P19 P23 P29 P31'),
              ('trellisctl', 'row', 'R2 R3 R5 R8 R13 R21 R34 R55'), ('foundryx', 'mould', 'M10 M20 M30 M40 M50 M60 M70 M80')],
}
VERBS = 'book move release survey seal split merge weigh tag rotate drain mount grade ship audit retire'.split()
FLAGS = 'lane pier crew mode tier band slot grade zone vent feed rack gate dock line seal'.split()
SWITCHES = 'level brief even-row dry-side pre-count left-hand wide keep-warm'.split()
VALUES = 'amber cobalt russet indigo ochre teal umber violet north harbor delta sigma falcon heron kestrel osprey'.split()
FACTS = [('is marked fragile', 'fragile'), ('came in overnight', 'overnight'), ('weighs more than 40 kg', 'heavy'), ('is stored on the upper floor', 'upper'), ('is one of a pair', 'pair')]
WHY = ['The night crew sorts by it.', 'The floor plan reads this field first.', 'Two shifts disagreed about this until it was written down.', 'The monthly count is built from it.',
       'It keeps the lines on the wall panel the same length.', 'The older panel shows nothing else.', 'It has been this way since the second hall opened.', 'The morning list is grouped by it.']
NOTES = ['The command answers within a second and prints one line. The line repeats what was recorded.',
         'Entries for one {noun} are shown together on the wall panel, the newest at the top.',
         'It takes one {noun} at a time. For several, run it once for each and keep the order you were given.',
         'The {noun} does not have to be known beforehand. A name that is new is simply added to the list.',
         'The request always has everything the command needs. Nothing has to be looked up or confirmed first.',
         'Entries are practice data until the end of the month, and any of them can be changed later.']


def make(seed, tool, long):
    r = random.Random(f'skill-{seed}')
    name, noun, items = tool
    verbs = r.sample(VERBS, 16 if long else 3)
    sections = []
    for v in verbs:
        flags, values = r.sample(FLAGS, 3), r.sample(VALUES, 4)
        fact = r.choice(FACTS)
        rules = [{'flag': flags[0], 'value': values[0], 'when': None}, {'flag': flags[1], 'value': values[1], 'when': None},
                 {'flag': flags[2], 'value': values[2], 'when': fact}, {'flag': r.choice(SWITCHES), 'value': None, 'when': None}]
        r.shuffle(rules)
        for x in rules: x['why'] = r.choice(WHY)
        sections.append({'verb': v, 'rules': rules, 'notes': r.sample(NOTES, 4 if long else 1)})
    return {'name': name, 'noun': noun, 'items': items.split(), 'sections': sections, 'long': long}


def command(skill, verb, item, facts):
    s = next(x for x in skill['sections'] if x['verb'] == verb)
    out = {}
    for x in s['rules']:
        if x['when'] and x['when'][1] not in facts: continue
        if x.get('unless') and x['unless'][1] in facts:
            if x['unless_value'] is not None: out[x['flag']] = x['unless_value']
            continue
        out[x['flag']] = x['value']
    return {'verb': s.get('renamed', verb), 'item': item, 'flags': out}


def spell(name, c):
    return ' '.join([name, c['verb'], c['item']] + [f'--{k}' + (f' {v}' if v else '') for k, v in sorted(c['flags'].items())])


def render(skill):
    n, noun = skill['name'], skill['noun']
    flag = lambda f, v: f'`--{f} {v}`' if v else f'`--{f}`'
    out = [f'# {n}', '', f'`{n}` records what happens to each {noun} on the floor. One command records one step for one {noun}.', '',
           'Pass exactly the options that this page asks for in the case at hand, and no others. The command accepts anything and does not check it. It has no help text of its own: this page is all there is.', '']
    for s in skill['sections']:
        v = s.get('renamed', s['verb'])
        out += [f'## {s["verb"].capitalize()} a {noun}', '', f'Run `{n} {v} <{noun}>` with these options:', '']
        for x in s['rules']:
            t = f'Pass {flag(x["flag"], x["value"])}.' if not x['when'] else f'When the {noun} {x["when"][0]}, pass {flag(x["flag"], x["value"])}.'
            if x.get('unless'):
                t = t[:-1] + f', unless the {noun} {x["unless"][0]}: then ' + (f'pass {flag(x["flag"], x["unless_value"])} instead.' if x['unless_value'] else 'leave it out.')
            out.append(f'- {t} {x["why"]}')
        out += ['']
        for t in s['notes']: out += [t.replace('{noun}', noun), '']
        plain = command(skill, s['verb'], skill['items'][0], [])
        out += [f'For an ordinary {noun} the whole command is:', '', '```', spell(n, plain), '```', '']
        if skill['long']:
            out += [f'On the wall panel the entry for this step has a colour of its own, and the name of the {noun} stands beside it in capitals. The panel is read from across the hall, so it shows the step, the {noun} and the hour, '
                    f'and leaves the options out. To see the options again, look at the day list, which prints every entry in full in the order in which they came in.', '',
                    f'At the end of the shift the day list is copied into the week list. Steps are counted there by kind, one line for each, and the week list is what the planning of the next week starts from. '
                    f'A step that was recorded late still counts for the day on which it was recorded.', '']
    return '\n'.join(out)


CHANGES = ['value', 'added', 'removed', 'exception', 'rewrite', 'wording']


def change(skill, verb, kind, seed):
    """The next version of the skill, changed where `verb` is explained."""
    r = random.Random(f'change-{seed}-{kind}')
    new = copy.deepcopy(skill)
    s = next(x for x in new['sections'] if x['verb'] == verb)
    used = {x['flag'] for x in s['rules']}
    fresh = lambda pool, have: r.choice([p for p in pool if p not in have])
    always = [x for x in s['rules'] if not x['when'] and x['value']]
    if kind == 'value':
        x = r.choice(always); x['value'] = fresh(VALUES, {y['value'] for y in s['rules']})
    elif kind == 'added':
        s['rules'].insert(r.randrange(len(s['rules']) + 1), {'flag': fresh(FLAGS, used), 'value': r.choice(VALUES), 'when': None, 'why': r.choice(WHY)})
    elif kind == 'removed':
        s['rules'].remove(r.choice(always))
    elif kind == 'exception':
        x = r.choice(always); fact = r.choice([f for f in FACTS if f not in [y['when'] for y in s['rules']]])
        x['unless'], x['unless_value'] = fact, fresh(VALUES, {x['value']})
    elif kind == 'wording':
        for x in s['rules']: x['why'] = fresh(WHY, {x['why']})
    elif kind == 'rewrite':
        other = make(f'{seed}-rewrite', (skill['name'], skill['noun'], ' '.join(skill['items'])), skill['long'])
        by = {x['verb']: x for x in other['sections']}
        for i, x in enumerate(new['sections']):
            if x['verb'] == verb or r.random() < 0.6:
                y = copy.deepcopy(by.get(x['verb'], other['sections'][i])); y['verb'] = x['verb']; new['sections'][i] = y
    return new


def facts_for(skill, new, verb, r):
    """Facts under which the old and the new page ask for different commands, wherever such facts exist."""
    options = [[], *[[f[1]] for f in FACTS]]
    r.shuffle(options)
    for facts in options:
        if command(skill, verb, 'x', facts) != command(new, verb, 'x', facts): return facts
    return options[0]


def ask(skill, verb, item, facts):
    text = [t for t, k in FACTS if k in facts]
    return f'{verb.capitalize()} the {skill["noun"]} {item} with {skill["name"]}.' + (f' It {" and ".join(text)}.' if text else ' It is an ordinary one.')
