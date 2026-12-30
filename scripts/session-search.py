#!/usr/bin/env python3
"""session-search.py: keep hov-search's index up to date with the session archive.

  index    read what each archived transcript gained since the last run, cut it
           into one doc per message block, and hand the docs to hov-search

Searching is hov-search's job (tools/hov-search); this script only feeds it.
The archive (session-archive.py) is the only source. Nothing here reads an
agent's own transcript folders, so a session stays searchable after the agent
deletes it, and the index can be thrown away and rebuilt from the archive.

What gets indexed: every `.jsonl` stream of Claude Code, Codex, pi and factory
except `journal.jsonl`. Tool-result files, `*.meta.json` and workflow state are
archived but not indexed. Each version of a rewritten file is its own stream.
A root the archive follows by hand under a label like `pi-runtime` is read as
that agent's (`--agent pi` finds it).
A doc is one text, thinking, tool-call or tool-result block; its id is
`<agent>/<key>:<line>:<block>`, where line is the 1-based line of the
transcript. Only whole lines are indexed: a last line with no newline yet waits
for the run after its newline arrives.

Secrets. The index and the archive keep the raw text, so a search for a leaked
token still finds where it leaked; hov-search masks what it prints. `redact()`
here is the same table for the Python tools that quote transcripts (recall and
session-handoff). Its rules are papercut's own (bin/papercut.py REDACTIONS) plus
the few cases a tool call's JSON-escaped input adds.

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

The backend is hov-search itself, through four commands: `build
<docs.jsonl> <dir>`, `update <docs.jsonl> <dir>`, `remove <dir> <files.txt>` and
`check <dir>`. Without it there is nothing to index into, and a run says how
to install it.

When the backend's format changes. `check` exits 4 on an index written in a
format the backend no longer reads. An index run asks first, and on that answer
forgets its cursors, empties the backend's folder and indexes the archive
again, newest capture first, within the same budgets as any run. Until that has
finished, a search finds only what has been indexed again.

When the host is busy. `index --busy-check CMD` (or SESSION_SEARCH_BUSY_CHECK)
names a command that says whether a run may read now: exit 0 lets it go on. Any
other exit, a command that cannot start, or one still running after 20 seconds
counts as busy, and the run takes no new stream; what waits is taken by a later
run (`deferred` and `busy=1` in its summary, exit 0). The command runs before the
first work that waits (a stream or the one-time session index build), then
every 30 seconds while work waits. With no command a run never waits on one.

Index: $SESSION_SEARCH_DIR, else ${XDG_DATA_HOME:-~/.local/share}/session-search-tantivy, the one
hov-search reads.
Store: --store, else session-archive.py's own default.
Environment: SESSION_SEARCH_MAX_SECONDS, SESSION_SEARCH_MAX_BYTES,
SESSION_SEARCH_BATCH_BYTES, SESSION_SEARCH_MIN_FREE_BYTES, SESSION_SEARCH_BUSY_CHECK,
SESSION_SEARCH_BACKEND (another hov-search binary).
Exit: 0 ok, also when another index run holds the lock · 1 a stream could not
be read, hov-search failed or is not installed, or the disk is below the
free-space floor with index work waiting · 2 usage · 3 zstd is missing.
"""

from __future__ import annotations

import argparse
import calendar
import collections
import contextlib
import fcntl
import functools
import hashlib
import importlib.util
import json
import logging
import math
import os
import re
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
from dataclasses import dataclass
from typing import BinaryIO, Literal

HERE = os.path.dirname(os.path.realpath(__file__))
ARCHIVE_SCRIPT = os.path.join(HERE, "session-archive.py")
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

LINE_CAP = 8 << 20  # bytes; a longer transcript line is not parsed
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
    if len(line) > LINE_CAP:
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

    def __init__(self, folder: str, backend: str):
        self.folder = folder
        self.backend_dir = os.path.join(folder, "backend")
        self.backend_path = backend
        self.pending_path = os.path.join(folder, "pending.json")
        self.batch_path = os.path.join(folder, "batch.jsonl")
        self.remove_path = os.path.join(folder, "remove.txt")
        state = os.path.join(folder, "driver.sqlite3")
        os.makedirs(self.backend_dir, mode=0o700, exist_ok=True)
        self.db = sqlite3.connect(state, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)
        # Only additive tables here: per-key readiness waits for run admission.
        CARDS.Store(self.db).create(bootstrap=False)

    def close(self) -> None:
        self.db.close()


    def cursor(self, file: str) -> Cursor | None:
        row = self.db.execute(
            f"SELECT {self._COLUMNS} FROM streams WHERE file=?", (file,)
        ).fetchone()
        return Cursor(*row) if row else None


    def echo_indexed(self, file: str, store_off: int, content_off: int) -> bool:
        try:
            row = self.db.execute(
                "SELECT 1 FROM echo_streams WHERE file=? AND store_off=? AND content_off=? LIMIT 1",
                (file, store_off, content_off),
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

    def run_backend(self, *args: str) -> str:
        done = subprocess.run(
            backend_argv(self.backend_path, *args), capture_output=True, check=False
        )
        if done.returncode != 0:
            detail = done.stderr.decode("utf-8", "replace").strip()[-400:]
            raise BackendError(f"backend {args[0]} exited {done.returncode}: {detail}")
        return done.stdout.decode("utf-8", "replace")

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


# ---- command line ---------------------------------------------------------------


def default_index() -> str:
    explicit = os.environ.get("SESSION_SEARCH_DIR")
    if explicit:
        return explicit
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    return os.path.join(base, TANTIVY_FOLDER)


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
        "${XDG_DATA_HOME:-~/.local/share}/session-search-tantivy, the one hov-search reads)",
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
    return parser


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    archive = load_archive()
    if archive.ZSTD is None:
        log("zstd is not on PATH; install it (apt install zstd, brew install zstd)")
        return 3
    os.umask(0o077)  # the index holds transcript text; it is private to its owner
    store = args.store or archive.default_store()
    backend = args.backend or os.environ.get("SESSION_SEARCH_BACKEND") or "tantivy"
    if backend in ("tantivy", "python"):  # names older setups pass; anything else is a path
        backend = find_tantivy_bin()
        if backend is None:
            log(
                "hov-search, which writes and searches the index, is not installed; build it with "
                f"`bash {os.path.join(HERE, 'install-hov-search.sh')}`"
            )
            return 1
    folder = args.index or default_index()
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
