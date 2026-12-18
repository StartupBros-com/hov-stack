#!/usr/bin/env python3
"""Read upgrade guidance for observed marketplace pins, without fetching or installing."""

import argparse
import json
import os
import re
import subprocess
import unicodedata
from pathlib import Path

MARKETPLACE = '.claude-plugin/marketplace.json'
NAME = re.compile(r'[a-z0-9][a-z0-9._-]*', re.ASCII)
VERSION = re.compile(r'v?([0-9]+)\.([0-9]+)\.([0-9]+)', re.ASCII)
SHA = re.compile(r'[a-f0-9]{40}', re.ASCII)
HEADING = re.compile(r' {0,3}(#{1,6})(?:\s+|$)(.*)')
FENCE = re.compile(r' {0,3}(```+|~~~+)(.*)')
NO_ACTION = {
    'nothing to do',
    'nothing to do: the next review picks it up automatically',
    'no action needed',
    'no action required',
    'no action is needed',
    'no action is required',
}


def version(text):
    match = VERSION.fullmatch(text) if isinstance(text, str) else None
    return tuple(map(int, match.groups())) if match else None


def git(repo, *args):
    # Keep partial clones offline, including Git versions predating GIT_NO_LAZY_FETCH.
    proc = subprocess.run(
        ['git', '--no-replace-objects', '-C', str(repo), *args],
        env={**os.environ, 'GIT_NO_LAZY_FETCH': '1', 'GIT_ALLOW_PROTOCOL': ''},
        capture_output=True, text=True, encoding='utf-8', errors='replace', check=False,
    )
    return proc.stdout if proc.returncode == 0 else None


def blob(repo, commit, path):
    if isinstance(commit, str) and SHA.fullmatch(commit):
        # Read bytes as data, not through Git's display or text-conversion machinery.
        return git(repo, 'cat-file', 'blob', f'{commit}:{path}')
    return None


def local_source(row, name):
    source = row.get('source')
    if source is None or source == f'./plugins/{name}':
        return None  # Older local cards use the manifest commit itself.
    if (isinstance(source, dict) and source.get('source') == 'git-subdir'
            and source.get('path') == f'plugins/{name}'
            and str(source.get('url')).lower().rstrip('/').removesuffix('.git') == 'https://github.com/startupbros-com/hov-stack'
            and isinstance(source.get('sha'), str) and SHA.fullmatch(source['sha'])):
        return source['sha']
    return ''


def iter_local_pins_newest_first(repo, wanted):
    top = git(repo, 'rev-parse', '--show-toplevel')
    if not top or Path(top.strip()).resolve() != repo.resolve():
        return
    commits = git(repo, 'log', '--first-parent', '--format=%H', 'HEAD', '--', MARKETPLACE)
    for commit in (commits or '').splitlines():
        raw = blob(repo, commit, MARKETPLACE)
        if raw is None:
            # The search cannot certify a contiguous range across an unreadable manifest.
            return
        try:
            rows = json.loads(raw)['plugins']
        except (ValueError, KeyError, TypeError):
            return
        if not isinstance(rows, list):
            return
        for row in rows:
            name = row.get('name') if isinstance(row, dict) else None
            if not isinstance(name, str) or name not in wanted:
                continue
            metadata = row.get('metadata')
            raw_version = metadata.get('version') if isinstance(metadata, dict) else None
            raw_version = raw_version or row.get('version')
            yield name, version(raw_version), commit, local_source(row, name)


def collect_pins(repo, ranges):
    if not ranges:
        return {}, set()
    found: dict[str, dict[tuple[int, ...], tuple[str, str | None]]] = {name: {} for name in ranges}
    wanted = set(ranges)
    newer: dict[str, tuple[int, ...]] = {}
    gaps = set()
    for name, key, commit, source in iter_local_pins_newest_first(repo, wanted):
        lower, upper = ranges[name]
        history = found[name]
        if key is None:
            # An unreadable card between the observed endpoints could hide a release.
            if upper in history and lower not in history:
                gaps.add(name)
            continue
        # Read one version past the lower bound. A rollback to that version
        # otherwise looks like an uninterrupted upgrade that skipped migrations.
        if source == '' or (name in newer and key > newer[name]):
            history.pop(lower, None)
            wanted.discard(name)
        elif key < lower:
            wanted.discard(name)
        elif key <= upper:
            history.setdefault(key, (commit, source))
        newer[name] = key
        if not wanted:
            break
    return found, gaps


def safe_text(text):
    return ''.join(c for c in text.expandtabs(4) if c == '\n' or not unicodedata.category(c).startswith('C'))


def strip_comments(line, in_comment):
    visible = []
    while line:
        if in_comment:
            end = re.search(r'--!?>', line)
            if not end:
                break
            line = line[end.end():]
            in_comment = False
        else:
            text, start, line = line.partition('<!--')
            visible.append(text)
            in_comment = bool(start)
    return ''.join(visible), in_comment


def note_sections(note):
    sections: list[list[str]] = []
    highlights: list[str] = []
    section: list[str] | None = None
    fence = None
    in_comment = False
    for line in safe_text(note).split('\n'):
        delimiter = FENCE.match(line)
        if not fence and (in_comment or (not delimiter and '<!--' in line)):
            line, in_comment = strip_comments(line, in_comment)
            if not line.strip():
                continue
            delimiter = FENCE.match(line)
        if fence:
            if delimiter and delimiter[1].startswith(fence) and not delimiter[2].strip():
                fence = None
        elif delimiter:
            fence = delimiter[1]
        else:
            heading = HEADING.match(line)
            if heading and len(heading[1]) <= 2:
                section = None
                title = heading[2].rstrip(' #').strip().casefold()
                if len(heading[1]) == 2 and re.match(r'(?:upgrade|upgrading|migrations?|migrating)\b', title):
                    section = []
                    sections.append(section)
                elif len(heading[1]) == 2 and title == 'highlights':
                    section = highlights
                continue
        if section is highlights:
            if not fence and line.startswith(('- ', '* ', '• ')):
                highlights.append(line[2:].strip())
        elif section is not None:
            section.append(line)
    paragraphs = ('\n'.join(section).strip() for section in sections)
    guidance = '\n\n'.join(p for p in paragraphs if p.casefold().rstrip('.') not in NO_ACTION)
    return highlights, guidance


