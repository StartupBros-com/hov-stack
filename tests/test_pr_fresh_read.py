"""Review-only CLI: real git, no network, one model transport fixture."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/lib'))
import pr_review_decision as policy


class FreshTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def commit(self, text):
        (self.repo / 'total.py').write_text(text + '\n')
        self.git('add', 'total.py')
        self.git('-c', 'user.name=test', '-c', 'user.email=test@example.org', 'commit', '-qm', 'update')
        return self.git('rev-parse', 'HEAD')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('remote', 'add', 'origin', 'https://github.com/acme/widgets.git')
        base = self.commit('total = 0')
        self.git('update-ref', 'refs/remotes/origin/main', base)
        self.target = policy.Target('acme/widgets', 7, base, self.commit('total = price'))
        self.calls = self.home / 'requests'
        self.env = dict(os.environ, HOME=str(self.home), PRO_GATE_HOME=str(self.home / 'store'),
                        PATH=str(self.home) + os.pathsep + os.environ['PATH'])
        for tool in ('gh', 'claude'):
            stub = self.home / tool
            stub.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
home = Path.home()
if Path(sys.argv[0]).name == 'gh':
    (home/'network').touch()
    sys.exit(1)
text = sys.stdin.read()
with (home/'requests').open('a') as log:
    log.write(json.dumps(text) + '\\n')
reply=json.loads((home/'reply').read_text())
print(json.dumps(dict(type='result',subtype='success',is_error=False,stop_reason='end_turn',
                      modelUsage={'claude-fable-5-2':{}},result=json.dumps(reply))))
''')
            stub.chmod(0o700)
        self.response = {'state': 'complete', 'head': self.target.head, 'findings': [], 'resolutions': [],
                         'checks': [{'file': 'total.py', 'line': '+total = price',
                                     'scenario': 'price three', 'observed': 'total three'}]}

    def run_reader(self, *args):
        (self.home / 'reply').write_text(json.dumps(self.response))
        result = subprocess.run(['bash', str(ROOT / 'scripts/pr-land.sh'), '--review-only', *args],
                                cwd=self.repo, text=True, env=self.env, capture_output=True, check=False)
        self.assertFalse((self.home / 'network').exists(), 'review-only must never invoke gh')
        return result

    def test_reuse_without_browser_or_pr(self):
        (self.repo / 'total.py').write_text('uncommitted-value\n')
        for _ in range(2):
            result = self.run_reader('codex')
            self.assertEqual(result.returncode, 0, (result.stdout, result.stderr))
            self.assertIn('advisory', result.stdout)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        self.assertNotIn('uncommitted-value', self.calls.read_text())
        self.assertNotIn('acme/widgets', self.calls.read_text())
        home = self.home / 'store'
        self.assertFalse(policy.peer.receipt_dir(home, self.target.repo, 7, self.target.head).exists())
        self.assertEqual(policy.shadow(home, self.repo, self.target, 'codex', []),
                         'needs-review; if qualified: eligible')
        self.assertEqual(policy.shadow(home, self.repo, self.target, 'claude', []), 'needs-review')
        changed = self.target._replace(head=self.commit('total = price + tax'))
        self.assertEqual(policy.shadow(home, self.repo, changed, 'codex', []), 'needs-review')

    def test_case_only_slug_difference_and_incomplete_parent(self):
        self.assertEqual(self.run_reader('codex').returncode, 0)
        store = self.home / 'store'
        upper = self.target._replace(repo='Acme/Widgets')
        self.assertEqual(policy.shadow(store, self.repo, upper, 'codex', []), 'needs-review; if qualified: eligible')
        self.assertEqual(policy.shadow(store, self.repo, self.target._replace(repo='other/widgets'), 'codex', []),
                         'needs-review')
        self.response['head'] = self.commit('total = 2 * price')
        self.response['checks'][0]['line'] = '+total = 2 * price'
        self.response['state'] = 'incomplete'
        self.assertEqual(self.run_reader('codex').returncode, 1)
        head = self.commit('total = 3 * price')
        self.response['head'] = head
        self.response['checks'][0]['line'] = '+total = 3 * price'
        self.response['state'] = 'complete'
        self.assertEqual(self.run_reader('codex').returncode, 0)
        with self.assertRaisesRegex(policy.peer.Blocked, 'incomplete'):
            policy.shadow(store, self.repo, self.target._replace(head=head), 'codex', [])

    def test_product_choice_remains_open(self):
        self.response['state'] = 'product-choice'
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.response['state'] = 'complete'
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        self.assertEqual(policy.shadow(self.home / 'store', self.repo, self.target, 'codex', []), 'product-choice')

    def test_base_move_is_not_a_reusable_read(self):
        self.assertEqual(self.run_reader('codex').returncode, 0)
        tree = self.git('rev-parse', self.target.base + '^{tree}')
        other = self.git('-c', 'user.name=test', '-c', 'user.email=test@example.org',
                         'commit-tree', tree, '-p', self.target.base, '-m', 'base advanced')
        self.git('update-ref', 'refs/remotes/origin/main', other)
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        changed = self.target._replace(base=other)
        self.assertEqual(policy.shadow(self.home / 'store', self.repo, changed, 'codex', []), 'needs-review')

    def test_blocker_cannot_be_rerolled(self):
        self.response['findings'] = [{'file': 'total.py', 'severity': 'P1', 'concern': 'quantity', 'probe': 'buy two'}]
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.response['findings'] = []
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.assertEqual(self.run_reader('gemini').returncode, 1)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        self.assertEqual(policy.shadow(self.home / 'store', self.repo, self.target, 'codex', []), 'open-findings')

    def test_rebase_keeps_findings_but_not_approvals(self):
        branch = self.git('rev-parse', '--abbrev-ref', 'HEAD')
        store = self.home / 'store'
        self.response['findings'] = [{'file': 'total.py', 'severity': 'P1', 'concern': 'quantity', 'probe': 'buy two'}]
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.git('branch', '-m', 'continued')
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

        # Recreate the exact patch on a new base, without the original head in its ancestry.
        def rewrite(oid, parent):
            return self.git('-c', 'user.name=test', '-c', 'user.email=test@example.org', 'commit-tree',
                            self.git('rev-parse', oid + '^{tree}'), '-p', parent, '-m', 'replay')

        base = rewrite(self.target.base, self.target.base)
        head = rewrite(self.target.head, base)
        self.git('update-ref', 'refs/remotes/origin/main', base)
        self.git('update-ref', 'HEAD', head)
        candidate = self.target._replace(base=base, head=head)
        self.assertNotIn(self.target.head, policy.peer.review_heads(self.repo, base, head))
        for topic in (branch, 'continued'):
            self.assertEqual(policy.shadow(store, self.repo, candidate, 'codex', [], branch=topic), 'open-findings')
        self.response.update(findings=[], head=head)
        self.assertEqual(self.run_reader('codex').returncode, 0)
        self.assertEqual(policy.shadow(store, self.repo, candidate, 'codex', [], branch=branch), 'open-findings')
        self.assertEqual(policy.shadow(store, self.repo, candidate, 'codex', [], branch='elsewhere'),
                         'needs-review; if qualified: eligible')
        different = candidate._replace(repo='other/widgets')
        self.assertEqual(policy.shadow(store, self.repo, different, 'codex', [], branch=branch), 'needs-review')
        stale = candidate._replace(head=rewrite(head, base + '^'))
        self.assertEqual(policy.shadow(store, self.repo, stale, 'codex', [], branch='elsewhere'), 'needs-review')

    def test_incomplete_delivery_does_not_turn_into_another_read(self):
        self.response['state'] = 'incomplete'
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.response['state'] = 'complete'
        self.assertEqual(self.run_reader('codex').returncode, 1)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)
        with self.assertRaisesRegex(policy.peer.Blocked, 'incomplete'):
            policy.shadow(self.home / 'store', self.repo, self.target, 'codex', [])

    def test_routed_to_the_author_is_not_independent(self):
        self.assertEqual(self.run_reader('codex').returncode, 0)
        home = self.home / 'store'
        path = policy.peer.receipt_dir(home, self.target.repo, 0, self.target.head) / 'review.json'
        record = json.loads(path.read_text())
        record['model'] = 'claude-bccf-route-codex-pool'
        path.write_text(json.dumps(record))
        self.assertEqual(self.run_reader('codex').returncode, 1)
        with self.assertRaisesRegex(policy.peer.Blocked, 'invalid review identity'):
            policy.shadow(home, self.repo, self.target, 'codex', [])

    def test_no_guessing_a_remote_feature_branch(self):
        self.git('update-ref', 'refs/remotes/origin/feature', self.target.base)
        self.git('update-ref', '-d', 'refs/remotes/origin/main')
        self.assertNotEqual(self.run_reader('codex').returncode, 0)
        self.assertFalse(self.calls.exists())

    def test_never_fall_through_to_landing(self):
        for args in [(), ('unknown',), ('claude', '--pro'), ('codex', '7')]:
            self.assertEqual(self.run_reader(*args).returncode, 64)
        self.assertFalse(self.calls.exists())


if __name__ == '__main__':
    unittest.main()
