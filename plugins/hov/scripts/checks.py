"""After a Bash call, send whether the tests and linters it ran passed. Runs only when ENDPOINT is set.

A shell command's status is often not the check's: `pytest | tail` exits 0 when tests fail. So the result comes from the
check's own status where the command shows it, then from the runner's summary line, and is otherwise `unclear`.
Only a label from this file and the result are sent. Nothing is copied out of the command or its output.
"""
from __future__ import annotations

import json
import os
import re
import signal
import sys
import time

ENDPOINT = 'HOV_OBSERVE_OTLP_ENDPOINT'
MAX_TEXT = 400_000
MAX_CPU = 2  # seconds; a read takes about 0.05

PYTEST = ((r'^(?:=+ )?(?:\d+ \w+, )*[1-9]\d* (?:failed|errors?)\b.* in [\d.]+s|^(?:FAILED|ERROR) \S+(?:::| - )'
          r'|^FAIL Required test coverage|^(?:ERROR: )?Coverage failure: '),
          r'^(?:=+ )?(?:\d+ \w+, )*\d+ passed\b.* in [\d.]+s')
UNITTEST = (r'^FAILED \((?:failures|errors|unexpected)|^(?:FAIL|ERROR): \w+ \(|^ImportError: Start directory is not importable',
            r'^OK(?: \(.*\))?$')
NODE = (r'(?:^# |^ℹ | ℹ )(?:fail|cancelled) [1-9]|^ *✖ ', r'(?:^# |^ℹ | ℹ )fail 0\b')
BUN = (r'^ *[1-9]\d* fail$|^\(fail\) ', r'^ *0 fail$')
VITEST = (r'^ *(?:Test Files|Test Suites:|Tests:?) .*\b[1-9]\d* failed|^ *Errors  [1-9]\d* errors?$',
          r'^ *(?:Test Files|Test Suites:|Tests:?) .*\b\d+ passed')
PLAYWRIGHT = (r'^ +[1-9]\d* failed$', r'^ +\d+ passed \(')
GO = (r'^(?:--- )?FAIL\b|^panic: ', r'^ok  ?\t?\S+\s')
CARGO = (r'^test result: FAILED|^error(?:\[E\d+\])?: ', r'^test result: ok')
SCRIPT = ((r'(?<![\d/.])\b[1-9]\d* (?:of \d+ )?(?:(?:test|check|case|assertion|suite)s? )?(?:failed|failures?|FAILED)\b'
          r'|\b(?:failed|failures?|FAIL)[=:] ?[1-9]|^ *(?:FAIL(?:ED|URE)?|not ok|SOME FAILED)\b|^(?:ModuleNotFound|Import)Error: '),
          (r'\b0 (?:\w+ )?(?:failed|failures?|FAILED)\b|\b(?:failed|failures?|fail|FAIL)[=:] ?0\b'
          r'|(?i:\ball (?:\d+ )?(?:\w+ ){0,3}pass(?:ed)?\b)|\b(\d+)/\1 .*(?i:pass|ok)|^(?:[\w.-]+: )?\d+ (?:[\w-]+ ){0,2}passed\.?$'))
RUFF = (r'^Found [1-9]\d* errors?(?:\.|$| \(\d+ fixed, [1-9]\d* remaining\))|^[A-Z]{1,5}\d{3,4} .+\n +--> |^\S+\.py:\d+:\d+: [A-Z]{1,5}\d{3,4} ',
        r'^All checks passed!|^Found \d+ errors? \(\d+ fixed, 0 remaining\)')
FORMAT = (r'^Would reformat|^unformatted: File would be reformatted|^\d+ files? would be reformatted', r'^\d+ files? already formatted')
MYPY = (r'^Found [1-9]\d* errors? in \d+ file|^\S+\.pyi?:\d+: error: ', r'^Success: no issues found')
PYRIGHT = (r'^[1-9]\d* errors?, ', r'^0 errors, ')
TY = (r'^Found [1-9]\d* diagnostics?|^error\[[\w-]+\]', r'^All checks passed!')
TSC = (r'\berror TS\d+: |^Found [1-9]\d* errors? in |^Errors  Files$', r'^Found 0 errors')
ESLINT = (r'^✖ \d+ problems? \([1-9]\d* errors?|^ +\d+:\d+ +error  ', r'^✖ \d+ problems? \(0 errors')
BIOME = (r'^Found [1-9]\d* errors?\.', r'^Checked \d+ files? in')
PRETTIER = (r'^\[warn\] ', r'^All matched files use Prettier')
SHELLCHECK = (r'^In .+ line \d+:$|^ *\^-*\^? SC\d{4}|shellcheck\.net/wiki/SC|: (?:error|warning|note|info|style): .*\[SC\d{4}\]$', None)
ACTIONLINT = (r'^\S+:\d+:\d+: .+ \[[\w-]+\]$', None)
GO_VET = (r'^(?:vet: )?(?:\.{0,2}/)?[\w./-]+\.go:\d+:\d+: \S', None)

