"""Opt-in recorder of traces and command results. Local, unless ENDPOINT names where results also go."""
from __future__ import annotations

import argparse
import difflib
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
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
LOCAL = {'hov.run', 'hov.verify'}
# A label its author chose, in characters a collector's filter can tell from text or a path.
LABEL = re.compile('[A-Za-z0-9][A-Za-z0-9._:-]{0,63}')
# What verify can say about a check: its flag, its key in the store, its key when sent.
LABELS = (('--name', 'check', 'hov.check'), ('--agent', 'agent', 'hov.checked_agent'))
ENDPOINT = 'HOV_OBSERVE_OTLP_ENDPOINT'
SEND_SECONDS = 2


class Conflict(Exception):
    pass


class NoTrace(Exception):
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


def open_store(root: Callable[[], Path], *, restore: bool = False) -> sqlite3.Connection:
    path = root() / 'observe-v1.db'
    os.close(os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600))
    db = sqlite3.connect(path, timeout=0.25)
    size = db.execute('PRAGMA page_size').fetchone()[0]
    # SQLite can pack identical rows less densely in checkpoint order than in arrival order.
    limit = (2 * MAX_BYTES if restore else MAX_BYTES) // size
    actual = db.execute(f'PRAGMA max_page_count={limit}').fetchone()[0]
    if actual > limit:
        db.execute('PRAGMA query_only=ON')
    db.execute('''CREATE TABLE IF NOT EXISTS spans(
        trace TEXT NOT NULL, id TEXT NOT NULL, parent TEXT, name TEXT NOT NULL,
        start_ns INTEGER NOT NULL, end_ns INTEGER NOT NULL, fields TEXT NOT NULL,
        PRIMARY KEY(trace,id)) WITHOUT ROWID''')
    return db


def record(db: sqlite3.Connection, rows: Iterable[tuple]) -> None:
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
        raise NoTrace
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


def failure(name: str, fields: dict) -> str | None:
    # A fixed reason built from stored fields only, never provider text; None when the span did not fail.
    if name in ROUTER:
        terminal = fields.get('hov.terminal')
        if terminal == 'client_cancelled':
            return None  # the router ranks a cancellation above the HTTP status it had already sent
        status = fields.get('http.response.status_code', 0)
        if status >= 400:
            return f'http {status}'
        return 'terminal error' if terminal == 'error' else None
    if name in LOCAL:
        return f"exit {fields['exit']}" if fields['exit'] != 0 else None
    if name == 'hov.check':
        return 'check failed' if fields['hov.result'] == 'failed' else None
    return 'success=false' if fields.get('success') is False else None


def failed_span(name: str, raw: str) -> bool:
    fields = json.loads(raw)
    # A cancelled request is not an error, but it still lists the trace among failures.
    cancelled = name in ROUTER and fields.get('hov.terminal') == 'client_cancelled'
    return failure(name, fields) is not None or cancelled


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


def attributes(fields: dict) -> list:
    attrs = []
    for key, value in fields.items():
        kind = {int: 'intValue', str: 'stringValue', bool: 'boolValue'}[type(value)]
        attrs.append({'key': key, 'value': {kind: str(value) if type(value) is int else value}})
    return attrs


def result(fields: dict) -> dict:
    named = {**fields, 'hov.exit': fields['exit'], 'hov.result': 'failed' if fields['exit'] else 'passed'}
    for _, stored, sent in LABELS:
        if stored in named:
            named[sent] = named.pop(stored)
    return named


def export(view: dict) -> dict:
    spans = []
    for row in view['spans']:
        attrs = attributes(result(row['fields']) if row['name'] in LOCAL else row['fields'])
        s = {'traceId': view['trace'], 'spanId': row['id'], 'name': row['name'], 'attributes': attrs,
                 'startTimeUnixNano': str(row['start_ns']), 'endTimeUnixNano': str(row['end_ns'])}
        if row['parent']:
            s['parentSpanId'] = row['parent']
        reason = failure(row['name'], row['fields'])
        if reason:
            s['status'] = {'code': 2, 'message': reason}  # STATUS_CODE_ERROR; viewers map it to an error level
        spans.append(s)
    return {'resourceSpans': [{'resource': {'attributes': attributes({'service.name': 'hov-observe'})},
                               'scopeSpans': [{'scope': {'name': 'hov.observe', 'version': '1'}, 'spans': spans}]}]}


