"""Local, opt-in OTLP/HTTP JSON recorder. No network client and no mail database access."""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

MAX_BODY = 2 * 1024 * 1024
MAX_BYTES = 64 * 1024 * 1024
ROUTER = {'hov.router.request', 'hov.router.attempt'}
NAMES = ROUTER | {'claude_code.interaction', 'claude_code.llm_request', 'claude_code.tool',
                  'claude_code.tool.execution', 'claude_code.tool.blocked_on_user'}
TERMINALS = {'completed', 'error', 'client_cancelled', 'headers', 'unknown'}
PROVIDERS = {'anthropic', 'codex', 'anthropic-compatible', 'openai-compatible', 'openai',
             'bedrock', 'gemini', 'vertex', 'xai', 'grok', 'unknown', 'claude-console-api',
             'zai', 'minimax', 'deepseek', 'nanogpt', 'vertex-ai', 'kilo', 'openrouter',
             'alibaba-coding-plan', 'qwen', 'ollama', 'ollama-cloud', 'meta'}
NUMERIC = {'hov.schema', 'hov.attempt', 'http.response.status_code', 'attempt', 'input_tokens',
           'output_tokens', 'cache_read_tokens', 'cache_creation_tokens'}


class Conflict(Exception):
    pass


def identity(value: str, length: int = 32) -> str:
    if not isinstance(value, str) or len(value) != length or not re.fullmatch('[0-9a-fA-F]+', value) or not int(value, 16):
        raise ValueError('invalid trace or span id')
    return value.lower()


def number(value: Any) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value < 2**63:
        raise ValueError('invalid integer')
    return value


def safe_fields(span: dict) -> dict:
    # Rebuild, never redact in place. In particular, both status and error can contain provider text.
    fields: dict[str, Any] = {}
    for attr in span.get('attributes', []):
        key, value = attr['key'], attr['value']
        if key in NUMERIC:
            fields[key] = number(value['intValue'])
        elif key == 'hov.advisor_retry_of' and span['name'] == 'hov.router.attempt':
            ref = value.get('stringValue')
            if isinstance(ref, str) and re.fullmatch('[0-9a-f]{16}', ref) and int(ref, 16):
                fields[key] = ref
        elif key in ('success', 'hov.stream'):
            if type(value['boolValue']) is not bool:
                raise ValueError('invalid boolean flag')
            fields[key] = value['boolValue']
        elif ((key == 'hov.terminal' and value['stringValue'] in TERMINALS)
              or (key == 'hov.provider' and value['stringValue'] in PROVIDERS)):
            fields[key] = value['stringValue']
    if span['name'] in ROUTER and fields.get('hov.schema') != 1:
        raise ValueError('unsupported router schema')
    return fields


def normalize(batch: dict) -> tuple[list, int]:
    rows = []
    skipped = 0
    for resource in batch['resourceSpans']:
        for scope in resource['scopeSpans']:
            for s in scope['spans']:
                if s['name'] not in NAMES:
                    skipped += 1
                    continue
                tid, sid = identity(s['traceId']), identity(s['spanId'], 16)
                parent = identity(s['parentSpanId'], 16) if s.get('parentSpanId') else None
                start, end = number(s['startTimeUnixNano']), number(s['endTimeUnixNano'])
                if parent == sid or start > end:
                    raise ValueError('invalid span')
                rows.append((tid, sid, parent, s['name'], start, end, json.dumps(safe_fields(s), sort_keys=True)))
    return rows, skipped


def open_store(root: Callable[[], Path]) -> sqlite3.Connection:
    path = root() / 'observe-v1.db'
    os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
    db = sqlite3.connect(path, timeout=0.25)
    size = db.execute('PRAGMA page_size').fetchone()[0]
    db.execute(f'PRAGMA max_page_count={MAX_BYTES // size}')
    db.execute('''CREATE TABLE IF NOT EXISTS spans(
        trace TEXT NOT NULL, id TEXT NOT NULL, parent TEXT, name TEXT NOT NULL,
        start_ns INTEGER NOT NULL, end_ns INTEGER NOT NULL, fields TEXT NOT NULL,
        PRIMARY KEY(trace,id)) WITHOUT ROWID''')
    return db


def record(db: sqlite3.Connection, rows: list) -> None:
    with db:
        for row in rows:
            if not db.execute('INSERT OR IGNORE INTO spans VALUES(?,?,?,?,?,?,?)', row).rowcount:
                old = db.execute('SELECT * FROM spans WHERE trace=? AND id=?', row[:2]).fetchone()
                if old != row:
                    raise Conflict


class Receiver(HTTPServer):
    def __init__(self, db: sqlite3.Connection, port: int):
        self.db = db
        super().__init__(('127.0.0.1', port), Handler)

    def handle_error(self, request, client_address):
        print('observe: dropped connection', file=sys.stderr)


