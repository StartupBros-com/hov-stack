"""Private, offline Kaggle scripts. A push creates a persistent version, not a VM.

Bind one unpredictable notebook to each job *before* calling push. Never repeat
that call on a lost reply. The provider ends the run; there is no lease to sweep.
Only the declared files and argv travel. No datasets, shell credentials or URLs.
"""
import base64
import csv
import io
import json
import math
import os
import re
import secrets
import shlex
import subprocess
import tempfile
import time
from pathlib import Path


class Unavailable(RuntimeError):
    """A read failed. Not proof that a submitted job did not run."""


MAX_INPUT = 512 * 1024  # inline in a script, not a dataset upload
SHAPES = {'T4': ('GPU', 'NvidiaTeslaT4', 12), 'TPUV5E8': ('TPU', 'TpuV5E8', 9)}
POLL = 10


def call(v, *args, timeout=45):
    # Do not echo a vendor traceback: it can contain a signed download URL.
    try:
        p = subprocess.run([*shlex.split(v['tool']), *args], check=False, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors='replace', timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable(f'Kaggle {args[0]}: {type(exc).__name__}') from exc
    if p.returncode:
        reason = next((s for s in ('verification', 'quota', '401', '403', '404', '429', 'authentication')
                       if s in (p.stdout + p.stderr).lower()), f'exit {p.returncode}')
        raise Unavailable(f'Kaggle {args[0]}: {reason}; check the configured CLI')
    return p.stdout.strip()


def quota(v):
    rows = {}
    try:
        for row in csv.DictReader(io.StringIO(call(v, 'quota', '--csv'))):
            resource = row['resource']
            if resource not in ('GPU', 'TPU'):
                continue
            hours = {k: float(row[k].rstrip('h')) for k in ('used', 'remaining', 'total')}
            if not all(math.isfinite(n) and 0 <= n <= hours['total'] for n in hours.values()):
                raise ValueError
            rows[resource] = {**hours, 'refresh': row['refreshAt']}
        if not rows:
            raise ValueError
    except (csv.Error, KeyError, AttributeError, TypeError, ValueError) as exc:
        raise Unavailable('cannot read weekly hours from Kaggle quota --csv') from exc
    return rows


def credits(v, _now):
    try:
        return [{'what': f'weekly {kind} hours', 'amount': f"{q['remaining']:g} of {q['total']:g} h left; resets {q['refresh']}",
                 'source': 'Kaggle quota', 'hours': q} for kind, q in quota(v).items()], []
    except Unavailable as exc:
        return [{'what': 'Kaggle quota', 'error': str(exc)}], [str(exc)]


def fit(card, seconds, q):
    resource, _, limit = SHAPES[card]
    if not 1 <= seconds <= limit * 3600:
        return f'{card} takes 1 second to {limit}h on Kaggle'
    if resource not in q:
        return f'no {resource} hours reported'
    left = q[resource]['remaining']
    if seconds > left * 3600:
        return f'only {left:g} {resource} hours left until {q[resource]["refresh"]}'
    return None


def prices(v, key, names, token, args):
    card = {'t4': 'T4', 'teslat4': 'T4', 'tpuv5e8': 'TPUV5E8'}.get(key)
    if not card:
        return ([], []), []
    try:
        q = quota(v)
    except Unavailable as exc:
        return ([], [str(exc)]), []
    reason = fit(card, args.duration or 1, q)
    return ([], []), [{'venue': v['name'], 'shape': card, 'billing_surface': 'weekly_hours',
                       'hours': q.get(SHAPES[card][0]), 'reason': reason,
                       'run_flags': f'--accelerator {card}', 'devices': 2 if card == 'T4' else 8}]


# Run in scratch, outside the notebook's saved working directory. Publish a
# short, nonce-bound manifest last. Provider COMPLETE alone is not success.
WORKER = r'''
import base64, hashlib, json, os, shutil, subprocess, tempfile
from pathlib import Path

def digest(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for chunk in iter(lambda: f.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()

def execute(j, m):
    if j['card'] == 'T4':
        cards = subprocess.check_output(['nvidia-smi', '--query-gpu=name', '--format=csv,noheader'], text=True).splitlines()
        m['hardware'] = cards
        if len(cards) < 2 or not all('T4' in c.split() for c in cards[:2]):
            raise RuntimeError('Kaggle did not supply two T4 GPUs')
    else:
        # Release the TPU runtime before launching another JAX process.
        probe = "import jax,json; print(json.dumps([d.device_kind for d in jax.devices('tpu')]))"
        devices = json.loads(subprocess.check_output(['python3', '-c', probe], text=True).splitlines()[-1])
        m['hardware'] = devices
        if len(devices) != 8 or not all(d.lower() in ('tpu v5 lite', 'tpu v5e', 'tpu v5 lite podslice') for d in devices):
            raise RuntimeError('Kaggle did not supply a v5e-8 TPU slice')
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in j['files'].items():
            (Path(tmp) / name).write_bytes(base64.b64decode(data))
        with tempfile.TemporaryFile() as log:
            try:
                p = subprocess.run(j['argv'], cwd=tmp, timeout=j['timeout'], stdout=log, stderr=subprocess.STDOUT)
                m['exit_code'] = p.returncode
            except subprocess.TimeoutExpired:
                m['state'] = 'timeout'
                return
            finally:
                log.seek(max(0, log.tell() - 65536))
                m['log'] = log.read().decode('utf-8', 'replace')
        if p.returncode:
            m['reason'] = 'command exited with %s' % p.returncode
            return
        for i, name in enumerate(j['outputs']):
            src = Path(tmp) / name
            if not src.is_file() or src.is_symlink():
                raise RuntimeError('missing or unsafe output: ' + name)
            dst = Path('result-%d.bin' % i)
            shutil.copyfile(src, dst)
            m['hashes'].append(digest(dst))
        m['state'] = 'succeeded'

m = {'nonce': JOB['nonce'], 'state': 'failed', 'hashes': []}
try:
    execute(JOB, m)
except Exception as e:
    m['reason'] = str(e)[:500]
Path('receipt.json').write_text(json.dumps(m))
'''


def prepare(spec):
    card = (spec['accelerator'] or '').upper()
    if card not in SHAPES:
        raise ValueError('Kaggle needs --accelerator T4 (two cards) or TPUV5E8')
    if any(spec[k] for k in ('gpu', 'high_mem', 'platform', 'needs', 'datasets', 'checkpoint_id', 'checkpoint_gen', 'ttl_seconds')):
        raise ValueError('use Colab for custom hardware requirements, datasets, checkpoints or --ttl')
    if spec['cores'] < 1 or spec['cores'] > 4 or spec['mem_bytes'] > 28 * 2**30 or spec['gpu_mem_bytes'] > (15 * 2**30 if card == 'T4' else 0):
        raise ValueError('Kaggle job exceeds the available cores or memory; T4 memory is per card')
    files = {}
    outputs = spec['outputs']
    names = [Path(p).name for p in spec['inputs']] + outputs
    if len({n.casefold() for n in names}) != len(names) or not all(re.fullmatch(r'[\w][\w .-]{0,199}', n) for n in names):
        raise ValueError('use distinct, plain input and output file names, not directories')
    left = MAX_INPUT
    for raw in spec['inputs']:
        p = Path(raw)
        if p.is_symlink() or not p.is_file() or p.suffix.lower() in ('.pem', '.key', '.p12', '.env'):
            raise ValueError('Kaggle takes ordinary non-secret files only')
        with p.open('rb') as f:
            data = f.read(left + 1)
        left -= len(data)
        if left < 0:
            raise ValueError('over 512 KiB of inline inputs; use Colab')
        files[p.name] = base64.b64encode(data).decode('ascii')
    return {'files': files, 'outputs': outputs, 'argv': spec['argv'], 'timeout': spec['timeout'], 'card': card}


def root(store, v):
    return store.state_root().parent / 'kaggle' / v['account']


def path(store, v, key):
    if not store.JOB_ID_RE.fullmatch(key):
        raise ValueError('use a short alphanumeric job id (also . _ -)')
    return root(store, v) / (key + '.json')


def has_job(store, v, key):
    return bool(store.JOB_ID_RE.fullmatch(key) and path(store, v, key).exists())


def records(store, v):
    return [json.loads(p.read_text()) for p in root(store, v).glob('*.json')]


def push(v, doc, payload):
    slug = doc['kernel'].split('/')[1]
    shape = SHAPES[payload['card']][1]
    meta = {'id': doc['kernel'], 'title': slug.replace('-', ' '), 'code_file': 'main.py',
            'language': 'python', 'kernel_type': 'script', 'is_private': True, 'enable_internet': False,
            'enable_gpu': payload['card'] == 'T4', 'machine_shape': shape}
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / 'kernel-metadata.json').write_text(json.dumps(meta))
        (Path(tmp) / 'main.py').write_text('JOB = ' + repr(dict(payload, nonce=doc['nonce'])) + '\n' + WORKER)
        return call(v, 'kernels', 'push', '-p', tmp, '--accelerator', shape, '--timeout', str(doc['timeout']), timeout=120)