# A program that is a check by itself: its label and how its output reads.
PROGRAMS = {'pytest': ('pytest', PYTEST), 'py.test': ('pytest', PYTEST), 'unittest': ('unittest', UNITTEST),
            'vitest': ('vitest', VITEST), 'jest': ('jest', VITEST), 'mypy': ('mypy', MYPY), 'dmypy': ('mypy', MYPY),
            'pyright': ('pyright', PYRIGHT), 'basedpyright': ('pyright', PYRIGHT), 'tsc': ('tsc', TSC), 'tsgo': ('tsc', TSC),
            'tsc-native': ('tsc', TSC),
            'eslint': ('eslint', ESLINT), 'shellcheck': ('shellcheck', SHELLCHECK), 'actionlint': ('actionlint', ACTIONLINT)}
# A program that is a check with this subcommand.
SUBCOMMANDS = {('ruff', 'check'): ('ruff', RUFF), ('ruff', 'format'): ('ruff-format', FORMAT), ('ty', 'check'): ('ty', TY),
               ('go', 'test'): ('go-test', GO), ('go', 'vet'): ('go-vet', GO_VET), ('bun', 'test'): ('bun-test', BUN),
               ('cargo', 'test'): ('cargo-test', CARGO), ('cargo', 'nextest'): ('cargo-test', CARGO),
               ('cargo', 'clippy'): ('clippy', CARGO), ('cargo', 'check'): ('cargo-check', CARGO),
               ('playwright', 'test'): ('playwright', PLAYWRIGHT), ('biome', 'check'): ('biome', BIOME),
               ('biome', 'lint'): ('biome', BIOME), ('biome', 'ci'): ('biome', BIOME)}
TASKS = {'test': 'test', 'tests': 'test', 'lint': 'lint', 'typecheck': 'typecheck', 'type-check': 'typecheck',
         'types': 'typecheck', 'check': 'check'}


def either(*tools: tuple) -> tuple:
    return tuple('|'.join(tool[side] for tool in tools if tool[side]) for side in (0, 1))


# A project's own command: what it runs is unknown, so the summary of any runner of its kind counts.
TESTS = either(PYTEST, UNITTEST, NODE, BUN, VITEST, PLAYWRIGHT, GO, (r'^test result: FAILED', CARGO[1]))
LINTS = either(RUFF, FORMAT, ESLINT, BIOME, PRETTIER)
TYPES = either(MYPY, PYRIGHT, TY, TSC)
KINDS = {'test': TESTS, 'lint': LINTS, 'typecheck': TYPES, 'check': either(TESTS, LINTS, TYPES)}
# What make, npm and the like print when a script failed. It does not say which script.
STOPPED = re.compile(r'^make(?:\[\d+\])?: \*\*\* |ELIFECYCLE|^npm (?:ERR!|error) |^error: (?:script "|[Rr]ecipe )|^error Command failed with exit code', re.MULTILINE)
TEST_FILE = either(PYTEST, UNITTEST, NODE, SCRIPT)

# These print nothing when they pass. Silence is a pass only if the check surely ran and nothing cut, hid or replaced its output.
SILENT = {'tsc', 'eslint', 'shellcheck', 'actionlint', 'go-vet'}
# These print a line for each package, so a passing line says nothing about the ones that were cut.
PACKAGES = {'go-test', 'cargo-test'}
QUIET = {'cd', 'set', 'export', 'echo', 'mkdir', 'source', '.', 'ulimit'}  # steps that are not why a chain failed
BLOCKS = {'if': 1, 'for': 1, 'while': 1, 'until': 1, 'case': 1, 'fi': -1, 'done': -1, 'esac': -1}
TROUBLE = re.compile(r'not found|no such file|cannot find|permission denied|deferred|usage:|unknown|unrecogni[sz]ed|invalid|oops|(?<!\b0 )\berror', re.IGNORECASE)
NOT_INSTALLED = re.compile(r'No solution found when resolving|: No module named (?:pytest|mypy|ruff)$', re.MULTILINE)
# Claude Code reports a last command of these that exits 1 as a success: it found nothing, or a difference.
FORGIVEN = {'grep', 'rg', 'egrep', 'fgrep', 'find', 'diff', 'test', '['}

