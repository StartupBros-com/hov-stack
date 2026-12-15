#!/usr/bin/env python3
"""Verified Gemini Deep Think (browser DOM) research packet CLI via Oracle.

Design invariants:
- Text-only inline source packaging: never passes `--file`, `--generate-image`,
  or `--edit-image` to Oracle, because Oracle's `selectGeminiExecutionMode`
  silently downgrades Deep Think to private HTTP cookie mode when attachments
  or image flags are present.
- Fail-closed mode verification: requires Oracle's captured log to prove
  `Using browser DOM automation for Deep Think` AND `Deep Think response received`,
  and refuses any run where Oracle logs a DOM-skip or fallback notice.
- Explicit blocked classification: sign-in redirects, missing Deep Think menu
  toggles, or unreachable Chrome CDP endpoints exit 4 (`blocked`) instead of
  silently switching models or billing surfaces.
- Per-endpoint exclusive `flock` locking: concurrent callers never collide on
  the same remote Chrome DevTools endpoint.
- Private capture boundary: packets carry `release_status: "private_capture"`
  and source git/SHA-256 provenance, keeping raw model commentary strictly
  separate from any public release ledger.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_CHROME = "127.0.0.1:9223"
DEFAULT_TIMEOUT_S = 900
DEFAULT_LOCK_WAIT_S = 15
DEFAULT_MAX_SOURCE_BYTES = 120_000
DEFAULT_MAX_TOTAL_BYTES = 400_000
TARGET_MODEL = "gemini-3-deep-think"
QUOTA_SURFACE = "google_ai_ultra_web"

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENDPOINT_RE = re.compile(r"^([A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\]):([0-9]{1,5})$")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}

DOM_START_MARKER = "Using browser DOM automation for Deep Think"
DOM_DONE_MARKER = "Deep Think response received"
ORACLE_CLI_DEEP_THINK_BUG_MARKER = "Gemini Deep Think is browser-only today"
DOWNGRADE_MARKERS = (
    "Deep Think DOM path skipped",
    "using HTTP/header fallback path",
    "Falling back to",
)
BLOCKED_PATTERNS = (
    ("sign_in_required", "showing a sign-in flow"),
    ("sign_in_required", "Waiting for Google sign-in"),
    ("sign_in_required", "Timed out waiting for Google sign-in"),
    ("deep_think_unavailable", "Unable to open Gemini tools menu"),
    ("deep_think_unavailable", 'Unable to select "Deep Think"'),
    ("deep_think_unavailable", "Deep Think did not appear selected"),
    ("ui_not_ready", "Timed out waiting for Gemini UI prompt input"),
)

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BLOCKED = 4
EXIT_BUSY = 5
EXIT_FAILED = 6


class UsageError(Exception):
    """Invalid caller input or disallowed flags."""


class BlockedError(Exception):
    """Environment/UI precondition prevents verified Deep Think execution."""

    def __init__(self, reason: str, category: str = "blocked"):
        super().__init__(reason)
        self.category = category


class BusyError(Exception):
    """Another caller already holds the per-endpoint browser lock."""


def _iso_utc(ts: float | None = None) -> str:
    if ts is None:
        ts = time.time()
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _state_dir() -> Path:
    raw = os.environ.get("DEEP_THINK_STATE_DIR")
    base = Path(raw) if raw else Path.home() / ".local" / "state" / "deep-think"
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    return base


def _oracle_bin() -> str | None:
    override = os.environ.get("DEEP_THINK_ORACLE_BIN")
    if override is not None:
        return override or None
    return shutil.which("oracle")


def resolve_oracle_executor_js(oracle_path: str) -> Path | None:
    """Locate @steipete/oracle's dist/src/gemini-web/executor.js from the CLI shim or binary."""
    override = os.environ.get("DEEP_THINK_ORACLE_EXECUTOR_JS")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    cli_path = Path(oracle_path)
    candidates: list[Path] = []
    try:
        resolved = cli_path.resolve()
        candidates.append(resolved)
        if resolved.is_file() and resolved.stat().st_size < 65536:
            text = resolved.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r"cmd-shim-target=(.+)", text)
            if m:
                candidates.insert(0, Path(m.group(1).strip()))
            m2 = re.search(r"(/[^'\"\s]+/node_modules/@steipete/oracle/dist/bin/oracle-cli\.js)", text)
            if m2:
                candidates.append(Path(m2.group(1)))
    except OSError:
        return None
    for cand in candidates:
        # cand is .../dist/bin/oracle-cli.js -> dist is cand.parents[1]
        for base in (cand.parent.parent, cand.parent):
            for rel in ("src/gemini-web/executor.js", "gemini-web/executor.js"):
                ex = base / rel
                if ex.is_file():
                    return ex
    return None


