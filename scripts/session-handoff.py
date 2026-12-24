#!/usr/bin/env python3
"""session-handoff.py: live-tail cross-harness handoff packs for Claude Code, Codex, and Antigravity.

Reads live on-disk session transcripts directly (zero archive/index lag, zero LLM calls,
zero extra daemons) with optional fallback to session-archive for pruned transcripts,
and renders a deterministic, goal-anchored, secret-redacted Markdown pickup pack.

  list    show recent sessions for the current worktree (or sibling worktrees of the same repo)
  pack    render a budgeted Markdown handoff pack for one session (default: most recent match)
"""
from __future__ import annotations

import argparse
import calendar
import dataclasses
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SEARCH_SCRIPT = HERE / "session-search.py"
ARCHIVE_SCRIPT = HERE / "session-archive.py"

DEFAULT_MAX_CHARS = 48_000
DEFAULT_HOURS = 48.0
DEFAULT_LIST_LIMIT = 10
GOAL_ANCHOR_MAX_CHARS = 2_000
CHECKPOINT_MAX_CHARS = 6_000
TOOL_INPUT_MAX_CHARS = 200
TOOL_OK_TAIL_CHARS = 240
TOOL_ERR_TAIL_CHARS = 1_200
MAX_COMMANDS_LEDGER = 16
MAX_FILES_LEDGER = 40
SCAN_HEAD_LINES = 80
SCAN_TAIL_BYTES = 32_768

AGENT_ALIASES = {
    "claude": "claude",
    "claude-code": "claude",
    "claude_code": "claude",
    "codex": "codex",
    "antigravity": "antigravity",
    "agy": "antigravity",
    "neon": "antigravity",
    "antigravity-cli": "antigravity",
    "antigravity_cli": "antigravity",
    "omp": "omp",
    "oh-my-pi": "omp",
    "oh_my_pi": "omp",
}

UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)
AGY_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
AGY_META_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>.*?"
    r"</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE)>",
    re.DOTALL,
)
SYSTEM_REMINDER_RE = re.compile(
    r"<system-reminder>.*?(?:</system-reminder>|\Z)", re.DOTALL
)
WRAPPER_TAG_RE = re.compile(
    r"^\s*<(?:system-reminder|local-command-caveat|command-name|command-message|"
    r"command-args|local-command-stdout|local-command-stderr|bash-input|"
    r"bash-stdout|bash-stderr|user-memory-input|environment_context|"
    r"permissions instructions|collaboration_mode|skills_instructions|hov-mail)\b"
)
INTERRUPT_RE = re.compile(r"^\[Request interrupted by user[^\]]*\]$")
WORKFLOW_SKILL_HEAD = "# Workflow authoring reference"
CLAUDE_COMPACT_PREFIX = "This session is being continued from a previous conversation"
CODEX_SCAFFOLD_PREFIXES = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<permissions instructions>",
    "<INSTRUCTIONS>",
)

READ_TOOLS = {
    "Read",
    "read",
    "read_file",
    "Glob",
    "glob",
    "Grep",
    "grep",
    "find",
    "LS",
    "ls",
    "ToolSearch",
    "find_by_name",
    "grep_search",
    "list_dir",
    "view_file",
    "view_file_outline",
    "view_code_item",
}
WRITE_TOOLS = {
    "Edit",
    "edit",
    "Write",
    "write",
    "MultiEdit",
    "NotebookEdit",
    "edit_file",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
    "apply_patch",
}
SHELL_TOOLS = {
    "Bash",
    "bash",
    "run_command",
    "shell_command",
    "local_shell_call",
    "exec_command",
}
ERROR_SIGNAL_RE = re.compile(
    r"(?i)(?:rate[\s_-]*limit|usage[\s_-]*limit|quota|429|529|overloaded|"
    r"api error|request failed|timed out|timeout|exited with code [1-9]|"
    r"exit status [1-9]|traceback \(most recent|panic:|fatal:|error:)"
)