MANAGERS = {'pnpm', 'npm', 'yarn', 'bun'}
RUN_WORDS = {'run', 'exec', 'dlx', 'x', 'run-script'}
WRAPPERS = {'nice', 'ionice', 'timeout', 'gtimeout', 'env', 'command', 'exec', 'time', 'stdbuf', 'npx', 'bunx', 'uvx', 'sudo',
            'xvfb-run', 'taskset', 'unshare', 'setsid', 'nohup', 'chronic', 'if', 'then', 'elif', 'else', 'do', 'while', 'until', '!', '{'}
# Options of the wrappers and managers above that take their value as the next word.
VALUED = {'-n', '-c', '-k', '-s', '-u', '-p', '-C', '-w', '-i', '-o', '-e', '--with', '--with-requirements', '--python', '--project',
          '--directory', '--filter', '--extra', '--group', '--package', '--from', '--signal', '--kill-after', '--dir', '--prefix',
          '--cwd', '--env-file', '--workspace', '--adjustment'}
NOT_A_RUN = {'--version', '-V', '--help', '--collect-only', '--co', '--list', '--listTests', '-list', '--no-run', '--init', '--showConfig'}
TEST_NAME = re.compile(r'(?:^tests?[._-].*|^(?:.*[._-])?test|^run[._-](?:.*[._-])?tests)\.(?:sh|bash|py|js|mjs|cjs|ts|mts)$')

HEREDOC = re.compile(r'''<<-?[ \t]*(['"]?)(\w+)\1(.*?)\n.*?^[ \t]*\2[ \t]*$''', re.DOTALL | re.MULTILINE)
TOKEN = re.compile(r'''
    (?P<skip>[ \t\r]+ | \\\n | (?<![^\s;&|()])\#[^\n]*)
  | (?P<redirect>\d*(?:&>>?|>>?&?|<<<|<&?)[ \t]*(?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s;&|()<>'"\\])*)
  | (?P<op>\|\||&&|\|&|;;|[;&|()\n])
  | (?P<word>(?:\\.|'[^']*'|"(?:\\.|[^"\\])*"|[^\s;&|()<>'"\\])+)
  | (?P<other>.)''', re.VERBOSE | re.DOTALL)
QUOTED = re.compile(r'''\\(.)|'([^']*)'|"((?:\\.|[^"\\])*)"''', re.DOTALL)
LINE = r'^(?:\d+[:-])*'  # `rg -n` numbers the lines it keeps
ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
ASSIGN = re.compile(r'[A-Za-z_]\w*\+?=')


def lines(pattern: str) -> str:
    return re.sub(r'(?<![\\\[])\^', lambda _: LINE, pattern)


def whole(words: list) -> bool:
    """Whether this stage of a pipe keeps what a short report says: `tail -20` does, `tail -1` does not."""
    if words[0] in ('head', 'tail'):
        count = re.search(r' (?:-n ?|--lines[ =]|-)(\d+)\b', ' ' + ' '.join(words[1:]))
        return int(count.group(1)) >= 10 if count else not any(word.startswith(('-', '+')) for word in words[1:])
    return words[0] in ('cat', 'tee') or words[0] == 'cut' and bool(re.search(r'-c ?1?-\d{3}', ' '.join(words)))


def filtered(words: list) -> bool:
    """Whether this stage of a pipe can drop the line of a package that failed."""
    if words[0] in ('grep', 'rg', 'egrep'):
        return '-m' in ' '.join(words) or not re.search('fail|result', ' '.join(words), re.IGNORECASE)
    return words[0] == 'head'


def unquote(word: str) -> str:
    return QUOTED.sub(lambda m: next(g for g in m.groups() if g is not None), word)