def _run_oracle_executor_workaround(
    executor_js: Path,
    *,
    host: str,
    port: int,
    timeout_s: int,
    prompt_file: Path,
    answer_file: Path,
    tmp_dir: Path,
    child_env: dict[str, str],
) -> tuple[int, str]:
    """Invoke Oracle's own createGeminiWebExecutor when oracle-cli.js rejects Deep Think in browser mode."""
    node = shutil.which("node")
    if not node:
        return 127, "[deep-think] node not found on PATH for Oracle executor workaround\n"
    runner_js = tmp_dir / "run_gemini_executor.mjs"
    runner_js.write_text(
        """import fs from "node:fs";
import { pathToFileURL } from "node:url";
const [executorPath, promptPath, answerPath, host, portStr, timeoutMsStr] = process.argv.slice(2);
const mod = await import(pathToFileURL(executorPath).href);
if (typeof mod.createGeminiWebExecutor !== "function") {
  throw new Error("createGeminiWebExecutor export not found");
}
const prompt = fs.readFileSync(promptPath, "utf8");
const exec = mod.createGeminiWebExecutor({ showThoughts: false });
const res = await exec({
  prompt,
  attachments: [],
  model: "gemini-3-pro-deep-think",
  config: {
    desiredModel: "gemini-3-deep-think",
    remoteChrome: { host, port: Number(portStr) },
    timeoutMs: Number(timeoutMsStr),
    keepBrowser: false,
    manualLogin: true,
  },
  log: (msg) => console.log(String(msg)),
});
const text = res?.answerMarkdown ?? res?.answerText ?? "";
fs.writeFileSync(answerPath, text, "utf8");
""",
        encoding="utf-8",
    )
    cmd = [
        node,
        str(runner_js),
        str(executor_js),
        str(prompt_file),
        str(answer_file),
        host,
        str(port),
        str(timeout_s * 1000),
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s + 90,
            env=child_env,
            check=False,
        )
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return proc.returncode, out
    except subprocess.TimeoutExpired as exc:
        out_s = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        err_s = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return 124, out_s + "\n" + err_s + f"\n[deep-think] timed out after {timeout_s + 90}s\n"


def parse_endpoint(raw: str, *, allow_remote_host: bool = False) -> tuple[str, int, str]:
    """Validate HOST:PORT for Chrome CDP, defaulting to loopback-only."""
    val = (raw or "").strip()
    m = ENDPOINT_RE.fullmatch(val)
    if not m:
        raise UsageError(f"invalid --remote-chrome endpoint {raw!r}; expected HOST:PORT (e.g. 127.0.0.1:9223)")
    host, port_s = m.group(1), m.group(2)
    port = int(port_s)
    if not 1 <= port <= 65535:
        raise UsageError(f"invalid --remote-chrome port {port}; expected 1..65535")
    if not allow_remote_host and host.lower() not in LOOPBACK_HOSTS:
        raise UsageError(
            f"refusing non-loopback Chrome endpoint {host!r}; pass --allow-remote-host if intended"
        )
    return host, port, f"{host}:{port}"


def probe_cdp(host: str, port: int, timeout_s: float = 3.0) -> dict[str, Any]:
    """Read /json/version from Chrome CDP without mutating tabs."""
    url = f"http://{host}:{port}/json/version"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                raise BlockedError(f"Chrome CDP {host}:{port} answered HTTP {resp.status}", "cdp_unreachable")
            data = json.loads(resp.read().decode("utf-8"))
    except BlockedError:
        raise
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise BlockedError(
            f"Chrome CDP endpoint {host}:{port} is not reachable ({exc})",
            "cdp_unreachable",
        ) from exc
    if not isinstance(data, dict) or not data.get("Browser"):
        raise BlockedError(f"Chrome CDP {host}:{port} returned unexpected version payload", "cdp_unreachable")
    return {
        "browser": str(data.get("Browser")),
        "protocol_version": str(data.get("Protocol-Version") or ""),
        "endpoint": f"{host}:{port}",
    }


