"""Exercise the local receiver and CLI as separate processes; no model account required."""
import contextlib
import hashlib
import json
import select
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_hov import HOV, HovFixture

TRACE = 'a' * 32
SECRET = 'private-diagnostic-never-store'


def span(name, sid, parent='', trace=TRACE, **fields):
    def value(v):
        if isinstance(v, bool):
            return {'boolValue': v}
        if isinstance(v, int):
            return {'intValue': str(v)}
        return {'stringValue': v}
    return {'name': name, 'traceId': trace, 'spanId': sid * 16, 'parentSpanId': parent * 16,
            'startTimeUnixNano': '1000000000', 'endTimeUnixNano': '2000000000',
            'events': [{'name': SECRET}], 'status': {'message': SECRET},
            'attributes': [{'key': k, 'value': value(v)} for k, v in fields.items()]}


def batch(*spans):
    return {'resourceSpans': [{'resource': {'attributes': [{'key': 'user.email', 'value': {'stringValue': SECRET}}]},
                               'scopeSpans': [{'scope': {'name': SECRET}, 'spans': list(spans)}]}]}


class ObserveCase(HovFixture):
    def setUp(self):
        super().setUp()
        self.server = subprocess.Popen([sys.executable, '-I', str(HOV), 'observe', 'listen', '--port', '0'],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env, text=True)
        self.addCleanup(self.close_server)
        self.assertTrue(select.select([self.server.stdout], [], [], 6)[0], 'no readiness line')
        line = self.server.stdout.readline()
        if not line:
            self.fail(self.server.communicate(timeout=2)[1])
        self.url = json.loads(line)['endpoint']
        self.assertTrue(self.url.startswith('http://127.0.0.1:'))

    def close_server(self):
        self.server.terminate()
        self.server.communicate(timeout=4)

    def post(self, data):
        request = urllib.request.Request(self.url, json.dumps(data).encode(), {'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=4) as response:
            return json.load(response)

    def explain(self, tid=TRACE):
        return json.loads(self.hov('observe', 'explain', tid).stdout)

    def test_replay_late_parents_concurrent_siblings_and_privacy(self):
        attempt = span('hov.router.attempt', '4', '3', **{'hov.provider': 'codex', 'hov.schema': 1,
                       'http.response.status_code': 200, 'hov.attempt': 1, 'hov.terminal': 'headers'})
        self.post(batch(attempt))
        self.assertEqual(self.explain()['orphans'], 1)
        req = span('hov.router.request', '3', '2', **{'hov.schema': 1, 'hov.terminal': 'error',
                   'http.response.status_code': 200, 'hov.provider': SECRET, 'hov.stream': True})
        turn = span('claude_code.interaction', '1', prompt=SECRET)
        call = span('claude_code.llm_request', '2', '1', success=True, error=SECRET, attempt=2)
        other = span('claude_code.llm_request', '5', '1', success=True, model=SECRET)
        self.post(batch(req, turn, call, other, attempt))
        view = self.explain()
        self.assertEqual(view['orphans'], 0)
        self.assertEqual(len(view['spans']), 5)
        self.assertEqual(view['execution'], 'unknown')
        self.assertEqual(view['verification'], 'unknown')
        self.assertEqual(view['stream_errors'], 1)
        self.assertIn('codex', json.dumps(view))
        self.assertNotIn(SECRET, json.dumps(view))
        self.assertIn(TRACE, self.hov('observe', 'failures').stdout)
        for path in self.state.rglob('*'):
            if path.is_file():
                self.assertNotIn(SECRET.encode(), path.read_bytes())
        # An incompatible replay is not allowed to replace existing evidence.
        with self.assertRaises(urllib.error.HTTPError) as conflict:
            self.post(batch(span('claude_code.tool', '2', '1')))
        self.assertEqual(conflict.exception.code, 409)
        self.assertEqual(view, self.explain())

    def test_reject_invalid_and_skip_unrecognized_spans(self):
        for bad in [None, {'resourceSpans': [{}]}, batch(span('claude_code.tool', '0')),
                    batch(span('claude_code.tool', '1', '1')), batch(span('claude_code.tool', '2', trace=SECRET)),
                    batch(span('hov.router.request', '1', **{'hov.schema': 2})),
                    batch(span('claude_code.llm_request', '3', success=SECRET))]:
            with self.subTest(bad=bad), self.assertRaises(urllib.error.HTTPError) as err:
                self.post(bad)
            self.assertEqual(err.exception.code, 400)
        response = self.post(batch(span(SECRET, '1'), span('claude_code.tool', '2')))
        self.assertEqual(int(response['partialSuccess']['rejectedSpans']), 1)
        self.assertEqual(len(self.explain()['spans']), 1)
        self.assertNotIn(SECRET, json.dumps(self.explain()))

    def test_terminal_process_and_independent_check_not_inferred_from_spans(self):
        # Two requests in a single interaction can both be reported successful while the process fails.
        script = "import os,sys; print(os.environ['TRACEPARENT']); sys.exit(7)"
        run = self.hov('observe', 'run', '--', sys.executable, '-c', script, check=False)
        self.assertEqual(run.returncode, 7, run.stderr)
        _, tid, parent, flags = run.stdout.strip().split('-')
        self.assertEqual(flags, '01')
        turn = span('claude_code.interaction', 'a', trace=tid)
        turn['parentSpanId'] = parent
        self.post(batch(turn, span('claude_code.llm_request', 'b', 'a', trace=tid, success=True),
                        span('claude_code.llm_request', 'c', 'a', trace=tid, success=True)))
        view = self.explain(tid)
        self.assertEqual(view['execution'], 'failed')
        self.assertEqual(view['orphans'], 0)
        self.assertEqual(view['verification'], 'unknown')
        self.hov('observe', 'verify', tid, '--', sys.executable, '-c', 'pass')
        self.assertEqual(self.explain(tid)['verification'], 'passed')
        fail = self.hov('observe', 'verify', tid, '--', sys.executable, '-c', 'raise SystemExit(9)', check=False)
        self.assertEqual(fail.returncode, 9)
        self.assertEqual(self.explain(tid)['verification'], 'mixed')
        self.assertEqual(self.explain(tid)['execution'], 'failed')
        self.assertNotIn('sys.exit', json.dumps(self.explain(tid)))
        self.assertIn(tid, self.hov('observe', 'failures').stdout)

    def test_export_marks_only_failed_spans_as_otel_errors(self):
        # A viewer must surface the failed check without knowing the trace ID: OTel status ERROR is code 2.
        run = self.hov('observe', 'run', '--', sys.executable, '-c', 'import os; print(os.environ["TRACEPARENT"])')
        _, tid, parent, _ = run.stdout.strip().split('-')
        self.hov('observe', 'verify', tid, '--', sys.executable, '-c', 'pass')
        self.hov('observe', 'verify', tid, '--', sys.executable, '-c', 'raise SystemExit(3)', check=False)
        turn = span('claude_code.interaction', '1', trace=tid)
        turn['parentSpanId'] = parent
        self.post(batch(turn, span('claude_code.llm_request', '2', '1', tid, success=False, error=SECRET),
                        span('claude_code.llm_request', '6', '1', tid, success=True),
                        # The router records the status it had sent with a cancellation, and ranks the cancellation.
                        span('hov.router.request', '3', '2', tid, **{'hov.schema': 1, 'hov.terminal': 'client_cancelled',
                                                                      'http.response.status_code': 499}),
                        span('hov.router.attempt', '4', '3', tid, **{'hov.schema': 1, 'http.response.status_code': 503}),
                        span('hov.router.request', '5', '6', tid, **{'hov.schema': 1, 'hov.terminal': 'error'}),
                        span('hov.router.attempt', '7', '5', tid, **{'hov.schema': 1, 'http.response.status_code': 200})))
        encoded = self.hov('observe', 'export', tid).stdout
        self.assertNotIn(SECRET, encoded)
        spans = json.loads(encoded)['resourceSpans'][0]['scopeSpans'][0]['spans']
        exits = {s['spanId']: a['value']['intValue'] for s in spans for a in s['attributes'] if a['key'] == 'exit'}
        status = {(s['name'], exits.get(s['spanId'], s['spanId'][0])): s.get('status') for s in spans}
        error = {'code': 2}
        self.assertEqual(status, {
            ('hov.run', '0'): None, ('hov.verify', '0'): None, ('hov.verify', '3'): {**error, 'message': 'exit 3'},
            ('claude_code.interaction', '1'): None, ('claude_code.llm_request', '6'): None,
            ('claude_code.llm_request', '2'): {**error, 'message': 'success=false'},
            ('hov.router.request', '3'): None, ('hov.router.attempt', '4'): {**error, 'message': 'http 503'},
            ('hov.router.request', '5'): {**error, 'message': 'terminal error'}, ('hov.router.attempt', '7'): None})
        # failures keeps its wider definition: a cancelled request still lists the trace.
        self.assertIn(tid, self.hov('observe', 'failures').stdout)
        # Status is derived on export, never stored: a replay of the export is no conflict, and the journal
        # still refuses OTLP copies of its own local verdicts (one run, two checks).
        before = self.explain(tid)
        self.assertEqual(int(self.post(json.loads(encoded))['partialSuccess']['rejectedSpans']), 3)
        self.assertEqual(self.explain(tid), before)

    def test_snapshot_recovers_all_acknowledged_spans_and_local_verdicts(self):

        run = self.hov('observe', 'run', '--', sys.executable, '-c', 'import os; print(os.environ["TRACEPARENT"])')
        _, tid, parent, _ = run.stdout.strip().split('-')
        turn = span('claude_code.interaction', '1', trace=tid, prompt=SECRET)
        turn['parentSpanId'] = parent
        self.post(batch(turn, span('claude_code.llm_request', '2', '1', tid, success=True),
                        span('hov.router.request', '3', '2', tid, **{'hov.schema': 1, 'hov.terminal': 'completed'}),
                        span('hov.router.attempt', '4', '3', tid, **{'hov.schema': 1, 'hov.provider': 'codex'}),
                        span('claude_code.tool', '1', '2', trace=TRACE)))
        self.assertEqual(self.hov('observe', 'verify', tid, '--', sys.executable, '-c',
                                 'raise SystemExit(1)', check=False).returncode, 1)
        # OTLP cannot create a local verdict, even when it knows a real trace ID.
        rejected = self.post(batch(span('hov.verify', '5', trace=tid, exit=0)))
        self.assertEqual(int(rejected['partialSuccess']['rejectedSpans']), 1)
        path = self.state.parent / 'copy'
        receipt = json.loads(self.hov('observe', 'snapshot', str(path)).stdout)
        self.assertEqual((receipt['traces'], receipt['spans']), (2, 7))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(SECRET.encode(), path.read_bytes())
        self.assertEqual(receipt['sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
        expected = {t: self.explain(t) for t in (tid, TRACE)}
        self.post(batch(span('claude_code.interaction', '2')))
        self.assertNotEqual(self.hov('observe', 'snapshot', str(path), check=False).returncode, 0)
        dest = {'HOV_STATE_DIR': str(self.state.parent / 'independent')}
        for inserted in (7, 0):
            replay = self.hov('observe', 'replay', str(path), '--sha256', receipt['sha256'], env_extra=dest)
            self.assertEqual(json.loads(replay.stdout)['inserted'], inserted)
            for t, view in expected.items():
                self.assertEqual(json.loads(self.hov('observe', 'explain', t, env_extra=dest).stdout), view)
        failures = json.loads(self.hov('observe', 'failures', env_extra=dest).stdout)
        self.assertEqual([(f['execution'], f['verification']) for f in failures], [('completed', 'failed')])
        late = self.state.parent / 'later'
        sha = json.loads(self.hov('observe', 'snapshot', str(late)).stdout)['sha256']
        self.assertEqual(json.loads(self.hov('observe', 'replay', str(late), '--sha256', sha,
                                            env_extra=dest).stdout)['inserted'], 1)
        self.assertEqual(json.loads(self.hov('observe', 'explain', TRACE, env_extra=dest).stdout)['orphans'], 0)

    def test_replay_allows_for_sqlite_repacking_but_recording_stays_capped(self):
        import random
        import runpy
        import sqlite3
        from contextlib import closing

        observe = runpy.run_path(str(HOV.with_name('observe.py')))
        rng = random.Random(0)
        keys = sorted(observe['NUMERIC'])
        rows = [(TRACE, f'{i:016x}', None, 'claude_code.tool', 1, 2,
                 json.dumps({k: 2**63-1 for k in rng.sample(keys, rng.randrange(9))}, sort_keys=True))
                for i in range(1, 3001)]
        path = self.state.parent / 'near-full'
        with closing(observe['open_store'](lambda: self.state)) as db:
            observe['record'](db, rows[::2] + rows[1::2])
            page_size = db.execute('PRAGMA page_size').fetchone()[0]
            size = page_size * db.execute('PRAGMA page_count').fetchone()[0]
            receipt = observe['snapshot'](db, path)
        # The recorder is full. In key order the same spans can occupy more pages.
        observe['open_store'].__globals__['MAX_BYTES'] = size
        dest = self.state.parent / 'restore'
        dest.mkdir()
        with closing(observe['open_store'](lambda: dest, restore=True)) as db:
            for added in (len(rows), 0):
                self.assertEqual(observe['replay'](db, path, receipt['sha256'])['inserted'], added)
            self.assertEqual(db.execute('SELECT * FROM spans ORDER BY trace,id').fetchall(), rows)
        with closing(observe['open_store'](lambda: dest)) as db:
            self.assertEqual(observe['snapshot'](db, self.state.parent / 'again'), receipt)
            with self.assertRaises(sqlite3.OperationalError):
                observe['record'](db, [(TRACE, f'{i:016x}', *rows[0][2:]) for i in range(4000, 5000)])
            self.assertEqual(db.execute('SELECT count(*) FROM spans').fetchone()[0], len(rows))

    def test_snapshot_yields_to_concurrent_writes(self):
        import runpy
        import sqlite3
        from contextlib import closing

        observe = runpy.run_path(str(HOV.with_name('observe.py')))
        path = self.state.parent / 'during-write'
        with closing(observe['open_store'](lambda: self.state)) as writer:
            rows, _ = observe['normalize'](batch(span('claude_code.tool', 'a')))
            observe['record'](writer, ((TRACE, f'{i:016x}', *rows[0][2:]) for i in range(1, 5001)))
            late = (TRACE, 'f'*16, None, 'hov.verify', 3, 4, '{"exit": 7}')

            class Reader(sqlite3.Connection):
                def backup(self, target, *, progress, **kwargs):
                    def after_step(status, remaining, total):
                        if remaining and writer.total_changes == 5000:
                            observe['record'](writer, [late])
                        progress(status, remaining, total)
                    super().backup(target, progress=after_step, **kwargs)

            with closing(sqlite3.connect(self.state / 'observe-v1.db', factory=Reader)) as reader:
                receipt = observe['snapshot'](reader, path)
            self.assertEqual(receipt['spans'], 5001)
            self.assertEqual(receipt, observe['snapshot'](writer, self.state.parent / 'settled'))

    def test_snapshot_stops_retrying_when_a_writer_holds_the_store(self):
        import sqlite3
        from contextlib import closing

        self.post(batch(span('claude_code.interaction', '1')))
        path = self.state.parent / 'busy'
        # Open the reader first: a lock during open_store won't exercise backup retries.
        reader = '''
import pathlib, runpy, sys
observe = runpy.run_path(sys.argv[1])
db = observe['open_store'](lambda: pathlib.Path(sys.argv[2]))
print('ready', flush=True)
sys.stdin.readline()
try:
    observe['snapshot'](db, pathlib.Path(sys.argv[3]))
except ValueError as exc:
    print(exc)
'''
        proc = subprocess.Popen([sys.executable, '-I', '-c', reader, str(HOV.with_name('observe.py')),
                                 str(self.state), str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                env=self.env, text=True)
        try:
            self.assertTrue(select.select([proc.stdout], [], [], 6)[0])
            self.assertEqual(proc.stdout.readline(), 'ready\n')
            with closing(sqlite3.connect(self.state / 'observe-v1.db')) as writer:
                writer.execute('BEGIN EXCLUSIVE')
                output, _ = proc.communicate('\n', timeout=7)
                self.assertEqual(proc.returncode, 0)
                self.assertIn('journal busy', output)
                self.assertFalse(path.exists())
        finally:
            proc.kill()
            proc.communicate(timeout=4)
        self.assertEqual(json.loads(self.hov('observe', 'snapshot', str(path)).stdout)['spans'], 1)

    def test_acknowledged_batch_survives_receiver_crash(self):
        self.post(batch(span('claude_code.interaction', '1'), span('claude_code.tool', '2', '1')))
        self.server.kill()
        self.server.wait(timeout=4)
        path = self.state.parent / 'after-crash'
        receipt = json.loads(self.hov('observe', 'snapshot', str(path)).stdout)
        dest = {'HOV_STATE_DIR': str(self.state.parent / 'empty')}
        self.hov('observe', 'replay', str(path), '--sha256', receipt['sha256'], env_extra=dest)
        restored = json.loads(self.hov('observe', 'explain', TRACE, env_extra=dest).stdout)
        self.assertEqual([(s['id'], s['parent']) for s in restored['spans']],
                         [('1' * 16, None), ('2' * 16, '1' * 16)])
        self.assertEqual(restored['verification'], 'unknown')

    def test_replay_rejects_damage_unsafe_fields_and_conflicts_atomically(self):
        import hashlib

        self.post(batch(span('claude_code.tool', '1'), span('claude_code.tool', '2', success=True)))
        path = self.state.parent / 'copy'
        digest = json.loads(self.hov('observe', 'snapshot', str(path)).stdout)['sha256']
        original = path.read_bytes()
        dest = {'HOV_STATE_DIR': str(self.state.parent / 'recovered')}
        def reject(content, sha=None):
            bad = self.state.parent / 'invalid'
            bad.write_bytes(content)
            err = self.hov('observe', 'replay', str(bad), '--sha256', sha or hashlib.sha256(content).hexdigest(),
                           env_extra=dest, check=False)
            self.assertNotEqual(err.returncode, 0)
            self.assertNotIn(SECRET, err.stderr)
            self.assertNotIn('prompt', err.stderr)
            self.assertNotIn('untrusted content', err.stderr)
            self.assertNotIn('tool_input', err.stderr)
            self.assertNotIn('Traceback', err.stderr)
            self.assertEqual(json.loads(self.hov('observe', 'list', env_extra=dest).stdout), [])
        reject(original, '0' * 64)
        reject(original[:original.rfind(b'\n', 0, -1)+1], digest)
        reject(original[:-4])
        reject(original.replace(b'"success":true', b'"prompt":"untrusted content"'))
        reject(original.replace(b'"success"', b'"tool_input"'))
        reject(original.replace(b'true', b'1'))
        reject(original + original)
        self.post(batch(span('claude_code.tool', '3')))
        other = self.state.parent / 'other'
        second = self.hov('observe', 'snapshot', str(other))
        self.assertEqual(json.loads(second.stdout)['spans'], 3)
        # Put a different last row in the target and ensure earlier inserts roll back.
        import sqlite3
        with sqlite3.connect(self.state.parent / 'recovered/observe-v1.db') as db:
            db.execute('INSERT INTO spans VALUES(?,?,?,?,?,?,?)', (TRACE, '2'*16, None, 'claude_code.tool', 1, 2, '{}'))
        err = self.hov('observe', 'replay', str(path), '--sha256', digest, env_extra=dest, check=False)
        self.assertNotEqual(err.returncode, 0)
        self.assertIn('conflict', err.stderr.lower())
        kept = json.loads(self.hov('observe', 'explain', TRACE, env_extra=dest).stdout)['spans']
        self.assertEqual([(r['id'], r['start_ns']) for r in kept], [('2'*16, 1)])

    def test_overlapping_traces_export_and_failed_attempts(self):
        from concurrent.futures import ThreadPoolExecutor

        def emit(trace):
            fields = {'hov.schema': 1, 'hov.terminal': 'headers', 'hov.provider': 'ollama',
                      'http.response.status_code': 503 if trace == TRACE else 200, 'hov.attempt': 1}
            self.post(batch(span('hov.router.attempt', '3', '2', trace, **fields),
                            span('hov.router.request', '2', '1', trace, **{'hov.schema': 1, 'hov.terminal': 'completed'}),
                            span('claude_code.llm_request', '1', trace=trace, success=True, model=SECRET)))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(emit, ['b' * 32, TRACE, 'c' * 32, TRACE]))
        self.assertEqual(len(json.loads(self.hov('observe', 'list').stdout)), 3)
        self.assertEqual([row['trace'] for row in json.loads(self.hov('observe', 'failures').stdout)], [TRACE])
        self.assertEqual(self.explain()['execution'], 'unknown')
        self.assertEqual(self.explain()['attempt_errors'], 1)
        self.assertEqual(self.explain('b' * 32)['attempt_errors'], 0)
        encoded = self.hov('observe', 'export', TRACE).stdout
        self.assertNotIn(SECRET, encoded)
        spans = json.loads(encoded)['resourceSpans'][0]['scopeSpans'][0]['spans']
        self.assertEqual([s['traceId'] for s in spans], [TRACE] * 3)
        self.assertEqual(spans[2]['parentSpanId'], spans[1]['spanId'])
        self.assertIn({'key': 'hov.provider', 'value': {'stringValue': 'ollama'}}, spans[2]['attributes'])
        self.assertEqual(self.post(json.loads(encoded)), {})
        self.assertEqual(len(self.explain()['spans']), 3)

    def test_advisor_replay_has_exact_request_timing_even_without_native_parents(self):
        def attempt(sid, parent, ordinal, status, start, end, **extra):
            row = span('hov.router.attempt', sid, parent, **{'hov.schema': 1, 'hov.attempt': ordinal,
                       'http.response.status_code': status, 'hov.terminal': 'headers', **extra})
            row.update(startTimeUnixNano=str(start * 1000000), endTimeUnixNano=str(end * 1000000))
            return row

        def request(sid, parent, terminal):
            return span('hov.router.request', sid, parent, **{'hov.schema': 1, 'hov.terminal': terminal})

        retry = attempt('5', '1', 2, 200, 1050, 1075, **{'hov.advisor_retry_of': '3' * 16})
        self.post(batch(request('1', 'a', 'completed'), request('2', 'b', 'completed'), retry,
                        attempt('4', '2', 1, 400, 1000, 1040), attempt('6', '2', 2, 200, 1050, 1075,
                        **{'hov.advisor_retry_of': SECRET})))
        view = self.explain()
        self.assertIsNone(view['advisor_retries'][0]['retry_elapsed_ns'])
        self.assertNotIn(SECRET, json.dumps(view))
        self.post(batch(attempt('3', '1', 1, 400, 1000, 1040)))
        view = self.explain()
        self.assertEqual(view['orphans'], 2)
        self.assertEqual(view['advisor_retries'], [{'request': '1' * 16, 'call': None, 'rejected': '3' * 16,
                         'retry': '5' * 16, 'retry_status': 200, 'terminal': 'completed', 'retry_elapsed_ns': 35000000}])
        self.assertEqual(view['execution'], 'unknown')
        self.assertEqual(self.post(json.loads(self.hov('observe', 'export', TRACE).stdout)), {})

    def test_interrupt_keeps_child_exit_and_verification_has_no_foreign_trace(self):
        import os
        import signal

        script = ('import signal,sys,time; signal.signal(signal.SIGINT, lambda *_: sys.exit(19)); '
                  'print("ready", flush=True); time.sleep(5)')
        with subprocess.Popen([sys.executable, '-I', str(HOV), 'observe', 'run', '--', sys.executable, '-c', script],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env,
                              text=True, start_new_session=True) as wrapper:
            self.assertTrue(select.select([wrapper.stdout], [], [], 5)[0])
            self.assertEqual(wrapper.stdout.readline().strip(), 'ready')
            os.killpg(wrapper.pid, signal.SIGINT)
            _, error = wrapper.communicate(timeout=5)
            self.assertEqual(wrapper.returncode, 19, error)
        tid = error.split('observe: trace ')[1].splitlines()[0]
        self.assertEqual(self.explain(tid)['execution'], 'failed')
        self.hov('observe', 'verify', tid, '--', sys.executable, '-c',
                 'import os; assert not (set(os.environ) & {"TRACEPARENT", "TRACESTATE"})',
                 env_extra={'TRACEPARENT': '00-' + TRACE + '-' + '1' * 16 + '-01', 'TRACESTATE': 'x=y'})

    def test_incomplete_post_is_not_committed_and_errors_use_json(self):
        import socket
        from urllib.parse import urlsplit

        data = json.dumps(batch(span('claude_code.tool', '1'))).encode()
        with socket.create_connection(('127.0.0.1', urlsplit(self.url).port), timeout=3) as sock:
            sock.sendall(b'POST /v1/traces HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: '
                         + str(len(data) + 1).encode() + b'\r\n\r\n' + data)
            sock.shutdown(socket.SHUT_WR)
            with sock.makefile('rb') as f:
                headers, body = f.read().split(b'\r\n\r\n')
        self.assertIn(b'400', headers)
        self.assertIn(b'application/json', headers)
        self.assertEqual(json.loads(body)['code'], 3)
        self.assertEqual(json.loads(self.hov('observe', 'list').stdout), [])

    def test_self_reference_and_http_rejection_are_not_stream_evidence(self):
        req = span('hov.router.request', '3', **{'hov.schema': 1, 'hov.terminal': 'error',
                   'http.response.status_code': 400})
        row = span('hov.router.attempt', '4', '3', **{'hov.schema': 1, 'hov.advisor_retry_of': '4' * 16,
                   'http.response.status_code': 400})
        row['endTimeUnixNano'] = row['startTimeUnixNano']
        self.post(batch(req, row))
        view = self.explain()
        self.assertIsNone(view['advisor_retries'][0]['retry_elapsed_ns'])
        self.assertEqual(view['stream_errors'], 0)
        self.assertEqual(view['request_errors'], 1)

    def test_no_store_cannot_prevent_command_execution(self):
        res = self.hov('observe', 'run', '--', sys.executable, '-c', 'raise SystemExit(17)',
                       env_extra={'HOV_STATE_DIR': str(self.state / 'observe-v1.db')}, check=False)
        self.assertEqual(res.returncode, 17, res.stderr)
        self.assertIn('terminal evidence was lost', res.stderr)

    def test_missing_links_and_cancelled_request_are_visible(self):
        self.post(batch(span('claude_code.llm_request', '1', success=True),
                        span('hov.router.request', '2', '3', **{'hov.schema': 1, 'hov.terminal': 'client_cancelled'})))
        view = self.explain()
        self.assertEqual(view['orphans'], 1)
        self.assertEqual(view['unlinked_calls'], 1)
        self.assertEqual(view['cancellations'], 1)
        self.assertEqual(view['requests_without_attempts'], 1)
        self.assertIn(TRACE, self.hov('observe', 'failures').stdout)

    def test_storage_exhaustion_does_not_overwrite_evidence(self):
        import runpy
        import sqlite3

        observe = runpy.run_path(str(HOV.with_name('observe.py')))
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE spans(t,id,p,n,s,e,f,PRIMARY KEY(t,id)) WITHOUT ROWID')
            db.execute('PRAGMA max_page_count=2')
            rows, _ = observe['normalize'](batch(span('claude_code.tool', 'a')))
            observe['record'](db, rows)
            with self.assertRaises(sqlite3.OperationalError) as err:
                observe['record'](db, [(TRACE, f'{i:016x}', *rows[0][2:]) for i in range(1, 300)])
            self.assertIn('full', str(err.exception))
            self.assertEqual(db.execute('SELECT * FROM spans').fetchall(), rows)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')


class Endpoint(BaseHTTPRequestHandler):
    """A trace endpoint that answers as the test's `plan` says."""

    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        self.server.got.append((self.path, self.headers['Content-Type'], json.loads(body)))
        status, answer, pause = self.server.plan
        time.sleep(pause)
        self.send_response(status)
        if status == 302:
            self.send_header('Location', '/elsewhere')
        self.send_header('Content-Length', str(len(answer)))
        self.end_headers()
        with contextlib.suppress(ConnectionError):  # the sender has given up on a slow answer
            for piece in ([bytes([byte]) for byte in answer] if self.server.drip else [answer]):
                time.sleep(self.server.drip)
                self.wfile.write(piece)

    def do_GET(self):
        self.server.got.append((self.path, None, None))
        self.send_error(404)

    def log_message(self, *args):
        pass


class SendCase(HovFixture):
    def setUp(self):
        super().setUp()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Endpoint)
        self.server.daemon_threads = True
        self.server.got, self.server.plan, self.server.drip = [], (200, b'{}', 0), 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f'http://127.0.0.1:{self.server.server_port}/v1/traces'
        self.dir = Path(self.tmp.name)
        self.env['HOV_OBSERVE_OTLP_ENDPOINT'] = self.url

    def sent(self):
        (path, kind, batch), = self.server.got
        self.assertEqual((path, kind), ('/v1/traces', 'application/json'))
        resource, = batch['resourceSpans']
        self.assertEqual(resource['resource']['attributes'], [{'key': 'service.name', 'value': {'stringValue': 'hov-observe'}}])
        scope, = resource['scopeSpans']
        self.assertEqual(scope['scope']['name'], 'hov.observe')
        item, = scope['spans']
        return item, {a['key']: next(iter(a['value'].values())) for a in item['attributes']}

    def test_a_check_lands_on_the_tool_call_that_ran_it_without_its_command(self):
        self.env['TRACEPARENT'] = f"00-{TRACE}-{'b' * 16}-01"
        code = f"import os,sys; print('{SECRET}', os.environ.get('TRACEPARENT')); sys.exit(3)"
        ran = self.hov('observe', 'verify', '--name', 'unit-tests', '--agent=a11636c1b01214a7c', '--',
                       sys.executable, '-c', code, check=False)
        self.assertEqual((ran.returncode, ran.stdout, ran.stderr), (3, f'{SECRET} None\n', ''))
        item, attrs = self.sent()
        self.assertEqual((item['traceId'], item['parentSpanId'], item['name']), (TRACE, 'b' * 16, 'hov.verify'))
        self.assertEqual(item['status'], {'code': 2, 'message': 'exit 3'})
        self.assertEqual(attrs, {'exit': '3', 'hov.exit': '3', 'hov.result': 'failed', 'hov.check': 'unit-tests',
                                 'hov.checked_agent': 'a11636c1b01214a7c'})
        self.assertNotIn(SECRET, json.dumps(self.server.got))
        self.assertNotIn(sys.executable, json.dumps(self.server.got))
        kept, = json.loads(self.hov('observe', 'explain', TRACE).stdout)['spans']
        self.assertEqual((kept['id'], kept['parent'], kept['fields']), (item['spanId'], 'b' * 16,
                         {'agent': 'a11636c1b01214a7c', 'check': 'unit-tests', 'exit': 3}))

    def test_a_run_and_its_check_share_the_new_trace(self):
        self.env['TRACEPARENT'] = f"00-{TRACE}-{'b' * 16}-01"
        ran = self.hov('observe', 'run', '--', 'printenv', 'TRACEPARENT')
        item, attrs = self.sent()
        self.assertEqual(ran.stdout, f"00-{item['traceId']}-{item['spanId']}-01\n")
        self.assertEqual(ran.stderr, f"observe: trace {item['traceId']}\n")
        self.assertNotEqual(item['traceId'], TRACE)
        self.assertNotIn('parentSpanId', item)
        self.assertNotIn('status', item)
        self.assertEqual(attrs, {'exit': '0', 'hov.exit': '0', 'hov.result': 'passed'})
        self.server.got.clear()
        self.hov('observe', 'verify', item['traceId'], '--name=ok', '--agent', 'a1', 'true')
        check, attrs = self.sent()
        self.assertEqual((check['traceId'], check['parentSpanId'], attrs['hov.check'], attrs['hov.checked_agent']),
                         (item['traceId'], item['spanId'], 'ok', 'a1'))
        view = json.loads(self.hov('observe', 'explain', item['traceId']).stdout)
        self.assertEqual((view['execution'], view['verification'], view['orphans']), ('completed', 'passed', 0))

    def test_an_undelivered_result_is_said_and_never_changes_the_exit_status(self):
        plans = {'http 503': (503, b'', 0), 'http 302': (302, b'', 0), 'the endpoint rejected it':
                 (200, b'{"partialSuccess":{"rejectedSpans":"1"}}', 0), 'no answer in time': (200, b'{}', 6),
                 'not an OTLP/HTTP JSON endpoint': (200, b'<html>', 0)}
        cases = [*plans.items(), ('not an OTLP/HTTP JSON endpoint', (200, b'[' * 60000, 0)),
                 ('not an OTLP/HTTP JSON endpoint', (200, b'{"partialSuccess":{"rejectedSpans":1e999}}', 0))]
        for why, plan in cases:
            with self.subTest(why, answer=plan[1][:40]):
                self.server.got.clear()
                self.server.plan = plan
                began = time.monotonic()
                ran = self.hov('observe', 'run', '--', sys.executable, '-c', 'raise SystemExit(5)', check=False)
                self.assertLess(time.monotonic() - began, 5)
                self.assertEqual(ran.returncode, 5)
                self.assertIn(f'observe: result not sent to HOV_OBSERVE_OTLP_ENDPOINT: {why}\n', ran.stderr)
                self.assertNotIn('terminal evidence was lost', ran.stderr)
                self.assertEqual(len(self.server.got), 1)
                tid = ran.stderr.split()[2]
                self.assertEqual(json.loads(self.hov('observe', 'explain', tid).stdout)['execution'], 'failed')
        for url in ('file:///etc/passwd', 'http://127.0.0.1:1/v1/traces', 'http://[bad', 'nonsense'):
            with self.subTest(url):
                self.env['HOV_OBSERVE_OTLP_ENDPOINT'] = url
                ran = self.hov('observe', 'run', '--', 'true')
                self.assertIn('observe: result not sent to', ran.stderr)
                self.assertNotIn(url, ran.stderr)

    def test_an_endpoint_that_trickles_cannot_hold_the_command(self):
        self.server.plan, self.server.drip = (200, b' ' * 40, 0), 0.25
        began = time.monotonic()
        ran = self.hov('observe', 'run', '--', 'true')
        self.assertLess(time.monotonic() - began, 5)
        self.assertIn('no answer in time', ran.stderr)

    @unittest.skipUnless(Path('/dev/full').exists(), 'needs /dev/full')
    def test_an_unwritable_stderr_does_not_change_the_exit_status(self):
        self.env['TRACEPARENT'] = f"00-{TRACE}-{'b' * 16}-01"
        self.env['HOV_OBSERVE_OTLP_ENDPOINT'] = 'http://127.0.0.1:1/v1/traces'
        for state in (self.env['HOV_STATE_DIR'], '/dev/null'):
            with open('/dev/full', 'w') as full:
                ran = subprocess.run([sys.executable, '-I', str(HOV), 'observe', 'verify', '--', 'true'],
                                     env={**self.env, 'HOV_STATE_DIR': state}, stderr=full, timeout=20, check=False)
            self.assertEqual(ran.returncode, 0)

    def test_the_command_gets_its_own_arguments_unread(self):
        code = 'import sys; print(sys.argv[1:])'
        own = ['--name', 'x', '--', '--agent', 'y', '--help']
        for ours in (['run', '--'], ['run'], ['verify', '--name', 'n', '--']):
            with self.subTest(ours):
                self.env['TRACEPARENT'] = f"00-{TRACE}-{'b' * 16}-01"
                ran = self.hov('observe', *ours, sys.executable, '-c', code, *own)
                self.assertEqual(ran.stdout, f'{own}\n')

    def test_a_certificate_error_does_not_name_the_host(self):
        import runpy
        import ssl
        import urllib.request
        from unittest import mock
        observe = runpy.run_path(str(HOV.with_name('observe.py')))
        wrong = ssl.SSLCertVerificationError(1, "certificate is not valid for 'private-host'")
        with mock.patch.object(urllib.request.OpenerDirector, 'open', side_effect=urllib.error.URLError(wrong)):
            self.assertEqual(observe['post']('https://private-host/v1/traces', {}), 'SSLCertVerificationError')

    def test_nothing_is_sent_without_an_endpoint_and_a_proxy_is_not_used(self):
        self.env['http_proxy'] = 'http://127.0.0.1:1'
        self.hov('observe', 'run', '--', 'true')
        self.assertEqual(len(self.server.got), 1)
        self.server.got.clear()
        for value in (None, ''):
            self.env.pop('HOV_OBSERVE_OTLP_ENDPOINT', None)
            if value is not None:
                self.env['HOV_OBSERVE_OTLP_ENDPOINT'] = value
            self.env['OTEL_EXPORTER_OTLP_TRACES_ENDPOINT'] = self.url
            self.assertEqual(self.hov('observe', 'run', '--', 'true').stderr.count('\n'), 1)
        self.assertEqual(self.server.got, [])

    def test_a_full_store_still_sends(self):
        self.env['TRACEPARENT'] = f"00-{TRACE}-{'b' * 16}-01"
        self.env['HOV_STATE_DIR'] = '/dev/null'
        ran = self.hov('observe', 'verify', '--', 'true')
        self.assertIn('terminal evidence was lost', ran.stderr)
        self.assertEqual(self.sent()[1]['hov.result'], 'passed')

    def test_a_session_verdict_survives_a_snapshot_and_a_forged_one_does_not(self):
        self.env['TRACEPARENT'] = f"00-{TRACE}-{'b' * 16}-01"
        self.hov('observe', 'verify', '--agent', 'a1', '--name', 'unit-tests', '--', 'false', check=False)
        receipt = json.loads(self.hov('observe', 'snapshot', str(self.dir / 'good')).stdout)
        before = self.hov('observe', 'explain', TRACE).stdout
        self.env['HOV_STATE_DIR'] = str(self.dir / 'other')
        self.hov('observe', 'replay', str(self.dir / 'good'), '--sha256', receipt['sha256'])
        self.assertEqual(self.hov('observe', 'explain', TRACE).stdout, before)
        import hashlib
        for wrong in (b'"check":"unit tests"', b'"check":7', b'"note":"x"'):
            data = (self.dir / 'good').read_bytes().replace(b'"check":"unit-tests"', wrong)
            (self.dir / 'bad').write_bytes(data)
            ran = self.hov('observe', 'replay', str(self.dir / 'bad'), '--sha256', hashlib.sha256(data).hexdigest(), check=False)
            self.assertIn('invalid snapshot; no rows replayed', ran.stderr)

    def test_a_wrong_guess_runs_nothing_and_names_the_right_command(self):
        marker = self.dir / 'ran'
        for args, hint in {
            ('show', TRACE): 'did you mean: hov observe explain',
            ('verfy', '--', 'touch', str(marker)): 'did you mean: hov observe verify',
            ('list', '--limt', '3'): 'did you mean --limit?',
            ('run', '--name', 'x', '--', 'touch', str(marker)): '--name is an option of: hov observe verify',
            ('verify', '--nam', 'x', TRACE, '--', 'touch', str(marker)): 'did you mean --name?',
            ('verify', 'touch', str(marker)): "'touch' is not a trace ID",
            ('verify', 'touch', '-c', str(marker)): "'touch' is not a trace ID",
            ('verify', '--name', 'two words', '--', 'touch', str(marker)): '--name takes up to 64',
            ('verify', '--agent', 'the helper', '--', 'touch', str(marker)): '--agent takes up to 64',
            ('verify', '--', 'touch', str(marker)): 'hov observe run -- COMMAND',
            ('verify', TRACE, '--', 'touch', str(marker)): 'hov observe list',
            ('verify', '--name', 'x'): 'expected a command after --',
            ('run',): 'expected a command after --',
            (): 'hov observe verify --name unit-tests',
        }.items():
            with self.subTest(args):
                ran = self.hov('observe', *args, check=False)
                self.assertEqual((ran.returncode, ran.stdout), (2, ''))
                self.assertIn(hint, ran.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(self.server.got, [])

    def test_help_explains_every_command_and_an_empty_store_says_so(self):
        text = self.hov('observe', '--help').stdout
        for name in ('run', 'verify', 'list', 'failures', 'explain', 'export', 'listen', 'snapshot', 'replay'):
            self.assertRegex(text, rf'\n    {name} +[a-z]')
            self.assertIn(f'usage: hov observe {name}', self.hov('observe', name, '--help').stdout)
        self.assertIn('HOV_OBSERVE_OTLP_ENDPOINT', text)
        ran = self.hov('observe', 'list')
        self.assertEqual(ran.stdout, '[]\n')
        self.assertIn('holds no traces', ran.stderr)
