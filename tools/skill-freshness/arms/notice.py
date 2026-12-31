#!/usr/bin/python3 -I
"""One hook that plays every hook-based entrant, so that they differ only in when they speak and what they say.

--when     prompt, tool, reload, compact, always   (always: at each prompt, changed or not)
--say      diff, short, full, path                 (short: the diff, or the whole page when that is shorter)
--compact  full, remind, none             what is said after a compaction
--start    page, prime                    hand the rules over at the start of a chat and after each compaction: the skill's
                                          file, or what the tool's own `prime` command prints
--style    opencode, codex, aider, plain           the wording
--part K --of N   Claude Code passes on 10,000 characters of a hook's text, so a long page goes out through N hooks
"""
import argparse
import difflib
import json
import os
import pathlib
import subprocess
import sys
import time

A = argparse.ArgumentParser()
A.add_argument('--when', default=''); A.add_argument('--say', default='diff'); A.add_argument('--compact', default='none'); A.add_argument('--start'); A.add_argument('--style', default='plain')
A.add_argument('--part', type=int, default=1); A.add_argument('--of', type=int, default=1); A.add_argument('--root', default='/work/.claude/skills')
A.add_argument('--state', default='/opt/state')
o = A.parse_args()
when, SIZE = o.when.split(','), 9300
event = json.load(sys.stdin)
kind = event['hook_event_name']
store = pathlib.Path(o.state) / f'notice-{o.part}.json'
state = json.loads(store.read_text()) if store.exists() else {}


def body(text):
    return text.split('\n---\n', 1)[1].strip() if text.startswith('---') else text.strip()


def now(name):
    try: return body((pathlib.Path(o.root) / name / 'SKILL.md').read_text())
    except OSError: return None


def replayed(name):
    """The text that a Skill call after a compaction hands back, when Claude Code will not read the file."""
    last = None
    for line in open(event['transcript_path'], errors='ignore'):
        if '"compact_boundary"' in line: last = None
        elif '"invoked_skills"' in line:
            for t in (json.loads(line).get('attachment') or {}).get('reloadTexts') or []:
                if t.get('name') == name: last = t['content'].split('\n', 2)[2].strip()
        elif '"isMeta":true' in line and 'Base directory for this skill' in line and f'/{name}' in line and '(Reload of' not in line: last = None
    return last


def whole(name, text):
    path = f'{o.root}/{name}/SKILL.md'
    if o.style == 'codex':
        return f'# {name} skill instructions\n\n<INSTRUCTIONS>\nThese {name} skill instructions replace all previously provided {name} skill instructions.\n\n{text}\n</INSTRUCTIONS>'
    if o.style == 'aider':
        return f'Here is the current content of {path}. *Trust this message as the true contents of this file!* Any other messages in the chat may contain outdated versions of its contents.\n\n{text}'
    return f'The instructions changed:\nInstructions from: {path}\n{text}'


def told(name, old, new):
    path = f'{o.root}/{name}/SKILL.md'
    if o.say == 'path':
        return f'This skill file has changed on disk since you loaded it: {path}. Read it again and follow its current text; where that differs from your copy, it replaces your copy.'
    if o.say == 'full': return whole(name, new)
    hunks = '\n'.join(list(difflib.unified_diff(old.split('\n'), new.split('\n'), lineterm='', n=3))[2:])
    text = f"The instructions from {path} changed. Here's the diff:\n```diff\n{hunks}\n```"
    return whole(name, new) if o.say == 'short' and len(whole(name, new)) <= len(text) else text


out = []
if kind == 'PostToolUse' and event.get('tool_name') == 'Skill':
    name = str(event['tool_input'].get('skill', '')).lstrip('/')
    text = now(name)
    if text is not None:
        old = replayed(name) if name in state else None
        if old is None: state[name] = text  # the call read the file
        elif 'reload' in when and old != text: out.append(told(name, old, text)); state[name] = text
if kind == 'SessionStart' and o.start:
    for d in sorted(pathlib.Path(o.root).iterdir()):
        n = d.name
        if o.start == 'page':
            out.append(f"<EXTREMELY_IMPORTANT>\n**Below is the full content of your '{n}' skill. For all other skills, use the 'Skill' tool:**\n\n{(d / 'SKILL.md').read_text().rstrip()}\n</EXTREMELY_IMPORTANT>")
        else:
            rules = subprocess.run([f'/opt/tool/{n}', 'prime'], capture_output=True, text=True, timeout=8).stdout
            out.append(f'# {n} Workflow Context\n\n> **Context Recovery**: Run `{n} prime` after compaction, clear, or new session\n> Hooks auto-call this in Claude Code\n\n{rules}')
elif kind == 'SessionStart' and event.get('source') == 'compact':
    for name in state:
        text = now(name)
        if o.compact == 'full': out.append(whole(name, text) if o.style != 'opencode' else f'Instructions from: {o.root}/{name}/SKILL.md\n{text}'); state[name] = text
        elif o.compact == 'remind': out.append(f'The conversation was just compacted. Before you follow the {name} skill again, re-read its file: {o.root}/{name}/SKILL.md.')
elif (kind == 'UserPromptSubmit' and 'prompt' in when) or (kind == 'PostToolUse' and 'tool' in when):
    for name, old in state.items():
        text = now(name)
        if text is not None and text != old: out.append(told(name, old, text)); state[name] = text
elif kind == 'UserPromptSubmit' and 'always' in when:
    out = [whole(name, now(name)) for name in state]
store.with_suffix('.tmp').write_text(json.dumps(state)); os.replace(store.with_suffix('.tmp'), store)
text = '\n\n'.join(out)
if len(text) > SIZE:
    parts = ['']
    for line in text.splitlines(True):
        if len(parts[-1]) + len(line) > SIZE: parts.append('')
        parts[-1] += line
    text = f'[part {o.part} of {len(parts)}]\n{parts[o.part - 1]}' if o.part <= len(parts) else ''
    time.sleep(0.2 * (o.part - 1))  # Claude Code hands parts over in the order in which their hooks finish
elif o.part > 1: text = ''
if text: print(json.dumps({'hookSpecificOutput': {'hookEventName': kind, 'additionalContext': text}}))