def observed(results: dict[str, str], call: dict, end: int) -> dict:
    """One hov.check span for each check that checks.py read out of an ordinary Bash call."""
    trace, parent = current_span()
    known = {'session.id': call.get('session_id'), 'agent_id': call.get('agent_id'), 'tool_use_id': call.get('tool_use_id')}
    fields = {key: value for key, value in known.items() if isinstance(value, str) and LABEL.fullmatch(value)}
    took = call.get('duration_ms')
    start = end - int(took * 1_000_000) if isinstance(took, (int, float)) and 0 <= took < 86_400_000 else end
    return export({'trace': trace, 'spans': [
        {'id': secrets.token_hex(8), 'parent': parent, 'name': 'hov.check', 'start_ns': start, 'end_ns': end,
         'fields': {**fields, 'hov.check': label, 'hov.result': result}} for label, result in results.items()]})


def note(text: str) -> None:
    # Python exits 120 when it cannot flush stderr; the command's own status must survive that.
    try:
        os.write(2, f'observe: {text}\n'.encode())
    except OSError:
        pass


def post(url: str, payload: dict) -> str | None:
    """Send one OTLP/HTTP JSON batch. Returns why it did not arrive, in fixed words, or None."""
    import http.client
    import urllib.error
    import urllib.request

    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    if not url.startswith(('http://', 'https://')):
        return 'not an http or https URL'
    try:
        request = urllib.request.Request(url, json.dumps(payload).encode(), {'Content-Type': 'application/json'})
        # No proxy: the usual endpoint is a collector on this host.
        with urllib.request.build_opener(urllib.request.ProxyHandler({}), Stay).open(request, timeout=SEND_SECONDS) as reply:
            answer = json.loads(reply.read(65536) or b'{}')
        return 'the endpoint rejected it' if int((answer.get('partialSuccess') or {}).get('rejectedSpans') or 0) else None
    except urllib.error.HTTPError as exc:
        return f'http {exc.code}'
    except (AttributeError, TypeError, ValueError, OverflowError, RecursionError):
        return 'not an OTLP/HTTP JSON endpoint'
    except (OSError, http.client.HTTPException) as exc:
        reason = getattr(exc, 'reason', exc)
        kind = type(reason).__name__
        # A certificate error's text names the endpoint's host.
        return kind if kind.startswith('SSL') else getattr(reason, 'strerror', None) or kind


def send(payload: dict) -> None:
    url = os.environ.get(ENDPOINT)
    if not url:
        return
    why = ['no answer in time']
    # A socket timeout restarts with every byte and does not cover name lookup; the join bounds the whole call.
    worker = threading.Thread(target=lambda: why.append(post(url, payload)), daemon=True)
    worker.start()
    try:
        worker.join(SEND_SECONDS)
    except KeyboardInterrupt:
        why[0] = 'interrupted'
    if why[-1]:
        note(f'result not sent to {ENDPOINT}: {why[-1]}')


MAX_SNAPSHOT = 3 * MAX_BYTES
JOURNAL_PREFIX = b'{"hov.journal":1,"spans":'


def validate_row(values: list) -> None:
    tid, sid, parent, name, start, end, fields = values
    if (identity(tid) != tid or identity(sid, 16) != sid or parent == sid or
            (parent is not None and identity(parent, 16) != parent) or
            type(start) is not int or type(end) is not int or number(start) > number(end) or
            not isinstance(fields, dict)):
        raise ValueError('invalid journal row')
    if name in LOCAL:
        labels = {key: value for key, value in fields.items() if key != 'exit'}
        if (type(fields.get('exit')) is not int or not -2**31 <= fields['exit'] < 2**32
                or not set(labels) <= {stored for _, stored, _ in LABELS}
                or not all(isinstance(value, str) and LABEL.fullmatch(value) for value in labels.values())
                or (name == 'hov.run' and (parent is not None or labels))):
            raise ValueError('invalid local outcome')
    elif name not in NAMES or safe_fields({'name': name, 'attributes': attributes(fields)}) != fields:
        raise ValueError('invalid journal attributes')


