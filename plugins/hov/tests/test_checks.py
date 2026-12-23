"""What checks.py reads out of an ordinary Bash call, and what it sends."""
import json
import os
import runpy
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = runpy.run_path(str(ROOT / 'scripts' / 'checks.py'))
SECRET = 'private-output-never-sent'
FAILED = f'FAILED tests/test_a.py::test_one - {SECRET}\n1 failed, 2 passed in 0.31s'
PASSED = '...                                    [100%]\n3 passed in 0.31s'


class Reading(unittest.TestCase):
    def reads(self, command, output, want, status=0):
        with self.subTest(command=command, output=output, status=status):
            self.assertEqual(CHECKS['read'](command, output, status), want)

    def test_a_pipe_does_not_hide_a_failed_run(self):
        self.reads('pytest -q | tail -3', FAILED, {'pytest': 'failed'})
        self.reads('cd app && uv run pytest -q 2>&1 | tail -3', FAILED, {'pytest': 'failed'})
        self.reads('pytest -q | tail -3', PASSED, {'pytest': 'passed'})
        self.reads('python3 -m unittest 2>&1 | tail -4', 'Ran 3 tests in 0.1s\n\nFAILED (failures=1)', {'unittest': 'failed'})
        self.reads('node --test a.test.mjs | grep ^ℹ', 'ℹ pass 2\nℹ fail 1', {'node-test': 'failed'})
        self.reads('bash tests/deploy.test.sh | tail -1', 'deploy: 4 passed, 1 failed', {'test-file': 'failed'})

    def test_output_cut_before_the_summary_is_not_a_pass(self):
        self.reads('pytest -q | head -1', '..F                                    [100%]', {'pytest': 'unclear'})
        self.reads('pytest -q > run.log 2>&1; wc -l run.log', '12 run.log', {'pytest': 'unclear'})
        self.reads('shellcheck a.sh > found.txt; wc -c found.txt', '0 found.txt', {'shellcheck': 'unclear'})

    def test_a_report_with_lines_cut_off_is_read_by_what_is_left(self):
        self.reads('npx eslint . | head -5', '\n/a/b.js\n  1:7  error  x is never used  no-unused-vars', {'eslint': 'failed'})
        self.reads('tsc --noEmit --pretty | tail -4', 'Errors  Files\n     2  src/a.ts:3', {'tsc': 'failed'})
        self.reads('actionlint | tail -3', '  |\n9 |     runs-on: ubuntu\n  |              ^~~~~~', {'actionlint': 'unclear'})
        self.reads('npx eslint . | tail -1', '', {'eslint': 'unclear'})
        self.reads('go test ./... | tail -3', 'ok  \ta/b\t0.1s', {'go-test': 'passed'})
        self.reads('go test ./... | head -2', 'ok  \ta/b\t0.1s\nok  \ta/c\t0.1s', {'go-test': 'unclear'})
        self.reads('go test ./... | grep ok', 'ok  \ta/b\t0.1s', {'go-test': 'unclear'})
        self.reads('cargo test | grep "test result"', 'test result: ok. 3 passed; 0 failed', {'cargo-test': 'passed'})

    def test_a_passing_line_does_not_hide_a_later_failure(self):
        self.reads('pytest -q --cov | tail -3', 'FAIL Required test coverage of 90% not reached.\n3 passed in 0.31s', {'pytest': 'failed'})
        self.reads('vitest run | tail -6', '      Tests  3 passed (3)\n     Errors  1 error', {'vitest': 'failed'})
        self.reads('node --test | tail -3', '# fail 0\n# cancelled 1', {'node-test': 'failed'})
        self.reads('make check | tail', 'All checks passed!\nmake: *** [Makefile:3: check] Error 1', {'check': 'failed'})
        self.reads('npm run lint | tail', 'All checks passed!\nFound 1 error in 1 file (checked 2 source files)', {'lint': 'failed'})
        # Two scripts, and the line does not say which one stopped.
        self.reads('pnpm lint | tail; pnpm test | tail', 'All checks passed!\n ELIFECYCLE  Command failed with exit code 1.',
                   {'lint': 'unclear', 'test': 'unclear'})
        self.reads('make lint | tail; make typecheck | tail', 'All checks passed!\na.ts(1,2): error TS2322: no',
                   {'lint': 'passed', 'typecheck': 'failed'})

    def test_a_status_that_is_turned_round_or_not_there_yet_is_not_read(self):
        self.reads('! pytest -q', '....', {'pytest': 'unclear'})
        self.reads('! pytest -q', '3 passed in 0.1s', {'pytest': 'passed'}, status=1)
        self.reads('npx tsc --noEmit & echo "rc=$?"', 'rc=0', {'tsc': 'unclear'})

    def test_colour_does_not_hide_the_summary(self):
        self.reads('pytest -q | tail -1', '\x1b[31m\x1b[1m1 failed\x1b[0m, \x1b[32m2 passed\x1b[0m\x1b[31m in 0.31s\x1b[0m', {'pytest': 'failed'})

    def test_naming_a_runner_is_not_running_it(self):
        for command in ('grep pytest notes.md', 'echo "2 failed"', 'command -v shellcheck', 'pytest --version', 'cat tests/test_a.py',
                        "git commit -m 'run pytest -q'", 'cat > n.md <<EOF\npytest -q\nEOF', 'bash -n tests/a.test.sh', 'ruff format .'):
            self.reads(command, '2 failed', {})

    def test_its_own_status_wins_where_the_command_shows_it(self):
        self.reads('pytest -q', FAILED, {'pytest': 'failed'}, status=1)
        self.reads('pytest -q', '2 failed earlier, says a log line', {'pytest': 'passed'})
        self.reads('pytest -q > run.log 2>&1; echo "rc=$?"', 'rc=1', {'pytest': 'failed'})
        self.reads('pytest -q | tail -1; echo "rc=${PIPESTATUS[0]}"', 'x\nrc=0', {'pytest': 'passed'})
        self.reads('pytest -q | tail -1; echo "rc=$?"', 'x\nrc=0', {'pytest': 'unclear'})  # that is tail's status
        self.reads('set -o pipefail; pytest -q | tail -1', 'x', {'pytest': 'failed'}, status=1)
        self.reads('ruff check -q . && echo clean', 'clean', {'ruff': 'passed'})
        self.reads('mypy . >/dev/null && echo clean || echo broken', 'broken', {'mypy': 'failed'})

    def test_a_run_that_never_finished_did_not_fail(self):
        self.reads('timeout 5 pytest -q', '....', {'pytest': 'unclear'}, status=124)
        self.reads('pytest -q', 'pytest: command not found', {'pytest': 'unclear'}, status=127)
        # The step before it failed, so the chain's status is not this check's.
        self.reads('ruff check . && mypy .', 'Found 2 errors.', {'ruff': 'failed'}, status=1)
        self.reads('cp a b && mypy .', "cp: cannot stat 'a'", {'mypy': 'unclear'}, status=1)

    def test_a_success_that_claude_code_or_the_shell_made_up_is_not_trusted(self):
        # A last command such as grep that exits 1 is reported as a success, so status 0 says nothing here.
        self.reads('set -o pipefail; node --test a.mjs | rg "^ℹ (pass|fail)"', 'ℹ pass 2\nℹ fail 1', {'node-test': 'failed'})
        self.reads('pytest -q > run.log 2>&1 && grep -c passed run.log', '0', {'pytest': 'unclear'})
        # `set -e` has no effect in the shell Claude Code runs commands in.
        self.reads('set -e; ruff check .; git status --short', 'Found 2 errors.\n M a.py', {'ruff': 'failed'})
        self.reads('set -e; pytest -q > run.log; git status --short', ' M a.py', {'pytest': 'unclear'})

    def test_a_loop_failed_when_any_round_did(self):
        loop = 'for t in a b; do bash tests/$t.test.sh >/dev/null 2>&1; echo "$t rc=$?"; done'
        self.reads(loop, 'a rc=1\nb rc=0', {'test-file': 'failed'})
        self.reads(loop, 'a rc=0\nb rc=0', {'test-file': 'passed'})

    def test_a_check_behind_a_failed_one_never_ran(self):
        self.reads('ruff check . && pytest -q | tail -3', 'Found 2 errors.', {'ruff': 'failed'})
        self.reads('uvx mypy@9 .', 'No solution found when resolving tool dependencies:', {'mypy': 'unclear'}, status=1)
        self.reads('ruff check -q . && pytest -q | tail -1', '3 passed in 0.1s', {'ruff': 'passed', 'pytest': 'passed'})

    def test_several_checks_in_one_command_keep_their_own_results(self):
        self.reads('ruff check . | tail -1; mypy . | tail -1; pytest -q | tail -2',
                   'All checks passed!\nFound 2 errors in 1 file (checked 3 source files)\n' + PASSED,
                   {'ruff': 'passed', 'mypy': 'failed', 'pytest': 'passed'})
        self.reads('pytest -q a | tail -1; pytest -q b | tail -1', '3 passed in 0.1s\n1 failed, 2 passed in 0.1s', {'pytest': 'failed'})
        self.reads('pytest -q a | tail -1; pytest -q b | tail -1', '3 passed in 0.1s', {'pytest': 'unclear'})
        # ruff and ty print the same line; one of them was silent.
        self.reads('ruff check -q .; ty check | tail -1', 'All checks passed!', {'ruff': 'unclear', 'ty': 'unclear'})

    def test_a_linter_that_prints_nothing_passed(self):
        self.reads('shellcheck a.sh | head -20; git status --short', ' M a.sh', {'shellcheck': 'passed'})
        self.reads('cd app && npx tsc --noEmit; git status --short', ' M a.ts', {'tsc': 'passed'})
        self.reads('shellcheck a.sh | tail -3', '   ^-- SC2086 (info): x', {'shellcheck': 'failed'})

    def test_a_linter_that_may_not_have_run_did_not_pass(self):
        self.reads('test -f tsconfig.json && npx tsc --noEmit; git status --short', ' M a.ts', {'tsc': 'unclear'})
        self.reads('git diff --quiet || npx eslint .', '', {'eslint': 'unclear'})
        self.reads('if [ -f tsconfig.json ]; then npx tsc --noEmit; else echo skipped; fi', 'skipped', {'tsc': 'unclear'})
        self.reads('npx tsc --noEmit & sleep 1; echo started', 'started', {'tsc': 'unclear'})
        self.reads('shellcheck a.sh; true', 'shellcheck: command not found', {'shellcheck': 'unclear'})
        self.reads('shellcheck -s nope a.sh; true', 'Unknown shell: nope', {'shellcheck': 'unclear'})
        self.reads('npx eslint src; echo done', 'Oops! Something went wrong! :(\ndone', {'eslint': 'unclear'})

    def test_project_scripts_keep_only_a_fixed_label(self):
        self.reads(f'pnpm test:{SECRET} | tail -5', ' Tests  1 failed | 4 passed (5)', {'test': 'failed'})
        self.reads('make lint', 'ok', {'lint': 'passed'})
        self.reads('make typecheck | tail -1; make lint | tail -1', 'a.ts(1,2): error TS2322: no\nAll checks passed!',
                   {'typecheck': 'failed', 'lint': 'passed'})

    def test_odd_commands_do_not_raise(self):
        for command in ('', '|', '&& pytest', 'pytest |', "echo 'unclosed", 'bash -c', 'bash -c "bash -c \'pytest\'"', '((', 'if', 'uv run', '\\'):
            CHECKS['read'](command, 'x', 0)
            CHECKS['read'](command, 'x', 1)