class Handler(BaseHTTPRequestHandler):
    server: Receiver
    timeout = 2

    def log_message(self, *args):
        pass  # request paths and diagnostics are not telemetry

    def send_error(self, code, message=None, explain=None):
        # Return a fixed OTLP status; never reflect the request line or raw parser error.
        rpc = {400: 3, 404: 5, 409: 6, 413: 8, 415: 3, 503: 14}.get(code, 12)
        body = json.dumps({'code': rpc, 'message': self.responses[code][0]}).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != '/v1/traces':
            return self.send_error(404)
        if (self.headers.get_content_type() != 'application/json' or self.headers.get('Content-Encoding', 'identity') != 'identity'
                or self.headers.get('Transfer-Encoding') or self.headers.get('Origin')):
            return self.send_error(415)
        try:
            length = number(self.headers.get('Content-Length'))
            if length > MAX_BODY:
                return self.send_error(413)
            body = self.rfile.read(length)
            if len(body) != length:
                return self.send_error(400)
            rows, skipped = normalize(json.loads(body))
            record(self.server.db, rows)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return self.send_error(400)
        except Conflict:
            return self.send_error(409)
        except sqlite3.Error:
            print('observe: storage unavailable, batch not recorded', file=sys.stderr)
            return self.send_error(503)
        result = {'partialSuccess': {'rejectedSpans': str(skipped), 'errorMessage': 'unrecognized span type'}} if skipped else {}
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())


def advisor_retries(requests: list, attempts: list, calls: set) -> list:
    # Only the router knows which 400 prompted this replay. Never infer it from ordering.
    by_request = {s['id']: s for s in requests}
    by_attempt = {s['id']: s for s in attempts}
    result = []
    for retry in attempts:
        ref = retry['fields'].get('hov.advisor_retry_of')
        if not ref:
            continue
        request = by_request.get(retry['parent'])
        call = request['parent'] if request else None
        rejected = by_attempt.get(ref)
        elapsed = None
        if (rejected and ref != retry['id'] and retry['parent'] and rejected['parent'] == retry['parent']
                and rejected['fields'].get('http.response.status_code') == 400
                and rejected['end_ns'] <= retry['start_ns']):
            elapsed = retry['end_ns'] - rejected['end_ns']
        result.append({'request': retry['parent'], 'call': call if call in calls else None,
                       'rejected': ref, 'retry': retry['id'], 'retry_elapsed_ns': elapsed,
                       'retry_status': retry['fields'].get('http.response.status_code'),
                       'terminal': request['fields'].get('hov.terminal', 'unknown') if request else 'unknown'})
    return result


def explain(db: sqlite3.Connection, tid: str) -> dict:
    rows = db.execute('SELECT id,parent,name,start_ns,end_ns,fields FROM spans WHERE trace=? ORDER BY start_ns,id', (tid,))
    spans = [{'id': i, 'parent': p, 'name': n, 'start_ns': start, 'end_ns': end, 'fields': json.loads(fields)}
             for i, p, n, start, end, fields in rows]
    if not spans:
        raise ValueError('no such trace')
    ids = {s['id'] for s in spans}
    checks = {s['fields']['exit'] == 0 for s in spans if s['name'] == 'hov.verify'}
    run = next((s for s in spans if s['name'] == 'hov.run'), None)
    execution = 'unknown'
    if run:
        execution = 'failed' if run['fields']['exit'] else 'completed'
    verification = 'unknown'
    if checks:
        verification = 'mixed' if len(checks) > 1 else ('passed' if True in checks else 'failed')
    calls = {s['id'] for s in spans if s['name'] == 'claude_code.llm_request'}
    requests = [s for s in spans if s['name'] == 'hov.router.request']
    attempts = [s for s in spans if s['name'] == 'hov.router.attempt']
    attempted = {s['parent'] for s in attempts}
    return {
        'schema': 1, 'trace': tid, 'execution': execution, 'verification': verification,
        'orphans': sum(bool(s['parent']) and s['parent'] not in ids for s in spans),
        'unlinked_calls': len(calls.difference(s['parent'] for s in requests)),
        'requests_without_attempts': sum(s['id'] not in attempted for s in requests),
        'attempt_errors': sum(router_error(s['fields']) for s in attempts),
        'advisor_retries': advisor_retries(requests, attempts, calls),
        'cancellations': sum(s['fields'].get('hov.terminal') == 'client_cancelled' for s in requests),
        'request_errors': sum(router_error(s['fields']) for s in requests),
        'stream_errors': sum(s['fields'].get('hov.stream') is True and s['fields'].get('hov.terminal') == 'error'
                             for s in requests),
        'spans': spans,
    }


def router_error(fields: dict) -> bool:
    return fields.get('hov.terminal') == 'error' or fields.get('http.response.status_code', 0) >= 400


