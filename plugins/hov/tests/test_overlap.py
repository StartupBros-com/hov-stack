"""Public overlap CLI and hook, using real Git and a fixture-only session listing."""
import json
import os
import runpy
import shutil
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from test_hov import HOV, SID_A, SID_B, HovFixture


class Overlap(HovFixture):
    def setUp(self):
        super().setUp()
        root = Path(self.tmp.name)
        self.env.update(HOME=str(root), GIT_CONFIG_NOSYSTEM='1', CLAUDE_CODE_SESSION_ID=SID_A)
        self.main, self.peer = root / 'main', root / 'peer'
        self.main.mkdir()
        self.git(self.main, 'init', '-qb', 'main')
        self.name = ':(glob)*[ab]\nfile'
        (self.main / self.name).write_text('base')
        self.commit(self.main)
        self.git(self.main, 'worktree', 'add', '-qb', 'feature', str(self.peer))
        self.rows = [{'sessionId': sid, 'cwd': str(cwd), 'status': 'busy', 'name': name}
                     for sid, cwd, name in [(SID_A, self.main, 'alpha'), (SID_B, self.peer, 'beta')]]
        self.listing()

    def listing(self):
        (Path(self.tmp.name) / 'agents.json').write_text(json.dumps(self.rows))

    def git(self, cwd, *args):
        return subprocess.check_output(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args],
                                       cwd=cwd, env=self.env)

    def commit(self, cwd):
        self.git(cwd, 'add', '-A')
        self.git(cwd, 'commit', '-qm', 'change')

    def inspect(self, path=None):
        res = subprocess.run([sys.executable, '-I', str(HOV), 'overlap', '--json', '--', path or self.name],
                             cwd=self.main, env=self.env, capture_output=True, text=True, timeout=5, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def evidence(self, *expected, path=None):
        result = self.inspect(path)
        self.assertTrue(result['complete'], result)
        self.assertEqual(result['path'], path or self.name)
        self.assertTrue(result['observed_at'])
        self.assertEqual([m['session_id'] for m in result['matches']], [SID_B] if expected else [])
        if expected:
            m, = result['matches']
            self.assertEqual((m['address'], m['branch'], os.path.realpath(m['worktree'])),
                             (SID_B[:8], 'feature', str(self.peer.resolve())))
            self.assertCountEqual([(e['source'], e['status']) for e in m['evidence']], expected)

    def test_index_worktree_and_untracked_evidence_stay_separate(self):
        p = self.peer / self.name
        p.write_text('staged')
        self.git(self.peer, 'add', '-A')
        p.write_text('base')
        self.evidence(('staged', 'M'), ('unstaged', 'M'))
        p.rename(self.peer / 'new')
        self.evidence(('staged', 'M'), ('unstaged', 'D'))
        self.evidence(('untracked', 'A'), path='new')
        self.git(self.peer, 'add', '-A')
        self.evidence(('staged', 'D'))
        self.evidence(('staged', 'A'), path='new')
        (self.peer / '.gitignore').write_text('ignored\n')
        (self.peer / 'ignored').touch()
        self.evidence(path='ignored')

    def read_hook(self, env=None, **extra):
        payload = {'tool_name': 'Read', 'tool_input': {'file_path': str(self.main / self.name)}, 'session_id': SID_A,
                       'cwd': str(self.main), 'permission_mode': 'default', 'hook_event_name': 'PostToolUse'}
        payload.update(extra)
        res = self.hook_raw('PostToolUse', payload, env_extra=env)
        return res['hookSpecificOutput']['additionalContext'] if res else ''

    def test_main_read_only_and_compatible_changes_need_no_message(self):
        self.assertEqual(self.read_hook(), '')
        (self.peer / self.name).write_text('changed')
        for env, payload in [({}, {'agent_id': 'sub'}), ({'HOV_HOOKS': '0'}, {}),
                             ({'HOV_REACH_NOTES': '0'}, {}), ({}, {'tool_name': 'Edit'}),
                             ({}, {'tool_input': {}})]:
            self.assertEqual(self.read_hook(env, **payload), '')
        text = self.read_hook()
        self.assertIn(SID_B[:8], text)
        self.assertIn('unstaged M', text)
        self.assertIn('compatible edits need no message', text)
        self.assertNotIn(self.name, text)  # literal newline must be escaped
        self.assertNotIn('beta', text)

    def test_probe_does_not_run_repo_programs_or_refresh_the_index(self):
        root = Path(self.tmp.name)
        marker = root / 'ran'
        program = root / 'helper'
        program.write_text(f'#!/bin/sh\ntouch {marker}\nexit 1\n')
        program.chmod(0o755)
        p = self.peer / 'simple'
        p.write_text('base')
        self.commit(self.peer)
        index = Path(os.fsdecode(self.git(self.peer, 'rev-parse', '--path-format=absolute', '--git-path', 'index')).strip())
        snapshot = index.read_bytes(), index.stat().st_mtime_ns
        for key in ['core.fsmonitor', 'diff.external', 'diff.foo.textconv', 'filter.foo.clean']:
            self.git(self.peer, 'config', key, str(program))
        p.write_text('unstaged')
        attrs = self.peer / '.gitattributes'
        attrs.write_text('simple diff=foo\n')
        self.evidence(('committed', 'A'), ('unstaged', 'M'), path='simple')
        attrs.write_text('simple filter=foo diff=foo\n')
        res = self.inspect('simple')
        self.assertFalse(res['complete'])
        self.assertEqual(res['matches'][0]['evidence'], [{'source': 'committed', 'status': 'A'}])
        self.assertFalse(marker.exists())
        self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), snapshot)

    def test_location_is_current_transcript_not_launch_repo_or_name(self):
        root = Path(self.tmp.name)
        (self.peer / self.name).write_text('changed')
        projects = root / 'claude' / 'projects' / 'repo'
        projects.mkdir(parents=True)
        t = projects / f'{SID_B}.jsonl'
        t.write_text(json.dumps({'cwd': str(self.peer)}) + '\n')
        self.rows[1]['cwd'] = str(self.main)
        clone = root / 'else' / 'main'
        clone.parent.mkdir()
        self.git(self.main, 'clone', '-q', str(self.main), str(clone))
        (clone / self.name).write_text('changed too')
        self.rows.extend([{'sessionId': 'cccccccc-1111-2222-3333-444444444444', 'state': 'done', 'cwd': str(self.peer)},
                          {'sessionId': 'dddddddd-1111-2222-3333-444444444444', 'status': 'busy', 'cwd': str(clone)}])
        self.rows[0]['cwd'] = str(self.peer)  # same session, but listing's cwd disagrees with CLI cwd
        self.listing()
        self.evidence(('unstaged', 'M'))
        self.rows[1]['cwd'] = str(self.peer)
        self.listing()
        t.write_text(json.dumps({'cwd': str(root / 'gone')}) + '\n')
        result = self.inspect()
        self.assertFalse(result['complete'])
        self.assertEqual(result['matches'], [])

    def test_disabled_discovery_is_unknown_and_duplicate_rows_are_one_match(self):
        self.env['HOV_AGENTS_CMD'] = ''
        self.assertFalse(self.inspect()['complete'])
        self.env['HOV_AGENTS_CMD'] = f"{shutil.which('cat')} {Path(self.tmp.name) / 'agents.json'}"
        (self.peer / self.name).write_text('changed')
        self.rows.append(dict(self.rows[1]))
        self.listing()
        self.evidence(('unstaged', 'M'))

    def test_outside_admin_and_symlink_targets_are_not_clean_misses(self):
        (self.main / 'link').symlink_to(self.main / self.name)
        for path in ('../main/' + self.name, '.git/config', 'link', str(self.peer / self.name)):
            with self.subTest(path=path):
                self.assertFalse(self.inspect(path)['complete'])

    def test_git_timeout_and_failed_location_are_not_clean_misses(self):
        root = Path(self.tmp.name)
        shim = root / 'git'
        real = shutil.which('git')
        self.assertIsNotNone(real)
        shim.write_text(f'#!/bin/sh\ncase "$*" in *"{self.peer}"*--abbrev-ref*) exit 1;; esac\nexec "{real}" "$@"\n')
        shim.chmod(0o755)
        self.env['PATH'] = str(root) + os.pathsep + self.env['PATH']
        self.assertFalse(self.inspect()['complete'])
        marker = root / 'hung'
        shim.write_text(f'#!/bin/sh\ncase "$*" in *merge-base*) touch "{marker}"; exec sleep 12;; esac\nexec "{real}" "$@"\n')
        start = time.monotonic()
        self.assertFalse(self.inspect()['complete'])
        self.assertLess(time.monotonic() - start, 3.5)
        self.assertTrue(marker.exists())

    def test_listing_timeout_leaves_mail_for_the_main_thread(self):
        self.hook('SessionStart', SID_A)
        self.hov('send', '--as', 'beta', '--to', 'alpha', 'mail body')
        hung = {'HOV_AGENTS_CMD': 'sleep 12'}
        self.assertEqual(self.read_hook(hung, agent_id='sub'), '')
        start = time.monotonic()
        text = self.read_hook(hung)
        self.assertLess(time.monotonic() - start, 4.8)
        self.assertIn('incomplete', text)
        self.assertIn('mail body', text)
        self.assertNotIn('mail body', self.read_hook())

    def test_a_worker_that_does_not_reap_cannot_exhaust_the_mail_budget(self):
        module = runpy.run_path(str(HOV))
        calls = []

        class Unreaped:
            pid = 123

            def __enter__(self):
                return self

            def __exit__(self, *args):
                raise AssertionError('Popen context exit waits without a deadline')

            def communicate(self, data=None, timeout=None):
                assert timeout is not None, 'worker reap must have a deadline'
                calls.append(timeout)
                raise subprocess.TimeoutExpired('worker', timeout)

        with patch.object(subprocess, 'Popen', return_value=Unreaped()), patch.object(os, 'killpg'):
            result = module['bounded_overlap'](str(self.main), SID_A, self.name)
        self.assertFalse(result['complete'])
        self.assertEqual(calls, [module['NOTE_LIST_S'], module['LISTING_MIN_S']])

    def test_branch_evidence_starts_at_merge_base(self):
        (self.main / self.name).write_text('caller only')
        self.commit(self.main)
        self.evidence()
        (self.peer / self.name).write_text('peer only')
        self.commit(self.peer)
        self.evidence(('committed', 'M'))
        self.assertFalse(self.state.exists())
