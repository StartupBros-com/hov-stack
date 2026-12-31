"""Bring one Vast directory home before anyone combines it with other results."""

import contextlib
import hashlib
import json
import os
import signal
import stat
import subprocess
import tempfile
import time
from pathlib import Path

MAX_BYTES = 8 << 30
MAX_ENTRIES = 65536
MAX_METADATA = 16 << 20

# Only the local receiver writes files. The sender has no say over local
# permissions, links, extraction commands or how much space to allocate.
SENDER = r'''
import json, os, stat, sys
out = sys.stdout.buffer
os.chdir(root)
def fail(exc):
    raise exc
for folder, dirs, files in os.walk('.', onerror=fail):
    for name in dirs + files:
        path = os.path.join(folder, name)
        info = os.lstat(path)
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            continue
        size = None if stat.S_ISDIR(info.st_mode) else info.st_size
        out.write(json.dumps([os.path.relpath(path), size]).encode() + b'\n')
        if size is not None:
            with open(path, 'rb') as source:
                while size:
                    block = source.read(min(size, 1 << 20))
                    if not block: raise SystemExit(1)
                    out.write(block)
                    size -= len(block)
                if source.read(1): raise SystemExit(1)
out.write(b'end\n')
'''


def arguments(parser):
    parser.description = (
        'Copy a finished, single-origin directory over vast-ssh (Python 3 on the worker). Each call creates a new '
        'private folder under --into, with files/ and a separate origin.json. Never merges or deletes. '
        'Up to 8 GiB and 65536 entries per return. For pricing, supply all four check options. Never score an already shared bank.'
    )
    parser.add_argument('source', metavar='INSTANCE:DIR', help='numeric Vast instance ID and a remote directory')
    parser.add_argument('--into', required=True, type=Path, help='local parent for the snapshots')
    parser.add_argument('--solver', type=Path, help='local, frozen solver or kit used for this run')
    parser.add_argument('--starts', type=Path, help='local, frozen starting inputs (file or directory)')
    parser.add_argument('--check', type=Path, help='trusted local executable: CHECK FILES STARTS must verify the entire return and print JSON case-to-gain scores')
    parser.add_argument('--since', help='first UTC rental day for pricing, YYYY-MM-DD')
    parser.add_argument('--json', action='store_true')


