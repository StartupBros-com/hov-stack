#!/usr/bin/env python3
"""session-import.py: copy the transcripts cass kept into the session archive.

cass kept a byte copy of every transcript file it indexed (its "raw mirror").
For transcripts the agents have since deleted, that copy is the only one left,
and the session archive (session-archive.py), which started later, never saw
them. `mirror` reads the mirror's manifests and stores each transcript the
archive lacks, under the key the file would have had if a capture pass had
found it, so session-search.py indexes it like any other. `recovery` does the
same for whole transcript files restored into a recovery folder, from a list
of the files to take with their sizes and SHA-256 hashes. `cassdb` rebuilds the
conversations that only cass's database still holds, from the records it kept
with each message.

Rules the code keeps:

  * The archive's own code decides and writes. Each file goes through
    session-archive.py's `find_or_create` and `append`, under the archive's
    lock: a file the archive already holds (byte for byte, or as the start of a
    stored version) stores nothing, a file that continues a stored version
    appends to it, anything else starts a new version beside the others. No
    stored byte is changed or removed.
  * A mirror entry is stored whole or not at all. Its manifest must name the
    mirror format this was written for, every blob must exist at the size the
    manifest gives, and the blobs must add up to the recorded file size.
    Anything else is refused, counted and named on stderr.
  * No source path is recorded for an imported file, so a capture pass looks at
    nothing new. The file's original path is kept in the import's own ledger.
  * Captures go first. Reading the mirror and putting a chunked transcript
    together need no lock; the lock is held only while one file is compared
    and appended. A file is started only when the archive's next capture pass
    is further off than the file should take (its size at 16 MiB a second,
    plus 90 seconds); otherwise the import waits, lock released, until that
    pass has run. A file that takes longer than that estimate can still cost
    the archive one pass, which the pass after it makes up.
  * A file is stored only when the bytes it adds leave the disk at or above the
    free-space floor. When one does not fit, nothing more is stored and the
    run exits 1.
  * One import runs on a store at a time.

What a run does NOT prove: the mirror's blobs are trusted as cass wrote them
(they are named by a BLAKE3 hash this file cannot recompute with the standard
library); sizes are checked, hashes are not.

Which files: a manifest's original path is placed under a root the same way a
capture pass places a file (`--root AGENT=DIR[:DEPTH]`, as session-archive.py
takes it; default: its built-in roots). A path under no root, or a file a
capture pass would not follow, is counted and left in the mirror.

The ledger, `<store>/imports/cass-mirror.jsonl`, has one line per manifest
that was settled (stored, extended, new version, already held, empty): the
manifest's name, the outcome, the stream it landed in and the original path.
The next run skips those manifests, so a run cut short by a budget or a kill
is continued by running it again; `--recheck` compares them again. A manifest
that was refused or hit an error is not in the ledger and is tried again.
Before the first byte of a key the archive did not have is stored, a `begun`
line names that key, synced to disk: it is how a later run knows the key is
the import's own when a kill came between the store write and the row that
settles it.

The recovery lane (`recovery`) keeps the same rules, with these differences:

  * The list names the files, one per line below a `path<TAB>size<TAB>sha256`
    header, each path relative to the recovery folder. A file is opened below
    that folder with no symbolic link followed, must be a regular file of the
    listed size, and is stored only when its SHA-256 matches the list.
  * A file's original path is the part of its path from a root's folder below
    the home folder on (`.claude/projects/...` under `--home`, default `~`),
    placed under that root. A path in which root folders are found more than
    once, or none at all, is counted and left alone.
  * Only keys the archive did not have are written; there is no switch for
    keys it had. Copies of one key run shortest first, so a longer copy that
    continues a shorter one extends it.
  * The ledger is `<store>/imports/cass-recovery.jsonl`, keyed by the listed
    path, with the original path and the SHA-256.
  * Which files a recovery folder holds whole is for the list to settle:
    partial or reassembled files are left off it.

The database lane (`cassdb`) keeps the same rules, with these differences:

  * cass's database is opened with SQLite's `immutable` flag: no lock is taken
    and cass's `-wal` and `-shm` files are never written. Writes cass has not
    checkpointed yet are not seen; `wal_frames_not_read` counts them.
  * A conversation is rebuilt with one transcript line per message, from the
    record cass kept with the message (MessagePack, in `extra_bin`). A record of
    the shape the agent's parser reads goes as it was, once even when cass made
    several messages of it. Any other message becomes a line holding its text,
    cass's time for it and the conversation's working directory; a Codex, pi or
    Factory file opens with its native header line naming that directory,
    since their records do not carry it; a system
    message is written as the user's, since only Codex's parser reads one. A
    line depends only on its message, the one before and the working
    directory, so a conversation that continues another rebuilds to bytes that
    continue its bytes. What JSON cannot hold becomes text: UTF-8 binary its
    text, other binary `[binary: N bytes]`, an extension value
    `[extension type T: N bytes]`, counted as `binary_values`.
  * The key, from the first rule that places it: the conversation's own path
    under a root (native); a root's folder found once in another machine's path
    (stage); a path cass made up, `a:b:c:d:` before a path below the agent's
    root (invented); the session the records name, a subagent's records giving
    `<session>/subagents/agent-<id>.jsonl` (record); else `cassdb-<uuid>.jsonl`,
    a uuid5 of what names the conversation in cass, the same on every run
    (made_up).
  * Only keys that no label of the agent other than this lane's holds are
    written, checked when listing, before rebuilding and again under the lock.
    The files go under `<agent>-cassdb`, a label no capture pass writes;
    session-search reads it as the agent's, so `--agent claude` includes it.
  * A conversation whose file is still on disk is left for the capture pass. A
    conversation with a made-up key, or placed by its records in a session the
    archive holds, whose messages are another conversation's or their start, is
    settled as `duplicate` and stores nothing; the ledger names the other.
  * An agent session-search has no parser for (cursor, opencode and others)
    has its conversations stored as Claude-shaped text lines under
    `claude-cassdb-<agent>`, with made-up keys.
  * The ledger is `<store>/imports/cass-db.jsonl`, keyed by cass's conversation
    id. A conversation cass goes on adding to after a run is taken again only
    with `--recheck`.

Usage:
  session-import.py [--store DIR] [--root AGENT=DIR[:DEPTH]]... mirror [--mirror DIR]
                    [--plan] [--names FILE] [--new-keys-only] [--recheck] [--limit N]
                    [--max-seconds N] [--max-bytes N] [--min-free-bytes N]
                    [--capture-every N] [--scratch DIR] [--json]
  session-import.py [--store DIR] [--root AGENT=DIR[:DEPTH]]... recovery --recovery DIR --list FILE
                    [--home DIR] [--plan] [--recheck] [--limit N] [--max-seconds N]
                    [--max-bytes N] [--min-free-bytes N] [--capture-every N] [--json]
  session-import.py [--store DIR] [--root AGENT=DIR[:DEPTH]]... cassdb [--db FILE] [--names FILE]
                    [--home DIR] [--plan] [--recheck] [--limit N] [--max-seconds N] [--max-bytes N]
                    [--min-free-bytes N] [--capture-every N] [--scratch DIR] [--json]

  --plan           read manifests and metadata only and print what a run would do
  --names FILE     only the manifest file names listed in FILE, one per line
  --new-keys-only  only keys the archive did not have before the import; a key it
                   already had is left for a later run, which compares in full
  --capture-every  seconds between the archive's capture passes (0: never wait for one)
  --scratch        folder for the temporary copy of a transcript the mirror keeps in
                   chunks (default: the store's `imports` folder, on the store's disk)

Exit: 0 ok, also when a budget ended the run early · 1 an entry was refused, a
store error was counted, a named manifest is missing, a file did not fit above
the free-space floor, or another import is running · 2 usage, or a list that
cannot be read, or a cass database without the tables this reads · 3 zstd is missing.
"""
from __future__ import annotations

import argparse
import collections
import fcntl
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import struct
import sys
import tempfile
import time
import urllib.parse
import uuid
from collections.abc import Callable

HERE = os.path.dirname(os.path.abspath(__file__))
ARCHIVE_SCRIPT = os.path.join(HERE, "session-archive.py")
MANIFEST_KIND = "cass_raw_session_mirror_v1"
CHUNKED = "fixed_chunks_v1"
IMPORTS = "imports"
LEDGER = os.path.join(IMPORTS, "cass-mirror.jsonl")
RECOVERY_LEDGER = os.path.join(IMPORTS, "cass-recovery.jsonl")
LIST_HEADER = "path\tsize\tsha256"
SHA256 = re.compile(r"[0-9a-f]{64}")
SETTLED = ("stored", "extended", "new_version", "held", "empty", "duplicate")   # outcomes the ledger keeps
COPY = 1 << 20
DEFAULT_CAPTURE_EVERY = 600    # session-archive.timer fires every ten minutes
# The timer adds up to a minute of random delay, so two passes start between
# nine and eleven minutes apart. The import stops taking files SLOT_LEAD seconds
# before ten minutes are up and stops waiting SLOT_GRACE seconds after.
SLOT_LEAD = 90
SLOT_GRACE = 180
# What a file is assumed to manage under the lock when its run-up is sized: a
# full comparison with a stored version and one zstd pass, on a busy disk.
IMPORT_RATE = 16 << 20
BLOCKED = 5.0                  # a wait for the lock longer than this: something else was writing
RUN_LOCK = os.path.join(IMPORTS, "run.lock")
LEDGER_SYNC_EVERY = 50


