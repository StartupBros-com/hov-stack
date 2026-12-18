"""Exercise the local receiver and CLI as separate processes; no model account required."""
import json
import select
import subprocess
import sys
import urllib.error
import urllib.request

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