def snapshot(db: sqlite3.Connection, path: Path) -> dict:
    digest = hashlib.sha256()
    started = time.monotonic()

    def check_busy(status: int, remaining: int, total: int) -> None:
        # SQLite retries BUSY/LOCKED beyond the connection timeout and restarts after writes.
        elapsed = time.monotonic() - started
        if (status in (5, 6) and elapsed >= 2) or (remaining and elapsed >= 10):
            raise ValueError('journal busy; retry snapshot')

    # Short steps release SQLite's read lock between page batches so writers can commit.
    with closing(sqlite3.connect(':memory:')) as copy:
        db.backup(copy, pages=16, progress=check_busy, sleep=0.05)
        if copy.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('journal integrity check failed')
        count, traces = copy.execute('SELECT sum(n), count(*) FROM (SELECT count(*) n FROM spans GROUP BY trace)').fetchone()
        if not count:
            raise ValueError('no spans to snapshot; check HOV_STATE_DIR')
        with tempfile.NamedTemporaryFile(dir=path.parent) as out:
            header = JOURNAL_PREFIX + str(count).encode() + b'}\n'
            out.write(header)
            digest.update(header)
            rows = copy.execute('SELECT trace,id,parent,name,start_ns,end_ns,fields FROM spans ORDER BY trace,id')
            for *keys, raw in rows:
                values = [*keys, json.loads(raw)]
                validate_row(values)
                line = (json.dumps(values, sort_keys=True, separators=(',', ':')) + '\n').encode()
                out.write(line)
                digest.update(line)
            if out.tell() > MAX_SNAPSHOT:
                raise ValueError('snapshot too large')
            out.flush()
            os.fsync(out.fileno())
            os.link(out.name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    return {'traces': traces, 'spans': count, 'sha256': digest.hexdigest()}


def journal_rows(source: io.BytesIO) -> Iterator[tuple]:
    header = re.fullmatch(re.escape(JOURNAL_PREFIX) + rb'([1-9][0-9]*)\}\n', source.readline(64))
    if not header:
        raise ValueError('invalid journal header')
    previous = ('', '')
    for _ in range(int(header[1])):
        line = source.readline(4096)
        if not line.endswith(b'\n'):
            raise ValueError('missing or oversized journal row')
        values = json.loads(line)
        validate_row(values)
        key = (values[0], values[1])
        if key <= previous:
            raise ValueError('duplicate or unordered journal row')
        previous = key
        yield (*values[:-1], json.dumps(values[-1], sort_keys=True))
    if source.read(1):
        raise ValueError('trailing journal data')


def replay(db: sqlite3.Connection, path: Path, expected: str) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as inp:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('expected a regular snapshot file')
        data = inp.read(MAX_SNAPSHOT + 1)
    if len(data) > MAX_SNAPSHOT or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('snapshot too large or SHA-256 mismatch')
    before = db.total_changes
    try:
        record(db, journal_rows(io.BytesIO(data)))
    except Conflict:
        raise ValueError('snapshot conflicts with stored span; no rows replayed') from None
    except (KeyError, TypeError, AttributeError, RecursionError, ValueError):
        raise ValueError('invalid snapshot; no rows replayed') from None
    return {'inserted': db.total_changes - before, 'sha256': expected}


def current_span() -> tuple[str, str]:
    # Claude Code gives each Bash command the ID of the exact tool call that ran it.
    found = re.fullmatch('(?!ff)[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}', os.environ.get('TRACEPARENT', ''))
    if not found:
        raise ValueError('no current trace: TRACEPARENT is not set here. Record the work first, then check it:\n'
                         '  hov observe run -- COMMAND\n'
                         '  hov observe verify TRACE -- CHECK    (run prints TRACE)')
    return identity(found[1]), identity(found[2], 16)


def target(trace: str | None, root: Callable[[], Path]) -> tuple[str, str | None]:
    """The trace a check belongs to, and the span in it that the check hangs from."""
    if trace is None:
        return current_span()
    try:
        tid = identity(trace)
    except ValueError:
        raise ValueError(f'{trace!r} is not a trace ID. To check work done in this session, put -- before the check:\n'
                         '  hov observe verify --name NAME -- CHECK') from None
    with closing(open_store(root)) as db:
        spans = db.execute("SELECT id, name='hov.run' FROM spans WHERE trace=? ORDER BY 2 DESC, start_ns", (tid,)).fetchall()
    if not spans:
        raise ValueError(no_trace(root))
    return tid, spans[0][0] if spans[0][1] else None


def no_trace(root: Callable[[], Path]) -> str:
    return (f'no such trace in {root() / "observe-v1.db"}\n'
            '  hov observe list    shows the traces in this store; HOV_STATE_DIR selects another one')


def run(a: argparse.Namespace, root: Callable[[], Path]) -> int:
    if not a.command:
        raise ValueError(f'expected a command after --, for example: hov observe {a.action} -- pytest -q')
    sid = secrets.token_hex(8)
    env = os.environ.copy()
    fields: dict[str, Any] = {}
    parent = None
    if a.action == 'run':
        tid = secrets.token_hex(16)
        print(f'observe: trace {tid}', file=sys.stderr, flush=True)
        env['TRACEPARENT'] = f'00-{tid}-{sid}-01'
    else:
        for flag, stored, _ in LABELS:
            value = getattr(a, flag[2:])
            if value is not None:
                if not LABEL.fullmatch(value):
                    raise ValueError(f'{flag} takes up to 64 letters, digits and . _ : - (no spaces or paths), '
                                     'for example: --name unit-tests')
                fields[stored] = value
        tid, parent = target(a.trace, root)
        env.pop('TRACEPARENT', None)
    env.pop('TRACESTATE', None)
    start = time.time_ns()
    with subprocess.Popen(a.command, env=env) as child:
        try:
            exit_code = child.wait()
        except KeyboardInterrupt:
            # Ctrl-C also reaches the foreground child. Keep its own exit status.
            if child.poll() is None:
                import signal
                child.send_signal(signal.SIGINT)
            exit_code = child.wait()
    end = max(start, time.time_ns())
    fields['exit'] = exit_code
    name = 'hov.' + a.action
    try:
        with closing(open_store(root)) as db:
            record(db, [(tid, sid, parent, name, start, end, json.dumps(fields, sort_keys=True))])
    except (OSError, sqlite3.Error, Conflict):
        note('command finished but terminal evidence was lost')
    send(export({'trace': tid, 'spans': [
        {'id': sid, 'parent': parent, 'name': name, 'start_ns': start, 'end_ns': end, 'fields': fields}]}))
    return exit_code if exit_code >= 0 else 128 - exit_code


ACTIONS = {
    'run': 'run a command under a new trace and record its exit status',
    'verify': 'run a separate check and record whether it passed, on this session or on a trace from run',
    'list': 'summarize the most recent traces in the local store',
    'failures': 'like list, but only traces with an error, a cancellation or a failed check',
    'explain': 'print one trace as JSON: execution, verification and every span',
    'export': 'print one trace as OTLP JSON for another viewer',
    'listen': 'receive OTLP/HTTP JSON on loopback until interrupted',
    'snapshot': 'write a new private checkpoint of every recorded span',
    'replay': 'merge a trusted checkpoint atomically, without replacing any spans',
}
# Words that spelling alone does not lead back to a command.
GUESSES = {'show': 'explain', 'get': 'explain', 'view': 'explain', 'ls': 'list', 'summary': 'list', 'status': 'list',
           'report': 'list', 'errors': 'failures', 'check': 'verify', 'test': 'verify', 'exec': 'run', 'serve': 'listen',
           'backup': 'snapshot', 'restore': 'replay', 'import': 'replay'}
FLAGS = {'--agent': 'verify', '--help': 'COMMAND', '--limit': 'list', '--name': 'verify', '--port': 'listen', '--sha256': 'replay'}
EPILOG = f"""examples:
  hov observe verify --name unit-tests -- pytest -q     record a check on the tool call that runs it
  hov observe verify --agent ID -- pytest -q            the same, for work a helper agent did
  hov observe run -- make build                         record a command under a new trace
  hov observe verify TRACE -- ./check-build.sh          check that command; run printed TRACE

output and exit status:
  JSON goes to stdout, diagnostics to stderr. run and verify exit with the command's own status;
  every other command exits 0, or 2 for a mistake in how it was called.

environment:
  {ENDPOINT}   also send each run and verify result to this OTLP/HTTP JSON traces URL.
                              The command, its arguments and its output are never sent.
  HOV_STATE_DIR               the folder that holds the local store, observe-v1.db
"""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        wrong = re.match('unrecognized arguments: (--[a-z0-9-]+)', message)
        near = difflib.get_close_matches(wrong[1], FLAGS, 1) if wrong else []
        if near == [message.split()[2].split('=')[0]]:
            message += f'\n  {near[0]} is an option of: hov observe {FLAGS[near[0]]}'
        elif near:
            message += f'\n  did you mean {near[0]}?'
        super().error(message)


def split_command(argv: list[str]) -> tuple[list[str], list[str]]:
    """Our own options and trace, then the command, whose arguments argparse must never read."""
    at, trace, seen = 1, argv[0] == 'verify', False
    while at < len(argv):
        label = argv[at].split('=')[0] in {flag for flag, _, _ in LABELS}
        if argv[at] == '--':
            return argv[:at], argv[at + 1:]
        if label or (argv[at].startswith('-') and not seen):
            at += 2 if label and '=' not in argv[at] else 1
        elif trace and not seen:
            at, seen = at + 1, True
        else:
            break
    return argv[:at], argv[at:]


def main(argv: list[str], root: Callable[[], Path]) -> int:
    p = Parser(prog='hov observe', usage='hov observe COMMAND ...', epilog=EPILOG,
               description='Record whether agent work succeeded and whether a separate check passed.',
               formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='action', prog='hov observe', required=True, metavar='COMMAND', title='commands')
    q = {name: sub.add_parser(name, help=text, description=text[0].upper() + text[1:] + '.', allow_abbrev=False)
         for name, text in ACTIONS.items()}
    q['listen'].add_argument('--port', type=int, default=4318)
    q['run'].usage = 'hov observe run -- COMMAND [ARG ...]'
    q['verify'].usage = 'hov observe verify [--name NAME] [--agent ID] [TRACE] -- COMMAND [ARG ...]'
    q['verify'].add_argument('--name', help='a short label for the check, for example unit-tests')
    q['verify'].add_argument('--agent', metavar='ID',
                             help='the helper agent whose work this checks: the agent ID its launch returned')
    q['verify'].add_argument('trace', nargs='?', metavar='TRACE',
                             help='the trace that run printed; without it, the tool call this runs in (TRACEPARENT)')
    for name in ('explain', 'export'):
        q[name].add_argument('trace', metavar='TRACE')
    for name in ('list', 'failures'):
        q[name].add_argument('--limit', type=int, default=20, help='1 to 200 (default 20)')
    q['snapshot'].add_argument('file', type=Path)
    q['replay'].add_argument('file', type=Path)
    q['replay'].add_argument('--sha256', required=True, help='digest from the trusted snapshot receipt')
    if not argv:
        p.print_help(sys.stderr)
        return 2
    if argv[0] not in ACTIONS and not argv[0].startswith('-'):
        near = [GUESSES[argv[0]]] if argv[0] in GUESSES else difflib.get_close_matches(argv[0], ACTIONS, 1)
        p.error(f'unknown command {argv[0]!r}' + (f'\n  did you mean: hov observe {near[0]}' if near else '')
                + '\n  every command: hov observe --help')
    command: list[str] = []
    if argv[0] in ('run', 'verify'):
        argv, command = split_command(argv)
    a = p.parse_args(argv)
    a.command = command
    try:
        if a.action in ('run', 'verify'):
            return run(a, root)
        with closing(open_store(root, restore=a.action == 'replay')) as db:
            if a.action == 'listen':
                if not 0 <= a.port <= 65535:
                    p.error('invalid port')
                with Receiver(db, a.port) as server:
                    print(json.dumps({'endpoint': f'http://127.0.0.1:{server.server_port}/v1/traces'}), flush=True)
                    server.serve_forever()
            elif a.action == 'snapshot':
                print(json.dumps(snapshot(db, a.file)))
            elif a.action == 'replay':
                print(json.dumps(replay(db, a.file, a.sha256)))
            elif a.action in ('explain', 'export'):
                try:
                    view = explain(db, identity(a.trace))
                except NoTrace:
                    raise ValueError(no_trace(root)) from None
                print(json.dumps(view if a.action == 'explain' else export(view)))
            else:
                if not 1 <= a.limit <= 200:
                    p.error('limit must be 1..200')
                print(json.dumps(summaries(db, a.action == 'failures', a.limit)))
                if not db.execute('SELECT 1 FROM spans LIMIT 1').fetchone():
                    print(f'observe: {root() / "observe-v1.db"} holds no traces. HOV_STATE_DIR selects another store; '
                          'traces that a client sends to its own endpoint are read there, not here.', file=sys.stderr)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, sqlite3.Error, ValueError) as exc:
        p.error(str(exc))
