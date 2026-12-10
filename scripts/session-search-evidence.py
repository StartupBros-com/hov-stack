"""What a search hit shows beside its stored preview: the conversation's title, an excerpt of the
matched block around the query's words, and how the conversation ended.

Text rules and one bounded reader of store files. session-search.py supplies the index rows, the
transcript parsers and the redaction, and decides what is printed. Nothing here prints, and no
error raised here carries transcript text.
"""

from __future__ import annotations

import collections
import fcntl
import json
import os
import re
import selectors
import struct
import subprocess
import time
from collections.abc import Iterable, Iterator

WIDTH = 240  # characters of the matched block a hit shows
SLACK = 24  # how far a cut may move to land on a space
TITLE_CHARS = 100
ENDING_CHARS = 200
BLOCK_CAP = 1_000_000  # characters; a longer block keeps its stored preview
LINE_CAP = 8 << 20  # bytes; a longer transcript line is not parsed
BUDGET_MS = 750  # what one search may spend reading the archive for excerpts
READERS = 4  # store files decoded at once
WORDS_MAX = 32  # query words an excerpt is centred on
CHUNK = 1 << 20

TOKEN = re.compile(r"[^\W_]+")
WORD = re.compile(r"(?:[^\W_]|\*)+")


def query_words(query: str, upper_only: bool | None = None) -> list[str]:
    """The words a hit is expected to hold: the query's terms and phrase words, lowercased, in order,
    without operators and without anything under NOT or a leading "-".

    It reads a query as the index does (session-index-backend.py's lex_query); the tests hold the two
    to each other. `upper_only` is that file's SESSION_OPS_UPPERCASE_ONLY: lowercase and/or/not are words.
    """
    if upper_only is None:
        upper_only = os.environ.get("SESSION_OPS_UPPERCASE_ONLY", "1") != "0"
    words: list[str] = []
    negated = [False]  # one entry per open group
    pending = False  # a NOT waiting for the term, phrase or group it applies to

    def take(found: Iterable[str]) -> None:
        nonlocal pending
        if not negated[-1] ^ pending:
            for word in found:
                if word not in words and len(words) < WORDS_MAX:
                    words.append(word)
        pending = False

    i, n = 0, len(query)
    while i < n:
        c = query[i]
        if c.isspace():
            i += 1
        elif c == "(":
            negated.append(negated[-1] ^ pending)
            pending = False
            i += 1
        elif c == ")":
            if len(negated) > 1:
                negated.pop()
            i += 1
        elif c == '"':
            j = query.find('"', i + 1)
            j = n if j < 0 else j
            take(TOKEN.findall(query[i + 1 : j].lower()))
            i = j + 1
        elif (
            c == "-"
            and (i == 0 or query[i - 1].isspace() or query[i - 1] == "(")
            and i + 1 < n
            and (query[i + 1] in '"(*' or TOKEN.match(query, i + 1))
        ):
            pending = not pending
            i += 1
        else:
            j = i
            while j < n and not query[j].isspace() and query[j] not in '"()':
                j += 1
            run = query[i:j]
            i = j
            if run in ("AND", "OR", "NOT") or (
                not upper_only and run.lower() in ("and", "or", "not")
            ):
                if run.upper() == "NOT":
                    pending = not pending
            else:
                take(word for word in WORD.findall(run.lower()) if word.strip("*"))
    return words


def matcher(words: list[str]) -> re.Pattern[str] | None:
    """One pattern that finds every whole token matching a query word. The number of the group that
    matched, less one, is the word's place in `words`; a * in a word stands for any run of letters."""
    if not words:
        return None
    parts = (
        "(" + r"[^\W_]*".join(re.escape(piece) for piece in word.split("*")) + ")"
        for word in words
    )
    return re.compile(
        r"(?<![^\W_])(?:" + "|".join(parts) + r")(?![^\W_])", re.IGNORECASE
    )


def best_window(occ: list[tuple[int, int, int]], width: int, nwords: int) -> tuple:
    """(distinct words, first match, one past the last match) of the earliest `width`-character window
    holding the most distinct query words. `occ` is (start, end, word) per match, in text order."""
    best = (0, 0, 0)
    counts = [0] * nwords
    distinct = right = 0
    for left in range(len(occ)):
        if left and left - 1 < right:
            word = occ[left - 1][2]
            counts[word] -= 1
            distinct -= counts[word] == 0
        right = max(right, left)
        limit = occ[left][0] + width
        while right < len(occ) and occ[right][1] <= limit:
            word = occ[right][2]
            distinct += counts[word] == 0
            counts[word] += 1
            right += 1
        if distinct > best[0]:
            best = (distinct, left, right)
            if distinct == nwords:
                break
    return best