def failed_span(name: str, raw: str) -> bool:
    fields = json.loads(raw)
    if name in ROUTER:
        return router_error(fields) or fields.get('hov.terminal') == 'client_cancelled'
    if name in ('hov.run', 'hov.verify'):
        return fields['exit'] != 0
    return fields.get('success') is False


def summaries(db: sqlite3.Connection, failures: bool, limit: int) -> list:
    query = 'SELECT trace FROM spans GROUP BY trace'
    if failures:
        db.create_function('failed_span', 2, failed_span)
        query += ' HAVING max(failed_span(name, fields))'
    query += ' ORDER BY max(end_ns) DESC, trace LIMIT ?'
    results = []
    for (tid,) in db.execute(query, (limit,)):
        view = explain(db, tid)
        view['n_spans'] = len(view.pop('spans'))
        results.append(view)
    return results


def export(view: dict) -> dict:
    spans = []
    for row in view['spans']:
        attrs = []
        for key, value in row['fields'].items():
            kind = {int: 'intValue', str: 'stringValue', bool: 'boolValue'}[type(value)]
            attrs.append({'key': key, 'value': {kind: str(value) if type(value) is int else value}})
        s = {'traceId': view['trace'], 'spanId': row['id'], 'name': row['name'], 'attributes': attrs,
                 'startTimeUnixNano': str(row['start_ns']), 'endTimeUnixNano': str(row['end_ns'])}
        if row['parent']:
            s['parentSpanId'] = row['parent']
        spans.append(s)
    return {'resourceSpans': [{'scopeSpans': [{'scope': {'name': 'hov.observe', 'version': '1'}, 'spans': spans}]}]}


def run(a: argparse.Namespace, root: Callable[[], Path]) -> int:
    cmd = a.command[1:] if a.command[:1] == ['--'] else a.command
    if not cmd:
        raise ValueError('expected -- COMMAND [ARG ...]')
    sid = secrets.token_hex(8)
    env = os.environ.copy()
    if a.action == 'run':
        tid = secrets.token_hex(16)
        print(f'observe: trace {tid}', file=sys.stderr, flush=True)
        env['TRACEPARENT'] = f'00-{tid}-{sid}-01'
        env.pop('TRACESTATE', None)
    else:
        tid = identity(a.trace)
        with closing(open_store(root)) as db:
            if not db.execute('SELECT 1 FROM spans WHERE trace=?', (tid,)).fetchone():
                raise ValueError('no such trace')
    if a.action == 'verify':
        env.pop('TRACEPARENT', None)
        env.pop('TRACESTATE', None)
    start = time.time_ns()
    with subprocess.Popen(cmd, env=env) as child:
        try:
            exit_code = child.wait()
        except KeyboardInterrupt:
            # Ctrl-C also reaches the foreground child. Keep its own exit status.
            if child.poll() is None:
                import signal
                child.send_signal(signal.SIGINT)
            exit_code = child.wait()
    end = max(start, time.time_ns())
    try:
        with closing(open_store(root)) as db:
            record(db, [(tid, sid, None, 'hov.' + a.action, start, end, json.dumps({'exit': exit_code}))])
    except (OSError, sqlite3.Error, Conflict):
        print('observe: command finished but terminal evidence was lost', file=sys.stderr)
    return exit_code if exit_code >= 0 else 128 - exit_code


def main(argv: list[str], root: Callable[[], Path]) -> int:
    p = argparse.ArgumentParser(prog='hov observe')
    sub = p.add_subparsers(dest='action', required=True)
    listen = sub.add_parser('listen', help='receive OTLP/HTTP JSON on loopback until interrupted')
    listen.add_argument('--port', type=int, default=4318)
    for name in ('run', 'verify'):
        q = sub.add_parser(name, help='record process exit separately from model and stream outcomes')
        if name == 'verify':
            q.add_argument('trace')
        q.add_argument('command', nargs=argparse.REMAINDER)
    for name in ('explain', 'export'):
        sub.add_parser(name).add_argument('trace')
    for name in ('list', 'failures'):
        sub.add_parser(name).add_argument('--limit', type=int, default=20)
    a = p.parse_args(argv)
    try:
        if a.action in ('run', 'verify'):
            return run(a, root)
        with closing(open_store(root)) as db:
            if a.action == 'listen':
                if not 0 <= a.port <= 65535:
                    p.error('invalid port')
                with Receiver(db, a.port) as server:
                    print(json.dumps({'endpoint': f'http://127.0.0.1:{server.server_port}/v1/traces'}), flush=True)
                    server.serve_forever()
            elif a.action in ('explain', 'export'):
                view = explain(db, identity(a.trace))
                print(json.dumps(view if a.action == 'explain' else export(view)))
            else:
                if not 1 <= a.limit <= 200:
                    p.error('limit must be 1..200')
                print(json.dumps(summaries(db, a.action == 'failures', a.limit)))
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, sqlite3.Error, ValueError) as exc:
        p.error(str(exc))
