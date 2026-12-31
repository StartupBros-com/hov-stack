"""The entrants. `after` names where an idea was taken from; none of them is that product, and most of the products do this
for another kind of file than a skill. See README.md for sources and for what a port cannot copy."""


def hooks(args, parts=1, tool=False, prompt=False, compact=False):
    """Every hook-based entrant hears of a Skill call, to know which skills are in use."""
    cmd = [{'type': 'command', 'command': f'/usr/bin/python3 -I /opt/arms/notice.py {args} --part {k} --of {parts}', 'timeout': 10} for k in range(1, parts + 1)]
    h = {'PostToolUse': [{'matcher': '*' if tool else 'Skill', 'hooks': cmd}]}
    if prompt: h['UserPromptSubmit'] = [{'hooks': cmd}]
    if compact: h['SessionStart'] = [{'matcher': 'compact', 'hooks': cmd}]
    return {'hooks': h}


def start(args):
    cmd = [{'type': 'command', 'command': f'/usr/bin/python3 -I /opt/arms/notice.py {args} --part {k} --of 6', 'timeout': 15} for k in range(1, 7)]
    return {'hooks': {'SessionStart': [{'matcher': 'startup|clear|compact', 'hooks': cmd}]}}


OURS = {'hooks': {'PostToolUse': [{'matcher': 'Skill', 'hooks': [{'type': 'command', 'command': '/usr/bin/node /opt/arms/shipped/hooks/PostToolUse/skill-refresh.js', 'timeout': 10}]}],
                  'SessionStart': [{'matcher': 'compact', 'hooks': [{'type': 'command', 'command': '/usr/bin/node /opt/arms/shipped/hooks/SessionStart/compact-skills.js', 'timeout': 10}]}]}}

def hybrid(script): return {'hooks': [{'type': 'command', 'command': f'/opt/arms/hybrid/hooks/bin/node-hook /opt/arms/hybrid/hooks/{script}', 'timeout': 10}]}


HYBRID = {'hooks': {'PostToolUse': [{'matcher': 'Skill', **hybrid('PostToolUse/skill-refresh.js')}, {'matcher': '*', **hybrid('PostToolUse/skill-watch.js')}],
                    'UserPromptSubmit': [hybrid('UserPromptSubmit/skill-watch-prompt.js')],
                    'SessionStart': [{'matcher': 'compact', **hybrid('SessionStart/compact-skills.js')}]}}

ARMS = {
    'stock': {'after': 'Claude Code 2.1.358 as it is'},
    'fresh': {'after': 'a new chat for each task (Huntley, Horthy): the ceiling, since nothing old is in it', 'fresh': True},
    'shipped': {'after': 'hov-stack as merged (ad149ac5)', 'settings': OURS},
    'hybrid': {'after': 'shipped, and a look at the files of loaded skills after every step and at every prompt', 'settings': HYBRID},
    'short-notice': {'after': 'opencode, AGENTS.md', 'settings': hooks('--when prompt,tool,reload --say short --compact full --style opencode', 6, True, True, True)},
    'full-notice': {'after': 'OpenAI Codex, AGENTS.md', 'settings': hooks('--when prompt,tool,reload --say full --compact full --style codex', 6, True, True, True)},
    'path-notice': {'after': 'a personal Claude Code hook (arssher), own wording', 'settings': hooks('--when prompt --say path', 1, False, True, False)},
    'reinject': {'after': 'superpowers: the whole skill at the start and after each compaction, its wording', 'settings': start('--start page')},
    'prime': {'after': 'Beads: a pointer skill, and a hook that runs the prime command of the tool at the start and after each compaction', 'settings': start('--start prime'), 'page': 'prime'},
    'remind': {'after': 'a generic reminder after each compaction, own wording', 'settings': hooks('--compact remind', 1, False, False, True)},
    'every-turn': {'after': 'Aider: the current file with every request', 'settings': hooks('--when always --style aider', 6, False, True, False)},
    'self-note': {'after': 'tlc-spec-driven, oh-my-claudecode: a line in the skill', 'page': 'note'},
    'stub': {'after': 'agent-browser: the skill points to a command that prints the rules', 'page': 'stub'},
    'rules-file': {'after': 'a pointer skill: read the file beside it with the Read tool', 'page': 'file'},
    'rules-cat': {'after': "Claude Code's own notice about files that a chat printed with cat (seen in stage 1): the skill says to cat the file beside it", 'page': 'cat'},
    'dynamic': {'after': "Claude Code's own !`command` in a skill", 'page': 'dynamic'},
}