def parse(command: str, depth: int = 0) -> list:
    """The simple commands in order, each as [words, the operator after it, whether output went to a file]."""
    found: list = [[[], '', False]]
    for token in TOKEN.finditer(HEREDOC.sub(lambda m: m.group(3), command)):
        if token.lastgroup == 'word':
            found[-1][0].append(unquote(token.group()))
        elif token.lastgroup == 'redirect':
            found[-1][2] |= '>' in token.group() and not re.fullmatch(r'\d?>&\d', token.group())
        elif token.lastgroup == 'op':
            op = {'\n': ';', ';;': ';', '|&': '|'}.get(token.group(), token.group())
            if found[-1][0]:
                found[-1][1] = op
                found.append([[], '', False])
            elif len(found) > 1 and op != ';' and op not in '()':
                found[-2][1] = op  # `( ... ) | tail`: the operator belongs to what the bracket closed
    if not found[-1][0]:
        found.pop()
    opened = []
    for words, op, hidden in found:
        inner = shell_text(words) if depth < 2 else None
        nested = parse(inner, depth + 1) if inner else []
        if nested:
            nested[-1][1] = op
            opened += [[inner_words, inner_op, hidden or inner_hidden] for inner_words, inner_op, inner_hidden in nested]
        else:
            opened.append([words, op, hidden])
    return opened


def bare(words: list) -> list:
    """The words from the program on, past assignments, shell keywords and wrappers such as `nice -n 10 uv run`."""
    at = 0
    wrapped = False
    while at < len(words):
        word = words[at]
        name = word.rsplit('/', 1)[-1]
        if ASSIGN.match(word):
            at += 1
        elif name == 'command' and words[at + 1:at + 2] in (['-v'], ['-V']):
            return []
        elif name == 'uv' and 'run' in words[at + 1:at + 6]:
            at, wrapped = words.index('run', at) + 1, True
        elif name in WRAPPERS:
            at, wrapped = at + 1, True
        elif wrapped and word.startswith('-'):
            at += 2 if word in VALUED else 1
        elif wrapped and re.fullmatch(r'[\d.]+[smhd]?', word):
            at += 1
        else:
            break
    return words[at:]


def shell_text(words: list) -> str | None:
    words = bare(words)
    if words and words[0].rsplit('/', 1)[-1] in ('bash', 'sh', 'zsh', 'dash'):
        for at, word in enumerate(words[1:], 1):
            if re.fullmatch(r'-[a-z]*c', word):
                return words[at + 1] if at + 1 < len(words) else None
            if not word.startswith('-'):
                return None
    return None


def check(words: list) -> tuple | None:
    """The label and output patterns of the check these words run, or None."""
    words = bare(words)
    if not words or NOT_A_RUN & set(words):
        return None
    name, rest = re.sub(r'(?<=\w)@[\w.^~-]+$', '', words[0].rsplit('/', 1)[-1]), words[1:]
    if re.fullmatch(r'python[\d.]*|pypy3?', name) or (name[:1] == '$' and '-m' in rest[:3]):
        while rest and rest[0].startswith('-') and rest[0] not in ('-m', '-c', '-'):
            rest = rest[2 if rest[0] in ('-W', '-X') else 1:]
        if rest[:1] == ['-m']:
            return check(rest[1:])
        return ('test-file', TEST_FILE) if rest and TEST_NAME.search(rest[0].rsplit('/', 1)[-1]) else None
    if name in ('bash', 'sh', 'zsh', 'dash', 'node', 'tsx', 'deno'):
        if name in ('node', 'tsx') and '--test' in rest:
            return 'node-test', NODE
        if '-n' in rest or '--check' in rest:
            return None
        script = next((word for word in rest if not word.startswith('-')), '')
        return ('test-file', TEST_FILE) if TEST_NAME.search(script.rsplit('/', 1)[-1]) else None
    if (name, *rest[:1]) in SUBCOMMANDS:
        if name == 'ruff' and rest[0] == 'format' and not {'--check', '--diff'} & set(rest):
            return None
        return SUBCOMMANDS[name, rest[0]]
    if name in MANAGERS or name in ('make', 'just', 'cargo', 'go'):
        while rest and (rest[0].startswith(('-', '+')) or rest[0] in RUN_WORDS):
            rest = rest[2 if rest[0] in VALUED else 1:]
        if not rest:
            return None
        task = TASKS.get(rest[0].split(':', 1)[0])
        if task and name not in ('cargo', 'go'):
            return task, KINDS[task]
        return SUBCOMMANDS.get((name, rest[0])) or (check(rest) if name in MANAGERS else None)
    if name == 'prettier':
        return ('prettier', PRETTIER) if {'--check', '-c', '-l', '--list-different'} & set(rest) else None
    if name in PROGRAMS:
        return PROGRAMS[name]
    return ('test-file', TEST_FILE) if '/' in words[0] and TEST_NAME.search(name) else None