def sha(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('expected a regular file, not a link or device')
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def manifest(root):
    """File hashes for the receipt; typed, mode-sensitive identity for comparisons."""
    def unreadable(exc):
        raise exc

    if root.is_symlink():
        raise ValueError('unexpected link')
    files, entries = {}, []
    if root.is_dir():
        for folder, dirs, names in os.walk(root, onerror=unreadable):
            path = Path(folder)
            if any((path / d).is_symlink() for d in dirs):
                raise ValueError('unexpected directory link')
            entries.append((str(path.relative_to(root)), 'dir', stat.S_IMODE(path.stat().st_mode)))
            for name in names:
                child = path / name
                key = str(child.relative_to(root))
                files[key] = sha(child)
                entries.append((key, 'file', stat.S_IMODE(child.stat().st_mode), files[key]))
    else:
        files['.'] = sha(root)
        entries.append(('.', 'file', stat.S_IMODE(root.stat().st_mode), files['.']))
    identity = hashlib.sha256(json.dumps(['v2', sorted(entries)]).encode()).hexdigest()
    return files, identity


def fingerprint(path):
    files, identity = manifest(path)
    if not files:
        raise ValueError('empty solver or starting directory')
    return identity


def references(args):
    info = {}
    if args.solver:
        info['build'] = fingerprint(args.solver)
    if args.starts:
        info['starts'] = fingerprint(args.starts)
    if args.check:
        info['checker'] = fingerprint(args.check)
        info['target'] = hashlib.sha256((info['starts'] + info['checker']).encode()).hexdigest()
    return info


def distinct(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('checker repeated a case')
    return result


def room(folder, size=0):
    fs = os.statvfs(folder)
    if fs.f_bavail * fs.f_frsize < size + (1 << 30) or (fs.f_files and fs.f_favail < 1024):
        raise ValueError('insufficient free space or inodes for this return')


def unpack(stream, incoming, progress=lambda: None):
    """Charge the entire stream, including directories, before each write."""
    remaining, metadata = MAX_BYTES, MAX_METADATA
    for i in range(MAX_ENTRIES + 1):
        progress()
        line = stream.readline(8193)
        if not line:
            raise EOFError
        if line == b'end\n':
            return
        metadata -= len(line)
        if len(line) > 8192 or metadata < 0 or i == MAX_ENTRIES:
            raise ValueError('return exceeds entry or metadata limit')
        header = json.loads(line)
        if not isinstance(header, list) or len(header) != 2 or not isinstance(header[0], str):
            raise ValueError('invalid return header')
        name, size = header
        parts = name.split('/')
        if len(parts) > 128 or any(p in ('', '.', '..') for p in parts) or '\\' in name:
            raise ValueError('invalid return path')
        # Never create implicit parents. Each directory consumes an entry and
        # each path must be new inside our private, initially empty directory.
        path = incoming / name
        if size is not None and (type(size) is not int or not 0 <= size <= remaining):
            raise ValueError('invalid size or return exceeds byte limit')
        room(incoming, size or 0)
        if size is None:
            path.mkdir(mode=0o700)
            continue
        remaining -= size
        with path.open('xb') as dest:
            while size:
                progress()
                block = stream.read(min(size, 1 << 20))
                if not block:
                    raise EOFError
                dest.write(block)
                size -= len(block)


@contextlib.contextmanager
def output_of(command, env, source=subprocess.DEVNULL):
    """Bound reads as well as process exit. Called only on the CLI main thread."""
    def expired(signum, frame):
        raise subprocess.TimeoutExpired(command, 3600)

    with subprocess.Popen(command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env) as proc:
        previous = signal.signal(signal.SIGALRM, expired)
        signal.alarm(3600)
        try:
            yield proc.stdout
            if proc.wait():
                raise ValueError(f'command failed (exit {proc.returncode})')
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
            if proc.poll() is None:
                proc.kill()


def transfer(ssh, instance, remote, incoming, relay):
    room(incoming)
    env = os.environ.copy()
    env.pop('VAST_SSH_URL', None)  # a stale shell override could name a different rental
    deadline = time.monotonic() + 3600

    def progress():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired('pull', 3600)
        signal.setitimer(signal.ITIMER_REAL, min(120, remaining))

    with tempfile.TemporaryFile() as source:
        source.write(f'root = {remote!a}\n{SENDER}'.encode('ascii'))
        for attempt in range(2):
            source.seek(0)
            try:
                with output_of([ssh, instance, 'python3', '-I', '-'], env, source) as stream:
                    unpack(stream, incoming, progress)
                return
            except (EOFError, subprocess.TimeoutExpired):
                # Retry a broken connection only before any payload was staged.
                url = relay(instance) if not attempt and not any(incoming.iterdir()) else None
                if not url:
                    raise ValueError(f'incomplete transfer; kept {incoming} without a receipt') from None
                env['VAST_SSH_URL'] = url


def receive(args, ssh, sets, outcomes, now, relay):
    instance, _, remote = args.source.partition(':')
    outcomes.validate_instance(instance)
    if not remote or remote.startswith(':') or any(ord(c) < 32 or c in '*?[]\\' for c in remote):
        raise ValueError('use INSTANCE:DIR with a single remote directory, without glob characters or backslashes')
    if args.check or args.since is not None:
        if not all((args.check, args.since, args.starts, args.solver)):
            raise ValueError('pricing needs --check, --since, --starts and --solver')
        outcomes.validate_since(args.since, now[:10])
        if not args.check.is_file() or not os.access(args.check, os.X_OK):
            raise ValueError('--check must be an executable on this machine')
    refs = references(args)
    parent = args.into.resolve()
    if any(parent.is_relative_to(path.resolve()) for path in (args.starts, args.solver) if path):
        raise ValueError('keep --into outside the solver and starting inputs')
    parent.mkdir(parents=True, exist_ok=True)
    pending = (outcomes.collecting(sets, instance, args.since, refs['target'], refs['build'], 'pull')
               if args.check else contextlib.nullcontext())
    with pending as commit:
        folder = Path(tempfile.mkdtemp(dir=parent, prefix=instance + '-'))
        incoming = folder / '.incoming'
        incoming.mkdir()
        transfer(ssh, instance, remote, incoming, relay)
        hashes, identity = manifest(incoming)
        receipt = dict(instance=instance, remote=remote, requested=now, files=hashes, **refs)
        origin = folder / 'origin.json'
        files = folder / 'files'
        incoming.rename(files)
        sets.write_json(origin, receipt)
        summary = {'instance': instance, 'folder': str(folder), 'files': len(hashes), 'recorded': False}
        if not args.check:
            return summary
        try:
            if not hashes or references(args) != refs:
                raise ValueError('empty return or changed local references')
            # Stay in the trusted calling directory; never run a returned command.
            with output_of([args.check.resolve(), files, args.starts.resolve()], os.environ) as stream:
                raw = stream.read(MAX_METADATA + 1)
                if len(raw) > MAX_METADATA:
                    raise ValueError('checker output exceeds 16 MiB')
            scores = json.loads(raw, object_pairs_hook=distinct)
            stats = outcomes.checked(scores)
            if references(args) != refs or manifest(files)[1] != identity:
                raise ValueError('inputs or answers changed during verification')
            sets.write_json(origin, dict(receipt, since=args.since, scores=scores))
        except (OSError, ValueError, ArithmeticError, RecursionError, subprocess.SubprocessError) as exc:
            raise ValueError(f'check failed; kept {folder} unpriced ({type(exc).__name__})') from None
        return dict(summary, **stats, recorded=commit(scores))