def _git_info(path: Path) -> dict[str, Any] | None:
    """Return {repo_name, commit, dirty, rel_path} if `path` is inside a git repo."""
    parent = path.parent if path.is_file() else path
    proc = subprocess.run(
        ["git", "-C", str(parent), "rev-parse", "--show-toplevel", "HEAD"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if proc.returncode != 0:
        return None
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    top = Path(lines[0]).resolve()
    commit = lines[1]
    try:
        rel = path.resolve().relative_to(top).as_posix()
    except ValueError:
        rel = path.name
    st = subprocess.run(
        ["git", "-C", str(top), "status", "--porcelain", "--", rel],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    dirty = bool(st.returncode == 0 and st.stdout.strip())
    return {
        "repo": top.name,
        "commit": commit,
        "dirty": dirty,
        "rel_path": rel,
    }


def load_sources(
    source_paths: list[str],
    *,
    max_source_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], str]]]:
    """Read, validate, hash, and prepare UTF-8 source files for text-only inline submission."""
    metas: list[dict[str, Any]] = []
    inlined: list[tuple[dict[str, Any], str]] = []
    total = 0
    seen: set[Path] = set()
    for raw in source_paths:
        p = Path(raw).expanduser()
        if not p.exists():
            raise UsageError(f"--source does not exist: {raw}")
        resolved = p.resolve()
        if not resolved.is_file():
            raise UsageError(f"--source must be a regular file: {raw}")
        if resolved in seen:
            continue
        seen.add(resolved)
        data = resolved.read_bytes()
        if b"\x00" in data[:8192]:
            raise UsageError(f"--source appears binary (cannot inline text-only): {raw}")
        if len(data) > max_source_bytes:
            raise UsageError(
                f"--source {raw} is {len(data)} bytes (limit {max_source_bytes}); "
                "extract the relevant slice or raise --max-source-bytes"
            )
        total += len(data)
        if total > max_total_bytes:
            raise UsageError(
                f"combined --source size ({total} bytes) exceeds --max-total-bytes ({max_total_bytes})"
            )
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UsageError(f"--source is not valid UTF-8 text: {raw}") from exc
        git_meta = _git_info(resolved)
        label = f"{git_meta['repo']}:{git_meta['rel_path']}" if git_meta else resolved.name
        meta = {
            "label": label,
            "path": str(resolved),
            "size_bytes": len(data),
            "sha256": _sha256_bytes(data),
            "git_repo": git_meta["repo"] if git_meta else None,
            "git_commit": git_meta["commit"] if git_meta else None,
            "git_dirty": git_meta["dirty"] if git_meta else None,
        }
        metas.append(meta)
        inlined.append((meta, text))
    return metas, inlined


def assemble_prompt(base_prompt: str, inlined: list[tuple[dict[str, Any], str]]) -> str:
    """Build one text-only prompt with explicit SHA-256 source fences (no --file attachments)."""
    parts = [base_prompt.strip()]
    if inlined:
        parts.append(
            "\n\n---\n"
            "GROUNDING SOURCES (inline text; cite source labels and quote exact claims "
            "when making recommendations, and flag any assumption not backed by these files):"
        )
        for meta, text in inlined:
            rev = f" commit={meta['git_commit'][:12]}" if meta.get("git_commit") else ""
            dirty = " (dirty)" if meta.get("git_dirty") else ""
            parts.append(
                f"\n### SOURCE: {meta['label']} (sha256={meta['sha256'][:16]}{rev}{dirty})\n"
                f"```text\n{text.rstrip()}\n```"
            )
    return "\n".join(parts).strip() + "\n"


def _default_out_dir(run_id: str) -> Path:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip()) / ".claude" / "deliverables" / "deep-think" / run_id
    return Path.home() / ".claude" / "deliverables" / "deep-think" / run_id