class Refused(Exception):
    """A mirror entry that cannot be put together exactly as its manifest describes."""


class LowDisk(Exception):
    """The free-space floor was reached: the run stores nothing more."""


class BadList(Exception):
    """A recovery list that is not the one shape this reads: nothing is imported from it."""


def log(message: str) -> None:
    print(f"session-import: {message}", file=sys.stderr)


def load_archive():
    """session-archive.py as a module: the store's layout and write rules live there."""
    name = "session_archive_for_import"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ARCHIVE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def default_mirror() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "coding-agent-search", "raw-mirror", "v1")


def whole_number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def read_manifest(mirror: str, name: str) -> dict:
    """One manifest, or Refused when it is not a JSON object naming an original path."""
    try:
        with open(os.path.join(mirror, "manifests", name), "rb") as fh:
            manifest = json.load(fh)
    except (OSError, ValueError, RecursionError) as error:
        raise Refused(f"manifest cannot be read: {type(error).__name__}: {str(error)[:200]}") from error
    if not isinstance(manifest, dict) or not isinstance(manifest.get("original_path"), str):
        raise Refused("manifest names no original path")
    if not encodable(manifest["original_path"]):
        raise Refused("the original path is not text a file name can hold")
    return manifest


def encodable(value: str) -> bool:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def blob_refs(manifest: dict) -> list:
    """[(path below the mirror, size)] for the blobs that make up one captured file, in order."""
    if manifest.get("manifest_kind") != MANIFEST_KIND:
        raise Refused(f"manifest kind {manifest.get('manifest_kind')!r}")
    for field in ("compression", "encryption"):
        value = manifest.get(field)
        state = value.get("state") if isinstance(value, dict) else value
        if state not in (None, "none"):
            raise Refused(f"{field} state {state!r}")
    size = manifest.get("source_size_bytes")
    if not whole_number(size):
        raise Refused("no source size")
    storage = manifest.get("content_storage")
    if storage is None:
        entries = [manifest]
    elif isinstance(storage, dict) and storage.get("kind") == CHUNKED:
        entries = storage.get("chunks")
        if not isinstance(entries, list) or storage.get("content_size_bytes") != size:
            raise Refused("chunk list does not describe the recorded file size")
    else:
        raise Refused(f"storage kind {storage.get('kind') if isinstance(storage, dict) else storage!r}")
    refs = []
    for entry in entries:
        relative = entry.get("blob_relative_path") if isinstance(entry, dict) else None
        length = entry.get("blob_size_bytes") if isinstance(entry, dict) else None
        if not isinstance(relative, str) or not relative or not whole_number(length):
            raise Refused("a blob entry has no path or size")
        if "\0" in relative or not encodable(relative) or any(
                part in ("", ".", "..") for part in relative.split("/")):
            raise Refused("a blob path leaves the mirror")
        refs.append((relative, length))
    if sum(length for _, length in refs) != size:
        raise Refused("the blobs do not add up to the recorded file size")
    return refs


def check_blobs(mirror: int, refs: list) -> None:
    """Refused unless every blob is a regular file of the size its manifest gives. Reads no content."""
    for relative, length in refs:
        open_blob(mirror, relative, length).close()


def open_blob(mirror: int, relative: str, length: int, what: str = "blob", source: str = "its manifest"):
    """One blob, opened below the mirror's folder (an open descriptor) with no symbolic link followed
    at any step: a link inside the mirror cannot make a file from elsewhere part of a transcript."""
    parts = relative.split("/")
    folder = os.dup(mirror)
    try:
        for part in parts[:-1]:
            below = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
            os.close(folder)
            folder = below
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=folder)
    except OSError as error:
        raise Refused(f"{what} {relative}: {error.strerror or error}") from error
    finally:
        os.close(folder)
    fh = os.fdopen(fd, "rb")
    found = os.fstat(fd)
    if not stat.S_ISREG(found.st_mode) or found.st_size != length:
        fh.close()
        raise Refused(f"{what} {relative} is not a file of the {length} bytes {source} gives")
    return fh


def open_content(mirror: int, refs: list, scratch: str):
    """An open file holding exactly the captured bytes: the blob itself, or the chunks put together.

    The copy of a chunked transcript has no name: it goes when it is closed, or
    with the process.
    """
    if len(refs) == 1:
        return open_blob(mirror, *refs[0])
    os.makedirs(scratch, mode=0o700, exist_ok=True)
    out = tempfile.TemporaryFile(dir=scratch)
    try:
        for relative, length in refs:
            copied = 0
            with open_blob(mirror, relative, length) as blob:
                while True:
                    data = blob.read(COPY)
                    if not data:
                        break
                    out.write(data)
                    copied += len(data)
            if copied != length:
                raise Refused(f"blob {relative} gave {copied} of its {length} bytes")
        out.flush()
    except BaseException:
        out.close()
        raise
    return out


def list_manifests(mirror: str, names: set | None, problem: Callable[[str, str], None]) -> list:
    """[(original path, captured at, name)], a path's captures together and oldest first.

    That order lets a file cass captured more than once as it grew extend one
    stored version. Only these three fields are kept: the mirror's manifests
    are half a gigabyte, and each is read again when its turn comes.
    """
    with os.scandir(os.path.join(mirror, "manifests")) as entries:
        listed = sorted(entry.name for entry in entries if entry.name.endswith(".json"))
    found = []
    for name in listed:
        if names is not None and name not in names:
            continue
        try:
            manifest = read_manifest(mirror, name)
        except Refused as error:
            problem(name, str(error))
            continue
        captured = manifest.get("captured_at_ms")
        found.append((manifest["original_path"], captured if whole_number(captured) else 0, name))
    found.sort()
    return found


def free_bytes(folder: str) -> int:
    """Free bytes on the disk a folder is on, or will be on once it is made."""
    while not os.path.exists(folder):
        folder = os.path.dirname(folder)
    return shutil.disk_usage(folder).free


def identity(A, roots: list, path: str) -> tuple:
    """('ok', agent, key), or ('outside_roots' | 'not_followed', None, None), as a capture pass would place it."""
    if "\0" in path or not os.path.isabs(path) or os.path.normpath(path) != path:
        return "outside_roots", None, None
    placed = A.Archive.place(path, roots)
    if placed is None or len(placed[1]) <= placed[0].depth:
        return "outside_roots", None, None
    root, parts = placed
    if not A.followed(root.agent, parts):
        return "not_followed", None, None
    return "ok", root.agent, "/".join(parts[root.depth:])