def submit(store, v, spec, payload, hours):
    key = spec['key']
    record = path(store, v, key)
    fingerprint = store.request_fingerprint(payload)
    if not record.exists():
        reason = fit(payload['card'], payload['timeout'], hours)
        if reason:
            raise ValueError(reason)
        slug = 'batch-' + secrets.token_hex(12)
        doc = {'id': key, 'venue': v['name'], 'kernel': v['account'] + '/' + slug, 'nonce': secrets.token_hex(16),
               'fingerprint': fingerprint, 'created': int(time.time()), 'timeout': spec['timeout'],
               'outputs': spec['outputs'], 'accelerator': payload['card'], 'state': 'starting'}
        try:
            store._publish_exclusive_json(record, doc)
        except FileExistsError:
            pass
        else:
            try:
                reply = push(v, doc, payload)
            except (Unavailable, OSError) as exc:
                return uncertain(doc, str(exc))
            if not re.search(r'Kernel version\s+1 successfully pushed\b', reply, re.IGNORECASE):
                return uncertain(doc, 'Kaggle did not confirm version 1')
            if spec['detach']:
                return doc
    doc = json.loads(record.read_text())
    if doc['fingerprint'] != fingerprint:
        raise ValueError('this key belongs to different work; use another --key')
    misses = 0
    while True:
        result = status(store, v, key)
        misses = misses + 1 if result['state'] == 'unknown' else 0
        if spec['detach'] or misses >= 3 or result['state'] not in ('starting', 'running', 'unknown'):
            return result
        if time.time() >= doc['created'] + doc['timeout'] + 600:
            return uncertain(doc, 'still waiting for Kaggle')
        time.sleep(POLL)


