#!/usr/bin/env python3
"""session-search.py: full-text search over the session archive.

  index    read what each archived transcript gained since the last run, cut it
           into one doc per message block, and hand the docs to the index backend
  search   one query, one process: the best sessions, each with the transcript
           line that matched
  show     print the transcript around a hit
  status   what is indexed, what is waiting, the last run

The archive (session-archive.py) is the only source. Nothing here reads an
agent's own transcript folders, so a session stays searchable after the agent
deletes it, and the index can be thrown away and rebuilt from the archive.

What gets indexed: every `.jsonl` stream of Claude Code, Codex, pi and factory
except `journal.jsonl`. Tool-result files, `*.meta.json` and workflow state are
archived but not indexed. Each version of a rewritten file is its own stream.
A root the archive follows by hand under a label like `pi-runtime` is read as
that agent's (`--agent pi` finds it).
Search returns one hit per session by default, so a main transcript and its
subagents share a result. `search --group-by file` returns each matching archived
file version separately. Once bounded transcript cards are ready, their lexical
evidence automatically reorders the first 120 eligible files; `show` refs stay
the same. Old indexes gain cards after normal indexing, within its remaining
budgets. Status reports file_cards as unavailable, backfilling or usable;
search uses baseline order while cards are unavailable or backfilling. No lexical
rebuild is needed.
The order of sessions. By default a session stands where its best file stands in
that file order and shows that file's hit (`--session-order best-file`). A card
scores the query against its file's title, prompts and replies, so a conversation
about the words tends to stand above one that mentions them once. Every default
search therefore asks the backend for 120 files and scores their cards; when those
hold fewer sessions than the page needs, one more ask brings the other sessions,
which follow in baseline order.
`--session-order baseline` is the backend's own session order, each session at
its best-matching block; a first page gets it as well while cards are unavailable
or backfilling. `--robot-meta` names the order used (`_meta.session_order`, with
`ranking_order` card or baseline). A cursor keeps the order of its first page; one
printed before this choice existed continues in baseline order.
Three search defaults serve an agent asking from inside a session. Its own session
(CLAUDE_CODE_SESSION_ID) stays in the hits, as cass keeps it, except its search
echoes: a tool call that runs session-search search or show, cass search, view or
expand, cass-rerank or cass-vec, and that call's result, found by its call id
(`--keep-own-session` keeps them too; `--exclude-session` leaves a whole session
out, the asking one included). A search stops after 120 seconds and prints
what it found (`--timeout`, 0 for none). A query with no hit is searched once more
with its words and phrases joined by OR, and the output names the query it replaced
(`or_retry_of`); a query that uses OR or NOT is never rewritten (`--no-or-retry`).
A page reached by `--offset` with no cursor is searched the way a first page is,
retry included, in the order that search gets now; a cursor keeps the query and the
order of its first page and says so when the cards have changed under it. Text
output's `more:` line names `--session-order baseline` when its page was in that order.
A doc is one text, thinking, tool-call or tool-result block; its id is
`<agent>/<key>:<line>:<block>`, where line is the 1-based line of the
transcript. Only whole lines are indexed: a last line with no newline yet waits
for the run after its newline arrives.

What a hit shows. Beside `preview` (the first 200 characters of the matched
block, as the index stored them) each hit carries `title`, the first line of
the conversation's opening prompt that says what it is about (a subagent's file
takes its main conversation's title, else the task it was handed); `snippet`,
up to 240 characters of the matched block around its densest run of the
query's words; `kind`, the block's kind; and `words`, [found, asked], how many
of the query's words the block holds. `ending`, the opening of the last
assistant message in the hit's file, is answered only when `--fields` names
it: a long conversation's last message is mostly about something other than
the search (#1084). Title and ending come from the file cards in the index and
are null when the opening or the ending says nothing. The
excerpt is cut from the archive at query time (`snippet_source: block`).
Reading gets 750 ms of a search, and never more than `--timeout` leaves. A hit
keeps its preview as its snippet (`snippet_source: preview`, `kind` and `words`
null) when its block was not read in time (`slow`), the store file no longer
holds the indexed bytes or the block no longer starts with its preview
(`changed`), its line or block is over the size cap (`large`), or the store
file cannot be read (`unreadable`); `--robot-meta` counts each under
`_meta.evidence`. A failed read never fails a search. A search that prints no
excerpt reads no store file: a `--fields` list without `snippet`, `kind` or
`words` (`minimal` and `summary` are such lists), `--robot-format sessions`
and `--dry-run`. The cutting rules and the reader are session-search-evidence.py.

What gets printed. `search` previews and `show` text pass through a credential
redactor before anything else touches them, then `--highlight`, then the
length cut. A hit's excerpt, title and ending are redacted as whole texts and
cut afterwards, so a credential at the edge of a cut is replaced whole; where
a card stored a text cut short, the word that cut split is dropped first.
The rules are papercut's own table (bin/papercut.py REDACTIONS, the
one its capture paths share), loaded only when the text carries one of their
trigger substrings, plus the few cases a 200-character preview or a tool
call's JSON-escaped input adds. The index and the archive keep the raw text, so
a search for a leaked token still finds where it leaked; `--no-redact` prints it.

How a run stays cheap. A stream's store file only grows by whole zstd frames,
one per capture pass, so the cursor kept for a stream is the store offset its
last run ended at, the content offset that goes with it, and the bytes of the
unfinished last line. The next run decodes from that offset, never from zero.
A hash of the 64 store bytes before the offset travels with the cursor: when
it no longer matches, or the archive's own cursor is behind this one (the
archive repaired the file), the stream's docs are removed and it is indexed
again from its first byte.

How a run survives a kill. The files a batch touches are written to
`pending.json` before the backend is called and cleared after the cursors are
committed. A run that finds the list removes those files from the index and
indexes them again, so a doc is never in the index twice; when the killed call
was the one that created the index, the backend's folder is emptied instead,
since everything in it came from that call. The backend's files are fsynced
before the cursors are committed. A stream that cannot be decoded, or that the
archive changed while it was being read, is left as it was for the next run.

The backend is a separate file (session-index-backend.py) with five commands:
`build <docs.jsonl> <dir>`, `update <docs.jsonl> <dir>`, `remove <dir>
<files.txt>`, `query <dir> <limit> <query>` and `check <dir>`. It is the index
campaign's docseg-bm25 engine (issue 885), scored in the form that ships; its
own header describes the file layout and its limits.

When the backend's format changes. `check` exits 4 on an index written in a
format the backend no longer reads. An index run asks first, and on that answer
forgets its cursors, empties the backend's folder and indexes the archive
again, newest capture first, within the same budgets as any run. Until that has
finished, a search finds only what has been indexed again. A backend with no
`check` command is never taken for stale.

When the host is busy. `index --busy-check CMD` (or SESSION_SEARCH_BUSY_CHECK)
names a command that says whether a run may read now: exit 0 lets it go on. Any
other exit, a command that cannot start, or one still running after 20 seconds
counts as busy, and the run takes no new stream; what waits is taken by a later
run (`deferred` and `busy=1` in its summary, exit 0). The command runs before the
first work that waits (a stream or the one-time session index build), then
every 30 seconds while work waits. With no command a run never waits on one.

Index: $SESSION_SEARCH_DIR, else ${XDG_DATA_HOME:-~/.local/share}/session-search-tantivy (the one
hov-search reads) where hov-search is installed, else ${XDG_DATA_HOME:-~/.local/share}/session-search-fmt3.
A host that has only the second keeps using it until `--backend tantivy index` builds the first.
Store: --store, else session-archive.py's own default.
Environment: SESSION_SEARCH_MAX_SECONDS, SESSION_SEARCH_MAX_BYTES,
SESSION_SEARCH_BATCH_BYTES, SESSION_SEARCH_MIN_FREE_BYTES, SESSION_SEARCH_BUSY_CHECK,
SESSION_SEARCH_BACKEND.
Exit: 0 ok, also when another index run holds the lock · 1 a stream could not
be read, the backend failed, the disk is below the free-space floor with
index work waiting, or there is no index to search · 2 usage · 3 zstd is missing.
"""

from __future__ import annotations

import argparse
import base64
import calendar
import collections
import contextlib
import fcntl
import functools
import hashlib
import importlib.util
import io
import json
import logging
import math
import os
import re
import selectors
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import BinaryIO, Literal

HERE = os.path.dirname(os.path.realpath(__file__))
ARCHIVE_SCRIPT = os.path.join(HERE, "session-archive.py")
BACKEND_SCRIPT = os.path.join(HERE, "session-index-backend.py")
TANTIVY_FOLDER = "session-search-tantivy"
TANTIVY_BIN = os.path.join(
    os.path.dirname(HERE), "tools", "hov-search", "target", "release", "hov-search"
)