@contextlib.contextmanager
def endpoint_lock(host: str, port: int, wait_s: float = DEFAULT_LOCK_WAIT_S):
    """Exclusive flock per Chrome CDP endpoint so concurrent callers never fight over tabs."""
    locks_dir = _state_dir() / "locks"
    locks_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"{host}_{port}")
    lock_path = locks_dir / f"{safe}.lock"
    deadline = time.monotonic() + max(0.0, float(wait_s))
    acquired = False
    with open(lock_path, "a+", encoding="utf-8") as fh:
        try:
            while True:
                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    acquired = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise BusyError(
                            f"Chrome endpoint {host}:{port} is locked by another deep-think run "
                            f"(waited {wait_s}s; see {lock_path})"
                        )
                    time.sleep(0.2)
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps({"pid": os.getpid(), "started_at": _iso_utc()}) + "\n")
            fh.flush()
            yield lock_path
        finally:
            if acquired:
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def verify_oracle_log(combined_log: str, rc: int, answer_text: str) -> tuple[str, bool, str | None]:
    """Fail-closed classification of Oracle's Gemini Deep Think execution log.

    Returns `(state, verified_deep_think_dom, reason)`.
    """
    for marker in DOWNGRADE_MARKERS:
        if marker in combined_log:
            return (
                "failed",
                False,
                f"oracle downgraded away from Gemini Deep Think DOM path ({marker!r})",
            )
    for category, pattern in BLOCKED_PATTERNS:
        if pattern in combined_log:
            hint = (
                " (verify Chrome is signed into gemini.google.com on the AI Ultra account)"
                if category == "deep_think_unavailable"
                else ""
            )
            return (
                "blocked",
                False,
                f"Gemini Deep Think UI blocked ({category}: {pattern}){hint}",
            )
    saw_dom = DOM_START_MARKER in combined_log
    saw_done = DOM_DONE_MARKER in combined_log
    if rc != 0:
        tail = [ln.strip() for ln in combined_log.splitlines() if ln.strip()][-3:]
        snippet = " | ".join(tail)[:300]
        return ("failed", False, f"oracle exited {rc}: {snippet}")
    if not saw_dom or not saw_done:
        missing = [
            name
            for name, ok in ((DOM_START_MARKER, saw_dom), (DOM_DONE_MARKER, saw_done))
            if not ok
        ]
        return (
            "failed",
            False,
            f"Deep Think DOM execution unverified (missing log marker: {', '.join(missing)})",
        )
    if not answer_text.strip():
        return ("failed", False, "oracle exited 0 but wrote an empty answer")
    return ("succeeded", True, None)


def render_packet_markdown(
    *,
    title: str,
    receipt: dict[str, Any],
    quota_surface: str,
    prompt_text: str,
    answer_text: str,
) -> str:
    """Format a source-linked private research packet with explicit provenance header."""
    lines = [
        f"# {title}",
        "",
        "## Provenance",
        "",
        f"- **Run ID:** `{receipt['run_id']}`",
        f"- **Release status:** `{receipt['release_status']}` (not auto-published to `research-hub`)",
        f"- **Requested model:** `{receipt['requested_model']}`",
        f"- **Verified execution mode:** `{receipt['actual_mode']}` (`verified_deep_think_dom={receipt['verified_deep_think_dom']}`)",
        f"- **Quota surface:** `{quota_surface}`",
        f"- **Project:** `{receipt.get('project') or 'unspecified'}`",
        f"- **Timestamp (UTC):** `{receipt['started_at']}` → `{receipt['finished_at']}` ({receipt['duration_seconds']}s)",
        f"- **Answer SHA-256:** `{receipt['answer_sha256']}`",
        "",
    ]
    sources = receipt.get("sources") or []
    if sources:
        lines.extend(
            [
                "### Grounding sources",
                "",
                "| Source | Commit | Dirty | Bytes | SHA-256 (prefix) |",
                "|---|---|---|---:|---|",
            ]
        )
        for src in sources:
            commit = f"`{src['git_commit'][:12]}`" if src.get("git_commit") else "—"
            dirty = "yes" if src.get("git_dirty") else ("no" if src.get("git_commit") else "—")
            lines.append(
                f"| `{src['label']}` | {commit} | {dirty} | {src['size_bytes']} | `{src['sha256'][:16]}` |"
            )
        lines.append("")
    lines.extend(
        [
            "## Prompt",
            "",
            prompt_text.strip(),
            "",
            "## Deep Think Analysis",
            "",
            answer_text.strip(),
            "",
        ]
    )
    return "\n".join(lines)


