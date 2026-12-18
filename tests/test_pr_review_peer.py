"""Exercise real git patch selection and the one-shot peer with a local transport fixture."""
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('peer', ROOT / 'scripts/lib/pr_review_peer.py')
peer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(peer)


class PeerTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], text=True).strip()

    def commit(self, line, message):
        (self.repo / 'total.py').write_text(line + '\n')
        self.git('add', 'total.py')
        self.git('-c', 'user.name=test', '-c', 'user.email=test@example.org', 'commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.repo = self.home / 'checkout'
        self.repo.mkdir()
        self.git('init', '-q')
        self.base = self.commit('total = 0', 'base')
        self.head = self.commit('total = price', 'calculate total')
        self.packet = peer.packet(self.repo, 'acme/widgets', 7, self.base, self.head, 'stock-reply:marker')
        self.reply = {'head': self.head, 'state': 'complete', 'checks': [{'file': 'total.py', 'line': '+total = price',
                          'scenario': 'Set the price to five and compare the total.', 'observed': 'The total has the value five.'}],
                          'findings': [], 'resolutions': []}

    def review(self, launch=True):
        return peer.review(self.home, self.packet, 'codex,codex', launch)

    def test_bound_once_and_rechecked(self):
        with patch.object(peer, 'ask', return_value=self.reply) as ask:
            self.review()
            self.review(False)
            self.review()
            self.assertEqual(ask.call_count, 1)
            for key in ('base', 'source', 'diff'):
                with patch.dict(self.packet, {key: 'changed'}), self.assertRaises(peer.Blocked):
                    self.review(False)
            self.assertEqual(ask.call_count, 1)

    def test_receipt_cannot_switch_to_author_model_on_resume(self):
        with patch.object(peer, 'ask', return_value=self.reply) as ask:
            self.review()
            receipt = peer.receipt_dir(self.home, 'acme/widgets', 7, self.head) / 'review.json'
            record = json.loads(receipt.read_text())
            record['model'] = 'claude-bccf-route-codex-primary'
            receipt.write_text(json.dumps(record))
            with self.assertRaisesRegex(peer.Blocked, 'route changed'):
                self.review(False)
            ask.assert_called_once()

    def test_no_reuse_of_author_or_reader_family(self):
        with patch.object(Path, 'home', return_value=self.home):
            for team in ('claude,codex', 'codex,claude'):
                with self.assertRaisesRegex(peer.Blocked, 'independent family'):
                    peer.choose(team)
            catalog = self.home / '.claude/cache/gateway-models.json'
            catalog.parent.mkdir(parents=True)
            models = [{'id': 'claude-bccf-route-' + name + '-pool'} for name in ('codex', 'grok')]
            catalog.write_text(json.dumps({'models': models}))
            # Grok returned no checks on either historical revision. Its presence in the
            # catalog does not qualify it, nor may the already involved Codex take over.
            with self.assertRaisesRegex(peer.Blocked, 'no independent family'):
                peer.choose('claude,codex')
            self.assertEqual(peer.choose('gemini,claude'), models[0]['id'])
            self.assertEqual(peer.choose('gemini,codex'), 'claude-fable-5-2')

    def test_failed_transport_spends_only_attempt(self):
        with patch.object(peer, 'ask', side_effect=peer.Blocked('no answer')) as ask:
            for _ in range(2):
                with self.assertRaises(peer.Blocked):
                    self.review()
            self.assertEqual(ask.call_count, 1)

    def test_incomplete_and_unanchored_answers_block(self):
        for change in [{'state': 'product-choice'}, {'state': 'incomplete'}, {'head': self.base},
                       {'checks': []}, {'checks': [dict(self.reply['checks'][0], line='+not in diff')]},
                       {'findings': None}, {'findings': [{'severity': 'P1'}]}, {'extra': 'SHIP'}]:
            with self.subTest(change=change), self.assertRaises(peer.Blocked):
                peer.validate(self.packet, dict(self.reply, **change))

    def test_fix_requires_differential_evidence_and_resolution(self):
        later = self.commit('total = price * count', 'fix quantity')
        with self.assertRaisesRegex(peer.Blocked, 'Review-test'):
            peer.packet(self.repo, 'acme/widgets', 7, self.base, later, 'fix', self.head, 'P1 missing quantity', 1)
        fixed = self.commit('total = count * price', 'Review-test: test_quantity | before: 3 != 6 | after: 6 == 6')
        self.packet = peer.packet(self.repo, 'acme/widgets', 7, self.base, fixed, 'fix', self.head, 'P1 missing quantity', 1)
        self.assertIn('-total = price\n', self.packet['fix_diff'])
        self.reply['head'] = fixed
        self.reply['checks'][0]['line'] = '+total = count * price'
        with self.assertRaises(peer.Blocked):
            peer.validate(self.packet, self.reply)
        self.reply['resolutions'] = [{'index': 1, 'proof': 'Two units at price three now produce six, rather than three.'}]
        peer.validate(self.packet, self.reply)

    def test_base_update_cannot_supply_another_prs_evidence(self):
        self.git('switch', '-q', '-c', 'upstream', self.base)
        (self.repo / 'notes').write_text('another change\n')
        self.git('add', 'notes')
        identity = ('-c', 'user.name=test', '-c', 'user.email=test@example.org')
        self.git(*identity, 'commit', '-qm', 'Review-test: another case | before: failed | after: passed')
        base = self.git('rev-parse', 'HEAD')
        self.git('switch', '-q', '-')
        self.commit('total = price + 0', 'unrelated edit')
        self.git(*identity, 'merge', '--no-edit', base)
        with self.assertRaisesRegex(peer.Blocked, 'Review-test'):
            peer.packet(self.repo, 'acme/widgets', 7, base, self.git('rev-parse', 'HEAD'),
                        'fix', self.head, 'P1 missing quantity', 1)

    def test_open_findings_survive_resume(self):
        self.reply['findings'] = [{'file': 'total.py', 'severity': 'P1', 'concern': 'Quantity is ignored in the total.',
                                      'probe': 'Buy two widgets and compare the charged price.'}]
        with patch.object(peer, 'ask', return_value=self.reply) as ask:
            for launch in (True, False):
                with self.assertRaisesRegex(peer.Blocked, 'open'):
                    self.review(launch)
            self.assertEqual(ask.call_count, 1)

    def test_peer_fix_must_bind_original_team_and_marker(self):
        self.reply['findings'] = [{'file': 'total.py', 'severity': 'P1', 'concern': 'Quantity ignored',
                                   'probe': 'Buy two widgets'}]
        with patch.object(peer, 'ask', return_value=self.reply), self.assertRaisesRegex(peer.Blocked, 'open'):
            self.review()
        fixed = self.commit('total = count * price', 'Review-test: two units | before: 3 | after: 6')
        args = (self.home, self.repo, 'acme/widgets', 7, self.base, fixed)
        with self.assertRaises(peer.Blocked):
            peer.prior_peer(*args, 'another', 'codex,codex')
        with self.assertRaises(peer.Blocked):
            peer.prior_peer(*args, 'marker', 'gemini,codex')
        data = peer.prior_peer(*args, 'marker', 'codex,codex')
        self.assertEqual(data['reviewed'], self.head)
        self.assertEqual(data['blockers'], 1)
        self.assertEqual(json.loads(data['original']), self.reply['findings'])

    def test_fix_reviewer_blockers_carry_forward_for_both_sources(self):
        for pro in (False, True):
            with self.subTest(pro=pro):
                slug = 'acme/pro' if pro else 'acme/fallback'
                args = (self.home, self.repo, slug, 7, self.base)
                first = {'file': 'total.py', 'severity': 'P1', 'concern': 'quantity', 'probe': 'buy two'}
                second = dict(first, concern='rounding')
                team = 'codex,codex'
                root = ('pro-fix:identity', self.head, 'P1 quantity', 1) if pro else None
                if not pro:
                    data = peer.packet(self.repo, slug, 7, self.base, self.head, 'stock-reply:marker')
                    with patch.object(peer, 'ask', return_value=dict(self.reply, findings=[first])), self.assertRaises(peer.Blocked):
                        peer.review(self.home, data, team, True)
                fixed = self.commit('total = count * price', 'Review-test: quantity | before: 3 | after: 6')
                data = peer.prior_peer(*args, fixed, 'marker', team, root)
                reviewed = dict(self.reply, head=fixed, findings=[second], resolutions=[{'index': 1, 'proof': 'count included'}],
                                checks=[dict(self.reply['checks'][0], line='+total = count * price')])
                with patch.object(peer, 'ask', return_value=reviewed), self.assertRaisesRegex(peer.Blocked, 'open'):
                    peer.review(self.home, data, team, True)
                bad = self.commit('total = round(count * price)', 'missing evidence')
                with self.assertRaisesRegex(peer.Blocked, 'Review-test'):
                    peer.prior_peer(*args, bad, 'marker', team, root)
                final = self.commit('total = round(count * price, 2)', 'Review-test: rounding | before: 1 | after: 1.45')
                data = peer.prior_peer(*args, final, 'marker', team, root)
                self.assertEqual(data['reviewed'], fixed)
                self.assertEqual(json.loads(data['original']), [second])
                self.assertEqual(len(data['tests']), 1)

    def test_subdirectory_and_empty_package_file_are_covered(self):
        subdir = self.repo / 'frontend'
        subdir.mkdir()
        (subdir / '__init__.py').touch()
        self.git('add', 'frontend')
        head = self.commit('total = price * count', 'package')
        self.git('config', 'diff.relative', 'true')
        data = peer.packet(subdir, 'acme/widgets', 7, self.base, head, 'marker')
        self.assertEqual(set(data['files']), {'frontend/__init__.py', 'total.py'})
        check = self.reply['checks'][0]
        checks = [dict(check, line='+total = price * count'), dict(check, file='frontend/__init__.py', line='new file mode 100644')]
        peer.validate(data, dict(self.reply, head=head, checks=checks))
        with self.assertRaises(peer.Blocked):
            peer.validate(data, dict(self.reply, head=head, checks=checks[1:]))

    def test_missing_receipt_never_dispatches_during_recheck(self):
        with patch.object(peer, 'ask') as ask, self.assertRaises(peer.Blocked):
            self.review(False)
        ask.assert_not_called()

    def test_reject_duplicate_json_keys(self):
        with self.assertRaises(ValueError):
            peer.decode('{"findings":["P1"],"findings":[]}')

    def test_transport_must_finish(self):
        envelope = {'type': 'result', 'subtype': 'success', 'is_error': False, 'stop_reason': 'end_turn',
                    'modelUsage': {'claude-fable-5-2': {}}, 'result': json.dumps(self.reply)}
        self.assertEqual(peer.answer(json.dumps(envelope), 'claude-fable-5-2'), self.reply)
        structured = dict(envelope, stop_reason='tool_use', structured_output=self.reply)
        self.assertEqual(peer.answer(json.dumps(structured), 'claude-fable-5-2'), self.reply)
        for change in [{'structured_output': {}}, {'structured_output': None}, {'result': 'P1 not in object'}]:
            with self.assertRaises(peer.Blocked):
                peer.answer(json.dumps(dict(structured, **change)), 'claude-fable-5-2')
        with self.assertRaisesRegex(peer.Blocked, 'transport envelope'):
            peer.answer('not JSON', 'claude-fable-5-2')
        for body in ['P1\n' + envelope['result'], envelope['result'] + '{}', '{"findings":["P1"],"findings":[]}']:
            with self.assertRaisesRegex(peer.Blocked, 'malformed review'):
                peer.answer(json.dumps(dict(envelope, result=body)), 'claude-fable-5-2')
        for change in [{'is_error': True}, {'stop_reason': 'max_tokens'}, {'result': 'no review'},
                       {'modelUsage': {'claude-fable-5-2': {}, 'claude-opus-5-5': {}}},
                       {'modelUsage': {'unexpected': {}}}, {'subtype': 'error'}]:
            with self.subTest(change=change), self.assertRaises((peer.Blocked, ValueError)):
                peer.answer(json.dumps(dict(envelope, **change)), 'claude-fable-5-2')


if __name__ == '__main__':
    unittest.main()
