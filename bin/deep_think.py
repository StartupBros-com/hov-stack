#!/usr/bin/env python3
"""Verified Gemini 4 Ultra (browser DOM) research packet CLI via native CDP.

Design invariants:
- Native Chrome DevTools Protocol (CDP) driver (`bin/deep_think_cdp.mjs`, Node >= 22):
  opens and always closes its own dedicated browser tab (`Target.createTarget` /
  `Target.closeTarget`), auto-discovers (or targets explicit `--account-index`) the
  signed-in Google AI Ultra `/u/N/app` session, and uses Temporary Chat by default.
- Text-only inline source packaging: hashes every UTF-8 `--source` file (SHA-256 + git
  commit/dirty provenance) and inlines it directly into the prompt.
- Fail-closed mode verification: requires the browser driver to select AND independently
  re-verify both the requested Gemini 4 model (`carbon`|`neon`|`hydrogen`) and thinking
  level (`high`|`medium`|`low`) via DOM `aria-label` + `aria-checked="true"` before
  submitting, refusing any silent downgrade or unverified response.
- Explicit blocked classification: sign-in redirects, non-Ultra tiers, missing UI
  controls, or unreachable Chrome CDP endpoints exit 4 (`blocked`) instead of silently
  switching models or quota surfaces.
- Per-endpoint exclusive `flock` locking: concurrent callers never collide on the same
  remote Chrome DevTools endpoint.
- Private capture boundary: packets carry `release_status: "private_capture"` and
  source SHA-256 provenance, keeping raw model commentary strictly separate from any
  public release ledger.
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
DEFAULT_MODEL = "carbon"
DEFAULT_THINKING = "high"
QUOTA_SURFACE = "google_ai_ultra_web"

MODEL_IDS: dict[str, str] = {
    "carbon": "gemini-4-carbon",
    "neon": "gemini-4-neon",
    "hydrogen": "gemini-4-hydrogen",
}
THINKING_LEVELS = ("high", "medium", "low")

RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENDPOINT_RE = re.compile(r"^([A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\]):([0-9]{1,5})$")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_BLOCKED = 4
EXIT_BUSY = 5
EXIT_FAILED = 6


class UsageError(Exception):
    """Invalid caller input or disallowed flags."""


class BlockedError(Exception):
    """Environment/UI precondition prevents verified Gemini Ultra DOM execution."""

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


def _node_bin() -> str | None:
    override = os.environ.get("DEEP_THINK_NODE_BIN")
    if override is not None:
        return override or None
    return shutil.which("node")


def _cdp_driver_path() -> Path:
    override = os.environ.get("DEEP_THINK_CDP_DRIVER")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "deep_think_cdp.mjs"


def _probe_node_runtime(node_bin: str) -> tuple[str | None, bool, str | None]:
    """Return `(version, has_native_ws, error_reason)` for the Node binary."""
    proc = subprocess.run(
        [
            node_bin,
            "-e",
            "console.log(JSON.stringify({version: process.version, ws: typeof globalThis.WebSocket === 'function', fetch: typeof globalThis.fetch === 'function'}))",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0:
        return None, False, f"node runtime check failed (exit {proc.returncode})"
    try:
        info = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None, False, "node runtime check returned unexpected output"
    ver = str(info.get("version") or "")
    ok = bool(info.get("ws") and info.get("fetch"))
    if not ok:
        return ver, False, f"node {ver} lacks native WebSocket/fetch (Node >= 22 required)"
    return ver, True, None


def parse_endpoint(raw: str, *, allow_remote_host: bool = False) -> tuple[str, int, str]:
    """Validate HOST:PORT for Chrome CDP, defaulting to loopback-only."""
    val = (raw or "").strip()
    m = ENDPOINT_RE.fullmatch(val)
    if not m:
        raise UsageError(
            f"invalid --remote-chrome endpoint {raw!r}; expected HOST:PORT (e.g. 127.0.0.1:9223)"
        )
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
                raise BlockedError(
                    f"Chrome CDP {host}:{port} answered HTTP {resp.status}", "cdp_unreachable"
                )
            data = json.loads(resp.read().decode("utf-8"))
    except BlockedError:
        raise
    except (OSError, urllib.error.URLError, ValueError) as exc:
        raise BlockedError(
            f"Chrome CDP endpoint {host}:{port} is not reachable ({exc})",
            "cdp_unreachable",
        ) from exc
    if not isinstance(data, dict) or not data.get("Browser"):
        raise BlockedError(
            f"Chrome CDP {host}:{port} returned unexpected version payload", "cdp_unreachable"
        )
    return {
        "browser": str(data.get("Browser")),
        "protocol_version": str(data.get("Protocol-Version") or ""),
        "endpoint": f"{host}:{port}",
    }


def _git_info(path: Path) -> dict[str, Any] | None:
    """Return {repo, commit, dirty, rel_path} if `path` is inside a git repo."""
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
    """Build one text-only prompt with explicit SHA-256 source fences."""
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


def verify_driver_result(
    result_doc: dict[str, Any] | None,
    rc: int,
    *,
    requested_model_id: str,
    requested_thinking: str,
    require_ultra: bool,
    combined_log: str,
) -> tuple[str, bool, str | None]:
    """Fail-closed classification of the native Gemini 4 CDP driver result.

    Returns `(state, verified_mode_dom, reason)`.
    """
    if result_doc is None:
        tail = [ln.strip() for ln in combined_log.splitlines() if ln.strip()][-3:]
        snippet = " | ".join(tail)[:300]
        return ("failed", False, f"CDP driver exited {rc} without writing a result payload: {snippet}")

    status = str(result_doc.get("status") or "")
    category = str(result_doc.get("category") or "")
    reason = str(result_doc.get("reason") or "")

    if status == "blocked":
        detail = f"{category}: {reason}" if category and reason else (reason or category or "blocked")
        return ("blocked", False, f"Gemini web UI blocked ({detail})")

    if rc != 0 or status != "succeeded":
        detail = reason or f"CDP driver exited {rc} with status={status!r}"
        return ("failed", False, detail)

    if result_doc.get("verified_mode_dom") is not True:
        return ("failed", False, "Gemini mode DOM verification flag was not true")

    actual_model = str(result_doc.get("actual_model") or "")
    if actual_model != requested_model_id:
        return (
            "failed",
            False,
            f"model mismatch: requested {requested_model_id!r}, driver observed {actual_model!r}",
        )

    actual_thinking = str(result_doc.get("actual_thinking_level") or "")
    if actual_thinking != requested_thinking:
        return (
            "failed",
            False,
            f"thinking level mismatch: requested {requested_thinking!r}, driver observed {actual_thinking!r}",
        )

    actual_tier = str(result_doc.get("account_tier") or "")
    if require_ultra and actual_tier != "Ultra":
        return (
            "blocked",
            False,
            f"Gemini web UI blocked (ultra_tier_required: observed tier {actual_tier!r})",
        )

    if not str(result_doc.get("answer_markdown") or "").strip():
        return ("failed", False, "CDP driver exited 0 but captured an empty answer")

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
        f"- **Model:** `{receipt['actual_model']}` (`{receipt.get('verified_model_label') or 'unverified'}`)",
        f"- **Thinking level:** `{receipt['actual_thinking_level']}` (`{receipt.get('verified_thinking_label') or 'unverified'}`)",
        f"- **Verified DOM mode:** `{receipt['actual_mode']}` (`verified_mode_dom={receipt['verified_mode_dom']}`, account_index=`{receipt.get('account_index')}`, tier=`{receipt.get('account_tier')}`, temporary_chat=`{receipt.get('temporary_chat')}`)",
        f"- **Quota surface:** `{quota_surface}`",
        f"- **Project:** `{receipt.get('project') or 'unspecified'}`",
        f"- **Timestamp (UTC):** `{receipt['started_at']}` -> `{receipt['finished_at']}` ({receipt['duration_seconds']}s)",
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
    citations = receipt.get("citations") or []
    if citations:
        lines.extend(["### Web citations captured", ""])
        for cite in citations:
            lines.append(f"- [{cite.get('title') or cite.get('url')}]({cite.get('url')})")
        lines.append("")
    lines.extend(
        [
            "## Prompt",
            "",
            prompt_text.strip(),
            "",
            "## Gemini Analysis",
            "",
            answer_text.strip(),
            "",
        ]
    )
    return "\n".join(lines)


def cmd_check(args: argparse.Namespace) -> int:
    host, port, endpoint = parse_endpoint(
        args.remote_chrome, allow_remote_host=args.allow_remote_host
    )
    node = _node_bin()
    driver = _cdp_driver_path()
    doc: dict[str, Any] = {
        "node_bin": node,
        "node_version": None,
        "cdp_driver": str(driver),
        "cdp_driver_present": driver.is_file(),
        "chrome_endpoint": endpoint,
        "chrome_reachable": False,
        "browser": None,
        "ready": False,
        "reason": None,
    }
    node_ok = False
    if node:
        ver, ok, err = _probe_node_runtime(node)
        doc["node_version"] = ver
        node_ok = ok
        if not ok:
            doc["reason"] = err
    else:
        doc["reason"] = "node (>= 22) not found on PATH"

    if not driver.is_file():
        doc["reason"] = f"CDP driver script missing: {driver}"

    if not args.skip_probe:
        try:
            info = probe_cdp(host, port)
            doc["chrome_reachable"] = True
            doc["browser"] = info["browser"]
        except BlockedError as exc:
            doc["reason"] = str(exc)
    else:
        doc["chrome_reachable"] = True

    doc["ready"] = bool(node_ok and driver.is_file() and doc["chrome_reachable"])
    if args.json:
        print(json.dumps(doc, indent=2, sort_keys=True))
    else:
        status = "READY" if doc["ready"] else f"BLOCKED ({doc['reason']})"
        print(
            f"deep-think check: {status} | node={doc['node_version']} | chrome={endpoint} ({doc['browser']})"
        )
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
    if args.account_index is not None and not 0 <= args.account_index <= 9:
        raise UsageError("--account-index must be between 0 and 9")

    host, port, endpoint = parse_endpoint(
        args.remote_chrome, allow_remote_host=args.allow_remote_host
    )
    requested_model_id = MODEL_IDS[args.model]
    require_ultra = not args.allow_any_tier

    run_id = args.run_id or f"dt-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    if not RUN_ID_RE.fullmatch(run_id) or ".." in run_id:
        raise UsageError(f"invalid --run-id {run_id!r}")

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else _default_out_dir(run_id)
    receipt_path = out_dir / "receipt.json"
    if receipt_path.exists():
        raise UsageError(
            f"refusing to overwrite existing receipt: {receipt_path}; choose a new --run-id or --out-dir"
        )

    source_metas, inlined = load_sources(
        args.source,
        max_source_bytes=args.max_source_bytes,
        max_total_bytes=args.max_total_bytes,
    )
    assembled_prompt = assemble_prompt(base_prompt, inlined)
    prompt_sha256 = _sha256_bytes(assembled_prompt.encode("utf-8"))

    node = _node_bin()
    if not node:
        raise BlockedError("node (>= 22) not found on PATH", "missing_node")
    driver = _cdp_driver_path()
    if not driver.is_file():
        raise BlockedError(f"CDP driver script missing: {driver}", "missing_driver")

    cdp_info = (
        {"browser": "probe-skipped", "protocol_version": "", "endpoint": endpoint}
        if args.skip_probe
        else probe_cdp(host, port)
    )

    title = args.title or f"Gemini Research Packet ({run_id})"
    driver_argv_template = [
        node,
        str(driver),
        "--host",
        host,
        "--port",
        str(port),
        "--model",
        args.model,
        "--thinking",
        args.thinking,
        "--timeout",
        str(args.timeout),
        "--temporary" if not args.no_temporary else "--no-temporary",
        "--require-ultra" if require_ultra else "--allow-any-tier",
    ]
    if args.account_index is not None:
        driver_argv_template.extend(["--account-index", str(args.account_index)])

    if args.dry_run:
        preview = {
            "dry_run": True,
            "run_id": run_id,
            "title": title,
            "project": args.project,
            "requested_model": requested_model_id,
            "requested_thinking_level": args.thinking,
            "require_ultra": require_ultra,
            "temporary_chat": not args.no_temporary,
            "account_index": args.account_index,
            "billing_surface": QUOTA_SURFACE,
            "transport": "native_cdp",
            "chrome_endpoint": endpoint,
            "browser": cdp_info["browser"],
            "out_dir": str(out_dir),
            "prompt_bytes": len(assembled_prompt.encode("utf-8")),
            "prompt_sha256": prompt_sha256,
            "sources": source_metas,
            "driver_argv_template": driver_argv_template,
            "release_status": "private_capture",
        }
        print(json.dumps(preview, indent=2, sort_keys=True))
        return EXIT_OK

    started_ts = time.time()
    started_at = _iso_utc(started_ts)
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    log_path = out_dir / "cdp.log"
    packet_path = out_dir / "packet.md"
    answer_path = out_dir / "answer.md"

    result_doc: dict[str, Any] | None = None
    with (
        endpoint_lock(host, port, wait_s=args.lock_wait),
        tempfile.TemporaryDirectory(prefix="deep-think-", dir=str(out_dir)) as tmp_dir,
    ):
        tmp_path = Path(tmp_dir)
        tmp_prompt = tmp_path / "prompt.txt"
        tmp_result = tmp_path / "result.json"
        tmp_prompt.write_text(assembled_prompt, encoding="utf-8")

        real_cmd = [
            *driver_argv_template,
            "--prompt-file",
            str(tmp_prompt),
            "--result-file",
            str(tmp_result),
        ]
        try:
            proc = subprocess.run(
                real_cmd,
                capture_output=True,
                text=True,
                timeout=args.timeout + 120,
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
            combined_log = (
                out_s + "\n" + err_s + f"\n[deep-think] timed out after {args.timeout + 120}s\n"
            )

        log_path.write_text(combined_log, encoding="utf-8")
        if tmp_result.is_file():
            try:
                loaded = json.loads(tmp_result.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    result_doc = loaded
            except ValueError:
                result_doc = None

    finished_ts = time.time()
    finished_at = _iso_utc(finished_ts)
    duration_s = round(finished_ts - started_ts, 2)

    state, verified_dom, reason = verify_driver_result(
        result_doc,
        rc,
        requested_model_id=requested_model_id,
        requested_thinking=args.thinking,
        require_ultra=require_ultra,
        combined_log=combined_log,
    )
    actual_mode = (
        "gemini_4_web_dom" if verified_dom else ("blocked" if state == "blocked" else "unverified")
    )
    doc_dict = result_doc or {}
    answer_text = str(doc_dict.get("answer_markdown") or "") if verified_dom else ""

    receipt: dict[str, Any] = {
        "schema_version": 2,
        "run_id": run_id,
        "title": title,
        "project": args.project,
        "state": state,
        "transport": "native_cdp",
        "requested_model": requested_model_id,
        "requested_thinking_level": args.thinking,
        "actual_model": doc_dict.get("actual_model") if verified_dom else None,
        "actual_thinking_level": doc_dict.get("actual_thinking_level") if verified_dom else None,
        "actual_mode": actual_mode,
        "verified_mode_dom": verified_dom,
        "verified_model_label": doc_dict.get("verified_model_label") if verified_dom else None,
        "verified_thinking_label": doc_dict.get("verified_thinking_label") if verified_dom else None,
        "verified_picker_label": doc_dict.get("verified_picker_label") if verified_dom else None,
        "account_index": doc_dict.get("account_index"),
        "account_tier": doc_dict.get("account_tier"),
        "temporary_chat": doc_dict.get("temporary_chat"),
        "billing_surface": QUOTA_SURFACE,
        "chrome_endpoint": endpoint,
        "browser": cdp_info["browser"],
        "driver_returncode": rc,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_seconds": duration_s,
        "prompt_sha256": prompt_sha256,
        "sources": source_metas,
        "citations": doc_dict.get("citations") if verified_dom else [],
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
                f"deep-think {run_id}: SUCCEEDED ({duration_s}s, {receipt['actual_model']} "
                f"thinking={receipt['actual_thinking_level']}, tier={receipt['account_tier']})\n"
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
        description="Run verified Gemini 4 Ultra (browser DOM) research packets via native CDP.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    ck = sub.add_parser("check", help="Check Node >= 22 runtime and Chrome CDP reachability.")
    ck.add_argument(
        "--remote-chrome",
        default=os.environ.get("DEEP_THINK_CHROME", DEFAULT_CHROME),
        help=f"Chrome DevTools HOST:PORT (default: {DEFAULT_CHROME})",
    )
    ck.add_argument("--allow-remote-host", action="store_true", help="Allow non-loopback CDP host.")
    ck.add_argument("--skip-probe", action="store_true", help=argparse.SUPPRESS)
    ck.add_argument("--json", action="store_true", help="Emit JSON status.")
    ck.set_defaults(func=cmd_check)

    rn = sub.add_parser("run", help="Run one verified Gemini 4 Ultra research packet.")
    rn.add_argument("-p", "--prompt", help="Research or counter-analysis prompt text.")
    rn.add_argument("--prompt-file", help="Read prompt text from a UTF-8 file.")
    rn.add_argument("--title", help="Markdown title for packet.md.")
    rn.add_argument("--project", help="Consuming project name (recorded in provenance).")
    rn.add_argument(
        "--model",
        choices=tuple(MODEL_IDS.keys()),
        default=DEFAULT_MODEL,
        help=f"Gemini 4 web model to select and verify (default: {DEFAULT_MODEL}).",
    )
    rn.add_argument(
        "--thinking",
        choices=THINKING_LEVELS,
        default=DEFAULT_THINKING,
        help=f"Thinking level to select and verify (default: {DEFAULT_THINKING}).",
    )
    rn.add_argument(
        "--account-index",
        type=int,
        default=None,
        help="Explicit Google multi-account /u/N/app index (default: auto-discover signed-in Ultra).",
    )
    rn.add_argument(
        "--no-temporary",
        action="store_true",
        help="Persist chat in Gemini sidebar instead of enabling Temporary Chat.",
    )
    rn.add_argument(
        "--allow-any-tier",
        action="store_true",
        help="Allow non-Ultra signed-in Gemini sessions instead of requiring Ultra tier.",
    )
    rn.add_argument(
        "--source",
        action="append",
        default=[],
        help="Repeatable UTF-8 source file to hash and inline text-only into the prompt.",
    )
    rn.add_argument("--max-source-bytes", type=int, default=DEFAULT_MAX_SOURCE_BYTES)
    rn.add_argument("--max-total-bytes", type=int, default=DEFAULT_MAX_TOTAL_BYTES)
    rn.add_argument(
        "--remote-chrome",
        default=os.environ.get("DEEP_THINK_CHROME", DEFAULT_CHROME),
        help=f"Chrome DevTools HOST:PORT (default: {DEFAULT_CHROME})",
    )
    rn.add_argument("--allow-remote-host", action="store_true", help="Allow non-loopback CDP host.")
    rn.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_S,
        help="Browser timeout in seconds (30..3600).",
    )
    rn.add_argument(
        "--lock-wait",
        type=float,
        default=DEFAULT_LOCK_WAIT_S,
        help="Seconds to wait for endpoint lock.",
    )
    rn.add_argument("--run-id", help="Explicit run id (alphanumeric, . _ -).")
    rn.add_argument("--out-dir", help="Output directory for packet.md and receipt.json.")
    rn.add_argument("--skip-probe", action="store_true", help=argparse.SUPPRESS)
    rn.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate inputs and print plan without opening a browser tab.",
    )
    rn.add_argument("--json", action="store_true", help="Emit JSON receipt on stdout.")
    rn.set_defaults(func=cmd_run)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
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