def find_tantivy_bin() -> str | None:
    """Locate hov-search, which answers the backend commands for a Tantivy index, if this host has it."""
    candidates = [
        TANTIVY_BIN,
        shutil.which("hov-search"),
        os.path.join(os.path.expanduser("~"), ".local", "bin", "hov-search"),
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def native_extractor(zstd_bin: str | None = None) -> str | None:
    """Return the native parallel zstd line extractor binary when real zstd is configured."""
    if os.environ.get("SESSION_SEARCH_NATIVE_EXTRACT") == "0":
        return None
    if zstd_bin is not None and os.path.basename(zstd_bin) != "zstd":
        return None
    return find_tantivy_bin()


def backend_for_index(folder: str) -> str | None:
    """Which engine an index folder is for: its manifest says; with nothing built yet, its name does."""
    manifest = os.path.join(folder, "backend", "manifest.json")
    try:
        with open(manifest, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return "tantivy" if os.path.basename(os.path.normpath(folder)) == TANTIVY_FOLDER else None
    except (OSError, ValueError):
        return None
    # Any version: the engine itself says when an older one has to be built again.
    if isinstance(data, dict) and str(data.get("fmt")).startswith("tantivy-"):
        return "tantivy"
    return None


def resolve_backend(spec: str | None) -> str:
    """Resolve a backend selector ('python', 'tantivy', or a path) to an executable or script path."""
    if not spec or spec == "python":
        return BACKEND_SCRIPT
    if spec == "tantivy":
        found = find_tantivy_bin()
        if found:
            return found
        raise SystemExit(
            "session-search: the tantivy backend is hov-search, which is not installed; build it with "
            f"`bash {os.path.join(HERE, 'install-hov-search.sh')}`"
        )
    return spec


def backend_argv(backend_path: str, *args: str) -> list[str]:
    """Command vector for running a backend: Python scripts run under `python3 -I`, compiled binaries directly."""
    if backend_path.endswith(".py") or not os.access(backend_path, os.X_OK):
        return [sys.executable, "-I", backend_path, *args]
    return [backend_path, *args]
_cards_spec = importlib.util.spec_from_file_location(
    "session_search_cards", os.path.join(HERE, "session-search-cards.py")
)
assert _cards_spec is not None and _cards_spec.loader is not None
CARDS = importlib.util.module_from_spec(_cards_spec)
_cards_spec.loader.exec_module(CARDS)
_evidence_spec = importlib.util.spec_from_file_location(
    "session_search_evidence", os.path.join(HERE, "session-search-evidence.py")
)
assert _evidence_spec is not None and _evidence_spec.loader is not None
EVIDENCE = importlib.util.module_from_spec(_evidence_spec)
_evidence_spec.loader.exec_module(EVIDENCE)

GUARD = 64  # store bytes before a cursor whose hash is kept with it
DEFAULT_MAX_SECONDS = 15 * 60  # a run takes no new stream after this long
DEFAULT_MAX_BYTES = 8 << 30  # decoded bytes per run before the rest waits
DEFAULT_BATCH_BYTES = (
    256 << 20
)  # doc text handed to the backend in one call (a stream is never split)
DEFAULT_MIN_FREE = (
    10 << 30
)  # free bytes on the index's disk below which a run indexes nothing more
BUSY_EVERY = 30  # seconds of a run between two asks of the busy check
BUSY_TIMEOUT = 20  # seconds the busy check may take before it counts as busy
OVERFETCH = 10  # sessions asked of the backend per session wanted, when a filter is set
STALE_INDEX = (
    4  # the backend's `check` exit status for an index in a format it does not read
)

UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS streams(
  file TEXT PRIMARY KEY, agent TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL,
  session TEXT NOT NULL, cwd TEXT,
  store_off INTEGER NOT NULL, content_off INTEGER NOT NULL, guard BLOB NOT NULL, carry BLOB NOT NULL,
  lines INTEGER NOT NULL, first_ts INTEGER NOT NULL, last_ts INTEGER NOT NULL, docs INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS frame_offsets(
  file TEXT NOT NULL, first_line INTEGER NOT NULL,
  store_off INTEGER NOT NULL, content_off INTEGER NOT NULL, skip_partial INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(file, first_line));
CREATE TABLE IF NOT EXISTS echo_blocks(
  file TEXT NOT NULL, line INTEGER NOT NULL, block INTEGER NOT NULL,
  PRIMARY KEY(file, line, block));
CREATE TABLE IF NOT EXISTS echo_calls(
  file TEXT NOT NULL, call_id TEXT NOT NULL,
  PRIMARY KEY(file, call_id));
CREATE TABLE IF NOT EXISTS echo_streams(
  file TEXT PRIMARY KEY, store_off INTEGER NOT NULL, content_off INTEGER NOT NULL);
"""

COUNTERS = (
    "streams",
    "waiting",
    "indexed",
    "new",
    "grown",
    "restarted",
    "docs",
    "bad_lines",
    "removed",
    "recovered",
    "rebuilt",
    "deferred",
    "left_for_next_run",
    "store_errors",
    "low_disk",
    "busy",
    "bytes_decoded",
    "text_bytes",
    "backend_calls",
    "shrank",
    "card_bytes_decoded",
    "card_backfilled",
    "card_waiting",
    "card_deferred",
    "card_errors",
)


class BackendError(Exception):
    """The index backend exited non-zero; the run stops and the next one recovers."""


def log(message: str) -> None:
    print(f"session-search: {message}", file=sys.stderr)


PAPERCUT_SCRIPT = os.path.join(HERE, os.pardir, "bin", "papercut.py")
WITHHELD = "[text withheld: the credential redaction rules did not load]"
_KB = "PRIV" + "ATE KEY-----"  # split so secret scanners do not flag this file
_PREFIXES = r"sk-|gh[pousr]_|github_pat_|xox[abprs]-|AKIA|ASIA|glpat-|[spr]k_(?:live|test)_|AIza"
# papercut's _EDGE: where a token may begin, straight after an encoded separator included.
_EDGE = (
    r"(?:\b|\\[bfnrtv0]|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|%[0-7][0-9a-fA-F]"
    r"|(?:\x1b|\\(?:u001[bB]|x1[bB]|033|e))\[[0-9;]*[A-Za-z])"
)
_NAME = (
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key)"
)
# Vendors papercut's table does not name: xAI, Groq, Hugging Face, npm, Supabase, PostHog,
# Stripe webhooks, Replicate, Firecrawl, Vercel, Resend. Then a Discord bot's token, a Google
# OAuth client secret, a Tailscale key and a Supabase secret key (its body holds _ and -, which
# the vendor rule's does not).
_VENDORS = (
    r"(?:xai-|gsk_|hf_|npm_|sbp_|phx_|whsec_|r8_|fc-|vcp_|re_[A-Za-z0-9]{6,12}_)"
)
_OTHER_TOKENS = (
    r"(?:[MNO][\w-]{23,27}\.[\w-]{6}\.[\w-]{7}|GOCSPX-|tskey-[a-z]+-|sb_secret_)[\w-]{20}"
)
# A password someone typed in plain words, where papercut's rule for a name before : or =
# does not reach: "sudo pw is x", "**password:** x", "use x as the password". The value holds
# a digit or one of @#$%^&, so "the password is required" stays readable, and a password made
# only of letters stays visible. The same pattern text, piece by piece, is in
# tools/hov-search/src/redact.rs; blanks are spelled out because \s differs there.
_PW = r"(?ai:\b(?:pw|pwd|passwd|password|passcode|passphrase)s?\b)"
_PW_GAP = r"[ \t\r\n\xa0]{1,3}"
_PW_CHAR = r"[^ \t\r\n\xa0\x22`]"
_PW_MARK = r"[0-9@#$%^&]"
_PW_VALUE = (
    r"[\x22'`*_\\(\[]{0,4})(?:"
    + _PW_CHAR + r"{3,64}" + _PW_MARK + _PW_CHAR + r"*|"
    + _PW_CHAR + r"{2}" + _PW_MARK + _PW_CHAR + r"+|"
    + _PW_CHAR + _PW_MARK + _PW_CHAR + r"{2,}|"
    + _PW_MARK + _PW_CHAR + r"{3,})"
)
_PW_NEXT = r"(" + _PW + _PW_GAP + _PW_VALUE
_PW_LATER = (
    r"(" + _PW + r"[^\n]{0,60}?(?:[:=>\u2192]\**[ \t\r\n\xa0]{0,3}|[|,\u2013\u2014-]" + _PW_GAP
    + r"|(?:['\u2019]s|[ \t\r\n\xa0](?ai:is|was|are|be|to|and|or))" + _PW_GAP + r")"
    + r"(?:(?ai:now|still|just|always|currently|maybe|probably|actually|literally|only|it['\u2019]?s)"
    + _PW_GAP + r"){0,2}" + _PW_VALUE
)
_PW_BEFORE = (
    r"(\A|[ \t\r\n\xa0])([^ \t\r\n\xa0]{4,64})(" + _PW_GAP + r"(?ai:is|was|as|for)" + _PW_GAP
    + r"(?:[A-Za-z'\u2019-]{1,12}" + _PW_GAP + r"){0,4}" + _PW
    + r"(?:[ \t\r\n\xa0.,;:!?)\x22'`*|]|\Z))"
)
# One cheap search decides whether a text needs the rules at all. It must match
# wherever a rule below or in papercut's table would change the text (the tests
# check that on every fixture): the key-block header, URL userinfo, a webhook
# path, a token prefix, a JWT, or a secret-bearing name next to : or =. The prefixes
# carry no edge here: the rules decide where a token may begin.
TRIGGER = re.compile(
    _KB + r"|://[^\s:@/]+:[^\s@/]+(?:@|\Z)|webhooks/\d|" + _PREFIXES
    + r"|eyJ|" + _VENDORS + r"[A-Za-z0-9]{20}|" + _OTHER_TOKENS
    + r"|(?i:bearer\s|authorization(?:\\?[\"'])?\s*[:=]|" + _NAME + r"(?:\\*[\"'])?\s*[:=]"
    + r")|" + _PW
)
# Cases papercut's capture text never needed, run after its table:
EXTRA_REDACTIONS = [
    # a key block with no END line: a preview stops at 200 characters
    (
        re.compile(r"(-----BEGIN [A-Z ]*" + _KB + r")(?!<redacted>)[\s\S]+\Z"),
        r"\1<redacted>",
    ),
    # a token cut off at the end of a preview, too short for papercut's {8,}
    (
        re.compile(r"(" + _EDGE + r"(?:" + _PREFIXES + r"))[\w-]{1,7}\Z"),
        r"\1<redacted>",
    ),
    # a URL's password cut off at the end of a preview, before the @ papercut's rule
    # needs. A host and port ending the text look the same, so up to five digits are
    # left alone: a password's first five digits, cut there, stay visible.
    (re.compile(r"(://[^\s:@/]+:)(?!\d{1,5}\Z)[^\s@/]+\Z"), r"\1<redacted>"),
    # AWS STS key id
    (re.compile(r"(" + _EDGE + r"ASIA)[0-9A-Z]{16}\b"), r"\1<redacted>"),
    (
        re.compile(r"(discord(?:app)?\.com/api/webhooks/\d+/)[\w-]{20,}"),
        r"\1<redacted>",
    ),
    # a secret-bearing name in JSON-escaped text (a tool call's input), where
    # papercut's rule stops at the backslash of \". No [\w-]{0,64} prefix: any
    # leading identifier characters stay untouched in surrounding text.
    (
        re.compile(
            r"("
            + _NAME
            + r"(?:\\[\"']\s*[:=]\s*(?:\\[\"'])?|\s*[:=]\s*\\[\"']))[^\s\"'\\,;&)]{4,}",
            re.IGNORECASE,
        ),
        r"\1<redacted>",
    ),
    (
        re.compile(r"(" + _EDGE + _VENDORS + r")[A-Za-z0-9]{20,}"),
        r"\1<redacted>",
    ),
    (re.compile(r"(" + _EDGE + r")" + _OTHER_TOKENS + r"[\w-]*"), r"\1<redacted>"),
    # a password typed in words: right after the word, further on (twice, for "x or y"), before it
    (re.compile(_PW_NEXT), r"\1<redacted>"),
    (re.compile(_PW_LATER), r"\1<redacted>"),
    (re.compile(_PW_LATER), r"\1<redacted>"),
    (
        re.compile(_PW_BEFORE),
        lambda m: m[1] + "<redacted>" + m[3] if re.search(_PW_MARK, m[2]) else m[0],
    ),
]
_rules: list[tuple[re.Pattern[str], str]] | Literal[False] | None = None


def redaction_rules():
    """papercut's REDACTIONS then EXTRA_REDACTIONS, loaded once; None when papercut will not load."""
    global _rules
    if _rules is None:
        try:
            spec = importlib.util.spec_from_file_location(
                "papercut_for_search", PAPERCUT_SCRIPT
            )
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            _rules = list(module.REDACTIONS) + EXTRA_REDACTIONS
        except Exception:
            logging.getLogger(__name__).exception(
                "session-search: the credential redaction rules did not load; text is withheld"
            )
            _rules = False
    return _rules or None


def apply_redactions(text: str) -> str:
    """Every rule, with no trigger check: redact() must equal this on any text."""
    rules = redaction_rules()
    if rules is None:
        return WITHHELD
    for pattern, replacement in rules:
        text = pattern.sub(replacement, text)
    return text


def redact(text: str) -> str:
    """Text with credentials replaced by <redacted>; returned as it is, at no cost, with no trigger in it."""
    if not text or not TRIGGER.search(text):
        return text
    return apply_redactions(text)


def load_archive():
    """session-archive.py as a module: the store's layout and read rules live there."""
    name = "session_archive_for_search"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ARCHIVE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---- transcript records to docs -----------------------------------------------
#
# claude_docs, codex_docs, flat_text and parse_ts follow the corpus builder the
# index campaign froze (same kinds, same block order, same line numbers), so a
# doc here is the doc the scorer measured. pi and factory have no such oracle;
# their fixtures in the tests come from the record shapes on this host.


def flat_text(value, depth: int = 0) -> str:
    """A tool result or other content value as text."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if depth > 6:
        return ""
    if isinstance(value, list):
        return "\n".join(
            text for text in (flat_text(item, depth + 1) for item in value) if text
        )
    if isinstance(value, dict):
        if value.get("type") == "text" and isinstance(value.get("text"), str):
            return value["text"]
        if value.get("type") in ("image", "input_image"):
            return ""
        for name in ("text", "content", "output", "stdout"):
            if name in value:
                return flat_text(value[name], depth + 1)
        return json.dumps(value, ensure_ascii=False)
    return ""


def message_blocks(who: str, role: str, content) -> Iterator[tuple]:
    """(role, kind, text) for an Anthropic-style message: a string, or a list of typed blocks."""
    spoken = "user_prompt" if who == "user" else "assistant_text"
    if isinstance(content, str):
        if content.strip():
            yield role, spoken, content
        return
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        kind_of = block.get("type")
        if kind_of == "text":
            text, kind = block.get("text") or "", spoken
        elif kind_of == "thinking":
            text, kind = block.get("thinking") or "", "thinking"
        elif kind_of in ("tool_use", "server_tool_use"):
            text = (
                (block.get("name") or "")
                + " "
                + json.dumps(block.get("input"), ensure_ascii=False)
            )
            kind = "tool_input"
        elif kind_of in ("tool_result", "advisor_tool_result") or (
            kind_of or ""
        ).endswith("_tool_result"):
            text, kind = flat_text(block.get("content")), "tool_output"
        else:
            continue
        if text and text.strip():
            yield role, kind, text


def claude_docs(record: dict) -> Iterator[tuple]:
    who = record.get("type")
    if who not in ("user", "assistant"):
        return
    message = record.get("message")
    if isinstance(message, dict):
        yield from message_blocks(
            who, message.get("role") or who, message.get("content")
        )


def factory_docs(record: dict) -> Iterator[tuple]:
    if record.get("type") != "message":
        return
    message = record.get("message")
    if isinstance(message, dict) and message.get("role") in ("user", "assistant"):
        yield from message_blocks(
            message["role"], message["role"], message.get("content")
        )


def codex_docs(record: dict) -> Iterator[tuple]:
    if record.get("type") != "response_item":
        return
    payload = record.get("payload")
    if not isinstance(payload, dict):
        return
    kind_of = payload.get("type")
    if kind_of == "message":
        role = payload.get("role") or "assistant"
        text = flat_text(payload.get("content"))
        kind = "user_prompt" if role == "user" else "assistant_text"
    elif kind_of == "reasoning":
        role, kind = "assistant", "thinking"
        text = flat_text(payload.get("summary"))
    elif kind_of in ("function_call", "custom_tool_call", "local_shell_call"):
        role, kind = "assistant", "tool_input"
        text = (
            (payload.get("name") or kind_of)
            + " "
            + flat_text(
                payload.get("arguments")
                or payload.get("input")
                or payload.get("action")
            )
        )
    elif kind_of in ("function_call_output", "custom_tool_call_output"):
        role, kind = "tool", "tool_output"
        text = flat_text(payload.get("output"))
    else:
        return
    if text and text.strip():
        yield role, kind, text


def pi_docs(record: dict) -> Iterator[tuple]:
    if record.get("type") != "message":
        return
    message = record.get("message")
    if not isinstance(message, dict):
        return
    role, content = message.get("role"), message.get("content")
    if role == "toolResult":
        text = flat_text(content)
        if text.strip():
            yield "tool", "tool_output", text
        return
    if role not in ("user", "assistant"):
        return
    spoken = "user_prompt" if role == "user" else "assistant_text"
    if isinstance(content, str):
        if content.strip():
            yield role, spoken, content
        return
    if not isinstance(content, list):
        return
    for block in content:
        if not isinstance(block, dict):
            continue
        kind_of = block.get("type")
        if kind_of == "text":
            text, kind = block.get("text") or "", spoken
        elif kind_of == "thinking":
            text, kind = block.get("thinking") or "", "thinking"
        elif kind_of == "toolCall":
            text = (
                (block.get("name") or "")
                + " "
                + json.dumps(block.get("arguments"), ensure_ascii=False)
            )
            kind = "tool_input"
        else:
            continue
        if text and text.strip():
            yield role, kind, text


AGY_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
AGY_META_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
    re.DOTALL,
)


def _unwrap_agy_user_input(text: str) -> str:
    """Extract the human request from Antigravity's <USER_REQUEST> wrapper so card titles
    and snippets show the real prompt instead of literal '<USER_REQUEST>'."""
    m = AGY_USER_REQ_RE.search(text)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return AGY_META_RE.sub("", text).strip()


def antigravity_docs(record: dict) -> Iterator[tuple[str, str, str]]:
    """Docs for one Antigravity CLI (agy) transcript_full.jsonl step."""
    rtype = record.get("type")
    if rtype == "USER_INPUT":
        raw = record.get("content")
        if isinstance(raw, str):
            text = _unwrap_agy_user_input(raw)
            if text:
                yield "user", "user_prompt", text
    elif rtype == "PLANNER_RESPONSE":
        thinking = record.get("thinking")
        if isinstance(thinking, str) and thinking.strip():
            yield "assistant", "thinking", thinking
        content = record.get("content")
        if isinstance(content, str) and content.strip():
            yield "assistant", "assistant_text", content
        tool_calls = record.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                name = tc.get("name") or ""
                text = (
                    (f"{name} " if name else "")
                    + json.dumps(tc.get("args"), ensure_ascii=False)
                )
                if text.strip():
                    yield "assistant", "tool_input", text
    elif rtype == "GENERIC":
        parts = [
            p
            for p in (record.get("content"), record.get("error"))
            if isinstance(p, str) and p.strip()
        ]
        if parts:
            yield "tool", "tool_output", "\n".join(parts)
    elif rtype == "ERROR_MESSAGE":
        err = record.get("error") or record.get("content")
        if isinstance(err, str) and err.strip():
            yield "tool", "tool_output", err
    elif rtype == "CHECKPOINT":
        content = record.get("content")
        if isinstance(content, str) and content.strip():
            yield "assistant", "assistant_text", content


PARSERS = {
    "claude": claude_docs,
    "codex": codex_docs,
    "pi": pi_docs,
    "omp": pi_docs,
    "factory": factory_docs,
    "antigravity": antigravity_docs,
}
_DEFAULT_PARSERS = dict(PARSERS)

# A search echo is a tool call that runs one of these, or that call's result. A program that reads the
# archive back to an agent counts with the subcommands that do so (None: every subcommand).
SEARCH_PROGRAMS = {
    "hov-search": {"search", "show", "export"},
    "session-search": {"search", "show"},
    "session-search.py": {"search", "show"},
    "session-handoff": {"pack", "list"},
    "session-handoff.py": {"pack", "list"},
    "cass": {"search", "view", "expand"},
    "cass-rerank": None,
    "cass-vec": None,
    "recall": None,
    "recall.py": None,
}
_DEFAULT_SEARCH_PROGRAMS = dict(SEARCH_PROGRAMS)
_SEARCH_NEEDLE_RE = re.compile(
    "|".join(sorted((re.escape(name) for name in SEARCH_PROGRAMS), key=len, reverse=True))
)
_QUOTE_ESC_TRANS = str.maketrans("", "", "'\"\\")
# Words that run the command after them: an env assignment, these, and their own options are skipped.
COMMAND_WRAPPERS = {
    "command", "env", "exec", "nice", "nohup", "python", "python3", "stdbuf", "sudo", "time",
    "timeout", "uv",
}  # fmt: skip
SHELLS = {"bash", "sh", "zsh", "dash"}
# Shell words that come before a command word: skipped like a wrapper.
SHELL_KEYWORDS = {"!", "{", "}", "if", "then", "else", "elif", "do", "while", "until"}
SHELL_OPERATORS = "();<>|&`"


# Options of COMMAND_WRAPPERS that take the next word as their value.
WRAPPER_VALUE_OPTIONS = {
    "-C", "-D", "-g", "-k", "-n", "-p", "-r", "-s", "-t", "-u", "-U", "-W", "-X", "--adjustment", "--chdir",
    "--directory", "--env-file", "--from", "--kill-after", "--project", "--python", "--signal", "--unset", "--with",
}  # fmt: skip


def stage_runs_search(words: list[str]) -> bool:
    words = list(words)
    while words and words[0] in SHELL_KEYWORDS:
        words.pop(0)
    while words and (
        re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0])
        or os.path.basename(words[0]) in COMMAND_WRAPPERS
    ):
        words.pop(0)
        # The wrapper's own options, their values, a duration (`timeout 60s`) and `uv run`.
        while words and (
            words[0].startswith("-")
            or re.fullmatch(r"\d+(\.\d+)?[smhd]?", words[0])
            or words[0] == "run"
        ):
            if words.pop(0) in WRAPPER_VALUE_OPTIONS and words:
                words.pop(0)
    if not words or os.path.basename(words[0]) not in SEARCH_PROGRAMS:
        return False
    subcommands = SEARCH_PROGRAMS[os.path.basename(words[0])]
    named = [w for w in words[1:] if not w.startswith("-")]
    # The subcommand may follow one option value (`--store DIR search`).
    return subcommands is None or any(w in subcommands for w in named[:2])


def runs_search(command: str) -> bool:
    """Whether a shell command runs a search program (SEARCH_PROGRAMS) as the command word of any stage,
    quotes respected: grepping, editing, echoing or naming the script is not running it."""
    # Sound C-speed prefilter: posix shlex only strips quotes/backslashes when joining word parts,
    # so any command invoking a SEARCH_PROGRAMS binary must contain its stem after stripping "'\\.
    if (
        SEARCH_PROGRAMS == _DEFAULT_SEARCH_PROGRAMS
        and not _SEARCH_NEEDLE_RE.search(command)
        and (
            ("'" not in command and '"' not in command and "\\" not in command)
            or not _SEARCH_NEEDLE_RE.search(command.translate(_QUOTE_ESC_TRANS))
        )
    ):
        return False
    for line in command.splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=SHELL_OPERATORS)
        lexer.whitespace_split = True
        try:
            tokens = list(lexer)
        except ValueError:  # an unclosed quote, as in one line of a multi-line string
            tokens = line.split()
        stage: list[str] = []
        for token in tokens + [";"]:
            if token and set(token) <= set(SHELL_OPERATORS):
                if stage_runs_search(stage):
                    return True
                stage = []
            else:
                stage.append(token)
    return False


def call_command(value) -> str | None:
    """The shell command line a tool call's input runs, or None: a `command` or `cmd` field (a string,
    or an argv whose shell `-c` script is taken), searched in a JSON object or a JSON string of one."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, RecursionError):
            return None
    if not isinstance(value, dict):
        return None
    command = value.get("command", value.get("cmd", value.get("CommandLine")))
    if isinstance(command, list) and all(isinstance(w, str) for w in command):
        if (
            len(command) >= 3
            and os.path.basename(command[0]) in SHELLS
            and command[-2].startswith("-")
            and "c" in command[-2]
        ):
            return command[-1]
        return shlex.join(command)
    return command if isinstance(command, str) else None


def _message_blocks_with_links(who: str, role: str, content) -> list[tuple]:
    """Single-pass (role, kind, text, call_id, answers, is_search) for Anthropic-style messages."""
    spoken = "user_prompt" if who == "user" else "assistant_text"
    if isinstance(content, str):
        return [(role, spoken, content, None, None, False)] if content.strip() else []
    if not isinstance(content, list):
        return []
    out: list[tuple] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind_of = block.get("type")
        if kind_of == "text":
            text = block.get("text") or ""
            if text and text.strip():
                out.append((role, spoken, text, None, None, False))
        elif kind_of == "thinking":
            text = block.get("thinking") or ""
            if text and text.strip():
                out.append((role, "thinking", text, None, None, False))
        elif kind_of in ("tool_use", "server_tool_use"):
            inp = block.get("input")
            text = (block.get("name") or "") + " " + json.dumps(inp, ensure_ascii=False)
            if text and text.strip():
                command = call_command(inp)
                out.append(
                    (role, "tool_input", text, block.get("id"), None, bool(command and runs_search(command)))
                )
        elif kind_of in ("tool_result", "advisor_tool_result") or (kind_of or "").endswith("_tool_result"):
            text = flat_text(block.get("content"))
            if text and text.strip():
                out.append((role, "tool_output", text, None, block.get("tool_use_id"), False))
    return out


def parse_with_links(base: str, record: dict) -> list[tuple]:
    """Single-pass (role, kind, text, call_id, answers, is_search) matching PARSERS[base] + doc_links."""
    if base == "claude":
        who = record.get("type")
        if who not in ("user", "assistant"):
            return []
        message = record.get("message")
        if not isinstance(message, dict):
            return []
        return _message_blocks_with_links(who, message.get("role") or who, message.get("content"))
    if base == "factory":
        if record.get("type") != "message":
            return []
        message = record.get("message")
        if not isinstance(message, dict) or message.get("role") not in ("user", "assistant"):
            return []
        return _message_blocks_with_links(message["role"], message["role"], message.get("content"))
    if base in ("pi", "omp"):
        if record.get("type") != "message":
            return []
        message = record.get("message")
        if not isinstance(message, dict):
            return []
        role, content = message.get("role"), message.get("content")
        if role == "toolResult":
            text = flat_text(content)
            return [("tool", "tool_output", text, None, message.get("toolCallId"), False)] if text.strip() else []
        if role not in ("user", "assistant"):
            return []
        spoken = "user_prompt" if role == "user" else "assistant_text"
        if isinstance(content, str):
            return [(role, spoken, content, None, None, False)] if content.strip() else []
        if not isinstance(content, list):
            return []
        out: list[tuple] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            kind_of = block.get("type")
            if kind_of == "text":
                text = block.get("text") or ""
                if text and text.strip():
                    out.append((role, spoken, text, None, None, False))
            elif kind_of == "thinking":
                text = block.get("thinking") or ""
                if text and text.strip():
                    out.append((role, "thinking", text, None, None, False))
            elif kind_of == "toolCall":
                args = block.get("arguments")
                text = (block.get("name") or "") + " " + json.dumps(args, ensure_ascii=False)
                if text and text.strip():
                    command = call_command(args)
                    out.append(
                        (role, "tool_input", text, block.get("id"), None, bool(command and runs_search(command)))
                    )
        return out
    if base == "codex":
        payload = record.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        out = []
        for role, kind, text in codex_docs(record):
            if kind == "tool_input":
                command = call_command(
                    payload.get("arguments") or payload.get("input") or payload.get("action")
                )
                out.append(
                    (role, kind, text, payload.get("call_id"), None, bool(command and runs_search(command)))
                )
            elif kind == "tool_output":
                out.append((role, kind, text, None, payload.get("call_id"), False))
            else:
                out.append((role, kind, text, None, None, False))
        return out
    if base == "antigravity":
        if record.get("type") == "PLANNER_RESPONSE":
            out = []
            thinking = record.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                out.append(("assistant", "thinking", thinking, None, None, False))
            content = record.get("content")
            if isinstance(content, str) and content.strip():
                out.append(("assistant", "assistant_text", content, None, None, False))
            tool_calls = record.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    name = tc.get("name") or ""
                    args = tc.get("args")
                    text = (f"{name} " if name else "") + json.dumps(args, ensure_ascii=False)
                    if text.strip():
                        command = call_command(args)
                        out.append(
                            ("assistant", "tool_input", text, None, None, bool(command and runs_search(command)))
                        )
            return out
        return [(role, kind, text, None, None, False) for role, kind, text in antigravity_docs(record)]
    return [(role, kind, text, None, None, False) for role, kind, text in PARSERS[base](record)]


def doc_links(agent: str, record: dict) -> list[tuple]:
    """(kind, call id, id of the call it answers, whether it runs a search) for each doc PARSERS makes of
    `record`, in the same order. Each block of a message is parsed on its own, so a doc lines up with the
    block it came from whatever the parser skips."""
    base = base_agent(agent)
    parse = PARSERS[base]
    if parse is _DEFAULT_PARSERS.get(base):
        return [
            (kind, call_id, answers, is_search)
            for _role, kind, _text, call_id, answers, is_search in parse_with_links(base, record)
        ]
    if base == "antigravity":
        out = []
        if record.get("type") == "PLANNER_RESPONSE":
            thinking = record.get("thinking")
            if isinstance(thinking, str) and thinking.strip():
                out.append(("thinking", None, None, False))
            content = record.get("content")
            if isinstance(content, str) and content.strip():
                out.append(("assistant_text", None, None, False))
            tool_calls = record.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    name = tc.get("name") or ""
                    text = (
                        (f"{name} " if name else "")
                        + json.dumps(tc.get("args"), ensure_ascii=False)
                    )
                    if text.strip():
                        command = call_command(tc.get("args"))
                        out.append(("tool_input", None, None, bool(command and runs_search(command))))
            return out
        for _role, kind, _text in parse(record):
            out.append((kind, None, None, False))
        return out
    if base == "codex":
        payload = record.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        out = []
        for _role, kind, _text in parse(record):
            if kind == "tool_input":
                command = call_command(
                    payload.get("arguments") or payload.get("input") or payload.get("action")
                )
                out.append(
                    (kind, payload.get("call_id"), None, bool(command and runs_search(command)))
                )
            elif kind == "tool_output":
                out.append((kind, None, payload.get("call_id"), False))
            else:
                out.append((kind, None, None, False))
        return out
    message = record.get("message")
    if not isinstance(message, dict):
        message = {}
    content = message.get("content")
    if not isinstance(content, list) or (base in ("pi", "omp") and message.get("role") == "toolResult"):
        out = []
        for _role, kind, _text in parse(record):
            answers = message.get("toolCallId") if kind == "tool_output" and base in ("pi", "omp") else None
            out.append((kind, None, answers, False))
        return out
    out = []
    for block in content:
        for _role, kind, _text in parse(dict(record, message=dict(message, content=[block]))):
            if kind == "tool_input":
                command = call_command(block.get("arguments" if base in ("pi", "omp") else "input"))
                out.append((kind, block.get("id"), None, bool(command and runs_search(command))))
            elif kind == "tool_output":
                out.append((kind, None, block.get("tool_use_id"), False))
            else:
                out.append((kind, None, None, False))
    return out


def omp_title_of(record: dict) -> str | None:
    """Explicit session title from an omp `title` slot or `session` header record."""
    if record.get("type") not in ("title", "session"):
        return None
    title = record.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    return None


def recoverable(base: str, record: dict) -> bool:
    """Require a provider envelope, not just a nested text or tool block."""
    def strings(obj, *keys):
        return all(isinstance(obj.get(key, ""), str) for key in keys)

    kind = record.get("type")
    if base == "codex":
        payload = record.get("payload")
        return (
            kind == "response_item"
            and isinstance(record.get("timestamp"), str)
            and isinstance(payload, dict)
            and isinstance(payload.get("type"), str)
            and strings(payload, "name", "role", "call_id")
        )
    message = record.get("message")
    if not isinstance(message, dict) or not strings(message, "toolCallId"):
        return False
    content = message.get("content")
    if isinstance(content, list):
        for block in content:
            if not isinstance(block, dict) or not strings(
                block, "type", "text", "thinking", "name", "id", "tool_use_id"
            ):
                return False
    elif not isinstance(content, str):
        return False
    role = message.get("role")
    if base == "claude":
        return kind in ("user", "assistant") and role == kind
    return (
        base in ("pi", "omp", "factory")
        and kind == "message"
        and isinstance(record.get("id"), str)
        and bool(record["id"])
        and role in ("user", "assistant", "toolResult")
    )


def line_records(base: str, line: bytes, counts=None) -> tuple[dict, ...] | list[dict]:
    """One intact record, or the leftmost complete suffix after a tear.

    Adapted from franken_agent_detection (see NOTICE.md). Keep the bounds and
    envelope checks in sync with tools/hov-search/src/evidence.rs.
    """
    if base == "claude" and line.startswith(b'{"type":"api-request'):
        return ()
    try:
        record = json.loads(line)
        return (record,) if isinstance(record, dict) else ()
    except (ValueError, RecursionError):
        if counts is not None:
            counts["bad_lines"] += 1
    if len(line) > EVIDENCE.LINE_CAP:
        return ()
    # serde_json rejects non-finite numbers even in unused fields. Accepting
    # them here would shift every later block relative to the Rust reader.
    def finite(token: str) -> float:
        value = float(token)
        if not math.isfinite(value):
            raise ValueError("non-finite JSON number")
        return value

    decoder = json.JSONDecoder(parse_float=finite, parse_constant=finite)
    attempts, budget = 64, 16 << 20
    for match in re.finditer(rb'\{(?=[ \t\r\n]*")', line):
        start = match.start()
        prev = start - 1
        while prev >= 0 and line[prev] in b" \t\r\n":
            prev -= 1
        if prev >= 0 and line[prev] in b":[,":  # ambiguous nested value
            continue
        attempts -= 1
        budget -= len(line) - start
        if attempts < 0 or budget < 0:
            break
        try:
            text = line[start:].decode("utf-8")
            records: list[dict] = []
            pos = 0
            while pos < len(text):
                record, pos = decoder.raw_decode(text, pos)
                if not isinstance(record, dict) or not recoverable(base, record):
                    break
                if len(records) == 1024:
                    return ()
                records.append(record)
                while pos < len(text) and text[pos] in " \t\r\n":
                    pos += 1
            else:
                return records
        except (ValueError, RecursionError):
            continue
    return ()


def card_line(accumulator, agent: str, line: bytes) -> None:
    """Use the lexical readers for both committed lines and the EOF projection."""
    base = base_agent(agent)
    for record in line_records(base, line):
        if base == "omp" and accumulator.first is None:
            title = omp_title_of(record)
            if title:
                accumulator.add("user", "user_prompt", title, base)
        for role, kind, text in PARSERS[base](record):
            accumulator.add(role, kind, text, base)

def projected_card(accumulator, cursor):
    projected = CARDS.Accumulator.loads(accumulator.dumps())
    if cursor.carry:
        card_line(projected, cursor.agent, cursor.carry)
    return projected


def base_agent(agent: str) -> str:
    """The agent whose transcripts an archive label holds. A root followed by hand is labelled
    `<agent>-<what>` (`session-archive.py --root pi-runtime=DIR`), and its files are that agent's."""
    return agent if agent in PARSERS else agent.split("-", 1)[0]


def parse_ts(value) -> int:
    if not isinstance(value, str) or len(value) < 19:
        return 0
    try:
        return calendar.timegm(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def indexed(agent: str, key: str) -> bool:
    """Is this stream a transcript the index reads?"""
    base = base_agent(agent)
    if base not in PARSERS:
        return False
    if base == "antigravity":
        return key.endswith("/.system_generated/logs/transcript_full.jsonl")
    return key.endswith(".jsonl") and key.rsplit("/", 1)[-1] != "journal.jsonl"


def session_of(agent: str, key: str) -> str:
    """The session a stream belongs to: a main transcript and its subagent files share one."""
    parts = key.split("/")
    first = parts[-1] if base_agent(agent) == "codex" else parts[0]
    found = UUID_RE.search(first) or UUID_RE.search(key)
    if found:
        return found.group(0)
    return first.removesuffix(".jsonl")


def file_name(agent: str, key: str, version: int) -> str:
    """The name the index knows a stream by."""
    return f"{agent}/{key}" + ("" if version == 1 else f"@v{version}")


def workdir_of(record: dict) -> str | None:
    for holder in (record, record.get("payload")):
        if (
            isinstance(holder, dict)
            and isinstance(holder.get("cwd"), str)
            and holder["cwd"]
        ):
            return holder["cwd"]
    return None


AGY_DB_DEFAULT = "~/.gemini/antigravity-cli/conversation_summaries.db"


@functools.cache
def _agy_workspace(db_path: str, conversation_id: str) -> str | None:
    try:
        con = sqlite3.connect(
            "file:" + urllib.parse.quote(db_path) + "?mode=ro", uri=True, timeout=1
        )
        try:
            row = con.execute(
                "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
        finally:
            con.close()
        uris = json.loads(row[0]) if row else None
        if not isinstance(uris, list) or not uris or not isinstance(uris[0], str):
            return None
        parsed = urllib.parse.urlparse(uris[0])
        if parsed.scheme != "file" or not parsed.path:
            return None
        return urllib.parse.unquote(parsed.path)
    except (sqlite3.Error, ValueError, OSError):
        return None


def agy_workspace(conversation_id: str) -> str | None:
    """The workspace folder Antigravity recorded for a conversation: the first `workspace_uris` entry of its
    summaries database (`SESSION_SEARCH_AGY_DB` overrides the path), as a path. None on any error or a
    conversation the database does not know. Cached for the process; each Indexer run clears it first
    (backfill_agy_workspaces)."""
    path = os.path.expanduser(os.environ.get("SESSION_SEARCH_AGY_DB") or AGY_DB_DEFAULT)
    return _agy_workspace(path, conversation_id)


# ---- the store, from an offset ------------------------------------------------


def decode_from(archive, path: str, start: int, end: int) -> Iterator[bytes]:
    """Yield the content held in store bytes [start, end) of a store file.

    `start` must be where a zstd frame begins. Raises the archive's StoreError
    when zstd rejects the bytes. session-archive.py's own reader starts at
    byte 0; the tests hold this one to it.
    """
    if end <= start:
        return
    with contextlib.ExitStack() as resources:
        try:
            fh = resources.enter_context(open(path, "rb"))
        except OSError as error:
            raise archive.StoreError(f"cannot open {path}: {error}") from error
        if getattr(archive, "use_libzstd", None) and archive.use_libzstd():
            yield from archive.decode_stream_libzstd(
                fh, path, start, end, f"zstd cannot decode {path} from byte {start}"
            )
            return
        try:
            fh.seek(start)
            proc = subprocess.Popen(
                [archive.ZSTD, "-dcq"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as error:
            raise archive.StoreError(
                f"cannot start zstd for {path}: {error}"
            ) from error

        assert proc.stdout is not None and proc.stderr is not None

        def feed() -> None:
            assert proc.stdin is not None
            left = end - start
            try:
                while left > 0:
                    data = fh.read(min(archive.CHUNK, left))
                    if not data:
                        break
                    proc.stdin.write(data)
                    left -= len(data)
            except (OSError, ValueError):
                pass
            finally:
                try:
                    proc.stdin.close()
                except OSError:
                    pass

        feeder = threading.Thread(target=feed, daemon=True)
        feeder.start()
        finished = False
        try:
            while True:
                chunk = proc.stdout.read(archive.CHUNK)
                if not chunk:
                    break
                yield chunk
            finished = True
        finally:
            proc.stdout.close()
            if not finished:
                proc.kill()
            feeder.join()
            detail = proc.stderr.read().decode("utf-8", "replace").strip()
            proc.stderr.close()
            code = proc.wait()
    if code != 0:
        raise archive.StoreError(
            f"zstd cannot decode {path} from byte {start}: {detail or f'exit {code:d}'}"
        )


_DEFAULT_DECODE_FROM = decode_from


def guard_of(path: str, offset: int) -> bytes:
    """A hash of the store bytes just before `offset`: it changes when the file was rewritten under a cursor."""
    with open(path, "rb") as fh:
        fh.seek(max(0, offset - GUARD))
        data = fh.read(min(GUARD, offset))
    return hashlib.blake2b(data, digest_size=16).digest()


# ---- index state --------------------------------------------------------------


@dataclass
class Cursor:
    file: str
    agent: str
    key: str
    version: int
    session: str
    cwd: str | None
    store_off: int
    content_off: int
    guard: bytes
    carry: bytes
    lines: int
    first_ts: int  # earliest and latest, not the first and last line's: lines can be out of time order
    last_ts: int
    docs: int
    line_ts: int = 0  # the last dated line of this run, which an undated line after it takes; not stored


def default_index(backend_spec: str | None = None) -> str:
    explicit = os.environ.get("SESSION_SEARCH_DIR")
    if explicit:
        return explicit
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    spec = backend_spec if backend_spec is not None else os.environ.get("SESSION_SEARCH_BACKEND")
    if spec == "python":
        return os.path.join(base, "session-search-fmt3")
    if spec == "tantivy":
        return os.path.join(base, TANTIVY_FOLDER)
    fmt3_dir = os.path.join(base, "session-search-fmt3")
    if spec is None and find_tantivy_bin() is not None:
        # hov-search reads only the Tantivy folder, so a host with no index yet starts there. One
        # with only the older index keeps it: a switch would search a half-built index for a while.
        tantivy_dir = os.path.join(base, TANTIVY_FOLDER)
        built = [os.path.isfile(os.path.join(d, "driver.sqlite3")) for d in (tantivy_dir, fmt3_dir)]
        if built[0] or not built[1]:
            return tantivy_dir
    return fmt3_dir


def write_durably(path: str, data: bytes) -> None:
    partial = path + ".partial"
    with open(partial, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(partial, path)
    fd = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Index:
    """The index folder: this tool's cursors (`driver.sqlite3`) and the backend's files (`backend/`)."""

    _COLUMNS = (
        "file, agent, key, version, session, cwd, store_off, content_off, guard, carry, lines,"
        " first_ts, last_ts, docs"
    )

    def __init__(self, folder: str, backend: str, readonly: bool = False):
        self.timed_out = False
        self.card_fallback = False
        self.backend_line: Callable[[str], None] | None = None
        self.backend_output: str | None = None
        self.backend_lines = 0
        self.query_deadline: float | None = None
        self.folder = folder
        self.backend_dir = os.path.join(folder, "backend")
        self.backend_path = backend
        self.pending_path = os.path.join(folder, "pending.json")
        self.batch_path = os.path.join(folder, "batch.jsonl")
        self.remove_path = os.path.join(folder, "remove.txt")
        state = os.path.join(folder, "driver.sqlite3")
        if readonly:
            if not os.path.exists(state):
                raise FileNotFoundError(state)
            self.db = sqlite3.connect(
                "file:" + urllib.parse.quote(os.path.abspath(state)) + "?mode=ro",
                uri=True,
                isolation_level=None,
            )
            return
        os.makedirs(self.backend_dir, mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(state, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)
        # Only additive tables here: per-key readiness waits for run admission.
        CARDS.Store(self.db).create(bootstrap=False)

    def close(self) -> None:
        self.db.close()

    def query_wait(self) -> None:
        """A later SQLite read gets only the query's remaining lock budget."""
        if self.query_deadline is not None:
            remaining = self.query_deadline - time.monotonic()
            self.db.execute(f"PRAGMA busy_timeout={max(1, int(remaining * 1000) + 1)}")

    def cursor(self, file: str) -> Cursor | None:
        self.query_wait()
        row = self.db.execute(
            f"SELECT {self._COLUMNS} FROM streams WHERE file=?", (file,)
        ).fetchone()
        return Cursor(*row) if row else None

    def seek_checkpoint(self, file: str, line: int) -> tuple[int, int, int, int]:
        """(store_off, content_off, first_line, skip_partial) for the latest zstd frame at or before `line`."""
        try:
            row = self.db.execute(
                "SELECT store_off, content_off, first_line, skip_partial FROM frame_offsets "
                "WHERE file=? AND first_line <= ? ORDER BY first_line DESC LIMIT 1",
                (file, max(1, line)),
            ).fetchone()
        except sqlite3.OperationalError:
            return (0, 0, 1, 0)
        return (int(row[0]), int(row[1]), int(row[2]), int(row[3])) if row else (0, 0, 1, 0)

    def echo_indexed(self, file: str, store_off: int, content_off: int) -> bool:
        try:
            row = self.db.execute(
                "SELECT 1 FROM echo_streams WHERE file=? AND store_off=? AND content_off=? LIMIT 1",
                (file, store_off, content_off),
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        return row is not None

    def is_echo_block(self, file: str, line: int, block: int) -> bool:
        try:
            row = self.db.execute(
                "SELECT 1 FROM echo_blocks WHERE file=? AND line=? AND block=? LIMIT 1",
                (file, line, block),
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        return row is not None

    def offsets(self) -> dict:
        return {
            row[0]: (row[1], row[2])
            for row in self.db.execute(
                "SELECT file, store_off, content_off FROM streams"
            )
        }

    def counts(self) -> tuple:
        """(streams, docs) the cursors say are in the index."""
        streams, docs = self.db.execute(
            "SELECT COUNT(*), COALESCE(SUM(docs), 0) FROM streams"
        ).fetchone()
        return streams, docs

    def backend_empty(self) -> bool:
        return not os.listdir(self.backend_dir)

    def stale(self) -> bool:
        """True when the backend says its folder holds an index in a format it does not read.
        Only `check` exiting STALE_INDEX means that: a backend with no such command exits otherwise."""
        if not os.path.isdir(self.backend_dir) or self.backend_empty():
            return False
        done = subprocess.run(
            backend_argv(self.backend_path, "check", self.backend_dir),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return done.returncode == STALE_INDEX

    def run_backend(self, *args: str, timeout: float | None = None) -> str:
        """Backend stdout. With `timeout` (seconds) a backend still running then is killed and what it had printed
        is returned, with `self.timed_out` set; its stderr is kept in `self.last_stderr`."""
        self.timed_out = False
        if self.backend_line is not None:
            return self.stream_backend(args, timeout)
        try:
            done = subprocess.run(
                backend_argv(self.backend_path, *args),
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as expired:
            self.timed_out = True
            self.last_stderr = ""
            return (expired.stdout or b"").decode("utf-8", "replace")
        self.last_stderr = done.stderr.decode("utf-8", "replace")
        if done.returncode != 0:
            detail = done.stderr.decode("utf-8", "replace").strip()[-400:]
            raise BackendError(f"backend {args[0]} exited {done.returncode}: {detail}")
        return done.stdout.decode("utf-8", "replace")

    def stream_backend(self, args: tuple[str, ...], timeout: float | None) -> str:
        """Consume complete query lines while draining both pipes within the budget."""
        deadline = self.query_deadline
        if timeout is not None:
            call_deadline = time.monotonic() + timeout
            deadline = (
                min(deadline, call_deadline) if deadline is not None else call_deadline
            )
        output, errors, pending = bytearray(), bytearray(), bytearray()
        scanned = 0
        with (
            subprocess.Popen(
                backend_argv(self.backend_path, *args),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            ) as proc,
            selectors.DefaultSelector() as selector,
        ):
            assert proc.stdout is not None and proc.stderr is not None
            selector.register(proc.stdout, selectors.EVENT_READ)
            selector.register(proc.stderr, selectors.EVENT_READ)
            try:
                while selector.get_map():
                    remaining = (
                        None if deadline is None else deadline - time.monotonic()
                    )
                    if remaining is not None and remaining <= 0:
                        self.timed_out = True
                        break
                    for key, _ in selector.select(remaining):
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        if key.fileobj is proc.stderr:
                            errors.extend(chunk)
                            continue
                        output.extend(chunk)
                        pending.extend(chunk)
                        start = 0
                        while (end := pending.find(b"\n", scanned)) >= 0:
                            if deadline is not None and time.monotonic() >= deadline:
                                self.timed_out = True
                                break
                            assert self.backend_line is not None
                            line = pending[start:end].decode("utf-8", "replace")
                            self.backend_lines += bool(line.strip())
                            self.backend_line(line)
                            start = scanned = end + 1
                            if self.timed_out:
                                break
                        del pending[:start]
                        scanned = len(pending)
                        if self.timed_out:
                            break
                    if self.timed_out:
                        break
                if not self.timed_out:
                    try:
                        proc.wait(
                            timeout=None
                            if deadline is None
                            else max(0, deadline - time.monotonic())
                        )
                    except subprocess.TimeoutExpired:
                        self.timed_out = True
                if not self.timed_out and pending:
                    # Successful EOF may terminate a JSON line without a newline.
                    assert self.backend_line is not None
                    line = pending.decode("utf-8", "replace")
                    self.backend_lines += bool(line.strip())
                    self.backend_line(line)
            finally:
                # Kill the group too: descendants may still hold either pipe open.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                tail, stderr = proc.communicate()
                output.extend(tail)
                errors.extend(stderr)
            self.last_stderr = errors.decode("utf-8", "replace")
            if not self.timed_out and proc.returncode != 0:
                raise BackendError(
                    f"backend {args[0]} exited {proc.returncode}: {self.last_stderr.strip()[-400:]}"
                )
        self.backend_output = output.decode("utf-8", "replace")
        return self.backend_output

    def remove_files(self, files: list) -> None:
        if not files or self.backend_empty():
            return
        with open(self.remove_path, "w", encoding="utf-8") as fh:
            fh.write("".join(name + "\n" for name in files))
        self.run_backend("remove", self.backend_dir, self.remove_path)
        os.unlink(self.remove_path)

    def reset_backend(self) -> None:
        shutil.rmtree(self.backend_dir)
        os.makedirs(self.backend_dir, mode=0o700)

    def sync_backend(self) -> None:
        """fsync what the backend wrote: its own commit may not wait for the disk, and the cursors are about to."""
        for folder, _dirs, names in os.walk(self.backend_dir):
            for name in names + ["."]:
                try:
                    fd = os.open(os.path.join(folder, name), os.O_RDONLY)
                except OSError:
                    continue  # a journal the backend already deleted
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)


class Indexer:
    def __init__(
        self,
        archive,
        store: str,
        index: Index,
        max_seconds: int = DEFAULT_MAX_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        batch_bytes: int = DEFAULT_BATCH_BYTES,
        min_free: int = 0,
        busy_check: list | None = None,
    ):
        self.A = archive
        self.store = archive.Archive(store, [], readonly=True)
        self.index = index
        self.max_seconds = max_seconds  # 0: no limit
        self.max_bytes = max_bytes  # 0: no limit
        self.batch_bytes = batch_bytes
        self.min_free = min_free  # 0: no floor
        self.busy_check = (
            busy_check or []
        )  # argv of the host's busy check; empty: never asked
        self.busy_asked: float | None = None
        self.n: collections.Counter = collections.Counter()
        self.batch: BinaryIO | None = None
        self.batch_context = contextlib.ExitStack()
        self.batch_text = 0
        self.ready: list = []  # cursors whose docs are in the open batch
        self.removals: list = []  # files to take out of the index before the batch goes in
        self.cards = CARDS.Store(index.db)
        self.ready_cards: dict = {}
        self.ready_frames: dict = {}  # file -> [(first_line, store_off, content_off, skip_partial)]
        self.ready_echo_blocks: dict = {}  # file -> [(line, block)]
        self.ready_echo_calls: dict = {}  # file -> set[str]
        self.ready_echo_covered: set = set()  # files whose full prefix is echo-indexed
        self.active_card = None
        self.active_echo_calls: set = set()
        self.active_echo_new_calls: set = set()
        self.active_echo_blocks: list = []
        # Test seams: a capture pass or a kill can land at each of these points.
        self.before_decode: Callable[[], None] = lambda: None
        self.after_decode: Callable[[], None] = lambda: None
        self.after_backend: Callable[[], None] = lambda: None
        self.before_driver_commit: Callable[[], None] = lambda: None
        self.after_driver_commit: Callable[[], None] = lambda: None

    def close(self) -> None:
        if self.batch is not None:
            self.batch_context.close()
        self.store.close()

    # ---- the archive's rows ------------------------------------------------------

    def archive_rows(self) -> list:
        """Every stream's row, fetched whole: a read held open would stop the capture pass's checkpoints.
        The row created last comes first. A run is cut short by its budget, and a first build or a
        rebuild takes hours; this way the transcripts that appeared since the first capture, the
        ones searched most, are searchable first. For the history that first capture copied, the
        order is the reverse of its walk, not of the sessions' age."""
        return self.store.db.execute(
            "SELECT id, agent, key, version, content_bytes, store_bytes, broken FROM streams ORDER BY id DESC"
        ).fetchall()

    def archive_row(self, stream_id: int) -> tuple | None:
        rows = self.store.db.execute(
            "SELECT id, agent, key, version, content_bytes, store_bytes, broken FROM streams WHERE id=?",
            (stream_id,),
        ).fetchall()
        return rows[0] if rows else None

    # ---- recovery ----------------------------------------------------------------

    def rebuild_stale(self) -> None:
        """Start over when the backend no longer reads the index: every stream is indexed again.
        The cursors go first. A kill after that leaves the old index with no cursors, and the next
        run finds it stale again; the other order could leave cursors over an empty folder, and
        those streams would never be indexed."""
        if not self.index.stale():
            return
        self.index.db.execute("BEGIN IMMEDIATE")
        self.index.db.execute("DELETE FROM streams")
        self.index.db.execute("DELETE FROM frame_offsets")
        self.index.db.execute("DELETE FROM echo_blocks")
        self.index.db.execute("DELETE FROM echo_calls")
        self.index.db.execute("DELETE FROM echo_streams")
        self.cards.clear()
        self.index.db.execute("COMMIT")
        self.index.reset_backend()
        if os.path.exists(self.index.pending_path):
            os.unlink(self.index.pending_path)
        self.n["rebuilt"] = 1
        log(
            "the index is in a format this backend does not read; it is emptied and built again from the archive"
        )

    def recover(self) -> None:
        """Undo a batch a killed run left half applied: its files leave the index and are indexed again."""
        if not os.path.exists(self.index.pending_path):
            return
        with open(self.index.pending_path, encoding="utf-8") as fh:
            pending = json.load(fh)
        files = pending["files"]
        if pending.get("created"):
            # The killed call was the one that made the index, so all it holds came from that
            # call, and a half-written index may not open at all: empty the folder.
            self.index.reset_backend()
        else:
            self.index.remove_files(files)
        self.index.db.execute("BEGIN IMMEDIATE")
        for name in files:
            self.cards.remove(name)
        for table in ("streams", "frame_offsets", "echo_blocks", "echo_calls", "echo_streams"):
            self.index.db.executemany(
                f"DELETE FROM {table} WHERE file=?", [(name,) for name in files]
            )
        self.index.db.execute("COMMIT")
        os.unlink(self.index.pending_path)
        self.n["recovered"] = len(files)
        log(
            f"a killed run left {len(files)} stream(s) half indexed; they are indexed again"
        )

    # ---- one stream ----------------------------------------------------------------

    def low_disk(self) -> bool:
        return (
            bool(self.min_free)
            and shutil.disk_usage(self.index.folder).free < self.min_free
        )

    def busy(self) -> bool:
        """The host's busy check, asked at most once per BUSY_EVERY seconds. It fails closed: only exit 0 lets the
        run go on, so a check that is missing, cannot start or hangs holds the run back instead of letting it read."""
        if not self.busy_check:
            return False
        if (
            self.busy_asked is not None
            and time.monotonic() - self.busy_asked < BUSY_EVERY
        ):
            return False
        self.busy_asked = time.monotonic()
        try:
            # Its own process group, so a timeout kills whatever the check started too; a child left
            # holding the pipes would otherwise keep the run waiting past the timeout.
            proc = subprocess.Popen(
                self.busy_check,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as error:
            log(
                f"busy check {self.busy_check[0]}: {error}; counted as busy, the rest waits for a later run"
            )
            return True
        try:
            out, err = proc.communicate(timeout=BUSY_TIMEOUT)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            log(
                f"busy check {self.busy_check[0]} ran past {BUSY_TIMEOUT} s; counted as busy, "
                "the rest waits for a later run"
            )
            return True
        if proc.returncode == 0:
            return False
        said = (out.strip() or err.strip()).decode("utf-8", "replace").splitlines()
        log(
            f"busy check exited {proc.returncode} ({said[0] if said else 'no reason given'}); "
            "the rest waits for a later run"
        )
        return True

    def discard(self, mark: tuple, reason: str, path: str) -> None:
        position, text, docs, bad = mark
        assert self.batch is not None
        self.batch.seek(position)
        self.batch.truncate()
        self.batch_text = text
        self.n["docs"] = docs
        self.n["bad_lines"] = bad
        log(f"{path}: {reason}; left for the next run")

    def one_stream(self, stream_id: int) -> None:
        row = self.archive_row(stream_id)
        if row is None or row[6]:
            return
        _id, agent, key, version, content_end, store_end, _broken = row
        file = file_name(agent, key, version)
        path = self.store.path_for(agent, key, version)
        cursor = self.index.cursor(file)
        restart = False
        if cursor is not None:
            if store_end == cursor.store_off and content_end == cursor.content_off:
                return
            try:
                moved = (
                    store_end <= cursor.store_off
                    or content_end < cursor.content_off
                    or guard_of(path, cursor.store_off) != cursor.guard
                )
            except OSError as error:
                self.n["store_errors"] += 1
                log(f"cannot read {path}: {error}")
                return
            if moved:
                restart = True
        existed = cursor is not None
        if cursor is None or restart:
            cursor = Cursor(
                file,
                agent,
                key,
                version,
                session_of(agent, key),
                None,
                0,
                0,
                b"",
                b"",
                0,
                0,
                0,
                0,
            )
            self.active_card = CARDS.Accumulator()
            self.active_echo_calls = set()
            echo_covered = True
        else:
            self.active_card = self.cards.accumulator(cursor)
            echo_covered = self.index.echo_indexed(file, cursor.store_off, cursor.content_off)
            if echo_covered:
                try:
                    self.active_echo_calls = {
                        r[0]
                        for r in self.index.db.execute(
                            "SELECT call_id FROM echo_calls WHERE file=?", (file,)
                        )
                    }
                except sqlite3.OperationalError:
                    self.active_echo_calls = set()
                    echo_covered = False
            else:
                self.active_echo_calls = set()
        self.active_echo_new_calls = set()
        self.active_echo_blocks = []
        if self.batch is None:
            with contextlib.ExitStack() as stack:
                self.batch = stack.enter_context(open(self.index.batch_path, "wb"))
                self.batch_context = stack.pop_all()
        mark = (self.batch.tell(), self.batch_text, self.n["docs"], self.n["bad_lines"])
        parts = [cursor.carry] if cursor.carry else []
        decoded = 0
        stream_frames: list[tuple[int, int, int, int]] = []
        cur_content = cursor.content_off
        self.before_decode()
        try:
            if cursor.store_off and guard_of(path, cursor.store_off) != cursor.guard:
                self.n["left_for_next_run"] += 1
                self.discard(mark, "the committed prefix changed before decoding", path)
                return
            prefix_guard = guard_of(path, store_end)
            spans = (
                self.A.frame_spans(path, cursor.store_off, store_end)
                if hasattr(self.A, "frame_spans")
                else []
            )
            if not spans or spans[-1][1] != store_end:
                spans = [(cursor.store_off, store_end)]
            use_shared_fh = (
                decode_from is _DEFAULT_DECODE_FROM
                and getattr(self.A, "use_libzstd", None)
                and self.A.use_libzstd()
            )
            with contextlib.ExitStack() as stream_stack:
                stream_fh = None
                if use_shared_fh:
                    try:
                        stream_fh = stream_stack.enter_context(open(path, "rb"))
                    except OSError as error:
                        raise self.A.StoreError(f"cannot open {path}: {error}") from error
                for f_start, f_end in spans:
                    has_carry = any(parts)
                    stream_frames.append(
                        (
                            cursor.lines + (2 if has_carry else 1),
                            f_start,
                            cur_content,
                            1 if has_carry else 0,
                        )
                    )
                    if stream_fh is not None:
                        if f_end <= f_start:
                            continue
                        chunks = self.A.decode_stream_libzstd(
                            stream_fh,
                            path,
                            f_start,
                            f_end,
                            f"zstd cannot decode {path} from byte {f_start}",
                        )
                    else:
                        chunks = decode_from(self.A, path, f_start, f_end)
                    for chunk in chunks:
                        decoded += len(chunk)
                        cur_content += len(chunk)
                        self.n["bytes_decoded"] += len(chunk)
                        cut = chunk.rfind(b"\n")
                        if cut < 0:
                            parts.append(chunk)
                            continue
                        whole = b"".join(parts) + chunk[:cut]
                        parts = [chunk[cut + 1 :]] if cut + 1 < len(chunk) else []
                        for line in whole.split(b"\n"):
                            cursor.lines += 1
                            self.one_line(cursor, line)
        except (self.A.StoreError, OSError) as error:
            self.n["store_errors"] += 1
            self.discard(mark, str(error), path)
            return
        if decoded != content_end - cursor.content_off:
            self.n["store_errors"] += 1
            self.discard(
                mark,
                f"decoded {decoded} bytes where the archive records "
                f"{content_end - cursor.content_off}",
                path,
            )
            return
        self.after_decode()
        now = self.archive_row(stream_id)
        if now is None or now[6] or now[5] < store_end or now[4] < content_end:
            self.n["left_for_next_run"] += 1
            self.discard(
                mark, "the archive changed this stream while it was read", path
            )
            return
        try:
            cursor.guard = guard_of(path, store_end)
            if cursor.guard != prefix_guard:
                self.n["left_for_next_run"] += 1
                self.discard(mark, "the stored prefix changed while it was read", path)
                return
        except OSError as error:
            self.n["store_errors"] += 1
            self.discard(mark, f"cannot read it: {error}", path)
            return
        cursor.store_off, cursor.content_off, cursor.carry = (
            store_end,
            content_end,
            b"".join(parts),
        )
        if restart:
            self.removals.append(file)
            self.n["restarted"] += 1
        else:
            self.n["grown" if existed else "new"] += 1
        self.ready.append(cursor)
        self.ready_cards[file] = self.active_card
        self.ready_frames[file] = stream_frames
        if echo_covered:
            self.ready_echo_covered.add(file)
            if self.active_echo_blocks:
                self.ready_echo_blocks[file] = list(self.active_echo_blocks)
            if self.active_echo_new_calls:
                self.ready_echo_calls[file] = set(self.active_echo_new_calls)
        self.n["indexed"] += 1

    def one_line(self, cursor: Cursor, line: bytes) -> None:
        if not line.strip():
            return
        base = base_agent(cursor.agent)
        before = cursor.docs
        for record in line_records(base, line, self.n):
            self.index_record(cursor, base, record, cursor.docs - before)

    def index_record(self, cursor: Cursor, base: str, record: dict, offset: int) -> None:
        ts = (
            parse_ts(record.get("timestamp") or record.get("created_at"))
            or cursor.line_ts
            or cursor.last_ts
        )
        if ts:
            cursor.line_ts = ts
            cursor.first_ts = min(cursor.first_ts or ts, ts)
            cursor.last_ts = max(cursor.last_ts, ts)
        if cursor.cwd is None:
            cursor.cwd = workdir_of(record)
        if cursor.cwd is None and base == "antigravity":
            cursor.cwd = agy_workspace(cursor.session)
        if self.active_card is not None and base == "omp" and self.active_card.first is None:
            title = omp_title_of(record)
            if title:
                self.active_card.add("user", "user_prompt", title, base)
        if PARSERS[base] is _DEFAULT_PARSERS.get(base):
            parsed_items = parse_with_links(base, record)
            for block_idx, (role, kind, text, call_id, answers, is_search) in enumerate(parsed_items, offset):
                if kind == "tool_input" and is_search:
                    if call_id:
                        self.active_echo_calls.add(call_id)
                        self.active_echo_new_calls.add(call_id)
                    self.active_echo_blocks.append((cursor.lines, block_idx))
                elif (
                    kind == "tool_output"
                    and answers
                    and answers in self.active_echo_calls
                ):
                    self.active_echo_blocks.append((cursor.lines, block_idx))
                if self.active_card is not None:
                    self.active_card.add(role, kind, text, base)
                doc = {
                    "id": f"{cursor.file}:{cursor.lines:d}:{block_idx:d}",
                    "session": cursor.session,
                    "file": cursor.file,
                    "agent": cursor.agent,
                    "role": role,
                    "kind": kind,
                    "ts": ts,
                    "text": text,
                }
                assert self.batch is not None
                self.batch.write(
                    json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace") + b"\n"
                )
                self.batch_text += len(text)
                cursor.docs += 1
                self.n["docs"] += 1
            return
        blocks = list(PARSERS[base](record))
        if any(k in ("tool_input", "tool_output") for _r, k, _t in blocks):
            links = doc_links(cursor.agent, record)
            if len(links) == len(blocks):
                for block_idx, (lkind, call_id, answers, is_search) in enumerate(links, offset):
                    if lkind == "tool_input" and is_search:
                        if call_id:
                            self.active_echo_calls.add(call_id)
                            self.active_echo_new_calls.add(call_id)
                        self.active_echo_blocks.append((cursor.lines, block_idx))
                    elif (
                        lkind == "tool_output"
                        and answers
                        and answers in self.active_echo_calls
                    ):
                        self.active_echo_blocks.append((cursor.lines, block_idx))
        for block, (role, kind, text) in enumerate(blocks, offset):
            if self.active_card is not None:
                self.active_card.add(role, kind, text, base)
            doc = {
                "id": f"{cursor.file}:{cursor.lines:d}:{block:d}",
                "session": cursor.session,
                "file": cursor.file,
                "agent": cursor.agent,
                "role": role,
                "kind": kind,
                "ts": ts,
                "text": text,
            }
            assert self.batch is not None
            self.batch.write(
                json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace") + b"\n"
            )
            self.batch_text += len(text)
            cursor.docs += 1
            self.n["docs"] += 1

    # ---- a batch -------------------------------------------------------------------

    def flush(self) -> None:
        """Hand the open batch to the backend, then commit the cursors of the streams in it."""
        if not self.ready and not self.removals:
            return
        files = sorted(set(self.removals) | {cursor.file for cursor in self.ready})
        if self.batch is not None:
            self.batch.flush()
        docs = self.batch is not None and self.batch.tell() > 0
        created = docs and self.index.backend_empty()
        write_durably(
            self.index.pending_path,
            json.dumps({"files": files, "created": created}).encode(),
        )
        self.index.remove_files(self.removals)
        self.n["removed"] += len(self.removals)
        if docs:
            self.index.run_backend(
                "build" if created else "update",
                self.index.batch_path,
                self.index.backend_dir,
            )
            self.n["backend_calls"] += 1
        self.index.sync_backend()
        self.after_backend()
        db = self.index.db
        db.execute("BEGIN IMMEDIATE")
        for table in ("streams", "frame_offsets", "echo_blocks", "echo_calls", "echo_streams"):
            db.executemany(
                f"DELETE FROM {table} WHERE file=?", [(name,) for name in self.removals]
            )
        db.executemany(
            f"INSERT OR REPLACE INTO streams({Index._COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    c.file,
                    c.agent,
                    c.key,
                    c.version,
                    c.session,
                    c.cwd,
                    c.store_off,
                    c.content_off,
                    c.guard,
                    c.carry,
                    c.lines,
                    c.first_ts,
                    c.last_ts,
                    c.docs,
                )
                for c in self.ready
            ],
        )
        frame_rows = [
            (c.file, fl, so, co, sp)
            for c in self.ready
            for fl, so, co, sp in self.ready_frames.get(c.file, ())
        ]
        if frame_rows:
            db.executemany(
                "INSERT OR REPLACE INTO frame_offsets(file, first_line, store_off, content_off, skip_partial) "
                "VALUES (?,?,?,?,?)",
                frame_rows,
            )
        echo_block_rows = [
            (c.file, ln, blk)
            for c in self.ready
            for ln, blk in self.ready_echo_blocks.get(c.file, ())
        ]
        if echo_block_rows:
            db.executemany(
                "INSERT OR IGNORE INTO echo_blocks(file, line, block) VALUES (?,?,?)",
                echo_block_rows,
            )
        echo_call_rows = [
            (c.file, cid)
            for c in self.ready
            for cid in self.ready_echo_calls.get(c.file, ())
        ]
        if echo_call_rows:
            db.executemany(
                "INSERT OR IGNORE INTO echo_calls(file, call_id) VALUES (?,?)",
                echo_call_rows,
            )
        echo_stream_rows = [
            (c.file, c.store_off, c.content_off)
            for c in self.ready
            if c.file in self.ready_echo_covered
        ]
        if echo_stream_rows:
            db.executemany(
                "INSERT OR REPLACE INTO echo_streams(file, store_off, content_off) VALUES (?,?,?)",
                echo_stream_rows,
            )
        for cursor in self.ready:
            accumulator = self.ready_cards[cursor.file]
            if accumulator is None:
                self.cards.remove(cursor.file)
            else:
                self.cards.replace(
                    cursor, accumulator, projected_card(accumulator, cursor)
                )
        self.before_driver_commit()
        db.execute("COMMIT")
        self.after_driver_commit()
        os.unlink(self.index.pending_path)
        if self.batch is not None:
            self.batch.seek(0)
            self.batch.truncate()
        self.n["text_bytes"] += self.batch_text
        self.batch_text = 0
        self.ready, self.removals = [], []
        self.ready_cards = {}
        self.ready_frames = {}
        self.ready_echo_blocks = {}
        self.ready_echo_calls = {}
        self.ready_echo_covered = set()

    # ---- a run ---------------------------------------------------------------------

    def backfill_cards(self, started: float) -> None:
        """Fill old committed prefixes without touching lexical docs or cursors."""
        if self.cards.status() in ("usable", "unavailable"):
            # Unavailable includes a legacy index whose readiness scan was deferred.
            return
        # Completion counters are constant-time, so even blocked runs can report
        # outstanding cards without scanning the corpus or loading carries.
        self.n["card_waiting"] = self.index.db.execute(
            "SELECT dirty FROM card_completion WHERE id=1"
        ).fetchone()[0]

        def admitted() -> bool:
            over_time = (
                self.max_seconds and time.monotonic() - started >= self.max_seconds
            )
            over_bytes = (
                self.max_bytes
                and self.n["bytes_decoded"] + self.n["card_bytes_decoded"]
                >= self.max_bytes
            )
            if over_time or over_bytes or self.n["busy"] or self.n["low_disk"]:
                return False
            if self.low_disk():
                self.n["low_disk"] = 1
                return False
            if self.busy():
                self.n["busy"] = 1
                return False
            return True

        def defer() -> None:
            self.n["card_deferred"] = self.n["card_waiting"]

        if not admitted():
            defer()
            return
        missing = set()
        for (file,) in self.index.db.execute(
            "SELECT s.file FROM streams s LEFT JOIN file_cards c ON c.file=s.file "
            "AND c.store_off=s.store_off AND c.content_off=s.content_off AND c.guard=s.guard "
            "WHERE c.file IS NULL"
        ):
            if not admitted():
                defer()
                return
            missing.add(file)
        if not missing:
            self.n["card_waiting"] = 0
            return
        todo = []
        if not admitted():
            defer()
            return
        for stream_id, agent, key, version, _, _, broken in self.archive_rows():
            if not admitted():
                defer()
                return
            file = file_name(agent, key, version)
            if not broken and indexed(agent, key) and file in missing:
                todo.append((stream_id, file))
        self.n["card_waiting"] = len(todo)
        for position, (stream_id, file) in enumerate(todo):
            if not admitted():
                self.n["card_deferred"] = len(todo) - position
                break
            cursor = self.index.cursor(file)
            if cursor is not None:
                if not admitted():
                    self.n["card_deferred"] = len(todo) - position
                    break
                self.backfill_card(stream_id, cursor)
            # Do not retain the previous carry while loading the next stream.
            del cursor

    def backfill_card(self, stream_id: int, cursor: Cursor) -> None:
        path = self.store.path_for(cursor.agent, cursor.key, cursor.version)
        accumulator = CARDS.Accumulator()
        carry = b""
        decoded = 0
        try:
            row = self.archive_row(stream_id)
            if (
                row is None
                or row[6]
                or row[5] < cursor.store_off
                or row[4] < cursor.content_off
            ):
                raise ValueError("archive prefix unavailable")
            self.before_decode()
            if guard_of(path, cursor.store_off) != cursor.guard:
                raise ValueError("stored prefix changed")
            for chunk in decode_from(self.A, path, 0, cursor.store_off):
                decoded += len(chunk)
                self.n["card_bytes_decoded"] += len(chunk)
                parts = (carry + chunk).split(b"\n")
                carry = parts.pop()
                for line in parts:
                    card_line(accumulator, cursor.agent, line)
            self.after_decode()
            now_row = self.archive_row(stream_id)
            if (
                decoded != cursor.content_off
                or carry != cursor.carry
                or now_row is None
                or now_row[6]
                or now_row[5] < cursor.store_off
                or now_row[4] < cursor.content_off
                or guard_of(path, cursor.store_off) != cursor.guard
            ):
                raise ValueError(
                    "committed prefix changed or decoded byte count differs"
                )
        except (self.A.StoreError, OSError, ValueError):
            self.n["card_errors"] += 1
            log("cannot backfill a committed file card; left for the next run")
            return
        db = self.index.db
        db.execute("BEGIN IMMEDIATE")
        try:
            self.cards.replace(cursor, accumulator, projected_card(accumulator, cursor))
            self.before_driver_commit()
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        self.after_driver_commit()
        self.n["card_backfilled"] += 1

    def check_health(self, before: tuple) -> None:
        """Count it a failure when the run leaves the index holding less than it found, or cursors over an empty
        backend folder: searches then miss sessions though no transcript failed to decode. Only emptying a stale
        index and undoing a half-applied batch may lower a count. A stream indexed again from its start holds every
        doc it held unless its store file was cut or replaced from outside, and then searches have lost text too."""
        streams, docs = self.index.counts()
        problems = []
        if not (self.n["rebuilt"] or self.n["recovered"]):
            if streams < before[0] + self.n["new"]:
                problems.append(
                    f"the index holds {streams} streams after the run; it held {before[0]} and the run "
                    f"added {self.n['new']}"
                )
            if docs < before[1]:
                problems.append(
                    f"the index holds {docs} docs after the run and {before[1]} before it"
                )
        if streams and self.index.backend_empty():
            problems.append(
                f"the cursors list {streams} indexed streams but {self.index.backend_dir} is empty, so "
                f"searches find nothing; delete {self.index.folder} and the next runs build it again"
            )
        for problem in problems:
            log(problem)
        self.n["shrank"] = int(bool(problems))

    def backfill_agy_workspaces(self) -> None:
        """Give the Antigravity streams indexed before their workspace was known the one the summaries
        database holds. Idempotent: only streams with no cwd are looked at, and one with no answer stays so."""
        _agy_workspace.cache_clear()
        db = self.index.db
        rows = db.execute("SELECT file, agent, session FROM streams WHERE cwd IS NULL").fetchall()
        found = [
            (ws, file)
            for file, agent, session in rows
            if base_agent(agent) == "antigravity" and (ws := agy_workspace(session))
        ]
        if found:
            db.executemany("UPDATE streams SET cwd=? WHERE file=?", found)

    def run(self) -> dict:
        started = time.monotonic()
        before = self.index.counts()
        self.rebuild_stale()
        self.recover()
        self.backfill_agy_workspaces()
        known = self.index.offsets()
        todo = []
        for (
            stream_id,
            agent,
            key,
            version,
            content_bytes,
            store_bytes,
            broken,
        ) in self.archive_rows():
            if not indexed(agent, key):
                continue
            self.n["streams"] += 1
            if broken:
                continue
            seen = known.get(file_name(agent, key, version))
            if seen is None and content_bytes == 0:
                continue
            if seen != (store_bytes, content_bytes):
                todo.append(stream_id)
        self.n["waiting"] = len(todo)
        # Readiness bootstrap and secondary indexes read and write the corpus,
        # even on a run with no changed transcripts. Both need normal admission.
        streams_indexes = (
            ("streams_session", "CREATE INDEX IF NOT EXISTS streams_session ON streams(session)"),
            (
                "streams_last_ts_file",
                "CREATE INDEX IF NOT EXISTS streams_last_ts_file ON streams(last_ts DESC, file ASC)",
            ),
            ("streams_agent", "CREATE INDEX IF NOT EXISTS streams_agent ON streams(agent)"),
        )
        missing_indexes: list[str] = []
        if todo or before[0]:
            existing_indexes = {
                row[0]
                for row in self.index.db.execute(
                    "SELECT name FROM sqlite_schema WHERE type='index' "
                    "AND name IN ('streams_session', 'streams_last_ts_file', 'streams_agent')"
                )
            }
            missing_indexes = [sql for name, sql in streams_indexes if name not in existing_indexes]
        bootstrap_cards = not self.index.db.execute(
            "SELECT 1 FROM card_completion WHERE id=1"
        ).fetchone()
        position = 0
        while missing_indexes or bootstrap_cards or position < len(todo):
            over_time = (
                self.max_seconds and time.monotonic() - started >= self.max_seconds
            )
            over_bytes = self.max_bytes and self.n["bytes_decoded"] >= self.max_bytes
            if over_time or over_bytes or self.low_disk():
                self.n["deferred"] = len(todo) - position
                self.n["low_disk"] = int(self.low_disk())
                break
            if self.busy():
                self.n["deferred"] = len(todo) - position
                self.n["busy"] = 1
                break
            if bootstrap_cards:
                self.cards.create()
                bootstrap_cards = False
                # Re-admit after populated-table initialization. Empty tables
                # share the first stream's admission.
                if before[0] or not todo:
                    continue
            if missing_indexes:
                if before[0]:
                    self.index.db.execute(missing_indexes.pop(0))
                    continue
                for sql in missing_indexes:
                    self.index.db.execute(sql)
                missing_indexes.clear()
            self.one_stream(todo[position])
            if self.batch_text >= self.batch_bytes:
                self.flush()
            position += 1
        self.flush()
        self.backfill_cards(started)
        self.check_health(before)
        summary: dict[str, int | float | str] = {
            name: self.n[name] for name in COUNTERS
        }
        summary["seconds"] = round(time.monotonic() - started, 2)
        summary["at"] = int(time.time())
        summary["file_cards"] = self.cards.status()
        self.index.db.execute(
            "INSERT OR REPLACE INTO meta(k, v) VALUES ('last_run', ?)",
            (json.dumps(summary),),
        )
        return summary


# ---- search, show, status -------------------------------------------------------


def now() -> int:
    """Epoch seconds; SESSION_SEARCH_NOW pins it for tests."""
    pinned = os.environ.get("SESSION_SEARCH_NOW")
    return int(pinned) if pinned else int(time.time())


def iso(stamp: int) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp)) if stamp else None


REL_RE = re.compile(r"^-(\d+)([smhdw])$")
REL_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_calendar_bound(value: str, end: bool) -> int:
    """Epoch seconds for a whole --since/--until date or datetime; ValueError for anything else, so a
    time-zone suffix is never dropped. A date is UTC (as an upper bound, its last second); a datetime is UTC
    unless it ends in an offset."""
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        day = datetime.strptime(value, "%Y-%m-%d")
        return calendar.timegm(day.timetuple()) + (86399 if end else 0)

    match = re.fullmatch(
        r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})"
        r"(?:\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})?",
        value,
        re.IGNORECASE,
    )
    if match is None:
        raise ValueError(f"invalid calendar bound: {value!r}")
    y, m, d, hh, mm, ss, offset = match.groups()
    offset_seconds = 0
    if offset and offset.upper() != "Z":
        sign = 1 if offset[0] == "+" else -1
        oh, om = int(offset[1:3]), int(offset[4:6])
        if oh > 23 or om > 59:
            raise ValueError(f"invalid offset: {offset}")
        offset_seconds = sign * (oh * 3600 + om * 60)
    local = datetime(int(y), int(m), int(d), int(hh), int(mm), int(ss))
    return calendar.timegm(local.timetuple()) - offset_seconds


def when(value: str, end: bool = False) -> int:
    """A date (YYYY-MM-DD, UTC; as an upper bound it covers the whole day), a datetime (YYYY-MM-DDTHH:MM:SS, UTC
    unless it ends in ±HH:MM), a keyword (now, today, yesterday: as an upper bound the end of that day) or an offset
    back from now (-7d, -24h, -30m, -1w, -90s), as epoch seconds."""
    text = value.strip().lower()
    t = now()
    day0 = t - t % 86400
    if text == "now":
        return t
    if text == "today":
        return day0 + 86399 if end else day0
    if text == "yesterday":
        return day0 - 1 if end else day0 - 86400
    rel = REL_RE.match(text)
    if rel:
        return t - int(rel.group(1)) * REL_UNIT[rel.group(2)]
    try:
        return parse_calendar_bound(value.strip(), end)
    except ValueError:
        raise SystemExit(
            f"session-search: cannot read {value!r} as a date (want YYYY-MM-DD, YYYY-MM-DDTHH:MM:SS with an "
            "optional Z or ±HH:MM, now, today, yesterday or an offset such as -7d, -24h, -30m, -1w)"
        ) from None


def time_bounds(args) -> tuple:
    """(since, until) epoch seconds, 0 for none; every flag given narrows the window."""
    t = now()
    day0 = t - t % 86400
    lows, highs = [], []
    if getattr(args, "today", False):
        lows.append(day0)
    if getattr(args, "yesterday", False):
        lows.append(day0 - 86400)
        highs.append(day0 - 1)
    if getattr(args, "week", False):
        lows.append(t - 7 * 86400)
    if args.days:
        lows.append(t - args.days * 86400)
    if args.since:
        lows.append(when(args.since))
    if args.until:
        highs.append(when(args.until, end=True))
    return (max(lows) if lows else 0), (min(highs) if highs else 0)


def read_sessions(source: str | None) -> set | None:
    """The chained-search filter: one hit file, or session id, per line of a file or of stdin ('-')."""
    if not source:
        return None
    with contextlib.ExitStack() as stack:
        fh = (
            sys.stdin
            if source == "-"
            else stack.enter_context(open(source, encoding="utf-8"))
        )
        return {line.strip() for line in fh if line.strip()}


class Filter:
    """--agent and --workspace (each repeatable, a hit matching any value of a flag passes), the time window,
    --sessions-from and the excluded sessions, applied to one hit's stream cursor. The asking agent's own session
    (CLAUDE_CODE_SESSION_ID, set in every Claude Code shell) stays, as cass keeps it, but collect() drops its
    search echoes (`echo`, set by search_snapshot) unless --keep-own-session is given. Its main transcript and
    its subagents' files share the id."""

    def __init__(self, args):
        self.agents = set(args.agent or ())
        self.workspaces = list(args.workspace or ())
        self.since, self.until = time_bounds(args)
        self.sessions = read_sessions(getattr(args, "sessions_from", None))
        self.exclude = set(getattr(args, "exclude_session", None) or ())
        own = (
            os.environ.get("CLAUDE_CODE_SESSION_ID")
            or os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
            or ""
        ).strip()
        self.own = (
            own
            if own
            and own not in self.exclude
            and not getattr(args, "keep_own_session", False)
            else None
        )
        self.echo: Callable[[dict, Cursor], bool] | None = None
        self.narrows = bool(
            self.agents
            or self.workspaces
            or self.since
            or self.until
            or self.sessions is not None
        )

    def dropped(self, session: str, hit: dict, cursor) -> bool:
        """Whether a hit that passed is one of the asking session's search echoes."""
        return (
            self.own is not None
            and session == self.own
            and self.echo is not None
            and self.echo(hit, cursor)
        )

    def excluded_slots(self, index: Index, by_file: bool, cap: int) -> int:
        """At most how many places of a ranked list the excluded sessions, and the asking session whose echoes
        are dropped, can take, never more than `cap`: one each when hits are grouped by session, one per indexed
        file of theirs when grouped by file."""
        left_out = set(self.exclude)
        if self.own is not None and self.echo is not None:
            left_out.add(self.own)
        if not left_out:
            return 0
        if not by_file:
            return min(cap, len(left_out))
        index.query_wait()
        marks = ",".join("?" * len(left_out))
        found = index.db.execute(
            f"SELECT count(*) FROM streams WHERE session IN ({marks})",
            sorted(left_out),
        ).fetchone()[0]
        return min(cap, found)

    def passes(self, cursor, file: str, session: str) -> bool:
        if self.agents and base_agent(cursor.agent) not in self.agents:
            return False
        if self.workspaces and not any(
            w in (cursor.cwd or "") for w in self.workspaces
        ):
            return False
        if self.since and cursor.last_ts and cursor.last_ts < self.since:
            return False
        if self.until and cursor.first_ts and cursor.first_ts > self.until:
            return False
        if (
            self.sessions is not None
            and file not in self.sessions
            and session not in self.sessions
        ):
            return False
        return session not in self.exclude


BIG_ASK = 1 << 30
SESSION_ORDER_WITH_FILES = (
    "session-search: --session-order, and a cursor of sessions in best-file order, "
    "take session grouping; leave out --group-by file"
)
FIELD_ALIASES = {
    "source_path": "file",
    "line_number": "line",
    "source_id": "stream",
    "conversation_id": "session",
    "content": "preview",
}
FIELD_SETS = {
    "minimal": "source_path,line_number,agent,source_id,conversation_id",
    "summary": "source_path,line_number,agent,title,score,source_id,conversation_id",
}


def explanation(index: Index, query: str) -> dict:
    deadline = getattr(index, "query_deadline", None)
    remaining = None if deadline is None else max(0.001, deadline - time.monotonic())
    raw = index.run_backend("explain", query, timeout=remaining)
    if index.timed_out:
        return {
            "parsed": {"operators": [], "terms": [], "phrases": [], "structure": ""}
        }
    return json.loads(raw)


def or_query(expl: dict) -> str | None:
    """The query's words and quoted phrases joined by OR, for a second search when no session holds them all; None
    when it has fewer than two, or uses OR or NOT itself. A query with NOT is never rewritten: the parse lists a
    negated phrase without marking it, and a retry must not bring back what the query left out."""
    parsed = expl["parsed"]
    if set(parsed["operators"]) - {"AND"}:
        return None
    parts = [term["text"] for term in parsed["terms"]] + [
        f'"{phrase}"' for phrase in parsed["phrases"]
    ]
    return " OR ".join(parts) if len(parts) > 1 else None


def highlighter(expl: dict):
    """text -> text with each token that matches a positive query term or wildcard wrapped in **."""
    pats = []
    for term in expl["parsed"]["terms"]:
        if term["negated"]:
            continue
        pat = term["text"].lower()
        pats.append(
            re.compile("^" + ".*".join(re.escape(x) for x in pat.split("*")) + "$")
        )
    for phrase in expl["parsed"]["phrases"]:
        for word in phrase.split():
            pats.append(re.compile("^" + re.escape(word.lower()) + "$"))

    def mark(text: str) -> str:
        return re.sub(
            r"[^\W_]+",
            lambda m: (
                f"**{m.group(0)}**"
                if any(p.match(m.group(0).lower()) for p in pats)
                else m.group(0)
            ),
            text,
        )

    return mark


def collect(
    index: Index,
    args,
    flt: Filter,
    need: int,
    deadline: float | None,
    *,
    by_file: bool | None = None,
) -> list:
    """Up to `need` hits (all of them when need is 0) that pass the filter, best first. A filter drops hits after
    the backend ranked them, so the backend is asked for more until `need` survive or it has no more to give.
    Excluded sessions alone add only the places they can take, up to the overfetch a narrowing filter costs.
    `by_file` (default: what --group-by says) asks for one hit per file."""
    if by_file is None:
        by_file = args.group_by == "file"
    grouping = ["--group-by", "file"] if by_file else []
    if need:
        ask = need * OVERFETCH if flt.narrows else need
        ask += flt.excluded_slots(index, by_file, need * (OVERFETCH - 1))
    else:
        ask = BIG_ASK
    hits: list[dict] = []
    previous: list[dict] = []

    def consume(line: str) -> None:
        if need and len(hits) >= need:
            return
        if deadline is not None and time.monotonic() >= deadline:
            index.timed_out = True
            return
        try:
            found = json.loads(line)
            file, line_no, block = found["id"].rsplit(":", 2)
            line_number, block_number = int(line_no), int(block)
            session = found["session"]
        except (ValueError, KeyError, TypeError, AttributeError):
            return  # malformed or truncated backend line
        cursor = index.cursor(file)
        if deadline is not None and time.monotonic() >= deadline:
            index.timed_out = True
            return
        if cursor is None or not flt.passes(cursor, file, session):
            return
        hit = {
            "session": session,
            "agent": cursor.agent,
            "workspace": cursor.cwd,
            "ref": f"{file}:{line_no}",
            "file": file,
            "stream": cursor.key,
            "version": cursor.version,
            "line": line_number,
            "block": block_number,
            "last_active": iso(cursor.last_ts),
            "preview": found.get("preview", ""),
        }
        if flt.dropped(session, hit, cursor):
            return
        hits.append(hit)

    while True:
        if deadline is not None and time.monotonic() >= deadline:
            index.timed_out = True
            return previous
        remaining = (
            None if deadline is None else max(0.001, deadline - time.monotonic())
        )
        hits = []
        index.backend_output = None
        index.backend_lines = 0
        index.backend_line = consume
        try:
            raw = index.run_backend(
                "query",
                index.backend_dir,
                str(ask),
                args.query,
                *grouping,
                timeout=remaining,
            )
        except sqlite3.OperationalError:
            if deadline is None or time.monotonic() < deadline:
                raise
            index.timed_out = True
        else:
            # Wrappers may replace stdout; keep that established seam, without
            # parsing or loading cursors twice on the ordinary streaming path.
            if raw is not index.backend_output and (
                deadline is None or time.monotonic() < deadline
            ):
                hits = []
                index.backend_lines = 0
                for line in io.StringIO(raw):
                    index.backend_lines += bool(line.strip())
                    consume(line)
                    if (deadline is not None and time.monotonic() >= deadline) or (
                        need and len(hits) >= need
                    ):
                        break
        finally:
            index.backend_line = None
            index.backend_output = None
        if deadline is not None and time.monotonic() >= deadline:
            index.timed_out = True
        if index.timed_out:
            # Every attempt is a longer prefix of the same ranking. Keep the
            # longest eligible prefix admitted before expiry, including prior attempts.
            return hits if len(hits) >= len(previous) else previous
        if not need or len(hits) >= need or index.backend_lines < ask or ask >= BIG_ASK:
            return hits
        previous = hits
        ask = min(BIG_ASK, ask * 4)


def ordered_collect(
    index: Index, args, flt: Filter, need: int, deadline: float | None
) -> list:
    """One eligible prefix and one order, independent of page boundaries.

    `--group-by file` is the backend's file order, its first 120 eligible files ranked again by their cards
    when the cards are usable. Session grouping in baseline order is the backend's own session order. Session
    grouping in best-file order (the default) takes those 120 files, keeps each session's first, and lets the
    sessions they do not hold follow in baseline order: a session with a file among the 120 stands where its
    best file stands and shows that file's hit. The backend ranks blocks once and prints the first of each
    session or of each file, so with no filter this is the file order with each session's first file kept,
    at the cost of two asks instead of every matching file. Under a filter a session past the 120 files is
    listed as baseline order lists it: only when the file of its best block passes. A first page that asks
    for best-file order while the cards are not usable gets baseline order, at baseline's cost. The session
    order used is left in args._session_used for the cursor and the metadata."""
    cards = CARDS.Store(index.db)
    wanted = getattr(args, "_order", "auto")
    by_session = args.group_by == "session"
    best_file = (
        by_session and getattr(args, "_session_order", "baseline") == "best-file"
    )
    rank_files = args.group_by == "file" or best_file

    def expired():
        return deadline is not None and time.monotonic() >= deadline

    usable = False
    revision = None
    if rank_files and wanted != "baseline" and not os.path.exists(index.pending_path):
        try:
            index.query_wait()
            usable = cards.status() == "usable"
            if usable:
                revision = index.db.execute(
                    "SELECT revision FROM card_meta WHERE id=1"
                ).fetchone()[0]
        except sqlite3.DatabaseError:
            pass
    if best_file and wanted == "auto" and not usable:
        best_file = rank_files = False
    args._session_used = (
        ("best-file" if best_file else "baseline") if by_session else None
    )
    if best_file and wanted == "card" and not usable:
        index.card_fallback = True
        return []  # Never apply a session offset to a different file order.
    use_cards = rank_files and wanted != "baseline" and usable
    if use_cards:
        if wanted == "card" and getattr(args, "_card_revision", revision) != revision:
            index.card_fallback = True
            return []  # Never apply an old offset to a changed card order.
        args._card_revision = revision

    def gather(wanted_hits: int, by_file: bool) -> list:
        try:
            return collect(index, args, flt, wanted_hits, deadline, by_file=by_file)
        except sqlite3.OperationalError:
            if not expired():
                raise
            index.timed_out = True
            return []

    if best_file:
        # The files the cards rank, whatever the page: its other sessions come from one more ask below.
        files_wanted = 120
    elif use_cards and need:
        files_wanted = max(120, need)
    else:
        files_wanted = need
    hits = gather(files_wanted, rank_files)
    more_files = len(hits) >= 120  # fewer: the backend had no more files, so no more sessions
    args._order = "baseline"
    if use_cards and os.path.exists(index.pending_path):
        use_cards = False
        index.card_fallback = True
    if use_cards and index.timed_out:
        index.card_fallback = True
    if use_cards and not index.timed_out:
        try:
            scores = cards.scores(
                [h["file"] for h in hits[:120]], args._card_query, expired
            )
            if expired():
                raise TimeoutError
            hits = CARDS.fuse(hits, scores)
            args._order = "card"
        except TimeoutError:
            index.card_fallback = True
            index.timed_out = True
        except (CARDS.InvalidCard, sqlite3.DatabaseError):
            index.card_fallback = True
            if expired():
                index.timed_out = True
    elif wanted == "card":
        index.card_fallback = True
    if best_file:
        if wanted == "card" and index.card_fallback:
            return []  # The cards failed under a later page, whose offset counts their order.
        first: dict[str, dict] = {}
        for hit in hits:
            first.setdefault(hit["session"], hit)
        if more_files and (not need or len(first) < need):
            for hit in gather(need, False):  # nothing, once the allowance has ended
                first.setdefault(hit["session"], hit)
        hits = list(first.values())
    return hits[:need] if need else hits


def aggregate(index: Index, args, flt: Filter, fields: list, expl: dict) -> dict:
    """Bucket counts over every matching doc (a doc is one message block): the backend counts docs per archived
    file, and each file's agent, workspace and last-active date (UTC) decide its bucket. match_type is `exact`
    unless the query holds wildcard terms, then those terms' kinds, such as `prefix`."""
    deadline = getattr(index, "query_deadline", None)
    remaining = None if deadline is None else max(0.001, deadline - time.monotonic())
    raw = index.run_backend(
        "query",
        index.backend_dir,
        "0",
        args.query,
        "--group-by",
        "count",
        timeout=remaining,
    )
    try:
        counts = (
            json.loads(raw.strip().splitlines()[-1])["counts"] if raw.strip() else {}
        )
    except ValueError:
        if not index.timed_out:
            raise
        counts = {}
    kinds = sorted(
        {
            t["subterms"][0]["pattern"].split(" ")[0]
            for t in expl["parsed"]["terms"]
            if t["subterms"][0]["pattern"] != "exact"
        }
    )
    match_type = "+".join(kinds) if kinds else "exact"
    buckets: dict[str, collections.Counter] = {f: collections.Counter() for f in fields}
    total = 0
    for file, n in counts.items():
        if deadline is not None and time.monotonic() >= deadline:
            index.timed_out = True
            break
        cursor = index.cursor(file)
        if cursor is None:
            continue
        session = session_of(cursor.agent, cursor.key)
        if not flt.passes(cursor, file, session):
            continue
        total += n
        values = {
            "agent": cursor.agent,
            "workspace": cursor.cwd or "-",
            "date": (iso(cursor.last_ts) or "-")[:10],
            "match_type": match_type,
        }
        for f in fields:
            buckets[f][values[f]] += n
    return {
        "total_matches": total,
        "aggregations": {f: dict(sorted(b.items())) for f, b in buckets.items()},
    }


@dataclass
class SearchPage:
    result: dict
    hits: list[dict]  # before --fields projection, for file names and source refs
    offset: int
    limit: int
    expl: dict = field(default_factory=dict)
    # The hits result["hits"] is owed, as the index gave them; None when the result lists none.
    pending: list[dict] | None = None


EVIDENCE_KEYS = ("title", "snippet", "snippet_source", "kind", "words", "ending")
# What a hit carries when --fields is not given. `ending` is cut and printed only when --fields
# names it (#1084).
DEFAULT_EVIDENCE_KEYS = tuple(key for key in EVIDENCE_KEYS if key != "ending")
CARD_KEYS = frozenset(("title", "ending"))  # cut from a file's card: no archive read
BLOCK_KEYS = frozenset(EVIDENCE_KEYS) - CARD_KEYS  # cut from the matched block in the archive
# How much of each text session-search-cards.py keeps (Accumulator.add); the tests hold these to it.
CARD_FIRST, CARD_USER, CARD_LAST = 6000, 1000, 4000


def asked_fields(args) -> set | None:
    """The hit keys --fields names, aliases resolved; None when the flag is not given."""
    if not args.fields:
        return None
    return {
        FIELD_ALIASES.get(name.strip(), name.strip())
        for name in FIELD_SETS.get(args.fields, args.fields).split(",")
    }


def evidence_wanted(args) -> tuple[bool, bool]:
    """(cards, blocks): will this search print a hit's title or ending, and its excerpt?
    What a search will not print, it does not read."""
    if args.robot_format == "sessions":
        return False, False
    names = asked_fields(args)
    if names is None:
        return True, True
    return bool(names & CARD_KEYS), bool(names & BLOCK_KEYS)


def evidence_rows(index: Index, hits: list, cards: bool, blocks: bool) -> dict:
    """What the index holds about these hits' files, read inside the search's snapshot: where each
    file's indexed bytes end, the nearest zstd frame seek checkpoint, and the cards a title and an
    ending are cut from. The archive is read afterwards, outside the snapshot."""
    rows: dict = {"streams": {}, "seeks": {}, "cards": {}, "mains": {}}
    sessions = {hit["file"]: hit["session"] for hit in hits}
    if blocks:
        min_lines: dict[str, int] = {}
        for hit in hits:
            f = hit["file"]
            ln = hit["line"]
            if f not in min_lines or ln < min_lines[f]:
                min_lines[f] = ln
        for file in sessions:
            rows["streams"][file] = index.db.execute(
                "SELECT store_off, content_off, guard FROM streams WHERE file=?",
                (file,),
            ).fetchone()
            rows["seeks"][file] = index.seek_checkpoint(file, min_lines.get(file, 1))
    if not cards:
        return rows
    store = CARDS.Store(index.db)

    def card_of(file: str):
        if file not in rows["cards"]:
            try:
                row = store.row(file)
                rows["cards"][file] = CARDS.Accumulator.loads(row[0]) if row else None
            except (
                CARDS.InvalidCard,
                sqlite3.DatabaseError,
                ValueError,
                KeyError,
                TypeError,
            ):
                rows["cards"][file] = None  # an index with no cards yet, or a card that does not load
        return rows["cards"][file]

    for file, session in sessions.items():
        card_of(file)
        if not EVIDENCE.helper_file(file):
            continue
        # A helper's transcript opens with the task it was handed. The conversation's title is in the
        # main transcript: the file beside its subagents folder, else the session's earliest main files.
        head, found, _ = file.partition("/subagents/")
        mains = [head + ".jsonl"] if found else []
        try:
            mains += [
                name
                for (name,) in index.db.execute(
                    "SELECT file FROM streams WHERE session=? ORDER BY first_ts, file LIMIT 64",
                    (session,),
                )
                if not EVIDENCE.helper_file(name)
            ][:3]
        except sqlite3.DatabaseError:
            pass
        rows["mains"][file] = [
            name
            for name in dict.fromkeys(mains)
            if name != file and card_of(name) is not None
        ]
    return rows


def indexed_store_file(archive, reader, hit: dict, row) -> tuple[str | None, str]:
    """(the store file of this hit's stream, "") while the archive still holds the bytes the index
    read; else (None, why not)."""
    if row is None:
        return None, "changed"
    store_off, _content_off, guard = row
    try:
        stream = next(
            (
                item
                for number, item, _path in reader.listed(hit["agent"], hit["stream"])
                if number == hit["version"]
            ),
            None,
        )
        if stream is None or stream.broken:
            return None, "unreadable"
        path = reader.stream_path(stream)
        if stream.store_bytes < store_off or guard_of(path, store_off) != guard:
            return None, "changed"
    except (archive.StoreError, OSError, sqlite3.Error):
        return None, "unreadable"
    return path, ""


def block_excerpt(
    hit: dict, data: bytes | None, words: list, safe, width: int
) -> tuple[dict | None, str]:
    """(the excerpt keys of a hit whose transcript line is `data`, ""), or (None, why its preview stands)."""
    if data is None:
        return None, "large"
    try:
        base = base_agent(hit["agent"])
        records = line_records(base, data)
        if not records:
            return None, "unreadable"
        blocks = [block for record in records for block in PARSERS[base](record)]
    except (ValueError, RecursionError):
        return None, "unreadable"
    preview = hit.get("preview") or ""
    # The index stored the block's first characters. A block that no longer starts with them is
    # not the block that matched, and nothing of it is shown.
    if (
        hit["block"] >= len(blocks)
        or not preview
        or not blocks[hit["block"]][2].startswith(preview)
    ):
        return None, "changed"
    _role, kind, text = blocks[hit["block"]]
    if len(text) > EVIDENCE.BLOCK_CAP:
        return None, "large"
    cut, count = EVIDENCE.excerpt(safe(text), words, width)
    return {
        "snippet": cut,
        "snippet_source": "block",
        "kind": kind,
        "words": [count, len(words)],
    }, ""


ECHO_LOOKBACK = 400  # lines before an asking-session hit searched for the call its result answers
ECHO_BUDGET_MS = 750  # what one search may spend reading the archive to find the asking session's echoes


class OwnEcho:
    """Tells collect() whether a hit of the asking session is one of its search echoes: a tool call that runs
    a search (runs_search), or the result of such a call, found by its call id among the ECHO_LOOKBACK lines
    before it. Lines are read from the store bytes the index read, within ECHO_BUDGET_MS for the whole search.
    A hit whose line cannot be read in time, or whose block no longer starts with what the index stored, is
    kept."""

    def __init__(
        self,
        archive,
        store: str,
        deadline: float | None,
        index: Index | None = None,
    ):
        self.archive = archive
        self.store = store
        self.deadline = deadline
        self.index = index
        self.stop: float | None = None  # set by the first check: the query's own time is not the budget's
        self.reader = None
        self.counts: collections.Counter = collections.Counter()
        self.seen: dict[tuple, bool] = {}  # one decision per block, however often the backend is asked
        self._indexed_files: dict[tuple, bool] = {}

    def __call__(self, hit: dict, cursor) -> bool:
        block = (hit["file"], hit["line"], hit["block"])
        if block in self.seen:
            return self.seen[block]
        if self.stop is None:
            self.stop = time.monotonic() + ECHO_BUDGET_MS / 1000.0
            if self.deadline is not None:
                self.stop = min(self.stop, self.deadline)
        if time.monotonic() >= self.stop:
            self.counts["kept unread"] += 1
            self.seen[block] = False
            return False
        if self.index is not None:
            key = (hit["file"], cursor.store_off, cursor.content_off)
            covered = self._indexed_files.get(key)
            if covered is None:
                covered = self.index.echo_indexed(*key)
                self._indexed_files[key] = covered
            if covered:
                echo = self.index.is_echo_block(hit["file"], hit["line"], hit["block"])
                self.counts["dropped" if echo else "kept"] += 1
                self.seen[block] = echo
                return echo
        result = self.read(hit, cursor)
        self.counts[
            "dropped" if result else "kept" if result is False else "kept unread"
        ] += 1
        self.seen[block] = bool(result)
        return bool(result)

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def read(self, hit: dict, cursor) -> bool | None:
        """Whether the hit is an echo; None when its line could not be read and matched."""
        archive = self.archive
        if archive.ZSTD is None or self.stop is None or time.monotonic() >= self.stop:
            return None
        try:
            if self.reader is None:
                self.reader = archive.Archive(self.store, [], readonly=True)
        except (archive.StoreError, OSError, sqlite3.Error):
            return None
        path, _trouble = indexed_store_file(
            archive,
            self.reader,
            hit,
            (cursor.store_off, cursor.content_off, cursor.guard),
        )
        if path is None:
            return None
        line = hit["line"]
        lo_line = max(1, line - ECHO_LOOKBACK)
        cp = (
            self.index.seek_checkpoint(hit["file"], lo_line)
            if self.index is not None
            else (0, 0, 1, 0)
        )
        job = (path, cursor.content_off, range(lo_line, line + 1), *cp)
        searches: dict = {}  # call id -> whether that call runs a search
        with contextlib.closing(
            EVIDENCE.read_lines(
                [job],
                archive.ZSTD,
                self.stop,
                extractor=native_extractor(archive.ZSTD),
            )
        ) as found:
            for _job, number, data in found:
                base = base_agent(hit["agent"])
                records = line_records(base, data) if data is not None else ()
                links = [link for record in records for link in doc_links(base, record)]
                for idx, (kind, call, _answers, search) in enumerate(links):
                    if number == line and idx >= hit["block"]:
                        break
                    if kind == "tool_input" and call:
                        searches[call] = search
                if number < line:
                    continue
                blocks = [block for record in records for block in PARSERS[base](record)]
                preview = hit.get("preview") or ""
                if (
                    hit["block"] >= len(blocks)
                    or len(links) != len(blocks)
                    or not preview
                    or not blocks[hit["block"]][2].startswith(preview)
                ):
                    return None
                kind, _call, answers, search = links[hit["block"]]
                if kind == "tool_input":
                    return search
                if kind == "tool_output":
                    return bool(answers) and searches.get(answers, False)
                return False
        return None


def hit_evidence(
    archive,
    store: str,
    args,
    hits: list,
    rows: dict,
    cards: bool,
    blocks: bool,
    deadline: float | None,
) -> tuple[list, dict | None]:
    """Per hit, the EVIDENCE_KEYS it can show; and, when blocks were read, what the reading cost.

    Everything shown from here is redacted before it is cut, unless --no-redact: a matched block as a
    whole, and a card's opening and ending texts before a line is picked from them. Reading the archive
    gets EVIDENCE.BUDGET_MS of the search, and never more than --timeout leaves: a hit whose block is
    not read by then, or cannot be read, keeps its stored preview as its snippet and says so.
    """
    safe = (lambda text: text) if args.no_redact else redact
    words = EVIDENCE.query_words(args.query)
    width = EVIDENCE.WIDTH
    if args.max_content_length:  # leave room for the "..." an excerpt carries at each cut end
        width = min(width, max(8, args.max_content_length - 8))
    ending = "ending" in (asked_fields(args) or ())
    found = [
        dict.fromkeys(EVIDENCE_KEYS if ending else DEFAULT_EVIDENCE_KEYS) for _ in hits
    ]
    if cards:
        lines: dict = {}

        def card_lines(file: str) -> tuple:
            if file not in lines:
                card = rows["cards"].get(file)
                lines[file] = (None, None)
                if card is not None:
                    lines[file] = (
                        EVIDENCE.title_line(
                            safe(EVIDENCE.uncut(card.first or "", CARD_FIRST)),
                            [safe(EVIDENCE.uncut(text, CARD_USER)) for text in card.users],
                        ),
                        # Not asked for, not cut: the ending is redacted as a whole text first.
                        EVIDENCE.ending_line(safe(EVIDENCE.uncut(card.last, CARD_LAST)))
                        if ending
                        else None,
                    )
            return lines[file]

        for hit, out in zip(hits, found):
            out["title"], last = card_lines(hit["file"])
            if ending:
                out["ending"] = last
            for main in rows["mains"].get(hit["file"], ()):
                title = card_lines(main)[0]
                if title:
                    out["title"] = title
                    break
    if not blocks or not hits:
        return found, None
    started = time.monotonic()
    stop = started + EVIDENCE.BUDGET_MS / 1000.0
    if deadline is not None:
        stop = min(stop, deadline)
    why: dict = {}  # hit number -> why its preview stands
    jobs: list = []
    waiting: dict = {}  # (job number, line) -> hit numbers
    by_file: dict = {}
    for number, hit in enumerate(hits):
        by_file.setdefault(hit["file"], []).append(number)
    try:
        reader = archive.Archive(store, [], readonly=True)
    except (archive.StoreError, OSError, sqlite3.Error):
        reader = None
    try:
        for file, numbers in by_file.items():
            path, trouble = (
                indexed_store_file(
                    archive, reader, hits[numbers[0]], rows["streams"].get(file)
                )
                if reader is not None and archive.ZSTD
                else (None, "unreadable")
            )
            if path is None:
                why.update(dict.fromkeys(numbers, trouble))
                continue
            for number in numbers:
                waiting.setdefault((len(jobs), hits[number]["line"]), []).append(number)
            cp = rows.get("seeks", {}).get(file, (0, 0, 1, 0))
            jobs.append(
                (path, rows["streams"][file][1], [hits[n]["line"] for n in numbers], *cp)
            )
    finally:
        if reader is not None:
            reader.close()
    if jobs:
        with contextlib.closing(
            EVIDENCE.read_lines(
                jobs,
                archive.ZSTD,
                stop,
                extractor=native_extractor(archive.ZSTD),
            )
        ) as lines_read:
            for job, line, data in lines_read:
                for number in waiting.pop((job, line), ()):
                    cut, trouble = block_excerpt(hits[number], data, words, safe, width)
                    if cut is None:
                        why[number] = trouble
                    else:
                        found[number].update(cut)
    late = time.monotonic() >= stop
    kept: collections.Counter = collections.Counter()
    for number, hit in enumerate(hits):
        out = found[number]
        if out["snippet_source"] is None:
            out["snippet"] = EVIDENCE.excerpt(
                safe(hit.get("preview") or ""), words, width
            )[0]
            out["snippet_source"] = "preview"
            kept[why.get(number) or ("slow" if late else "unreadable")] += 1
    return found, {
        "elapsed_ms": int((time.monotonic() - started) * 1000),
        "from_block": len(hits) - sum(kept.values()),
        "from_preview": dict(sorted(kept.items())),
    }


def search(index: Index, args, archive, store: str) -> int:
    no_effect = args._no_effect
    deadline = time.monotonic() + args.timeout / 1000.0 if args.timeout else None
    index.timed_out = False
    index.card_fallback = False
    index.query_deadline = deadline
    index.query_wait()
    index.db.execute("BEGIN")
    index.db.set_progress_handler(
        lambda: int(deadline is not None and time.monotonic() >= deadline), 1000
    )
    prefix = None
    rows = None
    cards = blocks = False
    try:
        echo = OwnEcho(archive, store, deadline, index=index)
        try:
            page = search_snapshot(index, args, deadline, echo)
        finally:
            echo.close()
        # A partial page can survive a query timeout; the keyed lookups below belong
        # to opening its results, not to ranking candidates.
        index.db.set_progress_handler(None, 0)
        if args.first_context is not None and page.hits:
            prefix = index.db.execute(
                "SELECT store_off,guard FROM streams WHERE file=?",
                (page.hits[0]["file"],),
            ).fetchone()
        if page.pending:
            cards, blocks = evidence_wanted(args)
            if cards or blocks:
                rows = evidence_rows(index, page.pending, cards, blocks)
    finally:
        index.db.set_progress_handler(None, 0)
        index.db.execute("ROLLBACK")
    # Don't hold the index snapshot while decompressing the archive or writing stdout.
    if page.pending is not None:
        found, cost = (
            hit_evidence(
                archive, store, args, page.pending, rows, cards, blocks, deadline
            )
            if rows is not None
            else (None, None)
        )
        mark = (
            highlighter(page.expl) if args.highlight and not args.aggregate else None
        )
        page.result["hits"] = [
            shape_hit(hit, args, page.expl, mark, found[number] if found else None)
            for number, hit in enumerate(page.pending)
        ]
        if cost is not None and "_meta" in page.result:
            page.result["_meta"]["evidence"] = cost
    if echo.counts and "_meta" in page.result:
        page.result["_meta"]["own_session"] = dict(sorted(echo.counts.items()))
    code = 0
    if args.first_context is not None:
        passage = None
        if page.hits:
            passage = first_passage(
                archive, store, page.hits[0], args.first_context, prefix, index_folder=index.folder
            )
            if passage is None:
                page.result["first_passage_error"] = "first matched block unavailable"
                code = 1
        page.result["first_passage"] = passage
    if no_effect:
        # In the result as well as on stderr: a caller that discards stderr still reads the result.
        page.result["no_effect"] = no_effect
        log(
            "no effect here (one lexical search; the index is kept current by its own timer): "
            + ", ".join(no_effect)
        )
    print_search_page(page, args)
    return code


def search_snapshot(
    index: Index, args, deadline: float | None, echo: OwnEcho | None = None
) -> SearchPage:
    started = time.monotonic()
    flt = Filter(args)
    flt.echo = echo
    payload = {}
    if args.cursor:
        try:
            payload = json.loads(
                base64.urlsafe_b64decode(args.cursor + "=" * (-len(args.cursor) % 4))
            )
        except ValueError:
            raise SystemExit(
                "session-search: --cursor is not a cursor a search printed"
            )
    offset = args.offset if args.offset else int(payload.get("offset", 0))
    limit = args.limit if args.limit is not None else int(payload.get("limit", 10))
    args._card_query = args.query
    if payload.get("or_retry_of") and args.query in (
        payload.get("or_retry_of"),
        payload.get("query"),
    ):
        args._card_query = payload["or_retry_of"]
    args._order = payload.get("order", "baseline" if args.cursor else "auto")
    if args._order not in ("auto", "baseline", "card"):
        raise SystemExit("session-search: invalid cursor order")
    chained_card = args._order == "card"
    # A cursor keeps the session order of its first page. One printed before sessions had a
    # choice of order names none: its pages are in baseline order.
    prior = payload.get("session_order", "baseline") if args.cursor else None
    if prior not in (None, "baseline", "best-file"):
        raise SystemExit("session-search: invalid cursor session order")
    if args.group_by != "session":
        if args.session_order or prior == "best-file":
            raise SystemExit(SESSION_ORDER_WITH_FILES)
    elif prior and args.session_order and args.session_order != prior:
        raise SystemExit(
            f"session-search: this cursor's pages are in {prior} session order; "
            "restart at the first page for another"
        )
    args._session_order = prior or args.session_order or "best-file"
    args._session_used = None
    # Older public cursors lack a revision; retain their existing behavior.
    if chained_card and "card_revision" in payload:
        args._card_revision = payload["card_revision"]
    retry_of = None
    if (
        payload.get("or_retry_of")
        and args.query in (payload.get("or_retry_of"), payload.get("query"))
        and payload.get("query")
        and not args.aggregate
    ):
        retry_of, args.query = (
            payload["or_retry_of"],
            payload["query"],
        )  # a later page of a search that was retried
    expl = (
        explanation(index, args.query)
        if (args.explain or args.highlight or args.aggregate)
        else {}
    )
    meta = {}
    if args.aggregate:
        fields = [f.strip() for f in args.aggregate.split(",") if f.strip()]
        unknown = [
            f for f in fields if f not in ("agent", "workspace", "date", "match_type")
        ]
        if unknown or not fields:
            raise SystemExit(
                "session-search: --aggregate takes agent, workspace, date, match_type (comma-separated)"
            )
        try:
            result = {"query": args.query, **aggregate(index, args, flt, fields, expl)}
        except sqlite3.OperationalError:
            if deadline is None or time.monotonic() < deadline:
                raise
            index.timed_out = True
            result = {
                "query": args.query,
                "total_matches": 0,
                "aggregations": {f: {} for f in fields},
            }
        aggregate_timeout = index.timed_out
        owed = None
        if args.limit is not None:
            owed = (
                ordered_collect(index, args, flt, offset + limit, deadline)[offset:]
                if limit
                else []
            )
            result["hits"] = []  # search() shapes them, once the snapshot is released
        if args.explain:
            result["explanation"] = expl
        if aggregate_timeout or index.timed_out:
            result["timed_out"] = True
            result["error"] = (
                f"timeout after {args.timeout} ms; counts and hits may be incomplete"
            )
        if chained_card and index.card_fallback:
            result["ranking_unavailable"] = True
            result["error"] = (
                "file-card order unavailable; retry the search from its first page"
            )
        return SearchPage(result, [], offset, limit, expl, owed)
    need = offset + limit + 1 if limit else 0
    everything = ordered_collect(index, args, flt, need, deadline)
    if (
        not everything
        and args.or_retry
        and retry_of is None
        # A cursor's later pages stay on the query its first page ran. An --offset with no
        # cursor has no first page to go by, so it finds out the way a first page does.
        and not (args.cursor and offset)
        and not index.timed_out
        and not (chained_card and index.card_fallback)
    ):
        relaxed = or_query(expl or explanation(index, args.query))
        if relaxed:
            retry_of, args.query = args.query, relaxed
            if expl:
                expl = explanation(index, relaxed)
            args._order = payload.get("order", "baseline" if args.cursor else "auto")
            everything = ordered_collect(index, args, flt, need, deadline)
    hits = everything[offset : offset + limit] if limit else everything[offset:]
    more = bool(limit) and len(everything) > offset + limit
    # search() shapes the hits, once the snapshot is released: an excerpt is read from the archive.
    result = {"query": args.query, "count": len(hits), "hits": []}
    if retry_of is not None:
        result["or_retry_of"] = retry_of
    if chained_card and index.card_fallback:
        result["ranking_unavailable"] = True
        result["error"] = (
            "file-card order unavailable; retry the search from its first page"
        )
        more = False
    if more:
        state = {"offset": offset + limit, "limit": limit, "order": args._order}
        if args._session_used:
            state["session_order"] = args._session_used
        if args._order == "card":
            state["card_revision"] = args._card_revision
        if retry_of is not None:
            state.update(query=args.query, or_retry_of=retry_of)
        result["next_cursor"] = (
            base64.urlsafe_b64encode(json.dumps(state).encode()).decode().rstrip("=")
        )
    if index.timed_out:
        result["timed_out"] = True
        result["error"] = (
            f"timeout after {args.timeout} ms; the hits are the ones found before it"
        )
    if args.explain:
        result["explanation"] = expl
    if args.robot_meta or args.request_id:
        meta = {
            "elapsed_ms": int((time.monotonic() - started) * 1000),
            "wildcard_truncated": "wildcard_truncated"
            in (getattr(index, "last_stderr", "") or ""),
            "group_by": args.group_by,
            "ranking_order": None if result.get("ranking_unavailable") else args._order,
        }
        if args.group_by == "session":
            meta["session_order"] = (
                None if result.get("ranking_unavailable") else args._session_used
            )
        if args.request_id:
            meta["request_id"] = args.request_id
        result["_meta"] = meta
    return SearchPage(result, hits, offset, limit, expl, hits)


def print_search_page(page: SearchPage, args) -> None:
    result = page.result
    if args.aggregate:
        print(json.dumps(result, indent=2))
        return
    shaped = result["hits"]
    # --fields names JSON keys, so it prints JSON; the text layout needs keys a field list leaves out.
    fmt = args.robot_format or ("json" if args.json or args.fields else None)
    if fmt == "sessions":
        for name in dict.fromkeys(h["file"] for h in page.hits):
            print(name)
    elif fmt == "jsonl":
        for h in shaped:
            print(json.dumps(h))
    elif fmt == "json":
        print(
            json.dumps(result, indent=2)
            if args.robot_format == "json"
            else json.dumps(result)
        )
    elif fmt == "compact":
        print(json.dumps(result, separators=(",", ":")))
    else:
        if args.explain:
            print(
                "explanation: "
                + json.dumps(result["explanation"]["parsed"]["structure"])
            )
        if "or_retry_of" in result:
            print(
                f"no session holds every word of {json.dumps(result['or_retry_of'])}; showing sessions with any of them"
            )
        if not shaped:
            print("no match")
        for number, hit in enumerate(shaped, 1):
            print(
                f"{number + page.offset}. {hit['agent']} {hit['session']}  {hit['last_active'] or '-'}  {hit['workspace'] or '-'}"
            )
            snippet = hit.get("snippet") or " ".join(hit["preview"].split())[:200]
            # A title the excerpt already shows (the hit is the opening prompt) is not printed a
            # second time.
            if hit.get("title") and hit["title"] not in snippet:
                print(f"   {hit['title']}")
            where = f"   {hit['ref']}"
            if hit.get("kind"):
                where += f"  {hit['kind']}"
                found, asked = hit["words"]
                if asked:
                    where += f", {found} of {asked} words"
            print(where)
            print("   " + snippet)
        if "next_cursor" in result:
            # An --offset page has no cursor to say which order its first page was in.
            order = (
                " --session-order baseline"
                if getattr(args, "_session_used", None) == "baseline"
                else ""
            )
            print(f"more: --offset {page.offset + page.limit}{order}")
        if "error" in result:
            print(result["error"])
        if "first_passage_error" in result:
            print(result["first_passage_error"])
        if result.get("first_passage"):
            print("First matched passage:")
            print(result["first_passage"]["text"], end="")


def shape_hit(
    hit: dict, args, expl, mark=None, found: dict | None = None
) -> dict:
    """One hit as it is printed. `found` is what hit_evidence gathered for it (EVIDENCE_KEYS, already
    redacted); None when the search prints none of those keys."""
    out = (
        {k: v for k, v in hit.items() if k != "file"} if not args.fields else dict(hit)
    )
    longest = args.max_content_length

    def fit(text: str) -> str:
        if longest and len(text) > longest:
            return text[: max(0, longest - 3)] + "..."
        return text

    text = out.get("preview", "")
    if not getattr(args, "no_redact", False):
        text = redact(text)
    if mark is not None:
        text = mark(text)
    if longest and len(text) > longest:
        out["preview_truncated"] = True
    out["preview"] = fit(text)
    if found is not None:
        out.update(found)
        if out["snippet"] is not None:
            out["snippet"] = fit(mark(out["snippet"]) if mark else out["snippet"])
        for key in ("title", "ending"):
            if out.get(key) is not None:
                out[key] = fit(out[key])
    if args.fields:
        wanted = [
            name.strip()
            for name in FIELD_SETS.get(args.fields, args.fields).split(",")
            if name.strip()
        ]
        # A name this tool cannot answer comes back null: a caller reading the key learns that,
        # where a dropped key reads the same as a hit with nothing to show. So does the title of
        # a conversation whose opening names no subject.
        return {w: out.get(FIELD_ALIASES.get(w, w)) for w in wanted}
    return out


def dry_run(backend: str, args) -> int:
    # hov-search reads its own options, so a query that opens with a minus has to follow `--`.
    query = [args.query] if backend.endswith(".py") else ["--", args.query]
    done = subprocess.run(
        backend_argv(backend, "explain", *query),
        stdout=subprocess.PIPE,
        check=True,
    )
    expl = json.loads(done.stdout)
    print(
        json.dumps(
            {
                "dry_run": True,
                "valid": bool(expl["parsed"]["structure"]),
                "query": args.query,
                "explanation": expl,
                "estimated_cost": expl["estimated_cost"],
                "warnings": expl["warnings"],
                "request_id": args.request_id,
            },
            indent=2,
        )
    )
    return 0


SHOW_MAX_CHARS = 4000


def first_passage(
    archive, store, hit, context, prefix, *, index_folder: str | None = None
) -> dict | None:
    """Only publish the buffered passage if its indexed source and matched block survived."""
    if prefix is None:
        log("the first match is no longer in the index")
        return None
    with io.StringIO() as buf:
        try:
            code = show(
                archive,
                store,
                hit["ref"],
                context=context,
                out=buf,
                required_block=hit["block"],
                prefix=prefix,
                index_folder=index_folder,
            )
        except (archive.StoreError, OSError, sqlite3.Error) as error:
            log(f"cannot open the first matched passage: {error}")
            return None
        if code:
            return None
        return {"ref": hit["ref"], "block": hit["block"], "text": buf.getvalue()}


def _show_seek_checkpoint(
    index_folder: str | None, file: str, line: int, path: str, store_bytes: int
) -> tuple[int, int, int]:
    """(store_off, first_line, skip_partial) from driver.sqlite3 if valid for this store file, else (0, 1, 0)."""
    if not index_folder or line <= 1:
        return (0, 1, 0)
    state = os.path.join(index_folder, "driver.sqlite3")
    if not os.path.exists(state):
        return (0, 1, 0)
    try:
        db = sqlite3.connect(
            "file:" + urllib.parse.quote(os.path.abspath(state)) + "?mode=ro",
            uri=True,
            isolation_level=None,
        )
    except sqlite3.Error:
        return (0, 1, 0)
    try:
        srow = db.execute(
            "SELECT store_off, guard FROM streams WHERE file=?", (file,)
        ).fetchone()
        if srow is None or store_bytes < srow[0] or guard_of(path, srow[0]) != srow[1]:
            return (0, 1, 0)
        cp = db.execute(
            "SELECT store_off, first_line, skip_partial FROM frame_offsets "
            "WHERE file=? AND first_line <= ? ORDER BY first_line DESC LIMIT 1",
            (file, line),
        ).fetchone()
        if cp is None or cp[0] <= 0 or cp[0] >= store_bytes or cp[1] > line:
            return (0, 1, 0)
        return (int(cp[0]), int(cp[1]), int(cp[2]))
    except (sqlite3.Error, OSError):
        return (0, 1, 0)
    finally:
        db.close()


def show(
    archive,
    store: str,
    ref: str,
    *,
    context: int,
    max_chars: int = SHOW_MAX_CHARS,
    no_redact: bool = False,
    out=None,
    required_block: int | None = None,
    prefix: tuple[int, bytes] | None = None,
    index_folder: str | None = None,
) -> int:
    file, _, line_text = ref.rpartition(":")
    if not file or not line_text.isdigit():
        raise SystemExit("session-search: show wants a hit's ref, <agent>/<key>:<line>")
    target = int(line_text)
    agent, _, rest = file.partition("/")
    key, version = rest, 1
    found = re.search(r"@v(\d+)$", rest)
    if found:
        key, version = rest[: found.start()], int(found.group(1))
    if base_agent(agent) not in PARSERS:
        raise SystemExit(f"session-search: no transcript reader for {agent!r}")
    reader = archive.Archive(store, [], readonly=True)
    try:
        stream = next(
            (
                item
                for number, item, _path in reader.listed(agent, key)
                if number == version
            ),
            None,
        )
        if stream is None or stream.broken:
            log(f"the archive holds no {file}")
            return 1
        path = reader.stream_path(stream)
        if prefix is not None:
            offset, guard = prefix
            if stream.store_bytes < offset or guard_of(path, offset) != guard:
                log("the archive no longer matches the indexed source")
                return 1
        low, high = max(1, target - context), target + context
        ts_lookback = max(1, low - 5)
        cp_store_off, cp_first_line, cp_skip_partial = _show_seek_checkpoint(
            index_folder, file, ts_lookback, path, stream.store_bytes
        )
        saw_target = required_block is None
        number = cp_first_line - 1
        last_ts = 0
        carry = b""
        skip_partial = bool(cp_skip_partial)
        chunks = (
            decode_from(archive, path, cp_store_off, stream.store_bytes)
            if cp_store_off
            else reader.read(stream)
        )
        for chunk in chunks:
            if skip_partial:
                nl = chunk.find(b"\n")
                if nl < 0:
                    continue
                chunk = chunk[nl + 1 :]
                skip_partial = False
            lines = (carry + chunk).split(b"\n")
            carry = lines.pop()
            for line in lines:
                number += 1
                if number > high:
                    return 0 if saw_target else 1
                if number < ts_lookback:
                    continue
                base = base_agent(agent)
                block = 0
                for record in line_records(base, line):
                    last_ts = parse_ts(record.get("timestamp") or record.get("created_at")) or last_ts
                    if number < low:
                        continue
                    for role, kind, text in PARSERS[base](record):
                        if not no_redact:
                            text = redact(text)
                        if number == target and block == required_block:
                            saw_target = True
                        mark = ">" if number == target else " "
                        print(
                            f"{mark} {number}:{block} {kind} {role} {iso(last_ts) or '-'}",
                            file=out,
                        )
                        print(
                            text if len(text) <= max_chars else text[:max_chars] + " [...]",
                            file=out,
                        )
                        print(file=out)
                        block += 1
    finally:
        reader.close()
    return 0 if saw_target else 1


def list_sessions(index: Index, args) -> int:
    """List indexed sessions from `streams` + `file_cards` (most recently active first)."""
    since, until = time_bounds(args)
    agents = set(args.agent or ())
    workspaces = list(args.workspace or ())
    safe = (lambda text: text) if args.no_redact else redact
    index.db.execute("BEGIN")
    try:
        rows = index.db.execute(
            "SELECT session, agent, cwd, first_ts, last_ts, docs, file FROM streams "
            "ORDER BY last_ts DESC, file ASC"
        ).fetchall()
        grouped: dict[str, dict] = {}
        for sess, agent, cwd, first_ts, last_ts, docs, file in rows:
            base = base_agent(agent)
            if agents and base not in agents:
                continue
            if workspaces and not any(cwd and w in cwd for w in workspaces):
                continue
            entry = grouped.get(sess)
            if entry is None:
                grouped[sess] = {
                    "session": sess,
                    "agent": base,
                    "workspace": cwd,
                    "first_ts": first_ts,
                    "last_ts": last_ts,
                    "files": 1,
                    "docs": docs,
                    "_files": [file],
                }
            else:
                entry["files"] += 1
                entry["docs"] += docs
                if first_ts and (not entry["first_ts"] or first_ts < entry["first_ts"]):
                    entry["first_ts"] = first_ts
                entry["last_ts"] = max(entry["last_ts"], last_ts)
                if not entry["workspace"] and cwd:
                    entry["workspace"] = cwd
                entry["_files"].append(file)
        filtered = []
        for entry in grouped.values():
            if since and entry["last_ts"] < since:
                continue
            if until and (not entry["first_ts"] or entry["first_ts"] > until):
                continue
            filtered.append(entry)
        filtered.sort(key=lambda e: (-e["last_ts"], e["session"]))
        total = len(filtered)
        offset = max(0, args.offset)
        page = filtered[offset : offset + args.limit] if args.limit else filtered[offset:]
        store = CARDS.Store(index.db)
        out_items = []
        for entry in page:
            title = None
            # Prefer non-helper main transcript for the session title.
            ordered_files = sorted(entry["_files"], key=lambda f: (EVIDENCE.helper_file(f), f))
            for f in ordered_files[:4]:
                try:
                    crow = store.row(f)
                    if crow:
                        acc = CARDS.Accumulator.loads(crow[0])
                        title = EVIDENCE.title_line(
                            safe(EVIDENCE.uncut(acc.first or "", CARD_FIRST)),
                            [safe(EVIDENCE.uncut(t, CARD_USER)) for t in acc.users],
                        )
                        if title:
                            break
                except (CARDS.InvalidCard, sqlite3.DatabaseError, ValueError, KeyError, TypeError):
                    pass
            out_items.append(
                {
                    "session": entry["session"],
                    "agent": entry["agent"],
                    "workspace": entry["workspace"],
                    "first_active": iso(entry["first_ts"]),
                    "last_active": iso(entry["last_ts"]),
                    "files": entry["files"],
                    "docs": entry["docs"],
                    "title": title,
                }
            )
    finally:
        index.db.execute("ROLLBACK")
    if args.json:
        print(json.dumps({"total": total, "sessions": out_items}, ensure_ascii=False))
    else:
        if not out_items:
            print("no sessions")
        for item in out_items:
            ws = item["workspace"] or "-"
            ttl = item["title"] or "-"
            print(
                f"{item['last_active'] or '-':20s}  {item['agent']:11s}  {item['session']}  "
                f"files={item['files']}  docs={item['docs']}  [{ws}]  {ttl}"
            )
    return 0


def status(archive, store: str, index: Index) -> dict:
    reader = archive.Archive(store, [], readonly=True)
    try:
        rows = reader.db.execute(
            "SELECT agent, key, version, content_bytes, broken FROM streams"
        ).fetchall()
    finally:
        reader.close()
    known = {
        row[0]: row[1]
        for row in index.db.execute("SELECT file, content_off FROM streams")
    }
    waiting = behind = eligible = 0
    for agent, key, version, content_bytes, broken in rows:
        if not indexed(agent, key) or broken or not content_bytes:
            continue
        eligible += 1
        done = known.get(file_name(agent, key, version), 0)
        if done != content_bytes:
            waiting += 1
            behind += max(0, content_bytes - done)
    streams, docs, content, unfinished = index.db.execute(
        "SELECT COUNT(*), COALESCE(SUM(docs), 0), COALESCE(SUM(content_off), 0),"
        " COALESCE(SUM(length(carry) > 0), 0) FROM streams"
    ).fetchone()
    last = index.db.execute("SELECT v FROM meta WHERE k='last_run'").fetchone()
    size = 0
    for folder, _dirs, names in os.walk(index.folder):
        for name in names:
            try:
                size += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return {
        "index": index.folder,
        "store": store,
        "streams_indexed": streams,
        "docs": docs,
        "content_bytes_indexed": content,
        "transcripts_in_archive": eligible,
        "streams_waiting": waiting,
        "content_bytes_waiting": behind,
        "streams_ending_in_an_unfinished_line": unfinished,
        "index_bytes_on_disk": size,
        "file_cards": "unavailable"
        if os.path.exists(index.pending_path)
        else CARDS.Store(index.db).status(),
        "half_applied_batch": os.path.exists(index.pending_path),
        "index_needs_rebuild": index.stale(),
        "last_run": json.loads(last[0]) if last else None,
    }


# ---- command line ---------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="session-search.py", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument(
        "--store",
        default=None,
        help="archive folder (default: session-archive.py's own)",
    )
    parser.add_argument(
        "--index",
        default=None,
        help="index folder (default: $SESSION_SEARCH_DIR, else "
        "${XDG_DATA_HOME:-~/.local/share}/session-search-tantivy where hov-search is installed, else "
        "${XDG_DATA_HOME:-~/.local/share}/session-search-fmt3)",
    )
    parser.add_argument("--backend", default=None, help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", required=True)
    index = sub.add_parser("index", help="one run: index what the archive gained")
    index.add_argument(
        "--max-seconds",
        type=int,
        default=int(
            os.environ.get("SESSION_SEARCH_MAX_SECONDS") or DEFAULT_MAX_SECONDS
        ),
        help="take no new stream after this long (0: no limit)",
    )
    index.add_argument(
        "--max-bytes",
        type=int,
        default=int(os.environ.get("SESSION_SEARCH_MAX_BYTES") or DEFAULT_MAX_BYTES),
        help="take no new stream after decoding this much (0: no limit)",
    )
    index.add_argument(
        "--batch-bytes",
        type=int,
        default=int(
            os.environ.get("SESSION_SEARCH_BATCH_BYTES") or DEFAULT_BATCH_BYTES
        ),
        help="doc text handed to the backend in one call",
    )
    index.add_argument(
        "--min-free-bytes",
        type=int,
        default=int(
            os.environ.get("SESSION_SEARCH_MIN_FREE_BYTES") or DEFAULT_MIN_FREE
        ),
        help="index nothing more, and exit 1, once the index's disk has less free space "
        "than this (0 turns the floor off)",
    )
    index.add_argument(
        "--busy-check",
        default=os.environ.get("SESSION_SEARCH_BUSY_CHECK") or "",
        help="a command, split like a shell line, asked before the first index work and every "
        f"{BUSY_EVERY} s: any exit but 0 leaves the rest for a later run",
    )
    index.add_argument("--json", action="store_true")
    find = sub.add_parser("search", help="the best-matching sessions for a query")
    find.add_argument("query")
    find.add_argument(
        "--first-context",
        type=int,
        choices=(0, 1, 2),
        metavar="N",
        help="open the first returned hit with N surrounding lines (0–2; redacted text or JSON)",
    )
    find.add_argument(
        "--limit", type=int, default=None, help="hits to print (default 10; 0: all)"
    )
    find.add_argument(
        "--offset", type=int, default=0, help="skip this many hits (paging)"
    )
    find.add_argument("--cursor", help="the next_cursor of a previous --json search")
    find.add_argument(
        "--group-by",
        choices=("session", "file"),
        default="session",
        help="one hit per session (default; --session-order says in what order) or per archived file "
        "version; file grouping automatically ranks its first 120 eligible matches with transcript cards "
        "when status reports usable, and uses baseline order while cards backfill or are unavailable",
    )
    find.add_argument(
        "--session-order",
        choices=("best-file", "baseline"),
        help="session grouping only. best-file (default): sessions in the order of their best matching "
        "file, taken from the order --group-by file gives, each showing that file's hit. baseline: "
        "the backend's own session order, which a first page also gets while cards backfill or are "
        "unavailable",
    )
    find.add_argument("--json", action="store_true")
    find.add_argument(
        "--agent",
        action="append",
        type=agent_name,
        choices=sorted(PARSERS),
        help="repeatable",
    )
    find.add_argument(
        "--workspace",
        action="append",
        help="only sessions whose working directory contains this text; repeatable",
    )
    find.add_argument(
        "--days", type=int, help="only sessions active in the last N days"
    )
    find.add_argument(
        "--today", action="store_true", help="only sessions active today (UTC)"
    )
    find.add_argument(
        "--yesterday", action="store_true", help="only sessions active yesterday (UTC)"
    )
    find.add_argument(
        "--week", action="store_true", help="only sessions active in the last 7 days"
    )
    find.add_argument(
        "--since",
        help="only sessions active on or after this: YYYY-MM-DD, YYYY-MM-DDTHH:MM:SS (UTC; or end it in ±HH:MM), "
        "now, today, yesterday, or an offset -7d -24h -30m -1w",
    )
    find.add_argument(
        "--until", help="only sessions that began on or before this (same forms)"
    )
    find.add_argument(
        "--aggregate",
        help="bucket counts over every match: agent,workspace,date,match_type",
    )
    find.add_argument(
        "--explain", action="store_true", help="add the parsed query to the output"
    )
    find.add_argument(
        "--dry-run",
        action="store_true",
        help="parse and describe the query; search nothing",
    )
    find.add_argument(
        "--fields",
        help="JSON hit fields, comma-separated, or minimal / summary; `ending` (the opening of the "
        "file's last assistant message) is answered only when named here",
    )
    find.add_argument(
        "--max-content-length",
        type=int,
        help="cut each preview, snippet, title and ending to N characters, '...' at the end",
    )
    find.add_argument(
        "--highlight",
        action="store_true",
        help="mark query terms in each preview and snippet with **",
    )
    find.add_argument(
        "--timeout",
        type=int,
        default=120000,
        help="milliseconds (default 120000, 0: none); at the limit the hits found so far are printed",
    )
    find.add_argument(
        "--sessions-from",
        help="only hits in the files or sessions listed in this file ('-': stdin)",
    )
    find.add_argument(
        "--exclude-session",
        action="append",
        help="leave out this session's hits; repeatable",
    )
    find.add_argument(
        "--keep-own-session",
        action="store_true",
        help="keep the search echoes of the session named by CLAUDE_CODE_SESSION_ID too (its calls that run a "
        "search and their results), which are left out by default; the rest of that session is always kept",
    )
    find.add_argument(
        "--no-or-retry",
        dest="or_retry",
        action="store_false",
        help="when no session holds every word, print nothing rather than search again for any of them "
        "(a query with OR or NOT is never searched again)",
    )
    find.add_argument(
        "--robot-format",
        choices=("json", "jsonl", "compact", "sessions", "toon"),
        metavar="{json,jsonl,compact,sessions}",
    )
    find.add_argument(
        "--robot-meta", action="store_true", help="add _meta with elapsed_ms"
    )
    find.add_argument("--request-id", help="echoed in _meta")
    find.add_argument(
        "--no-redact",
        action="store_true",
        help="print credentials in previews, snippets, titles and endings as they were written",
    )
    carried_flags(find)
    view = sub.add_parser("show", help="print the transcript around a hit")
    view.add_argument("ref", help="a hit's ref: <agent>/<key>:<line>")
    view.add_argument(
        "--context", type=int, default=2, help="transcript lines before and after"
    )
    view.add_argument(
        "--max-chars",
        type=int,
        default=SHOW_MAX_CHARS,
        help="characters printed per block",
    )
    view.add_argument(
        "--no-redact",
        action="store_true",
        help="print credentials as they were written",
    )
    sess = sub.add_parser(
        "sessions", help="list indexed sessions, most recently active first"
    )
    sess.add_argument(
        "--agent", action="append", type=agent_name, choices=sorted(PARSERS), help="repeatable"
    )
    sess.add_argument(
        "--workspace",
        action="append",
        help="only sessions whose working directory contains this text; repeatable",
    )
    sess.add_argument("--days", type=int, help="only sessions active in the last N days")
    sess.add_argument("--today", action="store_true", help="only sessions active today (UTC)")
    sess.add_argument(
        "--yesterday", action="store_true", help="only sessions active yesterday (UTC)"
    )
    sess.add_argument(
        "--week", action="store_true", help="only sessions active in the last 7 days"
    )
    sess.add_argument("--since", help="only sessions active on or after this timestamp")
    sess.add_argument("--until", help="only sessions that began on or before this timestamp")
    sess.add_argument("--limit", type=int, default=20, help="sessions to print (default 20; 0: all)")
    sess.add_argument("--offset", type=int, default=0, help="skip this many sessions")
    sess.add_argument("--json", action="store_true")
    sess.add_argument(
        "--no-redact", action="store_true", help="print titles without credential redaction"
    )
    report = sub.add_parser(
        "status", help="what is indexed, what is waiting, the last run"
    )
    report.add_argument("--json", action="store_true")
    return parser


# What agents type from habit with the older `cass search`, kept out of --help. The names are that
# tool's; nothing here reads its code or its data.
AGENT_ALIASES = {
    "claude_code": "claude",
    "claude-code": "claude",
    "pi_agent": "pi",
    "pi-agent": "pi",
    "omp": "omp",
    "oh-my-pi": "omp",
    "oh_my_pi": "omp",
    "droid": "factory",
    "agy": "antigravity",
    "antigravity-cli": "antigravity",
    "antigravity_cli": "antigravity",
}
# Flags asking for what this tool does not have: the search runs and names them as having no effect.
NO_EFFECT_FLAGS = (
    "--approximate",
    "--daemon",
    "--display",
    "--fast-only",
    "--max-tokens",
    "--model",
    "--quality-only",
    "--refresh",
    "--rerank",
    "--reranker",
    "--two-tier",
)
NO_EFFECT_VALUES = ("--display", "--max-tokens", "--model", "--reranker")


def agent_name(value: str) -> str:
    return AGENT_ALIASES.get(value, value)


def flag_dest(flag: str) -> str:
    return "carried_" + flag.lstrip("-").replace("-", "_")


def carried_flags(find: argparse.ArgumentParser) -> None:
    quiet = argparse.SUPPRESS
    find.add_argument("--robot", dest="json", action="store_true", help=quiet)
    # These two describe what a search here already is: one read-only process.
    find.add_argument("--no-maintenance", action="store_true", help=quiet)
    find.add_argument("--no-daemon", action="store_true", help=quiet)
    find.add_argument("--mode", choices=("lexical", "semantic", "hybrid"), help=quiet)
    find.add_argument("--source", help=quiet)
    find.add_argument("--data-dir", help=quiet)
    for flag in NO_EFFECT_FLAGS:
        names = [flag, "--catch-up"] if flag == "--refresh" else [flag]
        if flag in NO_EFFECT_VALUES:
            find.add_argument(*names, dest=flag_dest(flag), help=quiet)
        else:
            find.add_argument(
                *names, dest=flag_dest(flag), action="store_true", help=quiet
            )


def carried_no_effect(args) -> list:
    """The carried flags that changed nothing in this search. A flag naming another corpus is refused instead:
    answering from this archive would pass for an answer from that one."""
    if args.data_dir is not None:
        raise SystemExit(
            "session-search: --data-dir is another tool's folder; name this one's with --store and --index "
            "before `search`"
        )
    if args.source not in (None, "local", "all"):
        raise SystemExit(
            f"session-search: --source {args.source}: this archive holds the sessions of this machine only "
            "(local)"
        )
    named = [f"--mode {args.mode}"] if args.mode not in (None, "lexical") else []
    if args.robot_format == "toon":
        # The older tool's own encoding: this one answers in compact JSON and says so.
        args.robot_format = "compact"
        named.append("--robot-format toon")
    return named + [
        flag
        for flag in NO_EFFECT_FLAGS
        if getattr(args, flag_dest(flag)) not in (None, False)
    ]


def hyphen_values(argv: list) -> list:
    """`--since -7d` as `--since=-7d`: argparse takes a dash-led word for an option, and the relative offsets lead with one."""
    out: list[str] = []
    for i, word in enumerate(argv):
        if i and argv[i - 1] in ("--since", "--until") and word.startswith("-"):
            out[-1] = f"{argv[i - 1]}={word}"
        else:
            out.append(word)
    return out


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(
        hyphen_values(list(sys.argv[1:] if argv is None else argv))
    )
    archive = load_archive()
    if archive.ZSTD is None:
        log("zstd is not on PATH; install it (apt install zstd, brew install zstd)")
        return 3
    os.umask(0o077)  # the index holds transcript text; it is private to its owner
    store = args.store or archive.default_store()
    backend_spec = args.backend or os.environ.get("SESSION_SEARCH_BACKEND")
    folder = args.index or default_index(backend_spec)
    if backend_spec is None and backend_for_index(folder) == "tantivy" and find_tantivy_bin() is not None:
        backend_spec = "tantivy"
    backend = resolve_backend(backend_spec)
    if args.command == "show":
        return show(
            archive,
            store,
            args.ref,
            context=args.context,
            max_chars=args.max_chars,
            no_redact=args.no_redact,
            index_folder=folder,
        )
    if (
        args.command == "search"
        and args.first_context is not None
        and (
            args.aggregate
            or args.dry_run
            or args.no_redact
            or args.robot_format in ("sessions", "jsonl")
            or (args.fields and not (args.json or args.robot_format))
        )
    ):
        raise SystemExit(
            "session-search: --first-context requires an ordinary redacted text or JSON-object search"
        )
    if args.command == "search":
        args._no_effect = carried_no_effect(args)
    if (
        args.command == "search"
        and args.session_order
        and args.group_by != "session"
    ):
        raise SystemExit(SESSION_ORDER_WITH_FILES)  # before --dry-run, which runs no search
    if args.command == "search" and args.dry_run:
        return dry_run(backend, args)
    if args.command != "index":
        try:
            index = Index(folder, backend, readonly=True)
        except FileNotFoundError:
            log(f"no index at {folder}; run `session-search.py index` first")
            return 1
        try:
            if args.command == "search":
                return search(index, args, archive, store)
            if args.command == "sessions":
                return list_sessions(index, args)
            report = status(archive, store, index)
            if args.json:
                print(json.dumps(report, sort_keys=True))
            else:
                for name, value in report.items():
                    print(f"{name}: {value}")
            return 0
        except BackendError as error:
            if index.stale():
                log(
                    f"the index at {folder} is in a format this version does not read; "
                    "`session-search.py index` builds it again from the archive"
                )
            else:
                log(str(error))
            return 1
        finally:
            index.close()
    os.makedirs(folder, mode=0o700, exist_ok=True)
    lock = os.open(
        os.path.join(folder, "lock"),
        os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("another index run holds the lock; nothing to do")
            return 0
        index = Index(folder, backend)
        indexer = Indexer(
            archive,
            store,
            index,
            args.max_seconds,
            args.max_bytes,
            args.batch_bytes,
            args.min_free_bytes,
            shlex.split(args.busy_check),
        )
        try:
            summary = indexer.run()
        except BackendError as error:
            log(
                f"{error}; the next run takes the half-applied batch out and indexes it again"
            )
            return 1
        finally:
            indexer.close()
            index.close()
    finally:
        os.close(lock)
    if args.json:
        print(json.dumps(summary, sort_keys=True))
    else:
        print(
            "session-search: "
            + " ".join(f"{name}={value}" for name, value in summary.items())
        )
    return (
        1
        if summary["store_errors"]
        or summary["card_errors"]
        or summary["low_disk"]
        or summary["shrank"]
        else 0
    )


if __name__ == "__main__":
    sys.exit(main())
