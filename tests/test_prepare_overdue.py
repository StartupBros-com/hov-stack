"""Exercise maintenance from real pin history through a re-applied checked patch."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'release/scripts/prepare-overdue.py'


class OverdueTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.repo = Path(work.name) / 'repo'
        self.repo.mkdir()
        self.out = Path(work.name) / 'out'
        self.out.mkdir(mode=0o700)
        self.env = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
        self.git('init', '-q')
        url = 'https://github.com/example/plugins.git'
        self.git('remote', 'add', 'origin', url)
        for script in ('plugin-tag.sh', 'plugin-ci.sh', 'check-release-notes.sh'):
            path = 'release/scripts/' + script
            self.write(path, (ROOT / path).read_text(), executable=True)
        names = ['broken', 'good', 'quiet']
        for name in names:
            prefix = 'plugins/' + name
            self.write(prefix + '/VERSION', '1.0.0\n')
            self.write(prefix + '/.claude-plugin/plugin.json', json.dumps({'name': name, 'version': '1.0.0'}))
            self.write(prefix + f'/skills/{name}/SKILL.md', 'Original\n')
            self.write(prefix + '/tests/ci.sh', '#!/bin/sh\ntest "$(cat VERSION)" = 1.0.1\n', executable=True)
        pin = self.commit('initial release')
        cards = [{'name': n, 'metadata': {'version': '1.0.0'}, 'source': {
            'source': 'git-subdir', 'path': 'plugins/' + n, 'sha': pin, 'url': url}} for n in names]
        self.write('.claude-plugin/marketplace.json', json.dumps({'plugins': cards}))
        self.commit('chore: pin all three')

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=Test', '-c', 'user.email=t@example.invalid', *args],
                                       cwd=self.repo, env=self.env, text=True).strip()

    def write(self, path, content, executable=False):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
        if executable:
            file.chmod(0o755)

    def commit(self, subject):
        self.git('add', '.')
        self.git('commit', '-qm', subject)
        return self.git('rev-parse', 'HEAD')

    def prepare(self, *args):
        return subprocess.run([sys.executable, '-IB', str(SCRIPT), '--output-dir', str(self.out), *args],
                              cwd=self.repo, env=self.env, capture_output=True, text=True, check=False)

    def test_only_overdue_changes_are_prepared_and_failed_sibling_is_not_retained(self):
        self.write('plugins/broken/run', 'changed')
        self.write('plugins/broken/tests/ci.sh', '#!/bin/sh\nexit 42\n', executable=True)
        self.write('plugins/good/run', 'changed')
        change = self.commit('fix: adjust commands (#12)')
        self.write('plugins/good/run', 'changed again')
        head = self.commit('perf: another change')
        young = self.prepare()
        self.assertEqual(young.returncode, 0, young.stderr)
        self.assertEqual(list(self.out.iterdir()), [])
        result = self.prepare('--age-hours', '0')
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('plugin validation failed', result.stderr)
        self.assertEqual(self.git('status', '--porcelain'), '')
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        patch = self.out / 'good--v1.0.1.patch'
        self.assertEqual(list(self.out.iterdir()), [patch])
        self.git('apply', '--index', str(patch))
        self.assertEqual(patch.read_text().splitlines()[0], f"checked parent={head} tree={self.git('write-tree')}")
        body = self.git('show', ':plugins/good/docs/release-notes/v1.0.1.md')
        self.assertIn(change, body)
        self.assertIn(head, body)
        self.assertNotIn('fix:', body)
        self.assertEqual(self.git('show', ':plugins/good/VERSION'), '1.0.1')

    def test_unreadable_pin_is_not_a_clean_run(self):
        self.write('.claude-plugin/marketplace.json', 'not json')
        self.commit('malformed marketplace')
        result = self.prepare('--age-hours', '0')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot read a plugins list', result.stderr)
        self.assertEqual(list(self.out.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