class Sending(unittest.TestCase):
    TRACE, PARENT = 'ab' * 16, 'cd' * 8

    def setUp(self):
        got = self.got = []

        class Sink(BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(self.rfile.read(int(self.headers['Content-Length'])).decode())
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

            def log_message(self, *args):
                pass

        sink = HTTPServer(('127.0.0.1', 0), Sink)
        threading.Thread(target=sink.serve_forever, daemon=True).start()
        self.addCleanup(sink.server_close)
        self.addCleanup(sink.shutdown)
        self.env = {**os.environ, 'TRACEPARENT': f'00-{self.TRACE}-{self.PARENT}-01',
                    'HOV_OBSERVE_OTLP_ENDPOINT': f'http://127.0.0.1:{sink.server_port}/v1/traces'}

    def hook(self, event='PostToolUse', command='pytest -q | tail -3', **fields):
        """Run the command from hooks.json the way Claude Code runs it."""
        group = json.loads((ROOT / 'hooks' / 'hooks.json').read_text())['hooks'][event][-1]
        self.assertEqual((group['matcher'], group['hooks'][0]['async']), ('Bash', True))
        call = {'hook_event_name': event, 'session_id': 's-1', 'tool_use_id': 'toolu_01', 'duration_ms': 1500,
                'tool_input': {'command': command}, **fields}
        ran = subprocess.run(['/bin/sh', '-c', group['hooks'][0]['command']], input=json.dumps(call), text=True, capture_output=True, check=False,
                             env={**self.env, 'CLAUDE_PLUGIN_ROOT': str(ROOT), 'PATH': f'{Path(sys.executable).parent}:{os.environ["PATH"]}'},
                             timeout=20)
        self.assertEqual((ran.returncode, ran.stdout), (0, ''), ran.stderr)  # nothing for the chat, whatever happens
        return ran.stderr

    def spans(self):
        return [span for body in self.got for span in json.loads(body)['resourceSpans'][0]['scopeSpans'][0]['spans']]

    def test_a_hidden_failure_is_sent_as_an_error_on_the_call_that_ran_it(self):
        self.hook(command=f'pytest -q {SECRET} | tail -3', agent_id='a1b2', tool_response={'stdout': FAILED, 'stderr': ''})
        [span] = self.spans()
        self.assertEqual((span['name'], span['traceId'], span['parentSpanId']), ('hov.check', self.TRACE, self.PARENT))
        self.assertEqual({a['key']: a['value']['stringValue'] for a in span['attributes']},
                         {'hov.check': 'pytest', 'hov.result': 'failed', 'tool_use_id': 'toolu_01', 'session.id': 's-1', 'agent_id': 'a1b2'})
        self.assertEqual(span['status'], {'code': 2, 'message': 'check failed'})
        self.assertEqual(int(span['endTimeUnixNano']) - int(span['startTimeUnixNano']), 1_500_000_000)
        self.assertNotIn(SECRET, ''.join(self.got))

    def test_a_failed_call_is_read_too(self):
        self.hook('PostToolUseFailure', 'pytest -q && ruff check .', error='Exit code 1\n' + FAILED, is_interrupt=False)
        self.hook('PostToolUseFailure', 'pytest -q', error='Exit code 130\n' + FAILED, is_interrupt=True)
        self.assertEqual([[a['value']['stringValue'] for a in s['attributes'] if a['key'].startswith('hov.')] for s in self.spans()],
                         [['pytest', 'failed']])

    def test_an_id_that_is_text_is_left_out(self):
        self.hook(session_id=f'{SECRET} and more', agent_id=f'{SECRET}\n', tool_response={'stdout': FAILED, 'stderr': ''})
        self.assertEqual(len(self.spans()), 1)
        self.assertNotIn(SECRET, ''.join(self.got))

    def test_a_command_or_output_that_is_slow_to_read_is_given_up(self):
        self.hook(command='bash tests/a.test.sh | tail', tool_response={'stdout': '1/1 ' * 25_000, 'stderr': ''})
        self.hook(command='echo $((1<<a))\n' * 1_000 + 'pytest', tool_response={'stdout': PASSED, 'stderr': ''})
        self.assertEqual(self.got, [])

    def test_nothing_is_sent_without_a_check_an_endpoint_or_a_finished_run(self):
        done = {'stdout': PASSED, 'stderr': ''}
        self.hook(command='grep pytest notes.md', tool_response=done)
        self.hook(tool_response={**done, 'interrupted': True})
        self.hook(tool_response={**done, 'backgroundTaskId': 'b1'})
        self.hook(tool_response='text')
        self.env.pop('TRACEPARENT')
        self.assertEqual(self.hook(tool_response=done), '')
        self.env['HOV_OBSERVE_OTLP_ENDPOINT'] = ''
        self.hook(tool_response=done)
        self.assertEqual(self.got, [])


if __name__ == '__main__':
    unittest.main()