def cmd_check(args: argparse.Namespace) -> int:
    host, port, endpoint = parse_endpoint(args.remote_chrome, allow_remote_host=args.allow_remote_host)
    oracle = _oracle_bin()
    doc: dict[str, Any] = {
        "oracle_bin": oracle,
        "oracle_version": None,
        "chrome_endpoint": endpoint,
        "chrome_reachable": False,
        "browser": None,
        "ready": False,
        "reason": None,
    }
    if oracle:
        v = subprocess.run([oracle, "--version"], capture_output=True, text=True, timeout=10, check=False)
        if v.returncode == 0:
            doc["oracle_version"] = v.stdout.strip().splitlines()[-1] if v.stdout.strip() else None
    else:
        doc["reason"] = "oracle CLI not found on PATH"
    if not args.skip_probe:
        try:
            info = probe_cdp(host, port)
            doc["chrome_reachable"] = True
            doc["browser"] = info["browser"]
        except BlockedError as exc:
            doc["reason"] = str(exc)
    else:
        doc["chrome_reachable"] = True
    doc["ready"] = bool(oracle and doc["chrome_reachable"])
    if args.json:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        status = "READY" if doc["ready"] else f"BLOCKED ({doc['reason']})"
        print(f"deep-think check: {status} | oracle={doc['oracle_version']} | chrome={endpoint} ({doc['browser']})")
    return EXIT_OK if doc["ready"] else EXIT_BLOCKED