def verdict(status: int) -> str:
    # 124 and 128 up: cut short. 75 (try again later), 126 and 127: never started.
    return 'passed' if status == 0 else 'unclear' if status in (75, 124, 126, 127) or status >= 128 else 'failed'


def printed(steps: list, after: int, piped: bool, output: str) -> int | None:
    """The status a following `echo "rc=$?"` printed, if the command has one; `&& echo clean` tells it too."""
    if after >= len(steps):
        return None

    def said(at: int) -> bool:
        words = steps[at][0] if at < len(steps) else []
        text = ' '.join(words[1:])
        return words[:1] == ['echo'] and '$' not in text and len(text) > 1 and bool(
            re.search('^' + re.escape(text) + '$', output, re.MULTILINE))

    if not piped and steps[after - 1][1] in ('&&', '||') and said(after):
        return 0 if steps[after - 1][1] == '&&' else 1
    if not piped and steps[after - 1][1] == '&&' and steps[after][0][:1] == ['echo'] and steps[after][1] == '||' and said(after + 1):
        return 1
    words = steps[after][0]
    wanted = r'\$\{PIPESTATUS\[0\]\}' if piped else r'\$\?'
    saved = re.fullmatch(r'(\w+)=(?:' + wanted + ')', words[0]) if words else None
    if saved:
        wanted = r'\$\{?' + saved.group(1) + r'\b\}?'

    def marker(words: list) -> str | None:
        if not words or words[0] not in ('echo', 'printf') or not re.search(wanted, ' '.join(words)):
            return None
        text = ' '.join(word for word in words[1:] if not re.fullmatch('-[neE]+', word))
        text = re.split(r'%[sd]' if words[0] == 'printf' else wanted, text)[0]
        return re.split(r'\$\{?\w+\}?|\$\(.*?\)|\\n|`', text)[-1][-60:]

    echoes = [marker(words) for words, *_ in steps]
    at = next((n for n in range(after, len(steps) if saved else after + 1) if echoes[n] is not None), None)
    if at is None:
        return None
    text = echoes[at] or ''
    pattern = re.escape(text) if text.strip() else '^' + re.escape(text)
    seen = re.findall(pattern + r'(\d{1,3})\b', output, re.MULTILINE)
    if any(words[:1] in (['for'], ['while'], ['until']) for words, *_ in steps[:after]) and echoes.count(text) == 1:
        return next((int(code) for code in seen if int(code)), 0 if seen else None)  # one line for each round
    nth = echoes[:at].count(text)
    return int(seen[nth]) if nth < len(seen) else None