def _cut(text: str, lo: int, hi: int, keep_from: int, keep_to: int) -> str:
    """text[lo:hi] on one line, each end moved up to SLACK characters to fall between words, never
    into [keep_from, keep_to); "..." marks an end that is not the text's own."""
    if lo and not text[lo - 1].isspace():
        for at in range(lo, min(keep_from, lo + SLACK)):
            if text[at].isspace():
                lo = at + 1
                break
    if hi < len(text) and not text[hi].isspace():
        for at in range(hi - 1, max(keep_to, hi - SLACK) - 1, -1):
            if text[at].isspace():
                hi = at
                break
    body = " ".join(text[lo:hi].split())
    return ("... " if lo else "") + body + (" ..." if hi < len(text) else "")


def excerpt(text: str, words: list[str], width: int = WIDTH) -> tuple[str, int]:
    """(up to `width` characters of `text` around its densest run of distinct query words, how many
    distinct query words the whole text holds). With none of them in it: the head of the text, 0.

    It cuts and does not redact: give it text that is already safe to print, so a credential the
    window's edge would have split is replaced whole before the edge is chosen.
    """
    pattern = matcher(words)
    occ = (
        [(found.start(), found.end(), found.lastindex - 1) for found in pattern.finditer(text)]
        if pattern
        else []
    )
    if not occ:
        return _cut(text, 0, min(len(text), width), 0, 0), 0
    distinct, left, right = best_window(occ, width, len(words))
    if not distinct:  # every match is longer than the window: show the start of the first
        left, right = 0, 1
    start = occ[left][0]
    end = min(occ[right - 1][1], start + width)
    lo = max(0, start - (width - (end - start)) // 2)
    hi = min(len(text), lo + width)
    lo = max(0, hi - width)
    return _cut(text, lo, hi, start, end), len({word for _, _, word in occ})


# Lines that open a transcript without saying what it is about: harness tags, interruption and
# continuation notices, a skill's preamble, rules and bare markup.
WRAPPER = re.compile(
    r"^\s*(?:<[^>]{1,80}>.*|\[Request interrupted.*|\[Workflow harness.*|Caveat:.*"
    r"|This session is being continued.*|Base directory for this skill.*|#+\s*$|[-=*_`~\s]*)$",
    re.IGNORECASE,
)
TAGGED = re.compile(r"<([a-zA-Z][\w-]{0,40})>(.*?)</\1>", re.DOTALL)
# Tagged spans the harness wrote, not the person: dropped whole.
SKIP_TAGS = frozenset(
    {
        "system-reminder",
        "local-command-stdout",
        "local-command-stderr",
        "local-command-caveat",
        "command-message",
        "command-name",
        "command-stdout",
        "task-notification",
        "user-prompt-submit-hook",
        "environment_context",
        "user_instructions",
        "bash-stdout",
        "bash-stderr",
        "bash-input",
        "ADDITIONAL_METADATA",
        "USER_SETTINGS_CHANGE",
    }
)
# Tagged spans that hold what was asked: read first.
LIFT_TAGS = ("command-args", "user_query", "task", "USER_REQUEST")


def meaningful_lines(text: str) -> Iterator[str]:
    for tag, inner in TAGGED.findall(text):
        if tag in LIFT_TAGS and inner.strip():
            text = inner + "\n" + text
            break
    text = TAGGED.sub(
        lambda found: "" if found.group(1) in SKIP_TAGS else found.group(0), text
    )
    for line in text.split("\n"):
        line = " ".join(line.split())
        if len(line) >= 8 and not WRAPPER.match(line) and TOKEN.search(line):
            yield line.lstrip("#>*- ")


def title_line(first: str | None, users: Iterable[str] = ()) -> str | None:
    """The first line of the opening prompts that says what the conversation is about; None when no
    line does. Give it text that is already safe to print."""
    for text in (first or "", *users):
        for line in meaningful_lines(text):
            return line[:TITLE_CHARS]
    return None


def ending_line(last: str | None) -> str | None:
    """How a transcript ended: the opening of its last assistant message. Give it safe text."""
    if not last:
        return None
    return " ".join(meaningful_lines(last))[:ENDING_CHARS] or None


def uncut(text: str, cap: int) -> str:
    """`text` without its last word when it was stored cut at `cap` characters. A credential the cut
    split is too short for a redaction rule to know, so it is dropped before the rules run, not shown
    as far as it goes."""
    return text if len(text) < cap else re.sub(r"\S+\Z", "", text)


def helper_file(file: str) -> bool:
    """Is this the transcript of a helper (a subagent), not of the conversation that started it?"""
    return "/subagents/" in file or file.rsplit("/", 1)[-1].startswith("agent-")


class Lines:
    """Cuts the wanted lines out of one decoded stream as its chunks arrive. It parses nothing and
    keeps no line it was not asked for. Lines count from 1, as hit refs do."""

    def __init__(
        self,
        wanted: Iterable[int],
        limit: int,
        *,
        first_line: int = 1,
        skip_partial: bool = False,
    ):
        self.wanted = collections.deque(sorted({n for n in wanted if n > 0}))
        self.left = max(0, limit)  # decoded bytes remaining up to the indexed boundary
        self.seen = max(0, first_line - 1)  # line ends passed before this stream offset
        self.skip_partial = bool(skip_partial)  # discard bytes up to the first \n (finishes prior split line)
        self.part: bytearray | None = None  # the wanted line being collected

    @property
    def done(self) -> bool:
        return not self.wanted or self.left <= 0

    def feed(self, chunk: bytes) -> list[tuple[int, bytes | None]]:
        """(line number, its bytes) for each wanted line this chunk completes; None for the bytes of
        a line longer than LINE_CAP."""
        out: list[tuple[int, bytes | None]] = []
        chunk = chunk[: self.left]
        self.left -= len(chunk)
        pos = 0
        if self.skip_partial:
            nl = chunk.find(b"\n")
            if nl < 0:
                return out
            pos = nl + 1
            self.skip_partial = False
        while self.wanted and pos < len(chunk):
            target = self.wanted[0]
            if target <= self.seen:
                self.wanted.popleft()
                continue
            if self.part is None:
                skip = target - 1 - self.seen
                if skip:
                    count = chunk.count(b"\n", pos)
                    if count < skip:
                        self.seen += count
                        return out
                    pos = len(chunk) - len(chunk[pos:].split(b"\n", skip)[-1])
                    self.seen += skip
                self.part = bytearray()
            end = chunk.find(b"\n", pos)
            stop = len(chunk) if end < 0 else end
            if len(self.part) + stop - pos > LINE_CAP:
                # Still inside this line: the next wanted line counts its end like any other.
                out.append((target, None))
                self.wanted.popleft()
                self.part = None
                continue
            self.part += chunk[pos:stop]
            if end < 0:
                return out
            out.append((target, bytes(self.part)))
            self.wanted.popleft()
            self.part = None
            self.seen += 1
            pos = end + 1
        return out


def _stop(proc: subprocess.Popen) -> None:
    try:
        proc.kill()
    except OSError:
        pass
    if proc.stdout is not None:
        proc.stdout.close()
    proc.wait()


_NATIVE_HDR = struct.Struct("<IIi")


def _read_lines_native(
    jobs: list[tuple],
    extractor: str,
    deadline: float,
    workers: int,
) -> tuple[bool, Iterator[tuple[int, int, bytes | None]]]:
    """Run one parallel native `extract-lines` helper process over all jobs.

    Returns `(started, generator)`. If the helper exits nonzero before yielding any line (for
    example an older binary without `extract-lines`), callers fall back to `zstd -dcq`.
    """
    remaining_ms = int((deadline - time.monotonic()) * 1000)
    if remaining_ms <= 0:
        return True, iter(())

    payload_jobs = []
    for job in jobs:
        if len(job) == 3:
            path, limit, wanted = job
            store_off, content_off, first_line, skip_partial = 0, 0, 1, False
        else:
            path, limit, wanted, store_off, content_off, first_line, skip_partial = job
        payload_jobs.append(
            {
                "path": path,
                "limit": int(limit),
                "wanted": sorted({int(n) for n in wanted if n > 0}),
                "store_off": int(store_off),
                "content_off": int(content_off),
                "first_line": int(first_line),
                "skip_partial": bool(skip_partial),
            }
        )
    req_bytes = json.dumps(
        {
            "deadline_ms": remaining_ms,
            "line_cap": LINE_CAP,
            "workers": max(workers, 8),
            "jobs": payload_jobs,
        }
    ).encode("utf-8")

    try:
        proc = subprocess.Popen(
            [extractor, "extract-lines"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False, iter(())

    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(req_bytes)
        proc.stdin.close()
    except OSError:
        _stop(proc)
        return False, iter(())

    # Probe first chunk before committing to native mode so an old binary without `extract-lines`
    # falls back cleanly to `zstd -dcq`.
    fd = proc.stdout.fileno()
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    buf = bytearray()

    def _fill(need: int) -> bool:
        while len(buf) < need:
            wait = deadline - time.monotonic()
            if wait <= 0:
                return False
            if not sel.select(wait):
                return False
            try:
                chunk = os.read(fd, max(CHUNK, need - len(buf)))
            except OSError:
                return False
            if not chunk:
                return False
            buf.extend(chunk)
        return True

    first_ok = _fill(_NATIVE_HDR.size)
    if not first_ok and not buf:
        rc = proc.poll()
        if rc is None:
            wait = max(0.0, min(0.05, deadline - time.monotonic()))
            try:
                rc = proc.wait(timeout=wait)
            except subprocess.TimeoutExpired:
                rc = None
        sel.close()
        _stop(proc)
        # Nonzero exit with zero output -> unsupported subcommand/error -> fall back to zstd.
        if rc not in (None, 0):
            return False, iter(())
        return True, iter(())

    def _gen() -> Iterator[tuple[int, int, bytes | None]]:
        pos = 0
        try:
            while True:
                if len(buf) - pos < _NATIVE_HDR.size:
                    if pos:
                        del buf[:pos]
                        pos = 0
                    if not _fill(_NATIVE_HDR.size):
                        return
                job_idx, line_no, byte_len = _NATIVE_HDR.unpack_from(buf, pos)
                pos += _NATIVE_HDR.size
                if byte_len < 0:
                    yield job_idx, line_no, None
                    continue
                if len(buf) - pos < byte_len:
                    if pos:
                        del buf[:pos]
                        pos = 0
                    if not _fill(byte_len):
                        return
                data = bytes(buf[pos : pos + byte_len])
                pos += byte_len
                yield job_idx, line_no, data
        finally:
            sel.close()
            _stop(proc)

    return True, _gen()


def read_lines(
    jobs: list[tuple],
    zstd: str,
    deadline: float,
    readers: int = READERS,
    extractor: str | None = None,
) -> Iterator[tuple[int, int, bytes | None]]:
    """Yield (job number, line number, the line's bytes) as each wanted line is cut from its store file.

    A job is (store file, decoded bytes the index has read, wanted line numbers), optionally followed
    by a seek checkpoint (store_off, content_off, first_line, skip_partial) pointing to a zstd frame
    boundary at or before the earliest wanted line. When `extractor` names a `session-index-tantivy`
    binary, extraction runs in parallel in one native process using libzstd + SIMD newline scanning,
    falling back transparently to `zstd -dcq` if unavailable. Otherwise at most `readers` files are
    decoded at once, in job order. A line is yielded with None when it is longer than LINE_CAP, and
    not yielded at all when its file cannot be opened or decoded, ends before the line, or is still
    being read at `deadline` (time.monotonic seconds).

    Every decoder is killed before this generator finishes, whether it runs out, is closed early or
    fails: close it (contextlib.closing) when you stop reading it.
    """
    if extractor and jobs:
        started, gen = _read_lines_native(jobs, extractor, deadline, readers)
        if started:
            yield from gen
            return
    waiting = collections.deque(enumerate(jobs))
    running: dict[int, subprocess.Popen] = {}
    selector = selectors.DefaultSelector()
    try:
        while waiting or running:
            wait = deadline - time.monotonic()
            if wait <= 0:  # checked before a decoder is started, so a spent allowance starts none
                return
            while waiting and len(running) < readers:
                number, job = waiting.popleft()
                if len(job) == 3:
                    path, limit, wanted = job
                    store_off, content_off, first_line, skip_partial = 0, 0, 1, False
                else:
                    path, limit, wanted, store_off, content_off, first_line, skip_partial = job
                wanted_list = sorted({n for n in wanted if n > 0})
                if not wanted_list:
                    continue
                # Defensive guard: never seek past the earliest wanted line.
                if first_line > wanted_list[0] or store_off < 0 or content_off < 0 or content_off > limit:
                    store_off, content_off, first_line, skip_partial = 0, 0, 1, False
                lines = Lines(
                    wanted_list,
                    limit - content_off,
                    first_line=first_line,
                    skip_partial=skip_partial,
                )
                if lines.done:
                    continue
                try:
                    with open(path, "rb") as fh:
                        if store_off:
                            os.lseek(fh.fileno(), store_off, os.SEEK_SET)
                        proc = subprocess.Popen(
                            [zstd, "-dcq"],
                            stdin=fh,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL,
                        )
                except OSError:
                    continue
                assert proc.stdout is not None
                try:  # a larger pipe means fewer wakeups; Linux only, and never required
                    fcntl.fcntl(proc.stdout, fcntl.F_SETPIPE_SZ, CHUNK)
                except (AttributeError, OSError):
                    pass
                running[number] = proc
                selector.register(proc.stdout, selectors.EVENT_READ, (number, lines))
            if not running:
                continue
            for key, _ in selector.select(wait):
                number, lines = key.data
                try:
                    chunk = os.read(key.fd, CHUNK)
                except OSError:
                    chunk = b""
                for line, data in lines.feed(chunk):
                    yield number, line, data
                if not chunk or lines.done:
                    selector.unregister(key.fileobj)
                    _stop(running.pop(number))
    finally:
        for proc in running.values():
            _stop(proc)
        selector.close()