# Standalone secret redaction fallback if session-search.py / papercut cannot load.
_KB = "PRIV" + "ATE KEY-----"
# Where a token can start: a word boundary, or straight after an encoded separator (a
# literal \n, \u000a, %0A, a colour code), whose last character hides the boundary.
_START = (
    r"(?:\b|(?<=\\[bfnrtv0])|(?<=\\u[0-9a-fA-F]{4})|(?<=\\x[0-9a-fA-F]{2})|(?<=%[0-7][0-9a-fA-F])"
    r"|(?<=\[m)|(?<=\[[0-9;]m)|(?<=[0-9;][0-9]m))"
)
_FALLBACK_REDACTIONS = [
    (
        re.compile(r"(-----BEGIN [A-Z ]*" + _KB + r")[\s\S]*?(?:-----END [A-Z ]*" + _KB + r"|\Z)"),
        r"\1<redacted>",
    ),
    (
        re.compile(
            _START + r"((?:sk-|gh[pousr]_|github_pat_|xox[abprs]-|AKIA|ASIA|glpat-|"
            r"[spr]k_(?:live|test)_|AIza|btr-)[A-Za-z0-9._-]{6,})\b"
        ),
        "<redacted>",
    ),
    (
        re.compile(r"(://[^\s:@/]+:)[^\s@/]+(@)"),
        r"\1<redacted>\2",
    ),
    (
        re.compile(r"((?i:bearer)\s+)[A-Za-z0-9._~+/=-]{12,}"),
        r"\1<redacted>",
    ),
    (
        re.compile(
            r"((?:[\w-]{0,48})(?:password|passwd|pwd|secret|token|api[_-]?key|"
            r"access[_-]?key|private[_-]?key)[\"']?\s*[:=]\s*[\"']?)[^\s\"'\\,;&)]{6,}",
            re.IGNORECASE,
        ),
        r"\1<redacted>",
    ),
    (
        re.compile(_START + r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
        "<redacted>",
    ),
]
_search_redact_fn = None


def load_redactor():
    """Reuse session-search.py's redact() when available; fall back to local rules."""
    global _search_redact_fn
    if _search_redact_fn is not None:
        return _search_redact_fn
    if SEARCH_SCRIPT.is_file():
        try:
            spec = importlib.util.spec_from_file_location(
                "session_search_for_handoff", str(SEARCH_SCRIPT)
            )
            if spec is not None and spec.loader is not None:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if callable(getattr(mod, "redact", None)) and mod.redaction_rules() is not None:
                    _search_redact_fn = mod.redact
                    return _search_redact_fn
        except (OSError, ImportError, AttributeError, RuntimeError):
            # Fall back to the local regex redactor below if session-search cannot load.
            _search_redact_fn = None

    def _fallback(text: str) -> str:
        if not text:
            return text
        out = text
        for pat, repl in _FALLBACK_REDACTIONS:
            out = pat.sub(repl, out)
        return out

    _search_redact_fn = _fallback
    return _search_redact_fn


def redact_text(text: str, *, raw: bool = False) -> str:
    if raw or not text:
        return text
    return load_redactor()(text)


def normalize_agent(value: str | None) -> str | None:
    if not value:
        return None
    key = value.strip().lower()
    if key not in AGENT_ALIASES:
        valid = ", ".join(sorted({"claude", "codex", "antigravity", "agy"}))
        raise SystemExit(f"session-handoff: unknown agent {value!r} (expected one of: {valid})")
    return AGENT_ALIASES[key]


def parse_ts(value: Any) -> int:
    if isinstance(value, (int, float)):
        v = int(value)
        return v // 1000 if v > 10_000_000_000 else v
    if not isinstance(value, str) or len(value) < 19:
        return 0
    try:
        return calendar.timegm(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        return 0


def format_age(ts: int, now: float | None = None) -> str:
    if not ts:
        return "unknown"
    delta = max(0, int((now if now is not None else time.time()) - ts))
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        h, m = divmod(delta // 60, 60)
        return f"{h}h{m:02d}m ago" if m else f"{h}h ago"
    d, h = divmod(delta // 3600, 24)
    return f"{d}d{h}h ago" if h else f"{d}d ago"


def format_iso(ts: int) -> str:
    if not ts:
        return "unknown"
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    suffix = f"... (truncated, {len(text)} chars total)"
    keep = max(0, max_chars - len(suffix))
    return text[:keep].rstrip() + suffix


def tail_excerpt(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) <= max_chars:
        return text
    prefix = f"... ({len(text)} chars total, tail) ...\n"
    keep = max(0, max_chars - len(prefix))
    return prefix + text[-keep:].lstrip()


def clean_human_text(text: str) -> str:
    text = SYSTEM_REMINDER_RE.sub("", text)
    text = AGY_META_RE.sub("", text)
    m = AGY_USER_REQ_RE.search(text)
    if m and m.group(1).strip():
        text = m.group(1)
    stripped = text.strip()
    if any(stripped.startswith(p) for p in CODEX_SCAFFOLD_PREFIXES):
        return ""
    lines = []
    for chunk in re.split(r"\n{2,}", stripped):
        c = chunk.strip()
        if not c:
            continue
        if WRAPPER_TAG_RE.match(c) or INTERRUPT_RE.match(c):
            continue
        if c.startswith(WORKFLOW_SKILL_HEAD):
            continue
        if any(c.startswith(p) for p in CODEX_SCAFFOLD_PREFIXES):
            continue
        lines.append(c)
    return "\n\n".join(lines).strip()


def first_title_line(text: str, width: int = 110) -> str:
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if line.startswith("#"):
            line = line.lstrip("#").strip()
        if line:
            return truncate(line, width)
    return "(untitled)"


def canon_path(path: str | None) -> str:
    if not path:
        return ""
    try:
        return os.path.realpath(os.path.expanduser(path))
    except OSError:
        return os.path.abspath(os.path.expanduser(path))


def file_uri_to_path(uri: str) -> str:
    if uri.startswith("file://"):
        parsed = urllib.parse.urlparse(uri)
        return urllib.parse.unquote(parsed.path)
    return uri


def path_is_within(child: str, parent: str) -> bool:
    if not child or not parent:
        return False
    c = canon_path(child)
    p = canon_path(parent)
    if c == p:
        return True
    return c.startswith(p.rstrip("/") + "/")


def run_git(cwd: str, args: list[str], timeout: float = 3.0) -> str | None:
    try:
        res = subprocess.run(
            ["git", "-C", cwd, *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    return res.stdout.strip()


def _is_within_canon(child_canon: str, parent_canon: str) -> bool:
    if not child_canon or not parent_canon:
        return False
    if child_canon == parent_canon:
        return True
    prefix = parent_canon if parent_canon.endswith("/") else parent_canon + "/"
    return child_canon.startswith(prefix)


@dataclasses.dataclass
class RepoContext:
    cwd: str
    worktree_root: str
    common_dir: str
    branch: str
    head: str
    worktrees: dict[str, str]  # canonical worktree path -> branch (or "(detached)")
    _canon_cwd: str = dataclasses.field(default="", init=False, repr=False, compare=False)
    _canon_wt: str = dataclasses.field(default="", init=False, repr=False, compare=False)
    _sorted_worktrees: tuple[tuple[str, str], ...] = dataclasses.field(
        default=(), init=False, repr=False, compare=False
    )
    _cwd_cache: dict[str, tuple[str, str]] = dataclasses.field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        self._canon_cwd = canon_path(self.cwd) if self.cwd else ""
        self._canon_wt = canon_path(self.worktree_root) if self.worktree_root else ""
        # Match longest worktree prefix first so nested .claude/worktrees/<slug> doesn't match main checkout.
        self._sorted_worktrees = tuple(
            sorted(
                ((canon_path(wt_path), br) for wt_path, br in self.worktrees.items()),
                key=lambda item: len(item[0]),
                reverse=True,
            )
        )

    def classify_cwd(self, session_cwd: str | None) -> tuple[str, str]:
        """Return (match_scope, label_branch)."""
        if not session_cwd:
            return "other", ""
        cached = self._cwd_cache.get(session_cwd)
        if cached is not None:
            return cached
        sc = canon_path(session_cwd)
        if self._canon_wt and _is_within_canon(sc, self._canon_wt):
            res = ("exact-worktree", self.branch)
        elif not self._canon_wt and _is_within_canon(sc, self._canon_cwd):
            res = ("exact-worktree", "")
        else:
            res = ("other", "")
            for wt_path, br in self._sorted_worktrees:
                if _is_within_canon(sc, wt_path):
                    if wt_path == self._canon_wt:
                        res = ("exact-worktree", br)
                    else:
                        res = ("sibling-worktree", br)
                    break
        self._cwd_cache[session_cwd] = res
        return res


def inspect_repo(cwd: str) -> RepoContext:
    resolved = canon_path(cwd)
    if not os.path.isdir(resolved):
        return RepoContext(resolved, "", "", "", "", {})
    top = run_git(resolved, ["rev-parse", "--show-toplevel"]) or ""
    common = run_git(resolved, ["rev-parse", "--git-common-dir"]) or ""
    if top:
        top = canon_path(top)
    if common:
        common = canon_path(os.path.join(resolved, common))
    branch = run_git(resolved, ["rev-parse", "--abbrev-ref", "HEAD"]) or ""
    head = run_git(resolved, ["rev-parse", "--short", "HEAD"]) or ""
    worktrees: dict[str, str] = {}
    if top:
        raw = run_git(resolved, ["worktree", "list", "--porcelain"]) or ""
        cur_wt = ""
        cur_br = ""
        for line in raw.splitlines() + [""]:
            if not line.strip():
                if cur_wt:
                    worktrees[canon_path(cur_wt)] = cur_br or "(detached)"
                cur_wt = ""
                cur_br = ""
            elif line.startswith("worktree "):
                cur_wt = line[len("worktree ") :].strip()
            elif line.startswith("branch refs/heads/"):
                cur_br = line[len("branch refs/heads/") :].strip()
            elif line.startswith("branch "):
                cur_br = line[len("branch ") :].strip()
        if top not in worktrees:
            worktrees[top] = branch or "(detached)"
    return RepoContext(resolved, top, common, branch, head, worktrees)


@dataclasses.dataclass
class SessionCandidate:
    agent: str
    session_id: str
    path: str
    mtime: float
    size: int
    cwd: str = ""
    branch: str = ""
    title: str = ""
    source: str = "live"  # "live" | "archive"
    archive_agent: str = ""
    archive_key: str = ""
    archive_version: int = 1
    match_scope: str = "other"  # "exact-worktree" | "sibling-worktree" | "other"
    worktree_branch: str = ""
    parent_id: str = ""


@dataclasses.dataclass
class CommandRecord:
    tool: str
    command: str
    output: str
    is_error: bool


@dataclasses.dataclass
class Turn:
    role: str  # "user" | "assistant"
    text: str
    ts: int = 0
    tool_notes: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class ParsedSession:
    agent: str
    session_id: str
    path: str
    source: str
    cwd: str = ""
    branch: str = ""
    title: str = ""
    model: str = ""
    first_ts: int = 0
    last_ts: int = 0
    pr_links: list[str] = dataclasses.field(default_factory=list)
    goal: str = ""
    checkpoint: str = ""
    turns: list[Turn] = dataclasses.field(default_factory=list)
    files_touched: list[str] = dataclasses.field(default_factory=list)
    commands_run: list[CommandRecord] = dataclasses.field(default_factory=list)
    stop_state: str = "completed"  # "completed" | "interrupted" | "error" | "in-progress"
    stop_detail: str = ""
    last_user_prompt: str = ""


def _read_head_and_tail_bytes(
    path: str, size: int | None = None
) -> tuple[list[bytes], list[bytes]]:
    """Read up to `SCAN_HEAD_LINES` raw head lines and the last `SCAN_TAIL_BYTES`
    raw tail lines in at most two chunk reads, deferring UTF-8 decoding to only the
    few lines that pass byte-substring prefilters."""
    head: list[bytes] = []
    tail: list[bytes] = []
    try:
        if size is None:
            size = os.path.getsize(path)
        with open(path, "rb") as fh:
            if size <= SCAN_TAIL_BYTES:
                lines = fh.read().splitlines()
                return lines[:SCAN_HEAD_LINES], lines[SCAN_HEAD_LINES:]
            # 256 KiB covers 80 lines for most transcripts in a single read() syscall.
            chunk = fh.read(262_144)
            raw_lines = chunk.splitlines(keepends=True)
            if len(raw_lines) > SCAN_HEAD_LINES:
                head = raw_lines[:SCAN_HEAD_LINES]
            else:
                if raw_lines and not raw_lines[-1].endswith(b"\n"):
                    raw_lines[-1] += fh.readline()
                head = raw_lines
                while len(head) < SCAN_HEAD_LINES:
                    raw = fh.readline()
                    if not raw:
                        break
                    head.append(raw)
            fh.seek(max(0, size - SCAN_TAIL_BYTES))
            tail_bytes = fh.read()
            nl = tail_bytes.find(b"\n")
            if nl != -1:
                tail = tail_bytes[nl + 1 :].splitlines()
    except OSError:
        return [], []
    return head, tail


def _loads_bytes(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            return None


def _probe_claude_file(path: str, st: os.stat_result) -> SessionCandidate | None:
    head, tail = _read_head_and_tail_bytes(path, st.st_size)
    if not head and not tail:
        return None
    stem = os.path.splitext(os.path.basename(path))[0]
    sid = ""
    cwd = ""
    branch = ""
    ai_title = ""
    agent_name = ""
    first_user = ""

    # Scan tail in reverse on raw bytes to capture the latest sessionId/cwd/gitBranch/ai-title
    # while skipping decode + json.loads() on lines that cannot supply any still-missing field.
    for line in reversed(tail):
        if not line.strip():
            continue
        need_title = not ai_title and (b'"ai-title"' in line or b'"agent-name"' in line)
        need_cwd = not cwd and (b'"cwd"' in line or b'"relocated"' in line or b'"worktree-state"' in line)
        need_branch = not branch and b'"gitBranch"' in line
        need_sid = not sid and b'"sessionId"' in line
        if not (need_title or need_cwd or need_branch or need_sid):
            continue
        rec = _loads_bytes(line)
        if not isinstance(rec, dict):
            continue
        if not sid and isinstance(rec.get("sessionId"), str) and rec["sessionId"]:
            sid = rec["sessionId"]
        rtype = rec.get("type")
        if not cwd:
            if rtype == "relocated" and isinstance(rec.get("relocatedCwd"), str):
                cwd = rec["relocatedCwd"]
            elif rtype == "worktree-state":
                ws = rec.get("worktreeSession")
                if isinstance(ws, dict) and isinstance(ws.get("worktreePath"), str):
                    cwd = ws["worktreePath"]
            elif isinstance(rec.get("cwd"), str) and rec["cwd"]:
                cwd = rec["cwd"]
        if not branch and isinstance(rec.get("gitBranch"), str) and rec["gitBranch"]:
            branch = rec["gitBranch"]
        if not ai_title:
            if rtype == "ai-title" and isinstance(rec.get("aiTitle"), str) and rec["aiTitle"].strip():
                ai_title = rec["aiTitle"].strip()
            elif rtype == "agent-name" and isinstance(rec.get("agentName"), str) and rec["agentName"].strip():
                agent_name = rec["agentName"].strip()

    # Scan head forward on raw bytes for first_user, earlier agent-name, and any metadata absent from tail.
    head_sid = ""
    head_cwd = ""
    head_branch = ""
    head_ai_title = ""
    head_agent_name = ""
    for line in head:
        if not line.strip():
            continue
        need_user = not first_user and b'"user"' in line
        need_title = not ai_title and (b'"ai-title"' in line or (not head_agent_name and b'"agent-name"' in line))
        need_cwd = not cwd and (b'"cwd"' in line or b'"relocated"' in line or b'"worktree-state"' in line)
        need_branch = not branch and b'"gitBranch"' in line
        need_sid = not sid and b'"sessionId"' in line
        if not (need_user or need_title or need_cwd or need_branch or need_sid):
            continue
        rec = _loads_bytes(line)
        if not isinstance(rec, dict):
            continue
        if not sid and isinstance(rec.get("sessionId"), str) and rec["sessionId"]:
            head_sid = rec["sessionId"]
        rtype = rec.get("type")
        if not cwd:
            if rtype == "relocated" and isinstance(rec.get("relocatedCwd"), str):
                head_cwd = rec["relocatedCwd"]
            elif rtype == "worktree-state":
                ws = rec.get("worktreeSession")
                if isinstance(ws, dict) and isinstance(ws.get("worktreePath"), str):
                    head_cwd = ws["worktreePath"]
            elif isinstance(rec.get("cwd"), str) and rec["cwd"]:
                head_cwd = rec["cwd"]
        if not branch and isinstance(rec.get("gitBranch"), str) and rec["gitBranch"]:
            head_branch = rec["gitBranch"]
        if not ai_title:
            if rtype == "ai-title" and isinstance(rec.get("aiTitle"), str) and rec["aiTitle"].strip():
                head_ai_title = rec["aiTitle"].strip()
            elif rtype == "agent-name" and not head_ai_title and not head_agent_name and isinstance(rec.get("agentName"), str):
                head_agent_name = rec["agentName"].strip()
        if not first_user and rtype == "user" and not rec.get("isSidechain"):
            msg = rec.get("message")
            if isinstance(msg, dict):
                txt = _extract_anthropic_text(msg.get("content"))
                cleaned = clean_human_text(txt)
                if cleaned and not cleaned.startswith(CLAUDE_COMPACT_PREFIX):
                    first_user = cleaned

    title = ai_title or head_ai_title or head_agent_name or agent_name
    if not title and not first_user and tail:
        for line in tail:
            if b'"user"' not in line:
                continue
            rec = _loads_bytes(line)
            if isinstance(rec, dict) and rec.get("type") == "user" and not rec.get("isSidechain"):
                msg = rec.get("message")
                if isinstance(msg, dict):
                    txt = _extract_anthropic_text(msg.get("content"))
                    cleaned = clean_human_text(txt)
                    if cleaned and not cleaned.startswith(CLAUDE_COMPACT_PREFIX):
                        first_user = cleaned
                        break
    if not title and first_user:
        title = first_title_line(first_user)
    return SessionCandidate(
        agent="claude",
        session_id=sid or head_sid or stem,
        path=path,
        mtime=st.st_mtime,
        size=st.st_size,
        cwd=cwd or head_cwd,
        branch=branch or head_branch,
        title=title or "(untitled)",
    )


def _probe_codex_file(path: str, st: os.stat_result) -> SessionCandidate | None:
    head, tail = _read_head_and_tail_bytes(path, st.st_size)
    if not head and not tail:
        return None
    m = UUID_RE.search(os.path.basename(path))
    sid = m.group(0) if m else os.path.splitext(os.path.basename(path))[0]
    cwd = ""
    branch = ""
    first_user = ""
    for line in head:
        if not line.strip():
            continue
        if (
            b'"session_meta"' not in line
            and b'"turn_context"' not in line
            and (first_user or b'"response_item"' not in line)
        ):
            continue
        rec = _loads_bytes(line)
        if not isinstance(rec, dict):
            continue
        rtype = rec.get("type")
        payload = rec.get("payload")
        if not isinstance(payload, dict):
            continue
        if rtype == "session_meta":
            if isinstance(payload.get("id"), str) and payload["id"]:
                sid = payload["id"]
            if isinstance(payload.get("cwd"), str) and payload["cwd"]:
                cwd = payload["cwd"]
            git = payload.get("git")
            if isinstance(git, dict) and isinstance(git.get("branch"), str):
                branch = git["branch"]
        elif rtype == "turn_context":
            if isinstance(payload.get("cwd"), str) and payload["cwd"]:
                cwd = payload["cwd"]
        elif rtype == "response_item" and payload.get("type") == "message" and not first_user:
            if payload.get("role") == "user":
                cleaned = clean_human_text(_flat_text(payload.get("content")))
                if cleaned:
                    first_user = cleaned
    for line in reversed(tail):
        if b'"turn_context"' not in line:
            continue
        rec = _loads_bytes(line)
        if isinstance(rec, dict) and rec.get("type") == "turn_context":
            p = rec.get("payload")
            if isinstance(p, dict) and isinstance(p.get("cwd"), str) and p["cwd"]:
                cwd = p["cwd"]
                break
    return SessionCandidate(
        agent="codex",
        session_id=sid,
        path=path,
        mtime=st.st_mtime,
        size=st.st_size,
        cwd=cwd,
        branch=branch,
        title=first_title_line(first_user) if first_user else "(untitled)",
    )


def _read_agy_summaries(agy_dir: Path) -> dict[str, dict[str, str]]:
    db_path = agy_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return {}
    out: dict[str, dict[str, str]] = {}
    con = None
    try:
        uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        cur = con.execute(
            "SELECT conversation_id, title, workspace_uris, parent_conversation_id, status "
            "FROM conversation_summaries"
        )
        for cid, title, uris_raw, parent_id, status in cur:
            cwd = ""
            if isinstance(uris_raw, str) and uris_raw.strip():
                try:
                    uris = json.loads(uris_raw)
                    if isinstance(uris, list) and uris and isinstance(uris[0], str):
                        cwd = file_uri_to_path(uris[0])
                except ValueError:
                    cwd = file_uri_to_path(uris_raw.strip())
            out[str(cid)] = {
                "title": str(title or "").strip(),
                "cwd": cwd,
                "parent_id": str(parent_id or "").strip(),
                "status": str(status or "").strip(),
            }
    except sqlite3.Error:
        return {}
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
    return out


def _probe_agy_file(
    sid: str, path: str, st: os.stat_result, meta: dict[str, str]
) -> SessionCandidate:
    title = meta.get("title", "")
    cwd = meta.get("cwd", "")
    parent_id = meta.get("parent_id", "")
    if not title:
        head, _ = _read_head_and_tail_bytes(path, st.st_size)
        for line in head:
            if b'"USER_INPUT"' not in line:
                continue
            rec = _loads_bytes(line)
            if isinstance(rec, dict) and rec.get("type") == "USER_INPUT":
                raw = rec.get("content")
                if isinstance(raw, str):
                    cleaned = clean_human_text(raw)
                    if cleaned:
                        title = first_title_line(cleaned)
                        break
    return SessionCandidate(
        agent="antigravity",
        session_id=sid,
        path=path,
        mtime=st.st_mtime,
        size=st.st_size,
        cwd=cwd,
        title=title or "(untitled)",
        parent_id=parent_id,
    )


def _probe_omp_file(path: str, st: os.stat_result) -> SessionCandidate | None:
    head, tail = _read_head_and_tail_bytes(path, st.st_size)
    if not head and not tail:
        return None
    stem = os.path.splitext(os.path.basename(path))[0]
    m = UUID_RE.search(stem)
    sid = m.group(0) if m else stem
    cwd = ""
    branch = ""
    title = ""
    first_user = ""
    for line in head + tail:
        if not line.strip():
            continue
        if (
            b'"title"' not in line
            and b'"session"' not in line
            and (first_user or b'"message"' not in line)
        ):
            continue
        rec = _loads_bytes(line)
        if not isinstance(rec, dict):
            continue
        rtype = rec.get("type")
        if rtype == "title":
            t = rec.get("title")
            if isinstance(t, str) and t.strip():
                title = t.strip()
        elif rtype == "session":
            if isinstance(rec.get("id"), str) and rec["id"].strip():
                sid = rec["id"].strip()
            if isinstance(rec.get("cwd"), str) and rec["cwd"].strip():
                cwd = rec["cwd"].strip()
            if isinstance(rec.get("gitBranch"), str) and rec["gitBranch"].strip():
                branch = rec["gitBranch"].strip()
            if not title and isinstance(rec.get("title"), str) and rec["title"].strip():
                title = rec["title"].strip()
        elif rtype == "message" and not first_user:
            msg = rec.get("message")
            if isinstance(msg, dict) and msg.get("role") == "user":
                txt = _extract_anthropic_text(msg.get("content"))
                cleaned = clean_human_text(txt)
                if cleaned:
                    first_user = cleaned
    if not title and first_user:
        title = first_title_line(first_user)
    return SessionCandidate(
        agent="omp",
        session_id=sid,
        path=path,
        mtime=st.st_mtime,
        size=st.st_size,
        cwd=cwd,
        branch=branch,
        title=title or "(untitled)",
    )


def claude_config_dir(home: Path) -> Path:
    """Where Claude Code keeps its sessions. $CLAUDE_CONFIG_DIR moves this user's own folder
    and says nothing about another home named with --home."""
    custom = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(custom).expanduser() if custom and home == Path.home() else home / ".claude"


def discover_live_sessions(
    home: Path,
    *,
    agents: set[str] | None = None,
    cutoff_ts: float = 0.0,
    session_prefix: str = "",
    max_results: int = 0,
    exclude_ids: set[str] | None = None,
    repo: RepoContext | None = None,
    stop_after_exact: int = 0,
) -> list[SessionCandidate]:
    """Stat-first discovery sorted newest-first; probes only as many files as needed."""
    want = agents or {"claude", "codex", "antigravity", "omp"}
    prefix_lc = session_prefix.lower()
    excluded = {x.lower() for x in (exclude_ids or set())}
    raw_files: list[tuple[float, str, str, os.stat_result, Any]] = []

    if "claude" in want:
        root = claude_config_dir(home) / "projects"
        if root.is_dir():
            for proj in _safe_scandir(root):
                if not proj.is_dir(follow_symlinks=False):
                    continue
                for entry in _safe_scandir(Path(proj.path)):
                    if not entry.name.endswith(".jsonl") or entry.name == "journal.jsonl":
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if prefix_lc and prefix_lc not in entry.name.lower():
                        continue
                    if entry.name[:-6].lower() in excluded:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if cutoff_ts and st.st_mtime < cutoff_ts and not prefix_lc:
                        continue
                    raw_files.append((st.st_mtime, "claude", entry.path, st, None))

    if "codex" in want:
        root = home / ".codex" / "sessions"
        if root.is_dir():
            stack = [root]
            while stack:
                cur = stack.pop()
                for entry in _safe_scandir(cur):
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.name.endswith(".jsonl") and entry.is_file(follow_symlinks=False):
                        if prefix_lc and prefix_lc not in entry.name.lower():
                            continue
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if cutoff_ts and st.st_mtime < cutoff_ts and not prefix_lc:
                            continue
                        raw_files.append((st.st_mtime, "codex", entry.path, st, None))

    if "antigravity" in want:
        agy_dir = home / ".gemini" / "antigravity-cli"
        brain = agy_dir / "brain"
        if brain.is_dir():
            summaries = _read_agy_summaries(agy_dir)
            for entry in _safe_scandir(brain):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                sid = entry.name
                if prefix_lc and not sid.lower().startswith(prefix_lc):
                    continue
                if sid.lower() in excluded:
                    continue
                meta = summaries.get(sid, {})
                if meta.get("parent_id") and not prefix_lc:
                    continue
                logs = Path(entry.path) / ".system_generated" / "logs"
                tpath = logs / "transcript_full.jsonl"
                if not tpath.is_file():
                    tpath = logs / "transcript.jsonl"
                if not tpath.is_file():
                    continue
                try:
                    st = tpath.stat()
                except OSError:
                    continue
                if cutoff_ts and st.st_mtime < cutoff_ts and not prefix_lc:
                    continue
                raw_files.append((st.st_mtime, "antigravity", str(tpath), st, (sid, meta)))

    if "omp" in want:
        root = home / ".omp" / "agent" / "sessions"
        if root.is_dir():
            for proj in _safe_scandir(root):
                if not proj.is_dir(follow_symlinks=False):
                    continue
                for entry in _safe_scandir(Path(proj.path)):
                    if not entry.name.endswith(".jsonl") or entry.name == "journal.jsonl":
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if prefix_lc and prefix_lc not in entry.name.lower():
                        continue
                    m = UUID_RE.search(entry.name)
                    stem_id = (m.group(0) if m else entry.name[:-6]).lower()
                    if stem_id in excluded or entry.name[:-6].lower() in excluded:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if cutoff_ts and st.st_mtime < cutoff_ts and not prefix_lc:
                        continue
                    raw_files.append((st.st_mtime, "omp", entry.path, st, None))

    raw_files.sort(key=lambda item: item[0], reverse=True)
    found: list[SessionCandidate] = []
    exact_hits = 0
    for _mtime, kind, path, st, extra in raw_files:
        cand: SessionCandidate | None = None
        if kind == "claude":
            cand = _probe_claude_file(path, st)
        elif kind == "codex":
            cand = _probe_codex_file(path, st)
        elif kind == "antigravity":
            sid, meta = extra
            cand = _probe_agy_file(sid, path, st, meta)
        elif kind == "omp":
            cand = _probe_omp_file(path, st)
        if cand is None or cand.session_id.lower() in excluded:
            continue
        if repo is not None:
            scope, wt_branch = repo.classify_cwd(cand.cwd)
            cand.match_scope = scope
            cand.worktree_branch = wt_branch
            if stop_after_exact > 0 and scope == "exact-worktree":
                exact_hits += 1
        found.append(cand)
        if max_results > 0 and len(found) >= max_results:
            break
        if stop_after_exact > 0 and exact_hits >= stop_after_exact:
            break
    return found


def _safe_scandir(path: Path) -> list[os.DirEntry[str]]:
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


def default_archive_dir(home: Path) -> Path:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg) if xdg else (home / ".local" / "share")
    return base / "session-archive"


def lookup_in_archive(
    archive_dir: Path, session_prefix: str, *, agent_filter: str | None = None
) -> SessionCandidate | None:
    """Fallback lookup for pruned sessions stored in session-archive.py's store."""
    db_path = archive_dir / "state.sqlite3"
    if not db_path.is_file() or not session_prefix:
        return None
    con = None
    try:
        uri = f"file:{urllib.parse.quote(str(db_path))}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=1.0)
        rows = con.execute(
            "SELECT agent, key, version, content_bytes FROM streams "
            "WHERE broken = 0 AND key LIKE ? ORDER BY version DESC",
            (f"%{session_prefix}%",),
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass
    for agent, key, version, content_bytes in rows:
        base = agent.split("-", 1)[0]
        if base not in ("claude", "codex", "antigravity", "omp"):
            continue
        if agent_filter and base != agent_filter:
            continue
        if base == "antigravity" and not key.endswith("transcript_full.jsonl"):
            continue
        if not key.endswith(".jsonl") or key.endswith("/journal.jsonl"):
            continue
        m = UUID_RE.search(key)
        sid = m.group(0) if m else Path(key).stem
        if not sid.lower().startswith(session_prefix.lower()) and session_prefix.lower() not in key.lower():
            continue
        suffix = ".zst" if version == 1 else f".v{version}.zst"
        store_file = archive_dir / "data" / agent / key[:2] / (key + suffix)
        if not store_file.is_file():
            continue
        try:
            st = store_file.stat()
        except OSError:
            continue
        return SessionCandidate(
            agent=base,
            session_id=sid,
            path=str(store_file),
            mtime=st.st_mtime,
            size=int(content_bytes or st.st_size),
            source="archive",
            archive_agent=agent,
            archive_key=key,
            archive_version=int(version),
        )
    return None


def iter_jsonl_records(cand: SessionCandidate) -> Iterator[dict[str, Any]]:
    if cand.source == "archive":
        zstd = shutil.which("zstd")
        if not zstd:
            raise SystemExit("session-handoff: zstd is required to read archived transcripts")
        proc = subprocess.Popen(
            [zstd, "-dcq", cand.path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec
        finally:
            proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            proc.wait()
        return

    try:
        with open(cand.path, "r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    yield rec
    except OSError as exc:
        raise SystemExit(f"session-handoff: cannot read {cand.path}: {exc}") from exc


def _flat_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            t = _flat_text(item)
            if t:
                parts.append(t)
        return "\n".join(parts)
    if isinstance(value, dict):
        for key in ("text", "content", "output", "summary"):
            if key in value:
                t = _flat_text(value[key])
                if t:
                    return t
    return ""


def _extract_anthropic_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            t = block.get("text")
            if isinstance(t, str) and t.strip():
                parts.append(t)
    return "\n\n".join(parts)


def _tool_target(args: Any) -> str:
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
            if isinstance(parsed, dict):
                args = parsed
            else:
                return truncate(re.sub(r"\s+", " ", args).strip(), TOOL_INPUT_MAX_CHARS)
        except ValueError:
            return truncate(re.sub(r"\s+", " ", args).strip(), TOOL_INPUT_MAX_CHARS)
    if not isinstance(args, dict):
        return ""
    for key in (
        "file_path",
        "path",
        "Path",
        "TargetFile",
        "command",
        "CommandLine",
        "cmd",
        "pattern",
        "Query",
        "query",
        "url",
        "description",
    ):
        val = args.get(key)
        if isinstance(val, list) and val:
            val = " ".join(str(x) for x in val)
        if isinstance(val, str) and val.strip():
            return truncate(re.sub(r"\s+", " ", val).strip(), TOOL_INPUT_MAX_CHARS)
    return ""


def _extract_write_paths(tool_name: str, args: Any) -> list[str]:
    if tool_name not in WRITE_TOOLS:
        return []
    if isinstance(args, str):
        # apply_patch format: "*** Update File: path" / "*** Add File: path"
        paths = re.findall(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", args, re.MULTILINE)
        if paths:
            return [p.strip() for p in paths if p.strip()]
        try:
            args = json.loads(args)
        except ValueError:
            return []
    if not isinstance(args, dict):
        return []
    for key in ("file_path", "path", "Path", "TargetFile", "notebook_path"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return [val.strip()]
    if isinstance(args.get("input"), str):
        paths = re.findall(
            r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", args["input"], re.MULTILINE
        )
        if not paths:
            paths = re.findall(
                r"^\[([^\]#\n]+)#[0-9A-Fa-f]{4}\]", args["input"], re.MULTILINE
            )
        return [p.strip() for p in paths if p.strip()]
    return []


def _extract_shell_command(tool_name: str, args: Any) -> str:
    if tool_name not in SHELL_TOOLS:
        return ""
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return truncate(re.sub(r"\s+", " ", args).strip(), TOOL_INPUT_MAX_CHARS)
    if not isinstance(args, dict):
        return ""
    for key in ("command", "CommandLine", "cmd"):
        val = args.get(key)
        if isinstance(val, list) and val:
            return truncate(" ".join(str(x) for x in val), TOOL_INPUT_MAX_CHARS)
        if isinstance(val, str) and val.strip():
            return truncate(re.sub(r"\s+", " ", val).strip(), TOOL_INPUT_MAX_CHARS)
    return ""


def _record_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _merge_assistant_turn(turns: list[Turn], text: str, ts: int, tool_notes: list[str]) -> None:
    clean = text.strip()
    if not clean and not tool_notes:
        return
    if turns and turns[-1].role == "assistant":
        if clean:
            turns[-1].text = (turns[-1].text + "\n\n" + clean).strip() if turns[-1].text else clean
        turns[-1].tool_notes.extend(tool_notes)
        if ts:
            turns[-1].ts = ts
    else:
        turns.append(Turn(role="assistant", text=clean, ts=ts, tool_notes=list(tool_notes)))


def parse_claude_session(cand: SessionCandidate) -> ParsedSession:
    ps = ParsedSession(
        agent="claude",
        session_id=cand.session_id,
        path=cand.path,
        source=cand.source,
        cwd=cand.cwd,
        branch=cand.branch,
        title=cand.title,
    )
    tool_calls: dict[str, tuple[str, Any]] = {}  # id -> (name, input)
    last_interrupt = False
    last_error = ""

    for rec in iter_jsonl_records(cand):
        if rec.get("isSidechain"):
            continue
        ts = parse_ts(rec.get("timestamp"))
        if ts:
            if not ps.first_ts:
                ps.first_ts = ts
            ps.last_ts = max(ps.last_ts, ts)
        rtype = rec.get("type")
        if rtype == "relocated" and isinstance(rec.get("relocatedCwd"), str):
            ps.cwd = rec["relocatedCwd"]
        elif rtype == "worktree-state":
            ws = rec.get("worktreeSession")
            if isinstance(ws, dict) and isinstance(ws.get("worktreePath"), str):
                ps.cwd = ws["worktreePath"]
        elif isinstance(rec.get("cwd"), str) and rec["cwd"]:
            ps.cwd = rec["cwd"]
        if isinstance(rec.get("gitBranch"), str) and rec["gitBranch"]:
            ps.branch = rec["gitBranch"]
        if rtype == "ai-title" and isinstance(rec.get("aiTitle"), str) and rec["aiTitle"].strip():
            ps.title = rec["aiTitle"].strip()
        elif rtype == "pr-link":
            url = rec.get("prUrl")
            if isinstance(url, str) and url.strip():
                _record_unique(ps.pr_links, url.strip())
        elif rtype == "system":
            if rec.get("subtype") == "api_error" or rec.get("error"):
                last_error = truncate(str(rec.get("error") or rec.get("content") or "api_error"), 240)
            continue
        elif rtype not in ("user", "assistant"):
            continue

        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        if isinstance(msg.get("model"), str) and msg["model"]:
            ps.model = msg["model"]
        content = msg.get("content")
        blocks = (
            [{"type": "text", "text": content}]
            if isinstance(content, str)
            else content
            if isinstance(content, list)
            else []
        )

        if rtype == "user":
            raw_text = _extract_anthropic_text(blocks)
            if any(
                isinstance(b, dict)
                and b.get("type") == "text"
                and isinstance(b.get("text"), str)
                and INTERRUPT_RE.match(b["text"].strip())
                for b in blocks
            ):
                last_interrupt = True
            if rec.get("isCompactSummary") or raw_text.strip().startswith(CLAUDE_COMPACT_PREFIX):
                ps.checkpoint = raw_text.strip()
                continue
            cleaned = clean_human_text(raw_text)
            if cleaned:
                last_interrupt = False
                last_error = ""
                if not ps.goal:
                    ps.goal = cleaned
                ps.last_user_prompt = cleaned
                ps.turns.append(Turn(role="user", text=cleaned, ts=ts))
            for b in blocks:
                if not isinstance(b, dict) or b.get("type") != "tool_result":
                    continue
                tid = str(b.get("tool_use_id") or "")
                tname, tinput = tool_calls.get(tid, ("tool", {}))
                is_err = bool(b.get("is_error"))
                out_text = SYSTEM_REMINDER_RE.sub("", _flat_text(b.get("content"))).strip()
                if tname in SHELL_TOOLS:
                    cmd = _extract_shell_command(tname, tinput)
                    if cmd:
                        ps.commands_run.append(
                            CommandRecord(
                                tool=tname,
                                command=cmd,
                                output=out_text,
                                is_error=is_err or bool(ERROR_SIGNAL_RE.search(out_text[:500])),
                            )
                        )
                elif is_err and out_text:
                    ps.commands_run.append(
                        CommandRecord(
                            tool=tname,
                            command=_tool_target(tinput) or tname,
                            output=out_text,
                            is_error=True,
                        )
                    )
        elif rtype == "assistant":
            texts: list[str] = []
            notes: list[str] = []
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                btype = b.get("type")
                if btype == "text":
                    t = SYSTEM_REMINDER_RE.sub("", str(b.get("text") or "")).strip()
                    if t:
                        texts.append(t)
                        if (
                            "API Error:" in t
                            or "usage limit" in t.lower()
                            or "rate limit" in t.lower()
                        ) and len(t) < 400:
                            last_error = t
                elif btype == "tool_use":
                    tname = str(b.get("name") or "tool")
                    tid = str(b.get("id") or "")
                    tinput = b.get("input")
                    if tid:
                        tool_calls[tid] = (tname, tinput)
                    for wp in _extract_write_paths(tname, tinput):
                        _record_unique(ps.files_touched, wp)
                    if tname not in READ_TOOLS:
                        target = _tool_target(tinput)
                        notes.append(f"{tname}({target})" if target else f"{tname}()")
            _merge_assistant_turn(ps.turns, "\n\n".join(texts), ts, notes)

    _finalize_stop_state(ps, last_interrupt=last_interrupt, last_error=last_error)
    return ps


def parse_codex_session(cand: SessionCandidate) -> ParsedSession:
    ps = ParsedSession(
        agent="codex",
        session_id=cand.session_id,
        path=cand.path,
        source=cand.source,
        cwd=cand.cwd,
        branch=cand.branch,
        title=cand.title,
    )
    tool_calls: dict[str, tuple[str, Any]] = {}
    last_error = ""
    last_task_complete = False

    for rec in iter_jsonl_records(cand):
        ts = parse_ts(rec.get("timestamp"))
        if ts:
            if not ps.first_ts:
                ps.first_ts = ts
            ps.last_ts = max(ps.last_ts, ts)
        rtype = rec.get("type")
        payload = rec.get("payload")
        if not isinstance(payload, dict):
            continue
        if rtype == "session_meta":
            if isinstance(payload.get("cwd"), str) and payload["cwd"]:
                ps.cwd = payload["cwd"]
            git = payload.get("git")
            if isinstance(git, dict) and isinstance(git.get("branch"), str):
                ps.branch = git["branch"]
        elif rtype == "turn_context":
            if isinstance(payload.get("cwd"), str) and payload["cwd"]:
                ps.cwd = payload["cwd"]
            if isinstance(payload.get("model"), str) and payload["model"]:
                ps.model = payload["model"]
        elif rtype == "event_msg":
            et = payload.get("type")
            if et == "task_complete":
                last_task_complete = True
            elif et == "task_started":
                last_task_complete = False
            elif et in ("error", "turn_aborted"):
                last_error = truncate(str(payload.get("message") or payload.get("reason") or et), 240)
        elif rtype == "response_item":
            pt = payload.get("type")
            if pt == "message":
                role = payload.get("role")
                if role == "user":
                    cleaned = clean_human_text(_flat_text(payload.get("content")))
                    if cleaned:
                        last_error = ""
                        if not ps.goal:
                            ps.goal = cleaned
                        ps.last_user_prompt = cleaned
                        ps.turns.append(Turn(role="user", text=cleaned, ts=ts))
                elif role == "assistant":
                    txt = _flat_text(payload.get("content")).strip()
                    _merge_assistant_turn(ps.turns, txt, ts, [])
            elif pt in ("function_call", "custom_tool_call", "local_shell_call"):
                tname = str(payload.get("name") or pt)
                cid = str(payload.get("call_id") or "")
                raw_args = payload.get("arguments") or payload.get("input") or payload.get("action")
                if cid:
                    tool_calls[cid] = (tname, raw_args)
                for wp in _extract_write_paths(tname, raw_args):
                    _record_unique(ps.files_touched, wp)
                if tname not in READ_TOOLS:
                    target = _tool_target(raw_args)
                    note = f"{tname}({target})" if target else f"{tname}()"
                    _merge_assistant_turn(ps.turns, "", ts, [note])
            elif pt in ("function_call_output", "custom_tool_call_output"):
                cid = str(payload.get("call_id") or "")
                tname, tinput = tool_calls.get(cid, ("tool", {}))
                out_text = _flat_text(payload.get("output")).strip()
                is_err = bool(re.search(r"(?i)exit code:\s*[1-9]|failed|error:", out_text[:400]))
                if tname in SHELL_TOOLS or tname == "local_shell_call":
                    cmd = _extract_shell_command(tname, tinput) or _tool_target(tinput)
                    if cmd:
                        ps.commands_run.append(
                            CommandRecord(
                                tool=tname, command=cmd, output=out_text, is_error=is_err
                            )
                        )
                elif is_err and out_text:
                    ps.commands_run.append(
                        CommandRecord(
                            tool=tname,
                            command=_tool_target(tinput) or tname,
                            output=out_text,
                            is_error=True,
                        )
                    )

    if not ps.title and ps.goal:
        ps.title = first_title_line(ps.goal)
    _finalize_stop_state(
        ps,
        last_interrupt=False,
        last_error=last_error,
        explicit_complete=last_task_complete,
    )
    return ps


def parse_agy_session(cand: SessionCandidate) -> ParsedSession:
    ps = ParsedSession(
        agent="antigravity",
        session_id=cand.session_id,
        path=cand.path,
        source=cand.source,
        cwd=cand.cwd,
        title=cand.title,
    )
    pending_tools: list[tuple[str, Any]] = []
    last_error = ""

    for rec in iter_jsonl_records(cand):
        ts = parse_ts(rec.get("created_at") or rec.get("timestamp"))
        if ts:
            if not ps.first_ts:
                ps.first_ts = ts
            ps.last_ts = max(ps.last_ts, ts)
        rtype = rec.get("type")
        if rtype == "USER_INPUT":
            raw = rec.get("content")
            if isinstance(raw, str):
                cleaned = clean_human_text(raw)
                if cleaned:
                    last_error = ""
                    if not ps.goal:
                        ps.goal = cleaned
                    ps.last_user_prompt = cleaned
                    ps.turns.append(Turn(role="user", text=cleaned, ts=ts))
        elif rtype == "CHECKPOINT":
            raw = rec.get("content")
            if isinstance(raw, str) and raw.strip():
                ps.checkpoint = raw.strip()
        elif rtype == "PLANNER_RESPONSE":
            if isinstance(rec.get("model"), str) and rec["model"]:
                ps.model = rec["model"]
            content = rec.get("content")
            text = content.strip() if isinstance(content, str) else ""
            notes: list[str] = []
            tcalls = rec.get("tool_calls")
            if isinstance(tcalls, list):
                for tc in tcalls:
                    if not isinstance(tc, dict):
                        continue
                    tname = str(tc.get("name") or "tool")
                    targs = tc.get("args")
                    pending_tools.append((tname, targs))
                    for wp in _extract_write_paths(tname, targs):
                        _record_unique(ps.files_touched, wp)
                    if tname not in READ_TOOLS:
                        target = _tool_target(targs)
                        notes.append(f"{tname}({target})" if target else f"{tname}()")
            _merge_assistant_turn(ps.turns, text, ts, notes)
        elif rtype == "GENERIC":
            tname, targs = pending_tools.pop(0) if pending_tools else ("tool", {})
            parts = [
                p.strip()
                for p in (rec.get("content"), rec.get("error"))
                if isinstance(p, str) and p.strip()
            ]
            out_text = "\n".join(parts)
            is_err = bool(rec.get("error")) or bool(
                re.search(r"Command exited with code [1-9]", out_text[:400])
            )
            if tname in SHELL_TOOLS:
                cmd = _extract_shell_command(tname, targs)
                if cmd:
                    ps.commands_run.append(
                        CommandRecord(tool=tname, command=cmd, output=out_text, is_error=is_err)
                    )
            elif is_err and out_text:
                ps.commands_run.append(
                    CommandRecord(
                        tool=tname,
                        command=_tool_target(targs) or tname,
                        output=out_text,
                        is_error=True,
                    )
                )
        elif rtype == "ERROR_MESSAGE":
            err = rec.get("error") or rec.get("content")
            if isinstance(err, str) and err.strip():
                last_error = truncate(err.strip(), 240)

    if not ps.title and ps.goal:
        ps.title = first_title_line(ps.goal)
    _finalize_stop_state(ps, last_interrupt=False, last_error=last_error)
    return ps


def parse_omp_session(cand: SessionCandidate) -> ParsedSession:
    ps = ParsedSession(
        agent="omp",
        session_id=cand.session_id,
        path=cand.path,
        source=cand.source,
        cwd=cand.cwd,
        branch=cand.branch,
        title=cand.title,
    )
    tool_calls: dict[str, tuple[str, Any]] = {}  # id -> (name, arguments)
    last_interrupt = False
    last_error = ""

    for rec in iter_jsonl_records(cand):
        ts = parse_ts(rec.get("timestamp") or rec.get("updatedAt"))
        if ts:
            if not ps.first_ts:
                ps.first_ts = ts
            ps.last_ts = max(ps.last_ts, ts)
        rtype = rec.get("type")
        if rtype == "title":
            t = rec.get("title")
            if isinstance(t, str) and t.strip():
                ps.title = t.strip()
            continue
        if rtype == "session":
            if isinstance(rec.get("id"), str) and rec["id"].strip():
                ps.session_id = rec["id"].strip()
            if isinstance(rec.get("cwd"), str) and rec["cwd"].strip():
                ps.cwd = rec["cwd"].strip()
            if isinstance(rec.get("gitBranch"), str) and rec["gitBranch"].strip():
                ps.branch = rec["gitBranch"].strip()
            if (not ps.title or ps.title == "(untitled)") and isinstance(rec.get("title"), str) and rec["title"].strip():
                ps.title = rec["title"].strip()
            continue
        if rtype != "message":
            continue

        msg = rec.get("message")
        if not isinstance(msg, dict):
            continue
        if isinstance(msg.get("model"), str) and msg["model"]:
            ps.model = msg["model"]
        role = msg.get("role")
        content = msg.get("content")

        if role == "user":
            raw_text = _extract_anthropic_text(content)
            cleaned = clean_human_text(raw_text)
            if cleaned:
                last_interrupt = False
                last_error = ""
                if not ps.goal:
                    ps.goal = cleaned
                ps.last_user_prompt = cleaned
                ps.turns.append(Turn(role="user", text=cleaned, ts=ts))
        elif role == "assistant":
            blocks = (
                [{"type": "text", "text": content}]
                if isinstance(content, str)
                else content
                if isinstance(content, list)
                else []
            )
            texts: list[str] = []
            notes: list[str] = []
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                btype = b.get("type")
                if btype == "text":
                    t = SYSTEM_REMINDER_RE.sub("", str(b.get("text") or "")).strip()
                    if t:
                        texts.append(t)
                        if (
                            "API Error:" in t
                            or "usage limit" in t.lower()
                            or "rate limit" in t.lower()
                        ) and len(t) < 400:
                            last_error = t
                elif btype == "toolCall":
                    tname = str(b.get("name") or "tool")
                    tid = str(b.get("id") or "")
                    targs = b.get("arguments")
                    if tid:
                        tool_calls[tid] = (tname, targs)
                    for wp in _extract_write_paths(tname, targs):
                        _record_unique(ps.files_touched, wp)
                    if tname not in READ_TOOLS:
                        target = _tool_target(targs)
                        notes.append(f"{tname}({target})" if target else f"{tname}()")
            _merge_assistant_turn(ps.turns, "\n\n".join(texts), ts, notes)
        elif role == "toolResult":
            tid = str(msg.get("toolCallId") or "")
            tname, targs = tool_calls.get(tid, (str(msg.get("toolName") or "tool"), {}))
            is_err = bool(msg.get("isError") or msg.get("is_error"))
            out_text = SYSTEM_REMINDER_RE.sub("", _flat_text(content)).strip()
            if tname in SHELL_TOOLS:
                cmd = _extract_shell_command(tname, targs)
                if cmd:
                    ps.commands_run.append(
                        CommandRecord(
                            tool=tname,
                            command=cmd,
                            output=out_text,
                            is_error=is_err or bool(ERROR_SIGNAL_RE.search(out_text[:500])),
                        )
                    )
            elif is_err and out_text:
                ps.commands_run.append(
                    CommandRecord(
                        tool=tname,
                        command=_tool_target(targs) or tname,
                        output=out_text,
                        is_error=True,
                    )
                )

    _finalize_stop_state(ps, last_interrupt=last_interrupt, last_error=last_error)
    if (not ps.title or ps.title == "(untitled)") and ps.goal:
        ps.title = first_title_line(ps.goal)
    return ps


def _finalize_stop_state(
    ps: ParsedSession,
    *,
    last_interrupt: bool,
    last_error: str,
    explicit_complete: bool | None = None,
) -> None:
    if last_error:
        ps.stop_state = "error"
        ps.stop_detail = last_error
    elif last_interrupt:
        ps.stop_state = "interrupted"
        ps.stop_detail = "Last turn was interrupted by the user."
    elif explicit_complete is True:
        ps.stop_state = "completed"
        ps.stop_detail = "Last turn completed normally."
    elif ps.turns and ps.turns[-1].role == "user":
        ps.stop_state = "in-progress"
        ps.stop_detail = "Last user prompt has no final assistant reply recorded."
    elif ps.turns and ps.turns[-1].role == "assistant" and not ps.turns[-1].text:
        ps.stop_state = "in-progress"
        ps.stop_detail = "Stopped mid-tool-loop before emitting a final reply."
    else:
        ps.stop_state = "completed"
        ps.stop_detail = "Last turn ended with an assistant response."


def parse_session(cand: SessionCandidate) -> ParsedSession:
    if cand.agent == "claude":
        return parse_claude_session(cand)
    if cand.agent == "codex":
        return parse_codex_session(cand)
    if cand.agent == "antigravity":
        return parse_agy_session(cand)
    if cand.agent == "omp":
        return parse_omp_session(cand)
    raise SystemExit(f"session-handoff: unsupported agent {cand.agent!r}")


def _git_snapshot_section(
    repo: RepoContext, source_cwd: str, *, include_git: bool
) -> str:
    if not include_git:
        return ""
    target = repo.worktree_root or (canon_path(source_cwd) if source_cwd and os.path.isdir(source_cwd) else "")
    if not target:
        return ""
    br = run_git(target, ["rev-parse", "--abbrev-ref", "HEAD"])
    if not br:
        return ""
    head = run_git(target, ["rev-parse", "--short", "HEAD"]) or ""
    commits = run_git(target, ["log", "-n", "5", "--oneline"]) or ""
    status = run_git(target, ["status", "--short"]) or ""
    lines = ["## Live Workspace Git State", ""]
    lines.append(f"- **Worktree:** `{target}` (`{br}` @ `{head}`)")
    if source_cwd and canon_path(source_cwd) != target:
        lines.append(
            f"- **Note:** Source session ran in `{canon_path(source_cwd)}` "
            "(different worktree — reconcile before assuming edits exist here)."
        )
    if status:
        status_lines = status.splitlines()
        shown = status_lines[:25]
        lines.append(f"- **Dirty/untracked files ({len(status_lines)}):**")
        lines.append("```text\n" + "\n".join(shown) + ("\n..." if len(status_lines) > 25 else "") + "\n```")
    else:
        lines.append("- **Working tree:** clean")
    if commits:
        lines.append("- **Recent commits:**")
        lines.append("```text\n" + commits + "\n```")
    return "\n".join(lines)


def _render_action_ledger(ps: ParsedSession) -> str:
    if not ps.files_touched and not ps.commands_run:
        return ""
    lines = ["## Action & Evidence Ledger", ""]
    if ps.files_touched:
        shown = ps.files_touched[:MAX_FILES_LEDGER]
        extra = len(ps.files_touched) - len(shown)
        lines.append(f"**Files modified/written ({len(ps.files_touched)}):**")
        for fp in shown:
            lines.append(f"- `{fp}`")
        if extra > 0:
            lines.append(f"- *(+{extra} more files)*")
        lines.append("")
    if ps.commands_run:
        # Prioritize failing commands plus the most recent commands.
        recent = ps.commands_run[-MAX_COMMANDS_LEDGER:]
        lines.append(f"**Commands & checks (last {len(recent)} of {len(ps.commands_run)}):**")
        for rec in recent:
            tag = "FAIL" if rec.is_error else "ok"
            lines.append(f"- `[{tag}]` `{rec.command}`")
            if rec.output:
                cap = TOOL_ERR_TAIL_CHARS if rec.is_error else TOOL_OK_TAIL_CHARS
                excerpt = tail_excerpt(rec.output, cap)
                if rec.is_error or len(excerpt) <= TOOL_OK_TAIL_CHARS:
                    indented = "\n".join("  > " + ln for ln in excerpt.splitlines()[:12])
                    lines.append(indented)
    return "\n".join(lines).rstrip()


def _render_turn(turn: Turn, num: int) -> str:
    label = "User" if turn.role == "user" else "Assistant"
    ts_part = f" ({format_iso(turn.ts)})" if turn.ts else ""
    parts = [f"### Turn {num} ({label}){ts_part}"]
    if turn.text:
        parts.append(turn.text)
    if turn.tool_notes:
        shown = turn.tool_notes[:10]
        extra = len(turn.tool_notes) - len(shown)
        tool_line = "Tools: " + ", ".join(f"`{n}`" for n in shown)
        if extra > 0:
            tool_line += f" (+{extra} more)"
        parts.append(tool_line)
    return "\n\n".join(parts)


def render_pack(
    ps: ParsedSession,
    repo: RepoContext,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    include_git: bool = True,
    raw: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    max_chars = max(1_024, max_chars)

    # 1. Header metadata (always kept)
    meta_lines = [
        "# Session Handoff Pack",
        "",
        f"- **Source harness:** `{ps.agent}` (`{ps.session_id}`)",
        f"- **Transcript source:** `{ps.source}` (`{ps.path}`)",
        f"- **Last active:** {format_age(ps.last_ts, now)} ({format_iso(ps.last_ts)})",
    ]
    if ps.cwd:
        br_suffix = f" (branch `{ps.branch}`)" if ps.branch else ""
        meta_lines.append(f"- **Source workspace:** `{ps.cwd}`{br_suffix}")
    if ps.model:
        meta_lines.append(f"- **Last model:** `{ps.model}`")
    if ps.pr_links:
        meta_lines.append("- **Linked PRs:** " + ", ".join(ps.pr_links))
    meta_lines.append(f"- **Stop state:** `{ps.stop_state}` — {ps.stop_detail}")
    header_sec = "\n".join(meta_lines)

    git_sec = _git_snapshot_section(repo, ps.cwd, include_git=include_git)
    goal_sec = (
        "## Original Goal\n\n" + truncate(ps.goal, GOAL_ANCHOR_MAX_CHARS)
        if ps.goal
        else ""
    )
    checkpoint_sec = (
        "## Latest Compaction / Checkpoint Summary\n\n"
        + truncate(ps.checkpoint, CHECKPOINT_MAX_CHARS)
        if ps.checkpoint
        else ""
    )
    ledger_sec = _render_action_ledger(ps)

    stop_lines = [
        "## Resume Guidance",
        "",
        f"- **Stop state:** `{ps.stop_state}` — {ps.stop_detail}",
    ]
    if ps.last_user_prompt:
        stop_lines.append(
            "- **Most recent user request:**\n\n  > "
            + truncate(ps.last_user_prompt, 1_200).replace("\n", "\n  > ")
        )
    stop_lines.append(
        "- **Verify first:** Files on disk and live git state outrank earlier turn excerpts."
    )
    footer_sec = "\n".join(stop_lines)

    fixed_parts = [p for p in (header_sec, git_sec, goal_sec, checkpoint_sec, ledger_sec) if p]
    fixed_head = "\n\n".join(fixed_parts)

    # Reserve room for fixed head, footer, and turns section heading.
    turns_heading = "## Recent Conversation Turns"
    fixed_len = len(fixed_head) + len(footer_sec) + len(turns_heading) + 12
    # If ledger + checkpoint alone overshoot max_chars, cap them cleanly so turns still fit.
    if fixed_len > int(max_chars * 0.7) and ledger_sec:
        ledger_sec = truncate(ledger_sec, max(800, int(max_chars * 0.25)))
        fixed_parts = [p for p in (header_sec, git_sec, goal_sec, checkpoint_sec, ledger_sec) if p]
        fixed_head = "\n\n".join(fixed_parts)
        fixed_len = len(fixed_head) + len(footer_sec) + len(turns_heading) + 12

    turn_budget = max(512, max_chars - fixed_len)
    rendered_turns = [_render_turn(t, i + 1) for i, t in enumerate(ps.turns)]
    kept: list[str] = []
    sep = "\n\n---\n\n"
    used = 0
    for i in range(len(rendered_turns) - 1, -1, -1):
        omitted = i
        note = (
            f"> Note: {omitted} earlier turn(s) omitted to stay within the "
            f"{max_chars:,}-character handoff budget.\n\n"
            if omitted > 0
            else ""
        )
        add = (len(sep) if kept else 0) + len(rendered_turns[i])
        if len(note) + used + add <= turn_budget:
            kept.append(rendered_turns[i])
            used += add
        else:
            break

    omitted_turns = len(rendered_turns) - len(kept)
    if not kept and rendered_turns:
        note = (
            f"> Note: {len(rendered_turns) - 1} earlier turn(s) omitted and the newest "
            f"turn was trimmed to fit the {max_chars:,}-character budget.\n\n"
            if len(rendered_turns) > 1
            else ""
        )
        kept = [truncate(rendered_turns[-1], max(256, turn_budget - len(note)))]
        omitted_turns = len(rendered_turns) - 1
    else:
        kept.reverse()
        note = (
            f"> Note: {omitted_turns} earlier turn(s) omitted to stay within the "
            f"{max_chars:,}-character handoff budget.\n\n"
            if omitted_turns > 0
            else ""
        )

    turns_body = f"{turns_heading}\n\n{note}" + (
        sep.join(kept) if kept else "_No conversation turns recorded._"
    )
    markdown = f"{fixed_head}\n\n{turns_body}\n\n{footer_sec}".rstrip() + "\n"
    markdown = redact_text(markdown, raw=raw)
    if len(markdown) > max_chars:
        markdown = truncate(markdown, max_chars) + "\n"

    return {
        "agent": ps.agent,
        "session_id": ps.session_id,
        "source": ps.source,
        "path": ps.path,
        "cwd": ps.cwd,
        "branch": ps.branch,
        "title": redact_text(ps.title, raw=raw),
        "stop_state": ps.stop_state,
        "stop_detail": redact_text(ps.stop_detail, raw=raw),
        "total_turns": len(rendered_turns),
        "included_turns": len(kept),
        "omitted_turns": omitted_turns,
        "files_touched": len(ps.files_touched),
        "commands_run": len(ps.commands_run),
        "chars": len(markdown),
        "markdown": markdown,
    }


def current_own_session_ids(explicit: list[str] | None = None) -> set[str]:
    ids = set(explicit or [])
    for env_key in (
        "CLAUDE_CODE_SESSION_ID",
        "ANTIGRAVITY_CONVERSATION_ID",
        "CODEX_THREAD_ID",
        "OMP_SESSION_ID",
    ):
        val = os.environ.get(env_key, "").strip()
        if val:
            ids.add(val)
    return ids


def select_candidates(
    home: Path,
    repo: RepoContext,
    *,
    agent: str | None = None,
    hours: float = DEFAULT_HOURS,
    include_repo: bool = False,
    include_all: bool = False,
    exclude_ids: set[str] | None = None,
    session_prefix: str = "",
    max_all_results: int = 0,
    stop_after_exact: int = 0,
    now: float | None = None,
) -> tuple[list[SessionCandidate], str]:
    """Return (ranked candidates, effective_scope_note)."""
    now_ts = now if now is not None else time.time()
    cutoff = (now_ts - hours * 3600.0) if (hours > 0 and not session_prefix) else 0.0
    want = {agent} if agent else None
    early_cap = max_all_results if (include_all and not session_prefix) else 0
    exact_cap = stop_after_exact if (not include_all and not include_repo and not session_prefix) else 0
    raw = discover_live_sessions(
        home,
        agents=want,
        cutoff_ts=cutoff,
        session_prefix=session_prefix,
        max_results=early_cap,
        exclude_ids=exclude_ids,
        repo=repo,
        stop_after_exact=exact_cap,
    )
    excluded = {x.lower() for x in (exclude_ids or set())}
    filtered: list[SessionCandidate] = []
    for c in raw:
        if c.session_id.lower() in excluded:
            continue
        filtered.append(c)

    if session_prefix:
        filtered.sort(key=lambda c: c.mtime, reverse=True)
        return filtered, "session-id"

    if include_all:
        filtered.sort(key=lambda c: c.mtime, reverse=True)
        return filtered, "all"

    exact = [c for c in filtered if c.match_scope == "exact-worktree"]
    siblings = [c for c in filtered if c.match_scope == "sibling-worktree"]
    if include_repo:
        combined = exact + siblings
        combined.sort(key=lambda c: (0 if c.match_scope == "exact-worktree" else 1, -c.mtime))
        return combined, "repo"
    if exact:
        exact.sort(key=lambda c: c.mtime, reverse=True)
        return exact, "exact-worktree"
    if siblings:
        siblings.sort(key=lambda c: c.mtime, reverse=True)
        return siblings, "sibling-worktree-fallback"
    return [], "exact-worktree"


def cmd_list(args: argparse.Namespace) -> int:
    home = Path(os.path.expanduser(args.home))
    repo = inspect_repo(args.cwd)
    agent = normalize_agent(args.agent)
    exclude = set() if args.include_self else current_own_session_ids(args.exclude_session)
    cands, scope_used = select_candidates(
        home,
        repo,
        agent=agent,
        hours=args.hours,
        include_repo=args.repo,
        include_all=args.all,
        exclude_ids=exclude,
        max_all_results=args.limit if args.all else 0,
    )
    shown = cands[: args.limit]
    if args.json:
        payload = {
            "cwd": repo.cwd,
            "worktree_root": repo.worktree_root,
            "scope": scope_used,
            "total": len(cands),
            "sessions": [
                {
                    "agent": c.agent,
                    "session_id": c.session_id,
                    "age": format_age(int(c.mtime)),
                    "mtime": int(c.mtime),
                    "match_scope": c.match_scope,
                    "cwd": c.cwd,
                    "branch": c.branch or c.worktree_branch,
                    "title": redact_text(c.title, raw=args.raw),
                    "path": c.path,
                }
                for c in shown
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    if not shown:
        print(
            f"No recent sessions found (scope={scope_used}, hours={args.hours:g}). "
            "Try --repo, --all, or --hours 0.",
            file=sys.stderr,
        )
        return 1

    if scope_used == "sibling-worktree-fallback":
        print(
            f"# No other sessions in {repo.worktree_root or repo.cwd}; "
            "showing sibling worktrees in the same repo:",
            file=sys.stderr,
        )
    for c in shown:
        br = c.branch or c.worktree_branch or "-"
        scope_tag = "" if c.match_scope == "exact-worktree" else f" [{c.match_scope}]"
        title = redact_text(c.title, raw=args.raw)
        print(
            f"{c.agent:11s}  {format_age(int(c.mtime)):>9s}  {c.session_id[:8]}  "
            f"{br:24s}  {title}{scope_tag}"
        )
    if len(cands) > len(shown):
        print(f"... ({len(cands) - len(shown)} more; pass --limit {len(cands)})", file=sys.stderr)
    return 0


VALID_DEFAULT_HARNESSES = ("claude", "omp")


def _overlay_env_var(var_name: str, home: Path) -> str:
    """Read `var_name` from `<overlay>/env` following bin/hov-omp's HOV_STACK_OVERLAY/XDG rules."""
    xdg = os.environ.get("XDG_CONFIG_HOME") or ""
    base = xdg if os.path.isabs(xdg) else os.path.join(str(home), ".config")
    overlay = os.environ.get("HOV_STACK_OVERLAY") or os.path.join(base, "hov-stack")
    if not os.path.isabs(overlay):
        return ""
    env_file = Path(overlay) / "env"
    try:
        lines = env_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    found = ""
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[7:].strip()
        key, sep, val = s.partition("=")
        if sep and key.strip() == var_name:
            v = val.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            else:
                v = v.split("#", 1)[0].strip()
            found = v
    return found


def resolve_default_harness(home: Path | None = None) -> str:
    """Resolve default target harness from HOV_DEFAULT_HARNESS env or `<overlay>/env` (plan U17); defaults to claude."""
    if "HOV_DEFAULT_HARNESS" in os.environ:
        raw = os.environ["HOV_DEFAULT_HARNESS"].strip().lower()
    else:
        raw = _overlay_env_var("HOV_DEFAULT_HARNESS", home or Path.home()).strip().lower()
    if not raw:
        return "claude"
    if raw in VALID_DEFAULT_HARNESSES:
        return raw
    raise ValueError(
        f"session-handoff: unknown HOV_DEFAULT_HARNESS={raw!r}; "
        f"valid values are: {', '.join(VALID_DEFAULT_HARNESSES)}"
    )


def _pick_session(
    home: Path,
    repo: RepoContext,
    args: argparse.Namespace,
    *,
    agent: str | None,
    prefix: str,
    label: str,
    ambiguous_hint: str,
) -> tuple[SessionCandidate | None, int]:
    """The session `prefix` names, else the newest in scope, with 0. Else None and the exit status after
    saying why on stderr: 2 for a prefix several sessions share, 1 for no match. Used by pack and import-omp."""
    exclude = set() if (args.include_self or prefix) else current_own_session_ids(args.exclude_session)
    cands, scope_used = select_candidates(
        home,
        repo,
        agent=agent,
        hours=args.hours,
        include_repo=args.repo,
        include_all=args.all,
        exclude_ids=exclude,
        session_prefix=prefix,
        max_all_results=1 if (args.all and not prefix) else 0,
        stop_after_exact=1 if (not args.all and not args.repo and not prefix) else 0,
    )
    if cands:
        if prefix and len(cands) > 1:
            exact_id = [c for c in cands if c.session_id.lower() == prefix.lower()]
            if len(exact_id) == 1:
                return exact_id[0], 0
            matches = ", ".join(f"{c.agent}:{c.session_id[:12]}" for c in cands[:5])
            print(
                f"session-handoff: ambiguous session prefix {prefix!r} ({matches}); {ambiguous_hint}",
                file=sys.stderr,
            )
            return None, 2
        return cands[0], 0
    chosen: SessionCandidate | None = None
    if prefix:
        archive_dir = Path(os.path.expanduser(args.archive_dir)) if args.archive_dir else default_archive_dir(home)
        chosen = lookup_in_archive(archive_dir, prefix, agent_filter=agent)
    if chosen is None:
        hint = (
            f"{label} {prefix!r} not found in live transcripts or archive"
            if prefix
            else f"no matching {label} found (scope={scope_used}, hours={args.hours:g}); try --repo or --all"
        )
        print(f"session-handoff: {hint}", file=sys.stderr)
        return None, 1
    return chosen, 0


def _import_into_omp(chosen: SessionCandidate, cwd: str, as_json: bool) -> str | None:
    """Import a live Claude Code session into omp and print the result; None when it was imported, else why not."""
    if chosen.source != "live":
        return "archived session cannot be imported directly into omp"
    ok, stdout, stderr = import_claude_to_omp(chosen.path, cwd)
    if not ok:
        return stderr
    if as_json:
        print(
            json.dumps(
                {
                    "imported": True,
                    "source": chosen.path,
                    "session_id": chosen.session_id,
                    "cwd": cwd,
                    "stdout": stdout.strip(),
                    "stderr": stderr.strip(),
                },
                indent=2,
            )
        )
    else:
        sys.stdout.write(stdout if stdout else f"Imported {chosen.path} into omp\n")
    return None


def _write_pack(
    chosen: SessionCandidate, repo: RepoContext, args: argparse.Namespace, import_error: str | None = None
) -> int:
    """Print the handoff pack for `chosen`. After a failed omp import, its JSON says so (imported false)."""
    result = render_pack(
        parse_session(chosen),
        repo,
        max_chars=args.max_chars,
        include_git=not args.no_git,
        raw=args.raw,
    )
    if args.json:
        if import_error is not None:
            result["imported"] = False
            result["import_error"] = import_error
        print(json.dumps(result, indent=2))
    else:
        sys.stdout.write(result["markdown"])
    return 0


def _import_or_pack(chosen: SessionCandidate, repo: RepoContext, args: argparse.Namespace) -> int:
    """Import `chosen` into omp; when that cannot be done, say why and print a handoff pack instead."""
    import_error = _import_into_omp(chosen, canon_path(args.cwd), args.json)
    if import_error is None:
        return 0
    print(f"session-handoff: omp import failed ({import_error}); falling back to handoff pack", file=sys.stderr)
    return _write_pack(chosen, repo, args, import_error)


def cmd_pack(args: argparse.Namespace) -> int:
    home = Path(os.path.expanduser(args.home))
    if getattr(args, "pack_only", False):
        target_harness = "claude"
    elif getattr(args, "to_omp", False):
        target_harness = "omp"
    elif getattr(args, "target_harness", None):
        target_harness = args.target_harness
    else:
        try:
            target_harness = resolve_default_harness(home)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    repo = inspect_repo(args.cwd)
    chosen, rc = _pick_session(
        home,
        repo,
        args,
        agent=normalize_agent(args.agent),
        prefix=args.session_id or "",
        label="session",
        ambiguous_hint="pass more characters or --agent.",
    )
    if chosen is None:
        return rc
    if target_harness == "omp" and chosen.agent == "claude":
        return _import_or_pack(chosen, repo, args)
    return _write_pack(chosen, repo, args)


def resolve_omp_bin() -> str | None:
    override = os.environ.get("HOV_OMP_BIN", "").strip()
    if override:
        return shutil.which(override) or (
            override if os.path.isfile(override) and os.access(override, os.X_OK) else None
        )
    return shutil.which("hov-omp") or shutil.which("omp")


def import_claude_to_omp(jsonl_path: str, cwd: str) -> tuple[bool, str, str]:
    omp_bin = resolve_omp_bin()
    if not omp_bin:
        return False, "", "omp binary not found (checked HOV_OMP_BIN, hov-omp, omp)"
    try:
        res = subprocess.run(
            [omp_bin, "session", "import-claude", jsonl_path, "--cwd", cwd],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, "", str(exc)
    if res.returncode == 0:
        return True, res.stdout, res.stderr
    return False, res.stdout, (res.stderr or res.stdout or f"exit {res.returncode}").strip()


def cmd_import_omp(args: argparse.Namespace) -> int:
    home = Path(os.path.expanduser(args.home))
    repo = inspect_repo(args.cwd)
    target = args.target
    expanded = os.path.expanduser(target)
    if target and os.path.isfile(expanded):
        try:
            st = os.stat(expanded)
        except OSError as exc:
            print(f"session-handoff: cannot stat {expanded}: {exc}", file=sys.stderr)
            return 1
        chosen: SessionCandidate | None = _probe_claude_file(os.path.abspath(expanded), st) or SessionCandidate(
            agent="claude",
            session_id=Path(expanded).stem,
            path=os.path.abspath(expanded),
            mtime=st.st_mtime,
            size=st.st_size,
        )
    else:
        chosen, rc = _pick_session(
            home,
            repo,
            args,
            agent="claude",
            prefix=target or "",
            label="claude session",
            ambiguous_hint="pass more characters.",
        )
        if chosen is None:
            return rc
    return _import_or_pack(chosen, repo, args)

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="session-handoff.py",
        description="Live-tail cross-harness handoff packs across Claude Code, Codex, Antigravity, and OMP.",
    )
    p.add_argument("--home", default=str(Path.home()), help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--cwd", default=os.getcwd(), help="target directory (default: current directory)")
        sp.add_argument("--repo", action="store_true", help="include sibling worktrees of the same git repo")
        sp.add_argument("--all", action="store_true", help="search across all workspaces on this machine")
        sp.add_argument("--agent", help="filter by harness: claude, codex, antigravity, omp (aliases: agy, neon, oh-my-pi)")
        sp.add_argument("--hours", type=float, default=DEFAULT_HOURS, help="lookback window in hours (0 = no cutoff)")
        sp.add_argument("--exclude-session", action="append", default=[], help="session id to exclude")
        sp.add_argument("--include-self", action="store_true", help="do not exclude the calling session id")
        sp.add_argument("--raw", action="store_true", help="disable credential redaction (use with care)")
        sp.add_argument("--json", action="store_true", help="machine-readable JSON output")

    lp = sub.add_parser("list", help="list recent sessions for this worktree or repo")
    add_common(lp)
    lp.add_argument("--limit", type=int, default=DEFAULT_LIST_LIMIT, help="max rows to display")
    lp.set_defaults(func=cmd_list)

    pp = sub.add_parser("pack", help="render a deterministic Markdown handoff pack")
    pp.add_argument("session_id", nargs="?", default="", help="session id or unique prefix (optional)")
    pp.add_argument("--latest", action="store_true", help="explicitly pick the newest matching session")
    add_common(pp)
    pp.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="character budget for the pack")
    pp.add_argument("--no-git", action="store_true", help="omit live git status/log snapshot")
    pp.add_argument("--archive-dir", default="", help="override session-archive store path for pruned lookups")
    pp.add_argument("--to-omp", action="store_true", help="import a Claude session into omp via `omp session import-claude`, falling back to a handoff pack")
    pp.add_argument("--target-harness", choices=("claude", "omp"), default=None, help="override HOV_DEFAULT_HARNESS target for handoff (claude or omp)")
    pp.add_argument("--pack-only", action="store_true", help="always render the redacted Markdown handoff pack on stdout (skip omp import even when HOV_DEFAULT_HARNESS=omp)")
    pp.set_defaults(func=cmd_pack)

    ip = sub.add_parser("import-omp", help="import a Claude session into omp, falling back to a handoff pack")
    ip.add_argument("target", nargs="?", default="", help="Claude session id/prefix or path to a .jsonl transcript")
    add_common(ip)
    ip.add_argument("--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="character budget for fallback pack")
    ip.add_argument("--no-git", action="store_true", help="omit live git status/log snapshot on fallback")
    ip.add_argument("--archive-dir", default="", help="override session-archive store path for pruned lookups")
    ip.set_defaults(func=cmd_import_omp)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