def report(repo, name, before, after, history, *, pin_gap=False):
    result = {'plugin': name, 'from': before, 'to': after, 'status': 'upgrade', 'releases': [], 'warnings': []}
    lower, upper = version(before), version(after)
    if lower == upper:
        result['status'] = 'unchanged'
        return result
    if lower > upper:
        result['status'] = 'downgrade'
        result['warnings'].append('Downgrade observed; forward upgrade guidance does not apply.')
        return result
    warnings = result['warnings']
    if lower not in history or upper not in history:
        missing = ', '.join(v for k, v in ((lower, before), (upper, after)) if k not in history)
        warnings.append(f'No local marketplace pin evidence for {missing}; guidance may be incomplete.')
    if pin_gap:
        warnings.append(f'A local marketplace pin for {name} has an unreadable version in this range.')
    for key, (commit, source) in sorted(history.items()):
        if not lower < key <= upper:
            continue
        label = '.'.join(map(str, key))
        path = f'plugins/{name}/docs/release-notes/v{label}.md'
        note = blob(repo, source, path)
        note_commit = source
        if note is None and source is None:
            note = blob(repo, commit, path)
            note_commit = commit
        if not note:
            warnings.append(f'No local release notes for {name} {label}.')
        highlights, guidance = note_sections(note) if note else ([], None)
        result['releases'].append({
            'version': label, 'pin_commit': commit, 'notes_commit': note_commit if note else None,
            'path': path, 'highlights': highlights, 'guidance': guidance,
        })
    if warnings:
        result['status'] = 'incomplete'
        warnings.append('Compare the published release notes or retry with a checkout that has the marketplace history.')
    return result


def render(result, *, compact=False):
    for release in result['releases']:
        bullets = release['highlights']
        for text in (bullets[:1] if compact else bullets):
            print(f"  {release['version']} • {text}")
        if release['guidance']:
            print(f"  {release['version']}: {release['guidance'].replace(chr(10), chr(10) + '    ')}")
    for warning in result['warnings']:
        print(f'  {warning}')


def installed(path, ids):
    rows = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(rows, list):
        raise TypeError('plugin list is not an array')
    versions: dict[str, object] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get('scope') != 'user' or row.get('id') not in ids:
            continue
        ident = row['id']
        parsed = row.get('version')
        if ident in versions and versions[ident] != parsed:
            parsed = None
        versions[ident] = parsed
    return versions


def report_installed(repo, args):
    before_path, after_path, *ids = args
    ids = sorted({ident for ident in ids if all(NAME.fullmatch(part) for part in ident.partition('@')[::2])})
    unavailable = '  Installed plugin version comparison unavailable'
    try:
        before, after = (installed(path, ids) for path in (before_path, after_path))
    except (OSError, TypeError, ValueError):
        print(f'{unavailable}: could not read both Claude Code lists.')
        return
    changes = {}
    unknown = 0
    for ident in ids:
        a, b = before.get(ident), after.get(ident)
        if version(a) is None or version(b) is None:
            unknown += 1
        elif version(a) != version(b):
            changes[ident] = (a, b)
    ranges = {
        ident.removesuffix('@hov'): (version(a), version(b))
        for ident, (a, b) in changes.items() if ident.endswith('@hov') and version(a) < version(b)
    }
    history, gaps = collect_pins(repo, ranges)
    for ident, (a, b) in changes.items():
        print(f'  Installed {ident}: {a} -> {b}')
        name, market = ident.split('@')
        if market == 'hov':
            render(report(repo, name, a, b, history.get(name, {}), pin_gap=name in gaps), compact=True)
    if changes:
        print('  New Claude Code sessions can load the installed plugin changes above.')
    if unknown:
        print(f'{unavailable} for {unknown} attempted plugin(s): missing or unsupported version.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path.cwd(), help='checkout root (default: current directory)')
    parser.add_argument('--json', action='store_true', help='emit a JSON upgrade report')
    parser.add_argument('--installed', nargs='+', metavar='ARG', help=argparse.SUPPRESS)
    parser.add_argument('plugin', nargs='?')
    parser.add_argument('before', metavar='FROM', nargs='?')
    parser.add_argument('after', metavar='TO', nargs='?')
    args = parser.parse_args()
    if args.installed:
        if len(args.installed) < 3:
            parser.error('--installed requires two snapshots and at least one plugin ID')
        report_installed(args.repo, args.installed)
        return
    name, a, b = args.plugin, args.before, args.after
    if not name or not NAME.fullmatch(name) or version(a) is None or version(b) is None:
        parser.error('expected PLUGIN FROM TO (use a plugin name and x.y.z versions)')
    ranges = {name: (version(a), version(b))} if version(a) < version(b) else {}
    history, gaps = collect_pins(args.repo, ranges)
    result = report(args.repo, name, a, b, history.get(name, {}), pin_gap=name in gaps)
    if args.json:
        print(json.dumps(result))
    else:
        print(f'{name} {a} -> {b}: {result["status"]}')
        render(result)
        if result['status'] == 'upgrade' and not any(r['guidance'] for r in result['releases']):
            print('  No upgrade actions in the recorded release notes.')


if __name__ == '__main__':
    main()
