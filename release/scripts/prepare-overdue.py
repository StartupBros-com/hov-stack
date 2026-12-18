"""Build checked, review-only plugin patches from a trusted, committed checkout."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / 'scripts/plugin-delivery-report.py'
PREPARE = ROOT / 'tools/hov-guard/prepare_release.py'


def preview(row: dict, tip: str) -> str:
    # Commit subjects can describe several products. Keep engineering evidence
    # separate from editorial copy; infer neither compatibility nor user impact.
    name = row['name']
    paths = row['unprepared']
    if len(paths) == 1 and re.fullmatch(r'[a-zA-Z0-9./-]+', paths[0]) and len(paths[0]) <= 80:
        surface = paths[0]
    else:
        surface = f"{len(paths)} shipped file{'s' if len(paths) != 1 else ''}"
    base = row['pending'] or row['pin']
    changes = '\n'.join(f'- `{sha}`' for sha in row['candidate']['changes'])
    return (f'# {name} engineering preview\n\n## Highlights\n\n'
            f'- This preview changes {surface} in {name}.\n\n## Details\n\n'
            f'Review `plugins/{name}/` across `{base}..{tip}` before choosing the version, '
            f'writing member-facing notes and checking for migrations.\n\n'
            f'Changes that triggered preparation:\n\n{changes}\n')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', required=True, type=Path, help='existing private directory (0700)')
    parser.add_argument('--plugin', help='prepare only this plugin')
    parser.add_argument('--age-hours', type=int, default=24)
    args = parser.parse_args()
    command = [sys.executable, '-IB', str(REPORT), '--repo', '.', '--ref', 'HEAD', '--json',
               '--age-hours', str(args.age_hours)]
    if args.plugin:
        command.extend(['--plugin', args.plugin])
    probe = subprocess.run(command, stdout=subprocess.PIPE, check=False)
    if probe.returncode not in (0, 1, 2) or not probe.stdout:
        return 1
    data = json.loads(probe.stdout)
    if 'error' in data:
        print(data['error'], file=sys.stderr)
        return 1
    failed = False
    for row in data['cards']:
        if row['state'] == 'unknown':
            print(f"Cannot compare {row['name']!r}: {row['reason']!r}", file=sys.stderr)
            failed = True
            continue
        candidate = row['candidate']
        if not candidate:
            continue
        name = row['name']
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', name):
            print(f'Unsupported plugin name: {name!r}', file=sys.stderr)
            failed = True
            continue
        with tempfile.TemporaryDirectory() as temp:
            notes = Path(temp) / 'preview.md'
            notes.write_text(preview(row, data['tip']), encoding='utf-8')
            result = subprocess.run([sys.executable, '-IB', str(PREPARE), name, candidate['version'],
                                     '--base', data['tip'], '--notes-file', str(notes),
                                     '--output-dir', str(args.output_dir)], check=False)
            if result.returncode:
                failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