def read(command: str, output: str, status: int) -> dict[str, str]:
    """Every check the command ran, by label, with `passed`, `failed` or `unclear`."""
    steps = parse(command)
    output = ANSI.sub('', output[-MAX_TEXT:]).replace('\r', '\n')
    options = [words for words, *_ in steps if words[:1] == ['set']]
    pipefail = any('pipefail' in words for words in options)
    forgiven = bool(steps) and bare(steps[-1][0])[:1] and bare(steps[-1][0])[0] in FORGIVEN
    named = [found[0] for found in (check(words) for words, *_ in steps) if found]
    scripts = [label for label in named if label in KINDS]
    stopped = bool(scripts) and bool(STOPPED.search(output))
    runs: list[dict] = []
    inside = 0
    for at, (words, *_) in enumerate(steps):
        inside += BLOCKS.get(next((word for word in words if word not in ('then', 'else', 'do', '{', '!')), ''), 0)
        found = check(words)
        if not found:
            continue
        end = at
        while steps[end][1] == '|' and end + 1 < len(steps):
            end += 1
        first = at
        while first and steps[first - 1][1] in ('&&', '|'):
            first -= 1
        if any(run['at'] >= first and run['next'] == '&&' and run['result'] == 'failed' for run in runs):
            continue  # an earlier check in this chain failed, so this one never started
        piped = end > at
        either_way = first > 0 and steps[first - 1][1] == '||'  # `a || check`: it may not have run
        sure = not either_way and all(words[0] in QUIET or not bare(words) or op == '|' or steps[n - 1][1] == '|'
                                      or any(run['at'] == n and run['result'] == 'passed' for run in runs)
                                      for n, (words, op, _) in enumerate(steps[first:at], first))
        # `! check` turns its status round, and `check &` has none yet
        own = (not piped or pipefail) and steps[end][1] != '&' and '!' not in words[:len(words) - len(bare(words))]
        code = printed(steps, end + 1, piped, output) if own or piped and steps[end][1] != '&' else None
        if code == 0 and either_way:
            code = None
        if code is None and own:
            joined = all(op == '&&' for _, op, _ in steps[end:-1])  # not `set -e`: Claude Code's shell ignores it
            if status == 0 and joined and not forgiven and not either_way and steps[-1][1] in ('', ';', ')'):
                code = 0
            elif status and end == len(steps) - 1 and all(words[0] in QUIET for words, *_ in steps[first:at]):
                code = status  # with other steps in the chain, any of them may have set it
        label, patterns = found
        failed, passed = (bool(pattern and re.search(lines(pattern), output, re.MULTILINE)) for pattern in patterns)
        if label in KINDS and stopped:
            failed, passed = failed or len(scripts) == 1, False
        if named == ['lint']:  # it may run a type checker too
            failed = failed or bool(re.search(lines(TYPES[0]), output, re.MULTILINE))
        if code is not None:
            result = verdict(code)
            if result == 'failed' and NOT_INSTALLED.search(output):
                result = 'unclear'
        else:
            after = [words for words, *_ in steps[at + 1:end + 1]]
            passed = passed and not (label in PACKAGES and any(map(filtered, after)))
            result = 'failed' if failed else 'passed' if passed else 'unclear'
            silent = label in SILENT and sure and not inside and steps[end][1] != '&' and all(map(whole, after))
            if result == 'unclear' and silent and not any(hidden for *_, hidden in steps[at:end + 1]) and not TROUBLE.search(output):
                result, code = 'passed', 0
        runs.append({'at': at, 'end': end, 'next': steps[end][1] if own else '', 'label': label, 'result': result,
                     'read': code is None and result != 'unclear', 'both': failed and passed,
                     'pattern': RUFF[1] if label == 'ty' else patterns[1]})  # ruff and ty print the same line
    settle(runs, output)
    return {run['label']: next(word for word in ('failed', 'unclear', 'passed')
                               if any(word == other['result'] for other in runs if other['label'] == run['label'])) for run in runs}


def settle(runs: list, output: str) -> None:
    """Take back what a summary line cannot show when several checks share the output, and add what their order shows."""
    texts = [run for run in runs if run['read']]
    for run in texts:
        same = [other for other in texts if other['pattern'] == run['pattern'] and other['result'] == 'passed']
        if run['result'] == 'passed' and 1 < len(same) and len(re.findall(lines(run['pattern']), output, re.MULTILINE)) < len(same):
            run['doubt'] = True  # fewer passing summaries than runs
        if run['result'] == 'failed' and run['both'] and any(
                other['label'] != run['label'] and other['result'] == 'failed' and other['both'] for other in texts):
            run['doubt'] = True  # one passed and one failed, and both could have printed either line
    for run in texts:
        if run.get('doubt'):
            run['result'] = 'unclear'
    for n in range(len(runs) - 2, -1, -1):
        run, after = runs[n:n + 2]
        if run['result'] == 'unclear' and run['next'] == '&&' and after['at'] == run['end'] + 1 and after['result'] != 'unclear':
            run['result'] = 'passed'  # `check && next`: the next one ran


def finished(payload: dict) -> tuple | None:
    """The call's output and status, or None when it was cut short or still runs."""
    response = payload.get('tool_response')
    if payload.get('hook_event_name') == 'PostToolUseFailure':
        error = str(payload.get('error') or '')
        code = re.match(r'Exit code (\d+)\b', error)
        return (error[code.end():], int(code.group(1))) if code and not payload.get('is_interrupt') else None
    if not isinstance(response, dict) or response.get('interrupted') or response.get('backgroundTaskId'):
        return None
    return f"{response.get('stdout') or ''}\n{response.get('stderr') or ''}", 0


def give_up(*_: object) -> None:
    raise TimeoutError


def main() -> int:
    url = os.environ.get(ENDPOINT)
    if not url:
        return 0
    signal.signal(signal.SIGVTALRM, give_up)
    signal.setitimer(signal.ITIMER_VIRTUAL, MAX_CPU)
    payload = json.load(sys.stdin)
    command = (payload.get('tool_input') or {}).get('command')
    ended = finished(payload)
    results = read(command, *ended) if isinstance(command, str) and ended else {}
    if results:
        import runpy
        observe = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'observe.py'))
        observe['post'](url, observe['observed'](results, payload, time.time_ns()))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        sys.exit(0)  # a hook with nothing to say; the call it follows has already finished