def uncertain(doc, reason):
    return {**doc, 'state': 'unknown', 'reason': reason + '; do not resubmit',
            'next': f"compute-pool job-status {doc['id']} --venue {doc['venue']}"}


def download(v, doc, target, pattern):
    call(v, 'kernels', 'output', doc['kernel'] + '/1', '-p', str(target), '--file-pattern', pattern, '-q', timeout=600)


def status(store, v, key):
    record = path(store, v, key)
    if not record.exists():
        return {'id': key, 'venue': v['name'], 'state': 'unknown', 'reason': 'no job called ' + key}
    doc = json.loads(record.read_text())
    if doc['state'] not in ('starting', 'running'):
        return doc
    try:
        remote = call(v, 'kernels', 'status', doc['kernel'] + '/1')
        match = re.search(r'has status "(?:\w+\.)?(queued|pending|running|complete|error|cancelled|canceled|failed)"', remote, re.IGNORECASE)
        if not match:
            return uncertain(doc, 'unrecognized Kaggle status')
        state = match[1].lower()
        if state in ('queued', 'pending', 'running'):
            return {**doc, 'state': 'running' if state == 'running' else 'starting'}
        if state != 'complete':
            doc.update(state='cancelled' if state.startswith('cancel') else 'failed', reason='Kaggle: ' + state)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                download(v, doc, tmp, r'^receipt\.json$')
                receipt = json.loads((Path(tmp) / 'receipt.json').read_text())
            if (not isinstance(receipt, dict) or receipt.get('nonce') != doc['nonce'] or
                    receipt.get('state') not in ('succeeded', 'failed', 'timeout') or
                    receipt['state'] == 'succeeded' and (receipt.get('exit_code') != 0 or
                        not isinstance(receipt.get('hashes'), list) or len(receipt['hashes']) != len(doc['outputs']) or
                        not all(isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h) for h in receipt['hashes']))):
                return uncertain(doc, 'wrong or incomplete Kaggle receipt')
            doc.update({k: receipt[k] for k in ('state', 'reason', 'log', 'hardware', 'exit_code', 'hashes') if k in receipt})
        store._atomic_write_json(record, doc)
        return doc
    except (Unavailable, OSError, ValueError, TypeError) as exc:
        return uncertain(doc, str(exc))


def job(store, v, args):
    doc = status(store, v, args.key)
    verb = args.verb
    log = doc.pop('log', '')
    if verb == 'job-cancel' and doc['state'] in ('starting', 'running', 'unknown') and doc.get('kernel'):
        return {**doc, 'state': 'refused', 'reason': 'CLI cannot cancel: stop the session on Kaggle or let its timeout end it',
                'next': 'https://www.kaggle.com/code/' + doc['kernel']}
    if verb == 'job-logs':
        doc['stdout'] = log or 'Logs are available when the script exits.'
    if verb != 'job-result' or doc['state'] != 'succeeded' or not args.into:
        return doc
    dest = Path(args.into)
    if dest.exists() or dest.is_symlink():
        raise ValueError('use a new --into directory')
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        if doc['outputs']:
            download(v, doc, tmp, r'^result-[0-9]+\.bin$')
        for i, digest in enumerate(doc['hashes']):
            f = Path(tmp) / f'result-{i}.bin'
            if f.is_symlink() or not f.is_file() or store.sha256_file(f) != digest:
                raise Unavailable('output missing or SHA-256 mismatch')
        # Same filesystem: avoid a second copy or a half-written result file.
        dest.mkdir(mode=0o700)
        for i, name in enumerate(doc['outputs']):
            os.link(Path(tmp) / f'result-{i}.bin', dest / name)
    return {**doc, 'directory': str(dest)}