class Importer:
    LEDGER = LEDGER       # below the store
    NAME = "manifest"     # the ledger field naming what was settled

    def __init__(self, A, store: str, roots: list, mirror: str, scratch: str | None = None,
                 min_free: int = 0, max_bytes: int = 0, max_seconds: int = 0, capture_every: int = 0,
                 recheck: bool = False, new_keys_only: bool = False, limit: int = 0,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 free: Callable[[str], int] | None = None):
        self.A = A
        self.store = store
        self.roots = roots
        self.mirror = mirror
        self.mirror_fd = -1
        self.free = free or free_bytes
        self.blocked_after = BLOCKED
        self.scratch = scratch or os.path.join(store, IMPORTS)
        self.min_free = min_free
        self.max_bytes = max_bytes
        self.max_seconds = max_seconds
        self.capture_every = capture_every
        self.recheck = recheck
        self.new_keys_only = new_keys_only
        self.limit = limit
        self.clock = clock
        self.sleep = sleep
        self.n: collections.Counter = collections.Counter()
        self.slot: float | None = None          # when the next capture pass is due
        self.slot_from: tuple | None = None     # the pass record `slot` was worked out from
        self.ours: set = set()                     # (agent, key) of keys an import began
        self.archive = None
        self.ledger = None
        self.unsynced = 0

    def ledger_path(self) -> str:
        return os.path.join(self.store, self.LEDGER)

    def read_ledger(self) -> set:
        """Names of the manifests an earlier run settled; fills `ours`. A line a kill cut short is not a row."""
        names = set()
        try:
            with open(self.ledger_path(), "rb") as fh:
                for line in fh:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict):
                        continue
                    if row.get("outcome") in ("begun", "stored"):
                        self.ours.add((row.get("agent"), row.get("key")))
                    if row.get("outcome") in SETTLED:
                        names.add(row.get(self.NAME))
        except FileNotFoundError:
            pass
        return names

    def open_ledger(self) -> None:
        os.makedirs(os.path.dirname(self.ledger_path()), mode=0o700, exist_ok=True)
        fd = os.open(self.ledger_path(), os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        self.ledger = os.fdopen(fd, "r+b")
        # A line a kill cut short would join the next one written: end it first.
        size = os.fstat(fd).st_size
        if size and os.pread(fd, 1, size - 1) != b"\n":
            self.ledger.write(b"\n")
            self.ledger.flush()

    def note(self, row: dict) -> None:
        self.ledger.write((json.dumps(row, sort_keys=True) + "\n").encode())
        self.ledger.flush()
        self.unsynced += 1
        if self.unsynced >= LEDGER_SYNC_EVERY:
            self.sync_ledger()

    def sync_ledger(self) -> None:
        if self.ledger is not None and self.unsynced:
            os.fsync(self.ledger.fileno())
            self.unsynced = 0

    def begin(self, row: dict) -> None:
        """Record, durably, that the import is about to create this key. Comes before the first store write,
        so no kill can leave a key the import made looking like one the archive had."""
        self.ledger.write((json.dumps({self.NAME: row[self.NAME], "agent": row["agent"], "key": row["key"],
                                       "outcome": "begun"}, sort_keys=True) + "\n").encode())
        self.ledger.flush()
        os.fsync(self.ledger.fileno())
        self.unsynced = 0
        self.ours.add((row["agent"], row["key"]))

    def last_pass(self) -> tuple | None:
        """(end, start) of the archive's last capture pass, in seconds, or None when there has been none."""
        row = self.archive.db.execute("SELECT v FROM meta WHERE k='last_pass'").fetchone()
        if row is None:
            return None
        try:
            record = json.loads(row[0])
            end, took = float(record["at"]), float(record.get("seconds") or 0)
        except (ValueError, KeyError, TypeError, OverflowError):
            return None
        if not (math.isfinite(end) and math.isfinite(took)) or took < 0:
            return None
        return end, end - took

    def timer_seen(self, last: tuple | None, now: float) -> bool:
        """Does the state show a capture timer at work? Not when there was never a pass, or none for two intervals."""
        return last is not None and now - last[0] <= 2 * self.capture_every + SLOT_GRACE

    @staticmethod
    def lead(size: int) -> float:
        """How long before a pass is due a file of this size is no longer started."""
        return SLOT_LEAD + size // IMPORT_RATE

    def due(self, size: int) -> bool:
        """Is a capture pass due within this file's run-up?"""
        if not self.capture_every:
            return False
        last, now = self.last_pass(), self.clock()
        if not self.timer_seen(last, now):
            return False
        slot = self.slot if last == self.slot_from else last[1] + self.capture_every
        return slot - self.lead(size) <= now <= slot + SLOT_GRACE

    def give_way(self, size: int = 0) -> None:
        """Wait, holding nothing, while a capture pass is due.

        A capture pass takes the archive's lock without waiting and gives up
        when it is held, so an import holding it at that moment would cost the
        archive a pass. The next pass is due `capture_every` seconds after the
        last one started. A file is not started inside its run-up to that
        moment (`lead`): the import waits until the state shows a newer pass,
        or SLOT_GRACE seconds have gone by with none, and then starts the file
        at once, which is the longest run-up there is. A store whose last pass
        is more than two intervals old has no timer running, and is not waited
        for.
        """
        if not self.capture_every:
            return
        waited = False
        while True:
            last = self.last_pass()
            now = self.clock()
            if not self.timer_seen(last, now):
                return
            if last != self.slot_from:
                self.slot_from, self.slot = last, last[1] + self.capture_every
                if waited:
                    return
            if now > self.slot + SLOT_GRACE:
                self.slot += self.capture_every * max(1, int((now - self.slot) // self.capture_every))
                if waited:
                    self.n["capture_waits_timed_out"] += 1
                    return
                continue
            if now < self.slot - self.lead(size):
                return
            if not waited:
                self.n["waited_for_capture"] += 1
                waited = True
            self.sleep(1)

    def take_lock(self, lock: int, size: int) -> None:
        """The archive's lock, taken when no capture pass is due within this file's run-up."""
        self.give_way(size)
        asked = time.monotonic()
        fcntl.flock(lock, fcntl.LOCK_EX)
        if time.monotonic() - asked > self.blocked_after and self.due(size):
            # Something else held the lock for a while and a pass has come close
            # in the meantime: step back for it, once.
            fcntl.flock(lock, fcntl.LOCK_UN)
            self.give_way(size)
            fcntl.flock(lock, fcntl.LOCK_EX)

    def room(self, folder: str, more: int) -> bool:
        """Would `more` further bytes leave this folder's disk at or above the floor?"""
        return not self.min_free or self.free(folder) - more >= self.min_free

    def prepare(self, name: str) -> tuple:
        """What needs no lock: read and check one manifest, and open its bytes.

        Returns (ledger row or None, open content or None). No content means
        there is nothing to store: the row, when there is one, is settled as it
        stands, and without a row the manifest is left where it is.
        """
        manifest = read_manifest(self.mirror, name)
        path = manifest["original_path"]
        verdict, agent, key = identity(self.A, self.roots, path)
        if verdict != "ok":
            self.n[verdict] += 1
            return None, None
        refs = blob_refs(manifest)
        size = manifest["source_size_bytes"]
        row = {"manifest": name, "agent": agent, "key": key, "path": path, "bytes": size}
        if size == 0:
            self.n["empty"] += 1
            return dict(row, outcome="empty"), None
        if self.new_keys_only and (agent, key) not in self.ours and self.archive.listed(agent, key):
            self.n["key_in_archive_left_for_later"] += 1
            return None, None
        check_blobs(self.mirror_fd, refs)
        # The copy of a chunked transcript is the first thing written: it has to fit.
        # What goes to the store is checked under the lock, when its size is known.
        if len(refs) > 1 and not self.room(self.scratch, size):
            raise LowDisk()
        content = open_content(self.mirror_fd, refs, self.scratch)
        if os.fstat(content.fileno()).st_size != size:
            got = os.fstat(content.fileno()).st_size
            content.close()
            raise Refused(f"the mirror gave {got} of the {size} bytes recorded")
        return row, content

    def settle(self, row: dict, content) -> dict | None:
        """Under the lock: compare one file with what the archive holds and append what it lacks."""
        archive = self.archive
        agent, key, size = row["agent"], row["key"], row["bytes"]
        fd = content.fileno()
        snap = os.fstat(fd)
        new_key = not archive.listed(agent, key)
        if new_key:
            # Nothing of this key is held, so all of it is written: it has to fit
            # before the key is called the import's own.
            if not self.room(self.store, size):
                raise LowDisk()
            if (agent, key) not in self.ours:
                self.begin(row)
        elif self.new_keys_only and (agent, key) not in self.ours:
            # A capture pass stored this key while the import waited for the lock.
            self.n["key_in_archive_left_for_later"] += 1
            return None
        versions = archive.n["versions"]
        archive.db.execute("BEGIN")
        try:
            stream, window = archive.find_or_create(agent, key, fd, size)
            had = stream.content_bytes
            if size > had:
                # A frame is never larger than what it holds by more than a few bytes.
                if not self.room(self.store, size - had):
                    raise LowDisk()
                stream = archive.append(stream, fd, snap, window)
            archive.db.execute("COMMIT")
        except BaseException:
            # The state goes back to before this file. A frame that reached the
            # store file stays there, and the next look at this key adopts it.
            try:
                archive.db.execute("ROLLBACK")
            except sqlite3.Error:
                pass                 # SQLite had already ended the transaction; the first error is the one to report
            raise
        if new_key:
            outcome = "stored"
        elif archive.n["versions"] > versions:
            outcome = "new_version"
        else:
            outcome = "extended" if size > had else "held"
        self.n[outcome] += 1
        self.n["bytes_added"] += max(0, size - had)
        self.n["bytes_read"] += size
        return dict(row, outcome=outcome, version=stream.version)

    def refuse(self, name: str, reason: str) -> None:
        self.n["refused"] += 1
        log(f"refused {name}: {reason}")

    def listing(self, names: set | None) -> list:
        manifests = list_manifests(self.mirror, names, self.refuse)
        self.n["manifests"] = len(manifests)
        if names is not None:
            # A manifest refused while listing was found; it is counted there, not here.
            self.n["names_not_found"] = len(names) - len(manifests) - self.n["refused"]
            if self.n["names_not_found"]:
                log(f"{self.n['names_not_found']} named manifest(s) are not in the mirror")
        return manifests

    def run(self, names: set | None = None) -> dict:
        A = self.A
        started = time.monotonic()
        began = self.clock()
        os.makedirs(self.store, mode=0o700, exist_ok=True)
        os.makedirs(os.path.join(self.store, IMPORTS), mode=0o700, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
        running = os.open(os.path.join(self.store, RUN_LOCK), flags, 0o600)
        try:
            try:
                fcntl.flock(running, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.n["busy"] = 1
                log("another import is running on this store; nothing done")
                return self.summary(started)
            self.mirror_fd = os.open(self.mirror, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            manifests = self.listing(names)
            done = self.read_ledger()
            if self.recheck:
                done = set()
            self.archive = A.Archive(self.store, self.roots)
            lock = os.open(os.path.join(self.store, "lock"), flags, 0o600)
            try:
                self.open_ledger()
                handled = 0
                for index, (_path, _captured, name) in enumerate(manifests):
                    if name in done:
                        self.n["settled_before"] += 1
                        continue
                    if ((self.limit and handled >= self.limit)
                            or (self.max_bytes and self.n["bytes_read"] >= self.max_bytes)
                            or (self.max_seconds and self.clock() - began >= self.max_seconds)):
                        self.n["deferred"] = sum(1 for item in manifests[index:] if item[2] not in done)
                        break
                    handled += 1
                    settled = None
                    try:
                        settled, content = self.prepare(name)
                        if content is not None:
                            row, settled = settled, None
                            with content:
                                self.take_lock(lock, row["bytes"])
                                try:
                                    settled = self.settle(row, content)
                                finally:
                                    fcntl.flock(lock, fcntl.LOCK_UN)
                    except Refused as error:
                        self.refuse(name, str(error))
                    except LowDisk:
                        self.n["low_disk"] = 1
                        self.n["deferred"] = sum(1 for item in manifests[index:] if item[2] not in done)
                        log(f"free space is below {self.min_free} bytes, or this file would take it there; "
                            f"{self.n['deferred']} manifest(s) are not imported")
                        break
                    except sqlite3.Error as error:
                        # The state file itself failed (a full disk, a lock that never cleared).
                        # The file after this one would meet the same, so the run ends here.
                        self.n["store_errors"] += 1
                        self.n["deferred"] = sum(1 for item in manifests[index + 1:] if item[2] not in done)
                        log(f"{name}: the archive's state file failed, the run ends: {error}")
                        break
                    except (A.StoreError, A.SourceError, A.Skipped, OSError) as error:
                        self.n["store_errors"] += 1
                        log(f"{name}: {error}")
                    if settled is not None:
                        self.note(dict(settled, at=int(self.clock())))
            finally:
                self.sync_ledger()
                if self.ledger is not None:
                    self.ledger.close()
                os.close(lock)
                self.n["store_errors"] += self.archive.n["store_errors"]
                self.archive.close()
        finally:
            if self.mirror_fd >= 0:
                os.close(self.mirror_fd)
                self.mirror_fd = -1
            os.close(running)
        return self.summary(started)

    def plan(self, names: set | None = None) -> dict:
        """What a run would do, from manifests, blob sizes and the archive's state. Writes nothing."""
        A = self.A
        started = time.monotonic()
        manifests = self.listing(names)
        done = self.read_ledger()
        if self.recheck:
            done = set()
        self.archive = A.Archive(self.store, self.roots, readonly=True)
        self.mirror_fd = os.open(self.mirror, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            for _path, _captured, name in manifests:
                if name in done:
                    self.n["settled_before"] += 1
                    continue
                try:
                    manifest = read_manifest(self.mirror, name)
                    verdict, agent, key = identity(A, self.roots, manifest["original_path"])
                    if verdict != "ok":
                        self.n[verdict] += 1
                        continue
                    check_blobs(self.mirror_fd, blob_refs(manifest))
                except Refused as error:
                    self.refuse(name, str(error))
                    continue
                label = "key_in_archive" if self.archive.listed(agent, key) else "key_new"
                self.n[label] += 1
                self.n[label + "_bytes"] += manifest["source_size_bytes"]
        finally:
            os.close(self.mirror_fd)
            self.mirror_fd = -1
            self.archive.close()
        return self.summary(started)

    COUNTED = ("manifests", "names_not_found", "settled_before", "stored", "extended", "new_version", "held",
               "empty", "outside_roots", "not_followed", "key_in_archive_left_for_later", "refused",
               "store_errors", "low_disk", "busy", "deferred", "bytes_read", "bytes_added", "waited_for_capture",
               "capture_waits_timed_out", "key_new", "key_new_bytes", "key_in_archive", "key_in_archive_bytes")
    ALWAYS = ("manifests", "refused")

    def summary(self, started: float) -> dict:
        report = {name: self.n[name] for name in self.COUNTED if self.n[name] or name in self.ALWAYS}
        report["seconds"] = round(time.monotonic() - started, 2)
        return report


def read_list(path: str) -> list:
    """[(path below the recovery folder, size, sha256)] in the list's order; BadList for any line not of that
    shape."""
    rows, seen = [], set()
    try:
        with open(path, "rb") as fh:
            if fh.readline() != (LIST_HEADER + "\n").encode():
                raise BadList(f"{path}: the first line is not the header {LIST_HEADER!r}")
            for number, raw in enumerate(fh, 2):
                if not raw.endswith(b"\n"):
                    raise BadList(f"{path}:{number}: the last line has no newline; the list may have been cut short")
                try:
                    cells = raw[:-1].decode("utf-8").split("\t")
                except UnicodeDecodeError:
                    raise BadList(f"{path}:{number}: not UTF-8") from None
                if len(cells) != 3:
                    raise BadList(f"{path}:{number}: {len(cells)} fields, not 3")
                relative, size, digest = cells
                if (not relative or "\0" in relative or relative.startswith("/")
                        or any(part in ("", ".", "..") for part in relative.split("/"))):
                    raise BadList(f"{path}:{number}: a path that is not below the recovery folder")
                if not re.fullmatch(r"[0-9]+", size):
                    raise BadList(f"{path}:{number}: the size is not a whole number")
                if not SHA256.fullmatch(digest):
                    raise BadList(f"{path}:{number}: the hash is not a lowercase SHA-256")
                if relative in seen:
                    raise BadList(f"{path}:{number}: a path listed twice")
                seen.add(relative)
                rows.append((relative, int(size), digest))
    except OSError as error:
        raise BadList(f"cannot read {path}: {error.strerror or error}") from error
    return rows


class RecoveryImporter(Importer):
    """Whole transcript files restored into a recovery folder, taken from a list that gives each one's size and
    SHA-256. Only keys the archive did not have are written."""

    LEDGER = RECOVERY_LEDGER
    NAME = "file"
    COUNTED = ("files",) + Importer.COUNTED[1:] + ("key_new_keys",)
    ALWAYS = ("files", "refused")

    def __init__(self, A, store: str, roots: list, recovery: str, rows: list, home: str | None = None, **options):
        options["new_keys_only"] = True
        super().__init__(A, store, roots, recovery, **options)
        self.rows = {relative: (size, digest) for relative, size, digest in rows}
        self.order = [relative for relative, _size, _digest in rows]
        home = os.path.abspath(os.path.expanduser(home or "~"))
        # Each root's folder as it sits below the home folder: `/.claude/projects/` for ~/.claude/projects.
        self.markers = [(root, "/" + root.path[len(home) + 1:] + "/") for root in roots
                        if root.path.startswith(home + os.sep)]
        self.placed: dict = {}
        self.hashed: tuple | None = None     # the stamp of the file last hashed, when it was hashed

    def original(self, relative: str) -> tuple:
        """('ok', the path the file had) or ('outside_roots' | 'ambiguous', None).

        The path is the part of `relative` from a root's folder on, placed under
        that root. When root folders are found in it more than once, which one
        the file came from is not known.
        """
        padded = "/" + relative
        found = []
        for root, marker in self.markers:
            at = padded.find(marker)
            if at < 0:
                continue
            if padded.find(marker, at + 1) >= 0:
                return "ambiguous", None
            found.append(root.path + "/" + padded[at + len(marker):])
        if not found:
            return "outside_roots", None
        return ("ok", found[0]) if len(found) == 1 else ("ambiguous", None)

    def listing(self, names: set | None) -> list:
        """[((agent, key), (size, path), path)]: a key's copies together, shortest first, so a longer copy that
        continues a shorter one extends it."""
        found = []
        for relative in self.order:
            verdict, path = self.original(relative)
            if verdict == "ambiguous":
                self.refuse(relative, "root folders are found in its path more than once")
                continue
            if verdict == "ok":
                verdict, agent, key = identity(self.A, self.roots, path)
            if verdict != "ok":
                self.n[verdict] += 1
                continue
            self.placed[relative] = (path, agent, key)
            found.append(((agent, key), (self.rows[relative][0], relative), relative))
        found.sort()
        self.n["files"] = len(self.order)
        return found

    def open_checked(self, name: str):
        """The listed file, opened with no link followed, of the listed size and with the listed SHA-256."""
        size, digest = self.rows[name]
        content = open_blob(self.mirror_fd, name, size, what="file", source="the list")
        try:
            fd, done, hasher = content.fileno(), 0, hashlib.sha256()
            while done < size:
                data = os.pread(fd, min(COPY, size - done), done)
                if not data:
                    break
                hasher.update(data)
                done += len(data)
            if done != size or os.fstat(fd).st_size != size:
                raise Refused(f"file {name} gave {done} of the {size} bytes the list gives")
            if hasher.hexdigest() != digest:
                raise Refused(f"file {name} does not have the SHA-256 the list gives")
        except BaseException:
            content.close()
            raise
        self.hashed = self.stamp(os.fstat(fd))
        return content

    @staticmethod
    def stamp(found: os.stat_result) -> tuple:
        return found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns

    def settle(self, row: dict, content) -> dict | None:
        # The archive checks the file is unchanged from here to the end of its read; this covers the time
        # between the hash and here.
        if self.stamp(os.fstat(content.fileno())) != self.hashed:
            raise Refused(f"file {row[self.NAME]} changed after its SHA-256 was checked")
        return super().settle(row, content)

    def prepare(self, name: str) -> tuple:
        size, digest = self.rows[name]
        path, agent, key = self.placed[name]
        row = {self.NAME: name, "agent": agent, "key": key, "path": path, "bytes": size, "sha256": digest}
        if size == 0:
            self.n["empty"] += 1
            return dict(row, outcome="empty"), None
        if (agent, key) not in self.ours and self.archive.listed(agent, key):
            self.n["key_in_archive_left_for_later"] += 1
            return None, None
        return row, self.open_checked(name)

    def plan(self, names: set | None = None) -> dict:
        """What a run would do, from the list, file sizes and the archive's state. Reads no content; writes nothing."""
        started = time.monotonic()
        files = self.listing(names)
        done = self.read_ledger()            # also fills `ours`, which --recheck needs as much as a plain plan
        if self.recheck:
            done = set()
        self.archive = self.A.Archive(self.store, self.roots, readonly=True)
        self.mirror_fd = os.open(self.mirror, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        new_keys = set()
        try:
            for (agent, key), (size, _relative), name in files:
                if name in done:
                    self.n["settled_before"] += 1
                    continue
                if size == 0:
                    self.n["empty"] += 1
                    continue
                try:
                    open_blob(self.mirror_fd, name, size, what="file", source="the list").close()
                except Refused as error:
                    self.refuse(name, str(error))
                    continue
                held = (agent, key) not in self.ours and self.archive.listed(agent, key)
                label = "key_in_archive" if held else "key_new"
                self.n[label] += 1
                self.n[label + "_bytes"] += size
                if not held:
                    new_keys.add((agent, key))
        finally:
            os.close(self.mirror_fd)
            self.mirror_fd = -1
            self.archive.close()
        self.n["key_new_keys"] = len(new_keys)
        return self.summary(started)


CASSDB_LEDGER = os.path.join(IMPORTS, "cass-db.jsonl")
# cass's names for the agents session-search has a parser for. Any other agent's conversations are kept as
# Claude-shaped lines under `claude-cassdb-<its name>`, so they are searched like Claude's.
CASS_AGENTS = {"claude_code": "claude", "codex": "codex", "pi_agent": "pi", "factory": "factory"}
LANE = "cassdb"
# The shape of the record each agent's parser reads, as cass keeps it.
RECORD_SHAPES = {"claude": "claude-record", "codex": "codex-record", "pi": "message-record",
                 "factory": "message-record"}
# Made-up session ids, for conversations whose records name none, are uuid5 names in this space.
TOKEN_SPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/StartupBros-com/hov-stack/session-import/cassdb")
INVENTED = re.compile(r"[^:/]*:[^:/]*:[^:/]*:[^:/]*:")    # what cass puts before a path it made up
UUID_TEXT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
AGENT_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
SLUG = re.compile(r"[a-z0-9_]{1,40}")
RECORD_SCAN = 40       # how many of a conversation's first records are read for the session it names
OPENING = 3            # how many messages a conversation's opening is, for finding conversations that repeat it
OPENING_CHARS = 2000
SESSION_RECORDS = ("session", "session_meta", "session_start")   # records whose `id` is the session's
WAL_VERSION = 3007000


class BadDatabase(Exception):
    """cass's database is not one this lane can read: nothing is imported from it."""


def default_cass_db() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "coding-agent-search", "agent_search.db")


def _take(data: bytes, at: int, size: int) -> bytes:
    raw = data[at:at + size]
    if len(raw) != size:
        raise ValueError("MessagePack value runs past the end")
    return raw


_FIXED = {0xCA: ">f", 0xCB: ">d", 0xCC: ">B", 0xCD: ">H", 0xCE: ">I", 0xCF: ">Q", 0xD0: ">b", 0xD1: ">h",
          0xD2: ">i", 0xD3: ">q"}
_SIZED = {0xC4: (">B", False), 0xC5: (">H", False), 0xC6: (">I", False), 0xD9: (">B", True), 0xDA: (">H", True),
          0xDB: (">I", True)}


def unpack(data: bytes, at: int = 0) -> tuple:
    """One MessagePack value of `data` from `at`: (value, the offset after it).

    Binary values come back as bytes and extension values as ('ext', type, bytes). ValueError (or
    UnicodeDecodeError, for text that is not UTF-8) for bytes that are not MessagePack.
    """
    kind = _take(data, at, 1)[0]
    if kind <= 0x7F:
        return kind, at + 1
    if kind >= 0xE0:
        return kind - 0x100, at + 1
    if kind <= 0x8F:
        return _unpack_map(data, at + 1, kind & 0x0F)
    if kind <= 0x9F:
        return _unpack_list(data, at + 1, kind & 0x0F)
    if kind <= 0xBF:
        size = kind & 0x1F
        return _take(data, at + 1, size).decode("utf-8"), at + 1 + size
    if kind == 0xC0:
        return None, at + 1
    if kind in (0xC2, 0xC3):
        return kind == 0xC3, at + 1
    if kind in _FIXED:
        size = struct.calcsize(_FIXED[kind])
        return struct.unpack(_FIXED[kind], _take(data, at + 1, size))[0], at + 1 + size
    if kind in _SIZED:
        form, is_text = _SIZED[kind]
        width = struct.calcsize(form)
        size = struct.unpack(form, _take(data, at + 1, width))[0]
        raw = _take(data, at + 1 + width, size)
        return (raw.decode("utf-8") if is_text else raw), at + 1 + width + size
    if kind in (0xDC, 0xDD, 0xDE, 0xDF):
        width = 2 if kind in (0xDC, 0xDE) else 4
        count = int.from_bytes(_take(data, at + 1, width), "big")
        read = _unpack_list if kind in (0xDC, 0xDD) else _unpack_map
        return read(data, at + 1 + width, count)
    if 0xD4 <= kind <= 0xD8:
        size = 1 << (kind - 0xD4)
        ext = struct.unpack(">b", _take(data, at + 1, 1))[0]
        return ("ext", ext, _take(data, at + 2, size)), at + 2 + size
    if kind in (0xC7, 0xC8, 0xC9):
        width = {0xC7: 1, 0xC8: 2, 0xC9: 4}[kind]
        size = int.from_bytes(_take(data, at + 1, width), "big")
        ext = struct.unpack(">b", _take(data, at + 1 + width, 1))[0]
        return ("ext", ext, _take(data, at + 2 + width, size)), at + 2 + width + size
    raise ValueError(f"MessagePack type byte 0x{kind:02x}")


def _unpack_map(data: bytes, at: int, count: int) -> tuple:
    out = {}
    for _ in range(count):
        key, at = unpack(data, at)
        value, at = unpack(data, at)
        out[key] = value
    return out, at


def _unpack_list(data: bytes, at: int, count: int) -> tuple:
    out = []
    for _ in range(count):
        value, at = unpack(data, at)
        out.append(value)
    return out, at


def decode_record(blob) -> tuple:
    """(the record cass kept with a message, None) or (None, why there is none to use)."""
    if blob is None:
        return None, None
    data = bytes(blob)
    try:
        value, end = unpack(data)
    except (ValueError, TypeError, UnicodeDecodeError, struct.error, RecursionError, OverflowError):
        return None, "undecodable"
    if end != len(data):
        return None, "undecodable"
    return value, None


def shape_of(record) -> str:
    """Which agent's transcript line a record cass kept is, as far as its parser is concerned."""
    if not isinstance(record, dict):
        return "other"
    if record.get("type") in ("user", "assistant") and isinstance(record.get("message"), dict):
        return "claude-record"
    if "tool_use_id" in record and "source" in record and "message" not in record:
        return "claude-tool"           # a tool result cass split out of the line that carried it
    if "payload" in record and "type" in record:
        return "codex-record"
    if record.get("type") == "message" and isinstance(record.get("message"), dict):
        return "message-record"        # pi and factory
    return "other"


def jsonable(value, counts: collections.Counter):
    """`value` with what JSON cannot hold replaced by text, the same way every time: binary that is UTF-8 by its
    text, other binary and extension values by a placeholder giving their size, map keys by their text."""
    if isinstance(value, dict):
        return {key if isinstance(key, str) else _key_text(key, counts): jsonable(item, counts)
                for key, item in value.items()}
    if isinstance(value, list):
        return [jsonable(item, counts) for item in value]
    if isinstance(value, (bytes, bytearray)):
        counts["binary_values"] += 1
        try:
            return bytes(value).decode("utf-8")
        except UnicodeDecodeError:
            return f"[binary: {len(value)} bytes]"
    if isinstance(value, tuple):
        counts["binary_values"] += 1
        return f"[extension type {value[1]}: {len(value[2])} bytes]"
    return value


def _key_text(key, counts: collections.Counter) -> str:
    if isinstance(key, (bytes, bytearray, tuple)):
        return jsonable(key, counts)
    return json.dumps(key) if key is None or isinstance(key, bool) else str(key)


def dump_line(line) -> bytes:
    return (json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def iso_time(value) -> str | None:
    """A cass message time (milliseconds since the epoch; seconds for a few agents) as a transcript timestamp."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    ms = int(value * 1000 if value < 100_000_000_000 else value)
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms // 1000)) + f".{ms % 1000:03d}Z"
    except (OverflowError, OSError, ValueError):
        return None


def speaker(role) -> str:
    role = (role or "").lower()
    if role in ("assistant", "agent", "model"):
        return "assistant"
    if role in ("tool", "toolresult", "function"):
        return "tool"
    if role in ("system", "developer"):
        return "system"
    return "user"


def message_lines(base: str, role, content, created, record, shape: str, workdir) -> list:
    """The transcript lines one cass message becomes, for `base`'s parser.

    A record of the shape the parser reads is the original line and goes as it is. A tool result cass split out
    of a Claude line becomes a tool_result line. Anything else becomes a line holding the message's text, with
    cass's time for it and the conversation's working directory.
    """
    if shape == RECORD_SHAPES[base]:
        return [record]
    text = content or ""
    if base == "claude" and shape == "claude-tool":
        body = {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": record.get("tool_use_id"), "content": text,
             "is_error": bool(record.get("is_error"))}]}}
    elif not text.strip():
        return []
    else:
        who = speaker(role)
        if who == "system" and base != "codex":
            who = "user"   # the parsers for these agents read only user and assistant lines; cass searched these
        if base == "claude":
            if who == "tool":
                body = {"type": "user", "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "", "content": text}]}}
            else:
                body = {"type": who, "message": {"role": who, "content": [{"type": "text", "text": text}]}}
        elif base == "codex":
            if who == "tool":
                payload = {"type": "function_call_output", "call_id": "", "output": text}
            else:
                said = "input_text" if who == "user" else "output_text"
                named = (role or "").lower() if who == "system" else who
                payload = {"type": "message", "role": named, "content": [{"type": said, "text": text}]}
            body = {"type": "response_item", "payload": payload}
        elif who == "tool" and base == "pi":
            body = {"type": "message", "message": {"role": "toolResult", "content": [{"type": "text", "text": text}]}}
        elif who == "tool":
            body = {"type": "message", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "", "content": text}]}}
        else:
            body = {"type": "message", "message": {"role": who, "content": [{"type": "text", "text": text}]}}
    line = {"type": body.pop("type")}
    stamp = iso_time(created)
    if stamp:
        line["timestamp"] = stamp
    if workdir:
        line["cwd"] = workdir
    line.update(body)
    return [line]


def family(agent: str) -> str:
    """The agent an archive label holds files of: `claude` for `claude` and `claude-<anything>`."""
    return agent if agent in RECORD_SHAPES else agent.split("-", 1)[0]


def lane_label(agent: str) -> bool:
    """Is this archive label one this lane writes (`<agent>-cassdb`, `claude-cassdb-<name>`)?"""
    parts = agent.split("-")
    return len(parts) >= 2 and parts[1] == LANE


def header_line(base: str, created, workdir) -> dict | None:
    """The first line of a rebuilt Codex, pi or Factory transcript: their message records carry no working
    directory (the native file names it once, in a header cass does not keep), and session-search takes a
    file's workspace from the first line that names one. None for Claude, whose records carry their own."""
    if not workdir:
        return None
    if base == "codex":
        line = {"type": "session_meta", "payload": {"cwd": workdir}}
    elif base == "pi":
        line = {"type": "session", "cwd": workdir}
    elif base == "factory":
        line = {"type": "session_start", "cwd": workdir}
    else:
        return None
    when = iso_time(created)
    return {**line, "timestamp": when} if when else line


def session_id(base: str, key: str) -> str | None:
    """The session a key's file belongs to, the way session-search groups files (its `session_of`)."""
    parts = key.split("/")
    found = UUID_TEXT.search(parts[-1] if base == "codex" else parts[0]) or UUID_TEXT.search(key)
    return found.group(0) if found else None


def unread_wal_frames(db: str) -> int | None:
    """How many frames cass's write-ahead log holds past its last checkpoint: writes that a read of the database
    file alone, as this lane makes, does not see. None when it cannot tell."""
    try:
        size = os.path.getsize(db + "-wal")
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    if size <= 32:
        return 0
    try:
        with open(db + "-shm", "rb") as fh:
            index = fh.read(136)
    except FileNotFoundError:
        index = b""
    except OSError:
        return None
    if len(index) == 136 and struct.unpack("=I", index[:4])[0] == WAL_VERSION:
        frames, backfilled = struct.unpack("=I", index[16:20])[0], struct.unpack("=I", index[96:100])[0]
        return max(0, frames - backfilled)
    try:
        with open(db + "-wal", "rb") as fh:
            header = fh.read(32)
    except OSError:
        return None
    page = struct.unpack(">I", header[8:12])[0] if len(header) == 32 else 0
    return (size - 32) // (page + 24) if page else None


class CassDbImporter(Importer):
    """Conversations cass's own database holds and the archive lacks, rebuilt as transcript lines.

    cass kept each message's text and, for most, the transcript line it came from. A conversation whose file is
    gone, and that neither the raw mirror nor a recovery folder had, exists only there. Its lines are rebuilt
    from those records and stored under `<agent>-cassdb`, a label no capture pass writes, under the key its
    file would have had; only keys no other label of that agent holds are written.
    """

    LEDGER = CASSDB_LEDGER
    NAME = "conversation"
    COUNTED = ("conversations", "names_not_found", "settled_before", "stored", "extended", "new_version", "held",
               "empty", "duplicate", "key_in_archive", "session_in_archive", "live_file_left_for_capture",
               "key_in_archive_left_for_later", "placed_native", "placed_stage", "placed_invented", "placed_record",
               "placed_made_up", "no_parser", "refused", "store_errors", "low_disk", "busy", "deferred",
               "bytes_read", "bytes_added", "waited_for_capture", "capture_waits_timed_out", "key_new",
               "key_new_keys", "repeated_records", "undecodable_records", "binary_values", "wal_frames_not_read")
    ALWAYS = ("conversations", "refused")

    def __init__(self, A, store: str, roots: list, db: str, home: str | None = None, **options):
        options["new_keys_only"] = True
        super().__init__(A, store, roots, os.path.dirname(os.path.abspath(db)), **options)
        self.db_path = os.path.abspath(db)
        self.con = None
        self.entries: dict = {}
        self.labels: dict = collections.defaultdict(set)    # agent -> archive labels of that agent this lane never writes
        home = os.path.abspath(os.path.expanduser(home or "~"))
        # Each root's folder as it sits below a home folder, `/.claude/projects/`, to find it in another
        # machine's paths; and each root by agent, to place a path cass made up.
        self.markers = [(root, "/" + root.path[len(home) + 1:] + "/") for root in roots
                        if root.path.startswith(home + os.sep)]
        self.root_of = {}
        for root in roots:
            self.root_of.setdefault(root.agent, root)

    def open_db(self):
        """cass's database, read as its file stands: `immutable` takes no lock and never writes cass's
        `-shm` or `-wal` files, so a run cannot get in cass's way. Writes still in its write-ahead log are not
        seen; `wal_frames_not_read` counts them."""
        uri = "file:" + urllib.parse.quote(self.db_path) + "?immutable=1&mode=ro"
        try:
            con = sqlite3.connect(uri, uri=True)
            con.text_factory = lambda raw: raw.decode("utf-8", "replace")
            for table, columns in (("agents", {"id", "slug"}),
                                   ("conversations", {"id", "agent_id", "workspace_id", "source_id", "external_id",
                                                      "source_path"}),
                                   ("messages", {"conversation_id", "idx", "role", "created_at", "content",
                                                 "extra_bin"}),
                                   ("workspaces", {"id", "path"})):
                found = {row[1] for row in con.execute(f"PRAGMA table_info({table})")}
                if not columns <= found:
                    raise BadDatabase(f"{self.db_path}: table {table} lacks {', '.join(sorted(columns - found))}")
        except sqlite3.Error as error:
            raise BadDatabase(f"{self.db_path}: {error}") from error
        return con

    def close_db(self) -> None:
        if self.con is not None:
            self.con.close()
            self.con = None

    def held_snapshot(self) -> tuple:
        """({agent: keys}, {agent: session ids}) the archive holds under labels this lane never writes."""
        held, sessions = collections.defaultdict(set), collections.defaultdict(set)
        archive = self.A.Archive(self.store, self.roots, readonly=True)
        try:
            for agent, key in archive.db.execute("SELECT DISTINCT agent, key FROM streams"):
                if lane_label(agent):
                    continue
                base = family(agent)
                held[base].add(key)
                self.labels[base].add(agent)
                found = session_id(base, key)
                if found:
                    sessions[base].add(found)
        finally:
            archive.close()
        return held, sessions

    def held_now(self, label: str, key: str, fresh: bool = False) -> bool:
        """Does a label of this agent that this lane never writes hold the key now? `fresh` first reads which
        labels the archive has now, for a label that appeared after the run began."""
        base = family(label)
        if fresh:
            for (agent,) in self.archive.db.execute("SELECT DISTINCT agent FROM streams"):
                if not lane_label(agent) and family(agent) == base:
                    self.labels[base].add(agent)
        return any(self.archive.db.execute("SELECT 1 FROM streams WHERE agent=? AND key=? LIMIT 1",
                                           (agent, key)).fetchone()
                   for agent in sorted(self.labels[base] | {base}))

    def placed(self, base: str, path: str) -> tuple:
        """(how, key, where the file would be) for the key a capture pass would give the conversation's file, or
        (None, None, None). Its own path first; then a root's folder found once in it (another machine's home);
        then a path cass made up, below the agent's root."""
        if path.startswith("/") and "\0" not in path:
            verdict, agent, key = identity(self.A, self.roots, os.path.normpath(path))
            if verdict == "ok" and agent == base:
                return "native", key, os.path.normpath(path)
        padded = "/" + path.lstrip("/")
        for root, marker in self.markers:
            at = padded.find(marker)
            if root.agent != base or at < 0 or padded.find(marker, at + 1) >= 0:
                continue
            where = os.path.normpath(root.path + "/" + padded[at + len(marker):])
            verdict, agent, key = identity(self.A, self.roots, where)
            if verdict == "ok" and agent == base:
                return "stage", key, where
        made_up = INVENTED.match(path)
        root = self.root_of.get(base)
        if made_up and root is not None:
            where = os.path.normpath(root.path + "/" + path[made_up.end():].lstrip("/"))
            verdict, agent, key = identity(self.A, self.roots, where)
            if verdict == "ok" and agent == base:
                return "invented", key, where
        return None, None, None

    def named_session(self, cid: int) -> tuple:
        """(session id, subagent id or None) the conversation's first records name, or (None, None)."""
        session, side, agent_id = None, False, None
        for (blob,) in self.con.execute("SELECT extra_bin FROM messages WHERE conversation_id=? AND extra_bin IS "
                                        "NOT NULL ORDER BY idx LIMIT ?", (cid, RECORD_SCAN)):
            record, _problem = decode_record(blob)
            if not isinstance(record, dict):
                continue
            payload = record.get("payload")
            for holder in (record, payload if isinstance(payload, dict) else None):
                if not isinstance(holder, dict):
                    continue
                names = ("sessionId", "session_id") + (("id",) if holder.get("type") in SESSION_RECORDS else ())
                for name in names:
                    value = holder.get(name)
                    if session is None and isinstance(value, str) and UUID_TEXT.fullmatch(value):
                        session = value
                side = side or holder.get("isSidechain") is True
                value = holder.get("agentId")
                if agent_id is None and isinstance(value, str) and AGENT_ID.fullmatch(value):
                    agent_id = value
        return session, (agent_id if side else None)

    def texts(self, cid: int, limit: int = -1) -> list:
        return [row[0] or "" for row in self.con.execute(
            "SELECT content FROM messages WHERE conversation_id=? ORDER BY idx LIMIT ?", (cid, limit))]

    def openings(self, cid: int) -> list:
        """Hashes of the conversation's first message, first two and first three (as many as it has)."""
        found, digest = [], hashlib.blake2b(digest_size=16)
        for text in self.texts(cid, OPENING):
            digest.update(text[:OPENING_CHARS].encode() + b"\0")
            found.append(digest.copy().digest())
        return found

    def sequence(self, cid: int, cache: dict) -> list:
        if cid not in cache:
            cache[cid] = [hashlib.blake2b(text.encode(), digest_size=16).digest() for text in self.texts(cid)]
        return cache[cid]

    def repeats(self, conversations: list, made_up: set) -> dict:
        """{conversation: the one it repeats} for each conversation in `made_up` whose messages are, in order,
        those of another conversation of its agent or the start of them. The other is kept: one with a real key,
        or the longer, or at equal length the older."""
        found = {}
        by_agent = collections.defaultdict(list)
        for cid, base in conversations:
            by_agent[base].append(cid)
        for base, cids in by_agent.items():
            mine = [cid for cid in cids if cid in made_up]
            if not mine:
                continue
            # A conversation that starts another starts with the same first message, two or three.
            buckets = collections.defaultdict(list)
            for cid in cids:
                for depth, digest in enumerate(self.openings(cid), 1):
                    buckets[(depth, digest)].append(cid)
            cache: dict = {}
            for cid in mine:
                heads = self.openings(cid)
                if not heads:
                    continue
                own = self.sequence(cid, cache)
                for other in buckets[(len(heads), heads[-1])]:
                    if other == cid:
                        continue
                    theirs = self.sequence(other, cache)
                    if theirs[:len(own)] != own:
                        continue
                    if other not in made_up or len(theirs) > len(own) or other < cid:
                        found[cid] = other
                        break
        return found

    def listing(self, names: set | None) -> list:
        """[((label, key), (messages, conversation), name)] of the conversations to settle: a key's copies
        together, shortest first, so a copy that continues a shorter one extends it."""
        self.con = self.open_db()
        frames = unread_wal_frames(self.db_path)
        if frames:
            self.n["wal_frames_not_read"] = frames
            log(f"cass's write-ahead log holds {frames} frame(s) written after its last checkpoint; this run "
                "reads the database as of that checkpoint")
        held, sessions = self.held_snapshot()
        try:
            rows = self.con.execute(
                "SELECT c.id, a.slug, c.source_id, c.source_path, c.external_id, w.path FROM conversations c "
                "JOIN agents a ON a.id = c.agent_id LEFT JOIN workspaces w ON w.id = c.workspace_id "
                "ORDER BY c.id").fetchall()
            wanted, conversations, made_up = [], [], set()
            seen, identities = set(), collections.Counter()
            for cid, slug, source, path, external, workdir in rows:
                name = str(cid)
                if names is not None and name not in names:
                    take = False
                else:
                    take = True
                    seen.add(name)
                    self.n["conversations"] += 1
                path = path or ""
                base = CASS_AGENTS.get(slug)
                # A made-up key comes from what names the conversation in cass, so a later run gives it the same
                # key; conversations named alike are told apart by their order.
                identity_text = "\n".join((slug or "", source or "", path, external or ""))
                identities[identity_text] += 1
                if identities[identity_text] > 1:
                    identity_text += f"\n{identities[identity_text]}"
                token = str(uuid.uuid5(TOKEN_SPACE, identity_text))
                if base is None:
                    if take:
                        self.n["no_parser"] += 1
                        self.n["placed_made_up"] += 1
                        clean = slug if SLUG.fullmatch(slug or "") else "agent-" + token[:8]
                        wanted.append({"cid": cid, "name": name, "base": "claude",
                                       "label": f"claude-{LANE}-{clean}", "key": f"{LANE}-{token}.jsonl",
                                       "how": "made_up", "path": path, "workdir": workdir, "records": False})
                    continue
                conversations.append((cid, base))
                how, key, where = self.placed(base, path)
                if how is None:
                    session, side = self.named_session(cid)
                    if session is not None:
                        how = "record"
                        key = f"{session}/subagents/agent-{side}.jsonl" if side and base == "claude" else \
                            f"{session}.jsonl"
                    else:
                        how, key = "made_up", f"{LANE}-{token}.jsonl"
                        made_up.add(cid)
                if not take:
                    continue
                self.n["placed_" + how] += 1
                if key in held[base]:
                    self.n["key_in_archive"] += 1
                    continue
                if where is not None and os.path.lexists(where):
                    self.n["live_file_left_for_capture"] += 1
                    continue
                if how == "record" and session_id(base, key) in sessions[base]:
                    # Another file of this session is held: compare, as for a made-up key, before taking it.
                    self.n["session_in_archive"] += 1
                    made_up.add(cid)
                wanted.append({"cid": cid, "name": name, "base": base, "label": f"{base}-{LANE}", "key": key,
                               "how": how, "path": path, "workdir": workdir, "records": True})
            repeats = self.repeats(conversations, {entry["cid"] for entry in wanted if entry["cid"] in made_up})
            groups = collections.Counter((entry["label"], entry["key"]) for entry in wanted)
            found = []
            for entry in wanted:
                entry["repeats"] = repeats.get(entry["cid"])
                many = groups[(entry["label"], entry["key"])] > 1
                size = self.con.execute("SELECT count(*) FROM messages WHERE conversation_id=?",
                                        (entry["cid"],)).fetchone()[0] if many else 0
                self.entries[entry["name"]] = entry
                found.append(((entry["label"], entry["key"]), (size, entry["cid"]), entry["name"]))
        except sqlite3.Error as error:
            raise BadDatabase(f"{self.db_path}: {error}") from error
        if names is not None:
            self.n["names_not_found"] = len(names - seen)
            if self.n["names_not_found"]:
                log(f"{self.n['names_not_found']} named conversation(s) are not in cass's database")
        found.sort()
        return found

    def rebuild(self, entry: dict):
        """An open file holding the conversation's transcript lines. It has no name: it goes when it is closed."""
        os.makedirs(self.scratch, mode=0o700, exist_ok=True)
        out = tempfile.TemporaryFile(dir=self.scratch)  # noqa: SIM115 -- returned open; the caller closes it
        try:
            base, previous, headed = entry["base"], None, False
            for role, created, content, blob in self.con.execute(
                    "SELECT role, created_at, content, extra_bin FROM messages WHERE conversation_id=? ORDER BY idx",
                    (entry["cid"],)):
                record, problem = decode_record(blob) if entry["records"] else (None, None)
                if problem:
                    self.n["undecodable_records"] += 1
                shape = shape_of(record) if record is not None else "none"
                if shape == RECORD_SHAPES[base]:
                    if blob == previous:
                        # cass kept the line once for each message it made of it; the line goes once.
                        self.n["repeated_records"] += 1
                        continue
                    previous = blob
                else:
                    previous = None
                lines = message_lines(base, role, content, created, record, shape, entry["workdir"])
                if lines and not headed:
                    headed = True
                    header = header_line(base, created, entry["workdir"])
                    if header:
                        out.write(dump_line(header))
                for line in lines:
                    out.write(dump_line(jsonable(line, self.n)))
            out.flush()
        except sqlite3.Error as error:
            out.close()
            raise Refused(f"cass's database could not be read for this conversation: {error}") from error
        except BaseException:
            out.close()
            raise
        return out

    def prepare(self, name: str) -> tuple:
        entry = self.entries[name]
        row = {self.NAME: name, "agent": entry["label"], "key": entry["key"], "path": entry["path"],
               "method": entry["how"]}
        if entry["repeats"] is not None:
            self.n["duplicate"] += 1
            return dict(row, bytes=0, outcome="duplicate", repeats=str(entry["repeats"])), None
        key = (entry["label"], entry["key"])
        if key not in self.ours and (self.held_now(*key) or self.archive.listed(*key)):
            self.n["key_in_archive_left_for_later"] += 1
            return None, None
        if not self.room(self.scratch, 0):
            raise LowDisk()
        content = self.rebuild(entry)
        size = os.fstat(content.fileno()).st_size
        if size == 0:
            content.close()
            self.n["empty"] += 1
            return dict(row, bytes=0, outcome="empty"), None
        if not self.room(self.scratch, 0):
            content.close()
            raise LowDisk()
        return dict(row, bytes=size), content

    def settle(self, row: dict, content) -> dict | None:
        # Under the archive's lock: a capture pass may have stored the key under its own label since prepare.
        if (row["agent"], row["key"]) not in self.ours and self.held_now(row["agent"], row["key"], fresh=True):
            self.n["key_in_archive_left_for_later"] += 1
            return None
        return super().settle(row, content)

    def run(self, names: set | None = None) -> dict:
        try:
            return super().run(names)
        finally:
            self.close_db()

    def plan(self, names: set | None = None) -> dict:
        """What a run would do, from cass's database and the archive's state. Rebuilds nothing; writes nothing."""
        started = time.monotonic()
        try:
            found = self.listing(names)
            done = self.read_ledger()
            if self.recheck:
                done = set()
            new_keys = set()
            for key, _order, name in found:
                if name in done:
                    self.n["settled_before"] += 1
                elif self.entries[name]["repeats"] is not None:
                    self.n["duplicate"] += 1
                else:
                    self.n["key_new"] += 1
                    new_keys.add(key)
            self.n["key_new_keys"] = len(new_keys)
        finally:
            self.close_db()
        return self.summary(started)


def run_options(parser, A) -> None:
    """The options both lanes take: what a run may do, how far it goes, and how it gives way."""
    parser.add_argument("--plan", action="store_true", help="print what a run would do and write nothing")
    parser.add_argument("--recheck", action="store_true", help="compare entries an earlier run settled again")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many entries (0: no limit)")
    parser.add_argument("--max-seconds", type=int, default=0, help="take no new entry after this long (0: no limit)")
    parser.add_argument("--max-bytes", type=int, default=0,
                        help="take no new entry once this many source bytes were read (0: no limit)")
    parser.add_argument("--min-free-bytes", type=int,
                        default=int(os.environ.get("SESSION_ARCHIVE_MIN_FREE_BYTES") or A.DEFAULT_MIN_FREE),
                        help="store nothing more, and exit 1, once the disk has less free space than this "
                        "(0 turns the floor off)")
    parser.add_argument("--capture-every", type=int, default=DEFAULT_CAPTURE_EVERY,
                        help="seconds between the archive's capture passes; the import waits while one is due "
                        "(0: never wait)")
    parser.add_argument("--json", action="store_true")


def build_parser(A) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="session-import.py", description=__doc__.split("\n\n")[0])
    parser.add_argument("--store", default=None, help="archive folder (default: session-archive.py's own)")
    parser.add_argument("--root", action="append", metavar="AGENT=DIR[:DEPTH]",
                        help="place original paths under this folder instead of the built-in roots (repeatable)")
    sub = parser.add_subparsers(dest="command", required=True)
    mirror = sub.add_parser("mirror", help="import what cass's raw mirror holds and the archive lacks")
    mirror.add_argument("--mirror", default=None, help="the mirror's folder, the one holding `manifests` "
                        "(default: ${XDG_DATA_HOME:-~/.local/share}/coding-agent-search/raw-mirror/v1)")
    mirror.add_argument("--names", default=None, metavar="FILE",
                        help="only the manifest file names listed in FILE, one per line")
    mirror.add_argument("--new-keys-only", action="store_true",
                        help="only keys the archive did not have before the import")
    mirror.add_argument("--scratch", default=None,
                        help="folder for the temporary copy of a transcript kept in chunks "
                        "(default: the store's imports folder)")
    run_options(mirror, A)
    recovery = sub.add_parser("recovery", help="import listed whole transcript files from a recovery folder, "
                              "new keys only")
    recovery.add_argument("--recovery", required=True, metavar="DIR",
                          help="the folder the listed paths are below")
    recovery.add_argument("--list", required=True, metavar="FILE",
                          help="the files to take: a 'path<TAB>size<TAB>sha256' header, then one file per line")
    recovery.add_argument("--home", default=None, metavar="DIR",
                          help="the home folder the roots are found below, to find them inside listed paths "
                          "(default: ~)")
    run_options(recovery, A)
    cassdb = sub.add_parser("cassdb", help="rebuild and import the conversations only cass's database still "
                            "holds, new keys only")
    cassdb.add_argument("--db", default=None, metavar="FILE",
                        help="cass's database (default: "
                        "${XDG_DATA_HOME:-~/.local/share}/coding-agent-search/agent_search.db)")
    cassdb.add_argument("--names", default=None, metavar="FILE",
                        help="only the cass conversation ids listed in FILE, one per line")
    cassdb.add_argument("--home", default=None, metavar="DIR",
                        help="the home folder the roots are found below, to find them inside another "
                        "machine's paths (default: ~)")
    cassdb.add_argument("--scratch", default=None,
                        help="folder for the rebuilt transcript while it is stored (default: the store's "
                        "imports folder)")
    run_options(cassdb, A)
    return parser


def main(argv: list | None = None) -> int:
    A = load_archive()
    args = build_parser(A).parse_args(argv)
    if A.ZSTD is None:
        log("zstd is not on PATH; install it (apt install zstd, brew install zstd)")
        return 3
    os.umask(0o077)            # transcripts hold secrets; the archive is private to its owner
    store = args.store or A.default_store()
    roots = A.parse_roots(args.root)
    options = dict(min_free=args.min_free_bytes, max_bytes=args.max_bytes, max_seconds=args.max_seconds,
                   capture_every=args.capture_every, recheck=args.recheck, limit=args.limit)
    names = None
    if args.command == "recovery":
        recovery = os.path.abspath(os.path.expanduser(args.recovery))
        if not os.path.isdir(recovery):
            log(f"no folder {recovery}")
            return 2
        try:
            rows = read_list(args.list)
        except BadList as error:
            log(str(error))
            return 2
        importer = RecoveryImporter(A, store, roots, recovery, rows, home=args.home, **options)
        if not importer.markers:
            log("no root folder is below the home folder, so no listed path can be placed; give --home")
            return 2
    if args.command in ("mirror", "cassdb") and args.names:
        try:
            with open(args.names, encoding="utf-8") as fh:
                names = {line.strip() for line in fh if line.strip()}
        except OSError as error:
            log(f"cannot read {args.names}: {error.strerror or error}")
            return 2
    if args.command == "cassdb":
        db = os.path.abspath(os.path.expanduser(args.db or default_cass_db()))
        if not os.path.isfile(db):
            log(f"no database file {db}")
            return 2
        importer = CassDbImporter(A, store, roots, db, home=args.home, scratch=args.scratch, **options)
    elif args.command == "mirror":
        mirror = os.path.abspath(os.path.expanduser(args.mirror or default_mirror()))
        if not os.path.isdir(os.path.join(mirror, "manifests")):
            log(f"no manifests folder under {mirror}")
            return 2
        importer = Importer(A, store, roots, mirror, scratch=args.scratch, new_keys_only=args.new_keys_only,
                            **options)
    try:
        report = importer.plan(names) if args.plan else importer.run(names)
    except A.StoreError as error:
        log(str(error))
        return 1
    except BadDatabase as error:
        log(f"cass's database cannot be read here, nothing imported: {error}")
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        print("session-import: " + " ".join(f"{name}={value}" for name, value in report.items()))
    failed = ("refused", "store_errors", "low_disk", "names_not_found", "busy")
    return 1 if any(report.get(name) for name in failed) else 0


if __name__ == "__main__":
    sys.exit(main())