def cmd_run(args: argparse.Namespace) -> int:
    if bool(args.prompt) == bool(args.prompt_file):
        raise UsageError("provide exactly one of --prompt or --prompt-file")
    if args.prompt_file:
        pf = Path(args.prompt_file).expanduser()
        if not pf.is_file():
            raise UsageError(f"--prompt-file does not exist: {args.prompt_file}")
        base_prompt = pf.read_text(encoding="utf-8").strip()
    else:
        base_prompt = args.prompt.strip()
    if not base_prompt:
        raise UsageError("prompt must not be empty")
    if not 30 <= args.timeout <= 3600:
        raise UsageError("--timeout must be between 30 and 3600 seconds")

    host, port, endpoint = parse_endpoint(args.remote_chrome, allow_remote_host=args.allow_remote_host)

    run_id = args.run_id or f"dt-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    if not RUN_ID_RE.fullmatch(run_id) or ".." in run_id:
        raise UsageError(f"invalid --run-id {run_id!r}")

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else _default_out_dir(run_id)
    receipt_path = out_dir / "receipt.json"
    if receipt_path.exists():
        raise UsageError(f"refusing to overwrite existing receipt: {receipt_path}; choose a new --run-id or --out-dir")

    source_metas, inlined = load_sources(
        args.source,
        max_source_bytes=args.max_source_bytes,
        max_total_bytes=args.max_total_bytes,
    )
    assembled_prompt = assemble_prompt(base_prompt, inlined)
    prompt_sha256 = _sha256_bytes(assembled_prompt.encode("utf-8"))

    oracle = _oracle_bin()
    if not oracle:
        raise BlockedError("oracle CLI not found on PATH; install @steipete/oracle", "missing_oracle")

    cdp_info = (
        {"browser": "probe-skipped", "protocol_version": "", "endpoint": endpoint}
        if args.skip_probe
        else probe_cdp(host, port)
    )

    title = args.title or f"Deep Think Research Packet ({run_id})"
    cmd = [
        oracle,
        "--engine",
        "browser",
        "--remote-chrome",
        endpoint,
        "--model",
        TARGET_MODEL,
        "--verbose",
        "--browser-timeout",
        f"{args.timeout}s",
        "--write-output",
        "<answer.md>",
        "--prompt",
        "<inlined-prompt>",
    ]

    if args.dry_run:
        preview = {
            "dry_run": True,
            "run_id": run_id,
            "title": title,
            "project": args.project,
            "requested_model": TARGET_MODEL,
            "billing_surface": QUOTA_SURFACE,
            "chrome_endpoint": endpoint,
            "browser": cdp_info["browser"],
            "out_dir": str(out_dir),
            "prompt_bytes": len(assembled_prompt.encode("utf-8")),
            "prompt_sha256": prompt_sha256,
            "sources": source_metas,
            "oracle_argv_template": cmd,
            "release_status": "private_capture",
        }
        print(json.dumps(preview, indent=2, sort_keys=True))
        return EXIT_OK

    started_ts = time.time()
    started_at = _iso_utc(started_ts)
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_path = out_dir / "oracle.log"
    packet_path = out_dir / "packet.md"
    answer_path = out_dir / "answer.md"

    oracle_transport = "cli"
    with (
        endpoint_lock(host, port, wait_s=args.lock_wait),
        tempfile.TemporaryDirectory(prefix="deep-think-", dir=str(out_dir)) as tmp_dir,
    ):
        tmp_path = Path(tmp_dir)
        tmp_answer = tmp_path / "answer.md"
        tmp_prompt = tmp_path / "prompt.txt"
        tmp_prompt.write_text(assembled_prompt, encoding="utf-8")
        real_cmd = [
            oracle,
            "--engine",
            "browser",
            "--remote-chrome",
            endpoint,
            "--model",
            TARGET_MODEL,
            "--verbose",
            "--browser-timeout",
            f"{args.timeout}s",
            "--write-output",
            str(tmp_answer),
            "--prompt",
            assembled_prompt,
        ]
        child_env = dict(os.environ)
        child_env["ORACLE_BROWSER_ALLOW_COOKIE_ERRORS"] = "1"
        try:
            proc = subprocess.run(
                real_cmd,
                capture_output=True,
                text=True,
                timeout=args.timeout + 90,
                env=child_env,
                check=False,
            )
            rc = proc.returncode
            combined_log = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        except subprocess.TimeoutExpired as exc:
            rc = 124
            out_s = (
                exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, bytes)
                else (exc.stdout or "")
            )
            err_s = (
                exc.stderr.decode("utf-8", errors="replace")
                if isinstance(exc.stderr, bytes)
                else (exc.stderr or "")
            )
            combined_log = out_s + "\n" + err_s + f"\n[deep-think] timed out after {args.timeout + 90}s\n"

        # Work around upstream @steipete/oracle CLI parser bug where `oracle-cli.js`
        # runs `resolveApiModel` on gemini-3-deep-think even with `--engine browser`.
        if rc != 0 and ORACLE_CLI_DEEP_THINK_BUG_MARKER in combined_log:
            ex_js = resolve_oracle_executor_js(oracle)
            if ex_js is not None:
                oracle_transport = "executor_module_workaround"
                rc, mod_log = _run_oracle_executor_workaround(
                    ex_js,
                    host=host,
                    port=port,
                    timeout_s=args.timeout,
                    prompt_file=tmp_prompt,
                    answer_file=tmp_answer,
                    tmp_dir=tmp_path,
                    child_env=child_env,
                )
                combined_log = (
                    combined_log
                    + "\n[deep-think] oracle CLI hit browser-only parser bug; invoked Oracle gemini-web executor directly\n"
                    + mod_log
                )

        log_path.write_text(combined_log, encoding="utf-8")
        answer_text = tmp_answer.read_text(encoding="utf-8") if tmp_answer.is_file() else ""

    finished_ts = time.time()
    finished_at = _iso_utc(finished_ts)
    duration_s = round(finished_ts - started_ts, 2)

    state, verified_dom, reason = verify_oracle_log(combined_log, rc, answer_text)
    actual_mode = "gemini_deep_think_dom" if verified_dom else ("blocked" if state == "blocked" else "unverified")

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "title": title,
        "project": args.project,
        "state": state,
        "requested_model": TARGET_MODEL,
        "actual_model": TARGET_MODEL if verified_dom else None,
        "actual_mode": actual_mode,
        "verified_deep_think_dom": verified_dom,
        "billing_surface": QUOTA_SURFACE,
        "chrome_endpoint": endpoint,
        "browser": cdp_info["browser"],
        "oracle_transport": oracle_transport,
        "oracle_returncode": rc,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_s,
        "prompt_sha256": prompt_sha256,
        "sources": source_metas,
        "answer_path": None,
        "answer_sha256": None,
        "packet_path": None,
        "packet_sha256": None,
        "log_path": str(log_path),
        "release_status": "private_capture",
        "reason": reason,
    }

    if state == "succeeded":
        answer_bytes = answer_text.encode("utf-8")
        answer_path.write_bytes(answer_bytes)
        receipt["answer_path"] = str(answer_path)
        receipt["answer_sha256"] = _sha256_bytes(answer_bytes)
        packet_md = render_packet_markdown(
            title=title,
            receipt=receipt,
            quota_surface=QUOTA_SURFACE,
            prompt_text=base_prompt,
            answer_text=answer_text,
        )
        packet_bytes = packet_md.encode("utf-8")
        packet_path.write_bytes(packet_bytes)
        receipt["packet_path"] = str(packet_path)
        receipt["packet_sha256"] = _sha256_bytes(packet_bytes)

    receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(receipt, indent=2, sort_keys=True))
    else:
        if state == "succeeded":
            print(
                f"deep-think {run_id}: SUCCEEDED ({duration_s}s, verified DOM)\n"
                f"  packet:  {packet_path}\n"
                f"  receipt: {receipt_path}"
            )
        else:
            print(
                f"deep-think {run_id}: {state.upper()} ({reason})\n"
                f"  receipt: {receipt_path}\n"
                f"  log:     {log_path}",
                file=sys.stderr,
            )

    if state == "succeeded":
        return EXIT_OK
    if state == "blocked":
        return EXIT_BLOCKED
    return EXIT_FAILED


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="deep-think",
        description="Run verified Gemini Deep Think (browser DOM) research packets via Oracle.",
    )
    sub = p.add_subparsers(dest="subcommand", required=True)

    p_check = sub.add_parser("check", help="Check Oracle CLI and Chrome CDP reachability.")
    p_check.add_argument(
        "--remote-chrome",
        default=os.environ.get("DEEP_THINK_CHROME", DEFAULT_CHROME),
        help=f"Chrome DevTools HOST:PORT (default: {DEFAULT_CHROME})",
    )
    p_check.add_argument("--allow-remote-host", action="store_true", help="Allow non-loopback CDP host.")
    p_check.add_argument("--skip-probe", action="store_true", help=argparse.SUPPRESS)
    p_check.add_argument("--json", action="store_true", help="Emit JSON output.")
    p_check.set_defaults(func=cmd_check)

    p_run = sub.add_parser("run", help="Run one verified Gemini Deep Think research packet.")
    p_run.add_argument("-p", "--prompt", help="Research or counter-analysis prompt text.")
    p_run.add_argument("--prompt-file", help="Read prompt text from a UTF-8 file.")
    p_run.add_argument("--title", help="Markdown title for packet.md.")
    p_run.add_argument("--project", help="Consuming project name (recorded in provenance).")
    p_run.add_argument(
        "--source",
        action="append",
        default=[],
        help="Repeatable UTF-8 source file to hash and inline text-only into the prompt.",
    )
    p_run.add_argument("--max-source-bytes", type=int, default=DEFAULT_MAX_SOURCE_BYTES)
    p_run.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)
    p_run.add_argument(
        "--remote-chrome",
        default=os.environ.get("DEEP_THINK_CHROME", DEFAULT_CHROME),
        help=f"Chrome DevTools HOST:PORT (default: {DEFAULT_CHROME})",
    )
    p_run.add_argument("--allow-remote-host", action="store_true", help="Allow non-loopback CDP host.")
    p_run.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S, help="Browser timeout in seconds (30..3600).")
    p_run.add_argument("--lock-wait", type=float, default=DEFAULT_LOCK_WAIT_S, help="Seconds to wait for endpoint lock.")
    p_run.add_argument("--run-id", help="Explicit run id (alphanumeric, . _ -).")
    p_run.add_argument("--out-dir", help="Output directory for packet.md and receipt.json.")
    p_run.add_argument("--dry-run", action="store_true", help="Validate inputs and print plan without calling Oracle.")
    p_run.add_argument("--skip-probe", action="store_true", help=argparse.SUPPRESS)
    p_run.add_argument("--json", action="store_true", help="Emit JSON receipt on stdout.")
    p_run.set_defaults(func=cmd_run)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        return int(args.func(args))
    except UsageError as exc:
        print(f"deep-think: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except BlockedError as exc:
        print(f"deep-think: blocked ({exc.category}): {exc}", file=sys.stderr)
        return EXIT_BLOCKED
    except BusyError as exc:
        print(f"deep-think: busy: {exc}", file=sys.stderr)
        return EXIT_BUSY


if __name__ == "__main__":
    raise SystemExit(main())
