import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/plugin-upgrades.py'


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.pin('1.0.0')
        self.note('1.1.0', 'Never pinned: do not show this.')
        self.note('1.2.0', 'Move the old config.\x1b[31m\u202e')
        self.pin('1.2.0')
        self.note('1.3.0', 'Nothing to do: the next review picks it up automatically.')
        self.pin('1.3.0')
        self.note('1.4.0', 'Only in the development tree.')

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-C', str(self.repo), '-c', 'user.name=Test', '-c', 'user.email=test@example.org', *args],
            text=True,
        ).strip()

    def note(self, version, text):
        path = self.repo / f'plugins/demo/docs/release-notes/v{version}.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f'# Demo\n\n## Highlights\n\nNot upgrade guidance.\n\n## Upgrade\n\n{text}\n\n## Details\n\nNot an action.\n')
        return path

    def pin(self, version):
        self.pin_rows({'name': 'demo', 'metadata': {'version': version}})

    def pin_rows(self, *rows):
        path = self.repo / '.claude-plugin/marketplace.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({'plugins': rows}))
        self.git('add', '.')
        self.git('commit', '-qm', 'Pin marketplace cards')

    def run_cli(self, *args, repo=None):
        return subprocess.check_output([sys.executable, '-IB', str(SCRIPT), *args], cwd=repo or self.repo, text=True)

    def test_skipped_pinned_release_keeps_action_and_ignores_draft_and_dirty_notes(self):
        self.note('1.2.0', 'Dirty change: do not show this.')
        result = json.loads(self.run_cli('demo', '1.0.0', '1.3.0', '--json'))
        self.assertEqual(result['status'], 'upgrade')
        self.assertEqual([r['version'] for r in result['releases']], ['1.2.0', '1.3.0'])
        plain = self.run_cli('demo', '1.0.0', '1.3.0')
        self.assertIn('Move the old config.', plain)
        for unwanted in ('Never pinned', 'Dirty change', 'Not an action', '\x1b', '\u202e'):
            self.assertNotIn(unwanted, plain)

    def test_upgrade_comments_hide_headings_and_actions_but_not_fenced_examples(self):
        self.note('1.4.0', (
            'Move the config.<!-- Hidden inline action. -->\n'
            '<!--\n'
            '## Details\n'
            '```\n'
            'Hidden multiline action.\n'
            '-->\n'
            'Restart the service. <!-- Hidden again. -->Verify it.\n'
            '~~~html\n'
            '<!-- A literal fenced example.\n'
            '## Example heading\n'
            '~~~\n'
            'Check the logs.\n'
            '<!-- Keep this hidden to EOF.'
        ))
        self.pin('1.4.0')
        data = json.loads(self.run_cli('demo', '1.3.0', '1.4.0', '--json'))
        release, = data['releases']
        self.assertEqual(release['guidance'], (
            'Move the config.\n'
            'Restart the service. Verify it.\n'
            '~~~html\n'
            '<!-- A literal fenced example.\n'
            '## Example heading\n'
            '~~~\n'
            'Check the logs.'
        ))

    def test_alternate_html_comment_end_preserves_visible_migration(self):
        self.note('1.4.0', '<!-- Draft --!>Move the existing config.')
        self.pin('1.4.0')
        plain = self.run_cli('demo', '1.3.0', '1.4.0')
        self.assertIn('Move the existing config.', plain)
        self.assertNotIn('Draft', plain)

    def test_unreadable_intermediate_card_warns_and_keeps_readable_guidance(self):
        self.pin_rows({'name': 'demo', 'version': '1.4.0-rc.1'})
        self.note('1.4.0', 'Nothing to do.')
        self.pin('1.4.0')
        self.pin_rows({'name': 'demo', 'metadata': {}})
        note = self.note('1.5.0', 'Nothing to do.')
        note.write_text(note.read_text().replace('Not upgrade guidance.', '- First highlight.\n- Second highlight.'))
        self.pin('1.5.0')
        data = json.loads(self.run_cli('demo', '1.0.0', '1.5.0', '--json'))
        self.assertEqual(data['status'], 'incomplete')
        self.assertIn('unreadable version', data['warnings'][0])
        self.assertEqual([r['version'] for r in data['releases']], ['1.2.0', '1.3.0', '1.4.0', '1.5.0'])
        self.assertIn('Move the old config.', data['releases'][0]['guidance'])
        for lower, upper in (('1.3.0', '1.4.0'), ('1.4.0', '1.5.0')):
            with self.subTest(lower=lower, upper=upper):
                plain = self.run_cli('demo', lower, upper)
                self.assertIn('incomplete', plain)
                self.assertIn('unreadable version', plain)
                self.assertNotIn('No upgrade actions', plain)

        before = self.repo / 'before.json'
        after = self.repo / 'after.json'
        for path, version in ((before, '1.0.0'), (after, '1.5.0')):
            path.write_text(json.dumps([{'id': 'demo@hov', 'scope': 'user', 'version': version}]))
        compact = self.run_cli('--installed', str(before), str(after), 'demo@hov')
        self.assertIn('Installed demo@hov: 1.0.0 -> 1.5.0', compact)
        self.assertIn('Move the old config.', compact)
        self.assertIn('First highlight.', compact)
        self.assertNotIn('Second highlight.', compact)
        self.assertIn('unreadable version', compact)

    def test_unreadable_cards_outside_interval_or_for_other_plugins_do_not_warn(self):
        self.pin_rows({'name': 'demo'})
        self.note('1.5.0', 'Run the new config check.')
        self.pin('1.5.0')
        self.note('1.5.1', 'Nothing to do.')
        self.pin_rows({'name': 'demo', 'version': '1.5.1'}, {'name': 'other'})
        self.note('1.6.0', 'Nothing to do.')
        self.pin('1.6.0')
        self.pin_rows({'name': 'demo', 'version': '1.7.0-rc.1'})
        data = json.loads(self.run_cli('demo', '1.5.0', '1.6.0', '--json'))
        self.assertEqual(data['status'], 'upgrade')
        self.assertEqual(data['warnings'], [])
        self.assertEqual([r['version'] for r in data['releases']], ['1.5.1', '1.6.0'])

    def test_descriptive_upgrade_headings_keep_instructions(self):
        path = self.note('1.4.0', 'Move the existing config.')
        path.write_text(path.read_text().replace('## Upgrade', '## Upgrade instructions')
                        + '\n## Migrating from earlier versions\nRestart the service.\n')
        self.pin('1.4.0')
        plain = self.run_cli('demo', '1.3.0', '1.4.0')
        self.assertIn('Move the existing config.', plain)
        self.assertIn('Restart the service.', plain)
        self.assertNotIn('No upgrade actions', plain)

    def test_unrelated_malformed_card_cannot_suppress_a_readable_upgrade(self):
        self.note('1.4.0', 'Back up the old config.')
        self.pin_rows({'name': []}, {'name': 'demo', 'version': '1.4.0'})
        self.assertIn('Back up the old config.', self.run_cli('demo', '1.3.0', '1.4.0'))

    def test_noop_and_unpinned_target(self):
        self.assertEqual(json.loads(self.run_cli('demo', '1.0.0', '1.0.0', '--json'))['status'], 'unchanged')
        result = json.loads(self.run_cli('demo', '1.2.0', '1.4.0', '--json'))
        self.assertEqual(result['status'], 'incomplete')
        self.assertNotIn('Only in the development tree', json.dumps(result))

    def test_shallow_history_does_not_turn_missing_guidance_into_no_action(self):
        shallow = Path(self.temp.name) / 'shallow'
        self.git('clone', '-q', '--depth=1', self.repo.as_uri(), str(shallow))
        result = json.loads(self.run_cli('demo', '1.0.0', '1.3.0', '--json', repo=shallow))
        self.assertEqual(result['status'], 'incomplete')
        self.assertTrue(result['warnings'])
        self.assertEqual([r['version'] for r in result['releases']], ['1.3.0'])

    def test_external_source_cannot_claim_same_named_local_notes(self):
        manifest = self.repo / '.claude-plugin/marketplace.json'
        manifest.write_text(json.dumps({'plugins': [{'name': 'demo', 'metadata': {'version': '1.4.0'},
            'source': {'source': 'url', 'url': 'https://github.com/elsewhere/demo.git'}}]}))
        self.git('add', '.')
        self.git('commit', '-qm', 'External card')
        out = self.run_cli('demo', '1.3.0', '1.4.0')
        self.assertIn('incomplete', out)
        self.assertNotIn('Only in the development tree', out)

    def test_repin_after_rollback_does_not_claim_complete_guidance(self):
        self.pin('1.0.0')
        self.pin('1.3.0')
        out = self.run_cli('demo', '1.0.0', '1.3.0')
        self.assertIn('incomplete', out)
        self.assertNotIn('No upgrade actions', out)

    def test_highlights_and_migrations_come_from_the_pinned_source(self):
        path = self.note('1.4.0', 'Run the migration.')
        path.write_text(path.read_text().replace('Not upgrade guidance.', '- First change.\n- Another change.'))
        self.git('add', '.')
        self.git('commit', '-qm', 'Release source')
        sha = self.git('rev-parse', 'HEAD')
        self.note('1.4.0', 'Edited after release, not in the pin.')
        manifest = self.repo / '.claude-plugin/marketplace.json'
        manifest.write_text(json.dumps({'plugins': [{'name': 'demo', 'metadata': {'version': '1.4.0'},
            'source': {'source': 'git-subdir', 'path': 'plugins/demo', 'sha': sha,
                       'url': 'https://github.com/StartupBros-com/hov-stack.git'}}]}))
        self.git('commit', '-qam', 'Pin release source')
        data = json.loads(self.run_cli('demo', '1.3.0', '1.4.0', '--json'))
        release, = data['releases']
        self.assertEqual(release['notes_commit'], sha)
        self.assertEqual(release['highlights'], ['First change.', 'Another change.'])
        self.assertEqual(release['guidance'], 'Run the migration.')
        manifest.write_text(manifest.read_text().replace(sha, 'f' * 40))
        self.git('commit', '-qam', 'Unresolvable source')
        missing = self.run_cli('demo', '1.3.0', '1.4.0')
        self.assertIn('incomplete', missing)
        self.assertNotIn('Edited after release', missing)

    def test_real_pinned_pro_gate_migration(self):
        if subprocess.check_output(['git', 'rev-parse', '--is-shallow-repository'], cwd=ROOT, text=True).strip() == 'true':
            self.skipTest('needs historical marketplace commits')
        out = self.run_cli('pro-gate', '0.67.0', '0.69.1', repo=ROOT)
        self.assertIn('If you reviewed with ChatGPT', out)
        self.assertIn('0.68.0', out)
        self.assertNotIn('## Details', out)


if __name__ == '__main__':
    unittest.main()
