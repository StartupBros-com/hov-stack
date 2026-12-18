"""Candidate, qualification and blocker policy, independent of review transport."""
import json
import subprocess
import sys
import tempfile
import unittest
from itertools import permutations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/lib'))
import pr_review_decision as policy


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.target = policy.Target('acme/widgets', 7, 'a' * 40, 'b' * 40)
        self.reader = policy.Reader('independent', 'reader-v1')
        self.read = policy.Review(self.target, self.reader, 'c' * 64)
        self.old = self.target._replace(head='d' * 40)
        self.prior = policy.Review(self.old, policy.Reader('other', 'another'), 'e' * 64, blockers=2)

    def check(self, wanted, *reviews, **changes):
        context = {'author': 'author', 'qualified': {self.reader}, 'history_known': True}
        context.update(changes)
        for ordering in permutations(reviews):
            with self.subTest(reviews=ordering, context=context):
                self.assertEqual(policy.decide(self.target, ordering, **context), wanted)

    def test_disconnected(self):
        self.check('eligible', self.read)
        self.check('needs-review')
        self.check('needs-review', self.read, qualified=set())
        self.check('needs-review', self.read, author=self.reader.family)
        self.check('needs-review', self.read, author='')
        self.check('needs-review', self.read, qualified={self.reader._replace(model='other')})
        self.check('unknown-history', self.read, history_known=False)

    def test_exact_scope(self):
        for patch in ({'repo': 'other/widgets'}, {'pr': 8}, {'base': 'f' * 40}, {'head': 'f' * 40}):
            self.check('needs-review', self.read._replace(target=self.target._replace(**patch)))
        self.check('needs-review', self.read._replace(identity=''))

    def test_real_git_history_without_pro(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        reader = policy.peer

        def commit(value):
            git = ['git', '-C', str(home)]
            (home / 'unit').write_text(value + '\n')
            subprocess.run([*git, 'add', 'unit'], check=True)
            subprocess.run([*git, '-c', 'user.name=test', '-c', 'user.email=test@example.org',
                            'commit', '-qm', value], check=True)
            return subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip()

        def receipt(candidate, value, findings):
            data = reader.packet(home, *candidate, 'stock-reply:fixture')
            directory = reader.receipt_dir(home, candidate.repo, candidate.pr, candidate.head)
            directory.mkdir(parents=True)
            check = {'file': 'unit', 'line': '+' + value, 'scenario': 'read unit', 'observed': value}
            reply = {'state': 'complete', 'head': candidate.head, 'checks': [check],
                     'findings': findings, 'resolutions': []}
            record = {'team': 'codex,codex', 'model': 'claude-fable-5-2', 'request': reader.digest(data),
                      'source': data['source'], 'base': candidate.base, 'reply': reply}
            (directory / 'review.json').write_text(json.dumps(record))

        subprocess.run(['git', '-C', str(home), 'init', '-q'], check=True)
        first = self.target._replace(base=commit('zero'), head=commit('one'))
        self.assertEqual(policy.shadow(home, home, first, 'codex', []), 'needs-review')
        receipt(first, 'one', [])
        self.assertEqual(policy.shadow(home, home, first, 'codex', []), 'needs-review; if qualified: eligible')
        self.assertEqual(policy.shadow(home, home, first, 'claude', []), 'needs-review')
        second = first._replace(head=commit('two'))
        self.assertEqual(policy.shadow(home, home, second, 'codex', []), 'needs-review')
        receipt(second, 'two', [{'file': 'unit', 'severity': 'P1', 'concern': 'wrong total', 'probe': 'sum'}])
        third = first._replace(head=commit('three'))
        receipt(third, 'three', [])
        self.assertEqual(policy.shadow(home, home, third, 'codex', []), 'open-findings')
        tree = subprocess.check_output(['git', '-C', str(home), 'rev-parse', 'HEAD^{tree}'], text=True).strip()
        merged = subprocess.check_output(['git', '-C', str(home), '-c', 'user.name=test', '-c',
                                          'user.email=test@example.org', 'commit-tree', tree, '-p', first.head,
                                          '-p', third.head, '-m', 'integrate'], text=True).strip()
        self.assertEqual(policy.shadow(home, home, third._replace(head=merged), 'codex', []), 'open-findings')

    def test_pro_facts_can_hold_even_when_they_cannot_grant(self):
        binding = {'target': {'pr': 7, 'head_oid': self.target.head},
                   'repository': {'host': 'github.com', 'owner': 'acme', 'repo': 'widgets'},
                   'evidence': {'mode': 'full-pr', 'proof': {'base_oid': self.target.base}}}
        facts = {'input_binding': binding, 'canonical_identity': '1' * 64,
                 'verdict': 'SHIP', 'open_p0': 0, 'open_p1': 0}
        incumbent = {policy.INCUMBENT}
        self.check('eligible', policy.accepted_review(self.target, facts), qualified=incumbent)
        binding['target']['head_oid'] = self.old.head
        self.check('needs-review', policy.accepted_review(self.target, facts), qualified=incumbent)
        facts.update(verdict='FIX-FIRST', open_p1=1)
        self.check('open-findings', self.read, policy.accepted_review(self.target, facts))
        facts.update(verdict='NEEDS-DISCUSSION')
        self.check('product-choice', self.read, policy.accepted_review(self.target, facts))
        facts.update(open_p1=None)
        with self.assertRaises(policy.peer.Blocked):
            policy.accepted_review(self.target, facts)

    def test_clean_review_cannot_erase_a_blocker(self):
        self.check('open-findings', self.prior, self.read)
        self.check('product-choice', self.prior._replace(product_choice=True), self.read)
        self.check('open-findings', self.read._replace(blockers=1))
        self.check('open-findings', self.prior, self.read._replace(resolves={'0' * 64}))
        self.check('open-findings', self.prior, self.read._replace(resolves={self.prior.identity}), qualified=set())
        verified = self.read._replace(resolves={self.prior.identity})
        self.check('eligible', self.prior, verified)
        self.check('open-findings', self.prior, verified._replace(blockers=1))
        self.check('open-findings', self.prior, verified._replace(target=self.old))
        self.check('open-findings', self.prior, verified, self.read._replace(identity='f' * 64, blockers=1))
        self.check('product-choice', self.prior._replace(product_choice=True), verified)


if __name__ == '__main__':
    unittest.main()
