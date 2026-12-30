#!/usr/bin/env python3
"""Bounded Google Colab job runner and SDK bridge for compute-pool and fleet.

Design invariants:
- Durable ownership by persisted `notebook_hash` UUID and remote `endpoint` ID,
  never by local friendly-name guesses. Replaying the same `notebook_hash` via
  `colab_cli.client.Client.assign()` recovers an in-flight allocation instead of
  creating a duplicate runtime.
- Unrelated runtimes (browser notebooks, manual `colab new`) are never modified
  or destroyed by `cancel` or `compute-pool sweep`.
- Hardware requirements (accelerator, compute capability, VRAM, RAM, no-Docker /
  ToS policy) fail closed before and after allocation; never silently downgrade.
- Declared outputs and bounded stdout/stderr are collected and SHA-256 verified
  BEFORE `unassign(endpoint)`, and release is confirmed against `list_assignments()`.
- Quota observations retain exact timestamps and billing surface (`colab_compute_units`);
  CU balances are never fabricated into USD.
- Emails and runtime proxy URLs/tokens are scrubbed from all logs and receipts.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tarfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc  # noqa: UP017  # Python 3.9 compatibility


def _load_colab_storage():
    mod_path = Path(__file__).resolve().parent / "colab_storage.py"
    spec = importlib.util.spec_from_file_location("compute_pool_colab_storage", mod_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["compute_pool_colab_storage"] = mod
    spec.loader.exec_module(mod)
    return mod


colab_storage = _load_colab_storage()

DEFAULT_ADC_PATH = Path.home() / ".config/gcloud-colab/application_default_credentials.json"
DEFAULT_LOG_BYTES = 64 * 1024
MAX_CONTENTS_TRANSFER_BYTES = 64 * 1024 * 1024
# 16 MiB until 2026-12-24, when it refused a 49 MB file that the limit above allows and named no way round
DEFAULT_TRANSFER_BYTES = MAX_CONTENTS_TRANSFER_BYTES
DEFAULT_POLL_INTERVAL_S = 5.0
SIGN_ROOM_S = 900  # how long a signed URL outlives the job's own time limit
CHECKPOINT_SAVE_EVERY_S = 900  # while a job runs, once it has put .complete beside its files
NAMESPACE_COLAB = uuid.UUID("7f3b5f8e-52f8-4f58-92b1-9f31d21c7c41")

JOB_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}$")
ACTIVE_STATES = ("starting", "running", "stopping")
PROC = Path("/proc")  # absent on macOS
CANCEL_COLLECTS_S = 90  # a running job gets this long to hand over its logs before a cancel kills it
CANCEL_SETTLES_S = 180  # and a cancel this long to find and release the machine
TERMINAL_STATES = ("succeeded", "failed", "timeout", "cancelled", "refused", "unknown", "incomplete")

# Reference Colab runtime shapes (observed rates; live hardware is always verified post-alloc).
# "cores" is os.cpu_count() on a runtime this runner held (2026-12-14 to 2026-12-24). T4_HM, A100_HM, G4
# and V6E1 were never granted here; theirs come from jouyang4/AgenticColab, which matches all we did hold.
COLAB_SHAPES: dict[str, dict[str, Any]] = {
    "CPU": {
        "variant": "DEFAULT",
        "accelerator": "NONE",
        "high_mem": False,
        "vram_gb": 0,
        "compute_cap": None,
        "ram_gb": 12,
        "cores": 2,
        "cu_per_hr_ref": 0.08,
        "family": "cpu",
    },
    "CPU_HM": {
        "variant": "DEFAULT",
        "accelerator": "NONE",
        "high_mem": True,
        "vram_gb": 0,
        "compute_cap": None,
        "ram_gb": 50,
        "cores": 8,
        "cu_per_hr_ref": 0.26,
        "family": "cpu",
    },
    "T4": {
        "variant": "GPU",
        "accelerator": "T4",
        "high_mem": False,
        "vram_gb": 15,
        "compute_cap": "7.5",
        "ram_gb": 12,
        "cores": 2,
        "cu_per_hr_ref": 1.15,
        "family": "t4",
    },
    "T4_HM": {
        "variant": "GPU",
        "accelerator": "T4",
        "high_mem": True,
        "vram_gb": 15,
        "compute_cap": "7.5",
        "ram_gb": 50,
        "cores": 8,
        "cu_per_hr_ref": 1.57,
        "family": "t4",
    },
    "L4": {
        "variant": "GPU",
        "accelerator": "L4",
        "high_mem": False,
        "vram_gb": 22,
        "compute_cap": "8.9",
        "ram_gb": 52,
        "cores": 12,
        "cu_per_hr_ref": 1.94,
        "family": "l4",
    },
    "A100": {
        "variant": "GPU",
        "accelerator": "A100",
        "high_mem": False,
        "vram_gb": 40,
        "compute_cap": "8.0",
        "ram_gb": 83,
        "cores": 12,
        "cu_per_hr_ref": 6.73,
        "family": "a100",
    },
    "A100_HM": {
        "variant": "GPU",
        "accelerator": "A100",
        "high_mem": True,
        "vram_gb": 80,
        "compute_cap": "8.0",
        "ram_gb": 167,
        "cores": 12,
        "cu_per_hr_ref": 8.88,
        "family": "a100",
    },
    "H100": {
        "variant": "GPU",
        "accelerator": "H100",
        "high_mem": False,
        "vram_gb": 80,
        "compute_cap": "9.0",
        "ram_gb": 167,
        "cores": None,
        "cu_per_hr_ref": 18.05,
        "family": "h100",
    },
    "G4": {
        "variant": "GPU",
        "accelerator": "G4",
        "high_mem": False,
        "vram_gb": 96,
        "compute_cap": "12.0",
        "ram_gb": 176,
        "cores": 48,
        "cu_per_hr_ref": 10.05,
        "family": "g4",
    },
    "V5E1": {
        "variant": "TPU",
        "accelerator": "V5E1",
        "high_mem": False,
        "vram_gb": 0,
        "compute_cap": None,
        "ram_gb": 47,
        "cores": 24,
        "cu_per_hr_ref": 3.09,
        "family": "v5e1",
    },
    "V6E1": {
        "variant": "TPU",
        "accelerator": "V6E1",
        "high_mem": False,
        "vram_gb": 0,
        "compute_cap": None,
        "ram_gb": 172,
        "cores": 44,
        "cu_per_hr_ref": 5.09,
        "family": "v6e1",
    },
}

# The account held two CPU runtimes at once and refused a third, with or without a TPU
# runtime beside them (2026-12-24, eight then six requests).
CPU_RUNTIMES_AT_ONCE = 2
RUNTIME_MAX_S = 24 * 3600  # Colab ends a runtime after at most 24 hours
STARTUP_GRACE_S = 120  # a worker records its process id within seconds

FORBIDDEN_NEEDS = {
    "docker": "Colab hosted runtimes have no Docker daemon (colabtools#3618); use fleet, nebius, or vast",
    "podman-root": "Colab containers cannot run rootful podman/netavark; use nebius or vast VM",
    "systemd": "Colab containers have no systemd bus; use fleet or a VM venue",
    "deepfake": "Colab Prohibited Uses FAQ disallows deepfake/face-swap workloads; use mac-studio, vast, or fal",
    "face-swap": "Colab Prohibited Uses FAQ disallows deepfake/face-swap workloads; use mac-studio, vast, or fal",
    "proxy-server": "Colab Prohibited Uses FAQ disallows remote proxy or public web/media serving",
}

ARCH_TO_SHAPE = {
    "sm_75": "T4",
    "turing": "T4",
    "sm_80": "A100",
    "ampere": "A100",
    "sm_89": "L4",
    "ada": "L4",
    "sm_90": "H100",
    "sm_90a": "H100",
    "hopper": "H100",
    "h100": "H100",
    "sm_120": "G4",
    "sm_120a": "G4",
    "blackwell": "G4",
    "g4": "G4",
    "rtxpro6000": "G4",
}

FAMILY_TO_SHAPES = {
    "t4": ["T4", "T4_HM"],
    "l4": ["L4"],
    "a100": ["A100", "A100_HM"],
    "h100": ["H100"],
    "g4": ["G4"],
    "rtxpro6000": ["G4"],
    "blackwell": ["G4"],
    "v5e1": ["V5E1"],
    "v6e1": ["V6E1"],
    "cpu": ["CPU", "CPU_HM"],
}

URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")


class ColabError(RuntimeError):
    pass


class ColabRefused(ValueError):
    pass


def now_ts() -> int:
    override = os.environ.get("COMPUTE_POOL_NOW")
    return int(override) if override else int(time.time())


def iso_utc(ts: float | None = None) -> str:
    if ts is None:
        ts = now_ts()
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def scrub_text(text: str | None) -> str:
    if not text:
        return ""
    s = URL_RE.sub("<url-redacted>", str(text))
    s = EMAIL_RE.sub("<email-redacted>", s)
    return s


def state_root() -> Path:
    explicit = os.environ.get("COMPUTE_POOL_STATE_DIR")
    if explicit:
        base = Path(explicit)
    else:
        xdg = os.environ.get("XDG_STATE_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local/state") / "compute-pool"
    root = base / "colab"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def _atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{time.time_ns()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _publish_exclusive_json(path: Path, data: Any, mode: int = 0o600) -> None:
    """Create `path` atomically; raises FileExistsError if it already exists."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + f".new.{os.getpid()}.{time.time_ns()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.link(tmp, path)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


@contextlib.contextmanager
def leases_lock():
    root = state_root()
    lock_file = root / "leases.lock"
    with open(lock_file, "a", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _read_leases_unlocked() -> dict[str, dict[str, Any]]:
    path = state_root() / "leases.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_leases_unlocked(leases: dict[str, dict[str, Any]]) -> None:
    _atomic_write_json(state_root() / "leases.json", leases)


def upsert_lease(run_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    with leases_lock():
        leases = _read_leases_unlocked()
        cur = dict(leases.get(run_id) or {"run_id": run_id})
        cur.update(fields)
        leases[run_id] = cur
        _write_leases_unlocked(leases)
        return cur


def get_leases() -> dict[str, dict[str, Any]]:
    with leases_lock():
        return _read_leases_unlocked()


def find_lease_by_endpoint(endpoint: str) -> dict[str, Any] | None:
    leases = get_leases()
    # Prefer an active/allocating/releasing lease over an older released one.
    matches = [v for v in leases.values() if v.get("endpoint") == endpoint]
    if not matches:
        return None
    for status in ("active", "releasing", "allocating", "ambiguous"):
        for m in matches:
            if m.get("status") == status:
                return m
    return matches[-1]


def safe_filename(name: str) -> str:
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ColabRefused(f"invalid flat file name: {name!r}")
    return name


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def request_fingerprint(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def resolve_adc_path(venue: dict[str, Any] | None = None) -> str:
    if venue and venue.get("adc_path"):
        return os.path.expanduser(str(venue["adc_path"]))
    env_adc = os.environ.get("COLAB_ADC_PATH")
    if env_adc:
        return os.path.expanduser(env_adc)
    return str(DEFAULT_ADC_PATH)


def find_colab_python(tool_hint: str | None = None) -> str | None:
    override = os.environ.get("COLAB_RUNNER_PYTHON")
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override
    candidates = []
    if tool_hint:
        resolved = shutil.which(tool_hint) or tool_hint
        candidates.append(resolved)
    which_colab = shutil.which("colab")
    if which_colab:
        candidates.append(which_colab)
    candidates.append(str(Path.home() / ".local/bin/colab"))
    for cand in candidates:
        p = Path(cand)
        if not p.is_file():
            continue
        try:
            first = p.read_bytes().splitlines()[0].decode("utf-8", errors="ignore").strip()
        except OSError:
            continue
        if first.startswith("#!"):
            interp = first[2:].strip().split()[0]
            if (
                interp
                and os.path.isfile(interp)
                and os.access(interp, os.X_OK)
                and "python" in Path(interp).name.lower()
            ):
                return interp
    uv_py = Path.home() / ".local/share/uv/tools/google-colab-cli/bin/python"
    if uv_py.is_file() and os.access(uv_py, os.X_OK):
        return str(uv_py)
    return None


def sdk_call(
    op: str,
    payload: dict[str, Any] | None = None,
    *,
    venue: dict[str, Any] | None = None,
    timeout: int = 180,
) -> dict[str, Any]:
    """Invoke a Colab SDK operation via fake test shim or the pinned google-colab-cli venv."""
    body = json.dumps({"op": op, "payload": payload or {}, "venue": venue or {}})
    fake_bin = os.environ.get("COLAB_RUNNER_FAKE_BIN")
    if fake_bin:
        argv = [fake_bin, op]
        env = dict(os.environ)
    else:
        tool_hint = (venue or {}).get("tool")
        if isinstance(tool_hint, str) and tool_hint.strip():
            tool_hint = tool_hint.strip().split()[0]
        py = find_colab_python(tool_hint)
        if not py:
            raise ColabError(
                "google-colab-cli Python interpreter not found (install with `uv tool install google-colab-cli`)"
            )
        adc_path = resolve_adc_path(venue)
        if not os.path.isfile(adc_path):
            raise ColabError(
                f"Colab ADC file not found at {adc_path}; run isolated gcloud application-default login first"
            )
        argv = [py, str(Path(__file__).resolve()), "_sdk", op]
        env = dict(os.environ)
        env["GOOGLE_APPLICATION_CREDENTIALS"] = adc_path
        env["COLAB_ADC_PATH"] = adc_path

    try:
        proc = subprocess.run(
            argv,
            input=body,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ColabError(f"colab backend executable not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ColabError(f"colab backend '{op}' timed out after {timeout}s") from exc

    if proc.returncode != 0:
        err_msg = None
        if proc.stdout.strip():
            try:
                parsed = json.loads(proc.stdout.strip())
                if isinstance(parsed, dict) and parsed.get("error"):
                    err_msg = str(parsed["error"])
            except ValueError:
                pass
        msg = scrub_text(err_msg or proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
        raise ColabError(msg)
    try:
        out = json.loads(proc.stdout.strip() or "{}")
    except ValueError as exc:
        raise ColabError(f"colab backend '{op}' returned non-JSON: {scrub_text(proc.stdout[:200])}") from exc
    if not isinstance(out, dict):
        raise ColabError(f"colab backend '{op}' returned unexpected type")
    if out.get("error"):
        raise ColabError(scrub_text(str(out["error"])))
    return out


def resolve_shape(spec: dict[str, Any]) -> dict[str, Any]:
    """Validate requirements and resolve an exact Colab shape; fail closed on incompatibility."""
    platform = (spec.get("platform") or "").strip().lower()
    if platform and platform not in ("linux-x64", "linux_x86_64", "linux-amd64"):
        raise ColabRefused(f"Colab supports linux-x64 only (requested platform {platform!r})")

    needs = [str(n).strip().lower() for n in (spec.get("needs") or []) if str(n).strip()]
    for need in needs:
        if need in FORBIDDEN_NEEDS:
            raise ColabRefused(f"requirement {need!r} is incompatible with Colab: {FORBIDDEN_NEEDS[need]}")

    gpu_kind = (spec.get("gpu") or "").strip().lower()
    if gpu_kind and gpu_kind not in ("cuda", "gpu", "tpu"):
        raise ColabRefused(f"Colab does not support --gpu {gpu_kind!r} (only cuda/tpu)")

    mem_bytes = int(spec.get("mem_bytes") or 0)
    gpu_mem_bytes = int(spec.get("gpu_mem_bytes") or 0)
    cores = int(spec.get("cores") or 1)
    high_mem_req = bool(spec.get("high_mem"))
    explicit_accel = (spec.get("accelerator") or "").strip().upper()

    # Check if any --needs pins an exact GPU architecture.
    arch_shapes = []
    required_cc = None
    for need in needs:
        if need in ARCH_TO_SHAPE:
            sh = ARCH_TO_SHAPE[need]
            arch_shapes.append((need, sh))
            if need in ("sm_90a", "sm_90", "hopper", "h100"):
                required_cc = "9.0"
            elif need in ("sm_120", "sm_120a", "blackwell", "g4", "rtxpro6000"):
                required_cc = "12.0"
            elif need in ("sm_89", "ada"):
                required_cc = "8.9"
            elif need in ("sm_80", "ampere"):
                required_cc = "8.0"
            elif need in ("sm_75", "turing"):
                required_cc = "7.5"

    if len({s for _, s in arch_shapes}) > 1:
        raise ColabRefused(f"conflicting GPU architecture needs: {[n for n, _ in arch_shapes]}")

    if explicit_accel:
        key = "CPU" if explicit_accel == "NONE" else explicit_accel
        if high_mem_req and f"{key}_HM" in COLAB_SHAPES:
            key = f"{key}_HM"
        if key not in COLAB_SHAPES:
            raise ColabRefused(
                f"unknown Colab accelerator {explicit_accel!r}; supported: {', '.join(sorted(COLAB_SHAPES))}"
            )
        if arch_shapes:
            req_need, req_shape = arch_shapes[0]
            if COLAB_SHAPES[key]["accelerator"] != COLAB_SHAPES[req_shape]["accelerator"]:
                raise ColabRefused(
                    f"requirement {req_need!r} requires {req_shape}, incompatible with --accelerator {explicit_accel}"
                )
        shape_name = key
    elif arch_shapes:
        shape_name = arch_shapes[0][1]
        if high_mem_req and f"{shape_name}_HM" in COLAB_SHAPES:
            shape_name = f"{shape_name}_HM"
    elif gpu_kind == "tpu":
        shape_name = "V6E1" if mem_bytes > 45 * 2**30 else "V5E1"
    elif gpu_kind in ("cuda", "gpu") or gpu_mem_bytes > 0:
        need_vram_gb = gpu_mem_bytes / (2**30)
        need_ram_gb = mem_bytes / (2**30)
        # Pick the lowest-CU/hr GPU shape that fits both VRAM and host RAM without downgrading.
        gpu_candidates = ["T4", "T4_HM", "L4", "A100", "A100_HM", "G4", "H100"]
        chosen = None
        for cand in gpu_candidates:
            c = COLAB_SHAPES[cand]
            if c["vram_gb"] >= need_vram_gb and c["ram_gb"] >= need_ram_gb and (c["cores"] or 0) >= cores:
                if high_mem_req and not c["high_mem"] and f"{cand}_HM" in COLAB_SHAPES:
                    continue
                chosen = cand
                break
        if not chosen:
            raise ColabRefused(
                f"no single Colab GPU shape fits gpu_mem={need_vram_gb:.1f} GiB, mem={need_ram_gb:.1f} GiB, cores={cores}"
            )
        shape_name = chosen
    else:
        need_ram_gb = mem_bytes / (2**30)
        if need_ram_gb > 50:
            raise ColabRefused(f"requested {need_ram_gb:.1f} GiB RAM exceeds Colab CPU high-mem shape (~50 GiB)")
        shape_name = "CPU_HM" if (high_mem_req or need_ram_gb > 11 or cores > 2) else "CPU"

    have_cores = COLAB_SHAPES[shape_name]["cores"]
    if have_cores is not None and cores > have_cores:
        bigger = [f"{o['run_flags']} ({o['cores']} cores, {o['ram_gb']} GB, {o['cu_per_hour_ref']} CU/h)"
                  for o in colab_shapes_with_cores(cores, mem_bytes / 2**30)]
        raise ColabRefused(
            f"Colab {shape_name} has {have_cores} cores, not the {cores} asked for; "
            + (f"shapes that have them: {', '.join(bigger)}" if bigger else
               f"no Colab shape has them; `compute-pool prices --cores {cores}` lists rentals that do"))

    shape = dict(COLAB_SHAPES[shape_name])
    shape["shape_name"] = shape_name
    shape["required_compute_cap"] = required_cc or shape.get("compute_cap") if (
        explicit_accel in ("H100", "G4", "A100", "L4", "T4") or arch_shapes
    ) else None
    shape["requested_mem_bytes"] = mem_bytes
    shape["requested_gpu_mem_bytes"] = gpu_mem_bytes
    shape["requested_cores"] = cores
    shape["needs"] = needs
    return shape


def verify_hardware(requested: dict[str, Any], actual: dict[str, Any]) -> tuple[bool, str | None]:
    """Fail closed if the live runtime does not satisfy the requested hardware spec."""
    if not actual or not isinstance(actual, dict):
        return False, "runtime hardware probe returned no data"

    arch = str(actual.get("machine") or "")
    if arch and arch not in ("x86_64", "amd64"):
        return False, f"unexpected runtime architecture {arch!r} (expected x86_64)"

    req_mem = int(requested.get("requested_mem_bytes") or 0)
    act_mem = int(actual.get("mem_total_bytes") or 0)
    if req_mem and act_mem and act_mem < req_mem:
        return False, f"runtime host RAM {act_mem / 2**30:.1f} GiB < requested {req_mem / 2**30:.1f} GiB"

    if requested.get("variant") == "GPU":
        gpus = actual.get("gpus") or []
        if not gpus:
            return False, f"requested GPU ({requested.get('accelerator')}) but nvidia-smi reported no GPU"
        g0 = gpus[0]
        act_cc = str(g0.get("compute_cap") or "").strip()
        act_name = str(g0.get("name") or "").strip()
        act_vram_bytes = int(g0.get("memory_total_mib") or 0) * 1024 * 1024

        req_vram = int(requested.get("requested_gpu_mem_bytes") or 0)
        if req_vram and act_vram_bytes < req_vram:
            return False, (
                f"runtime GPU VRAM {act_vram_bytes / 2**30:.1f} GiB ({act_name}) "
                f"< requested {req_vram / 2**30:.1f} GiB"
            )

        req_cc = requested.get("required_compute_cap")
        if req_cc and act_cc != req_cc:
            return False, (
                f"runtime GPU {act_name!r} compute capability {act_cc!r} "
                f"does not match required {req_cc!r}"
            )
        req_accel = str(requested.get("accelerator") or "").upper()
        if req_accel == "H100" and "H100" not in act_name.upper() and act_cc != "9.0":
            return False, f"requested H100 but got {act_name!r} (cc {act_cc!r})"
        if req_accel == "A100" and "A100" not in act_name.upper():
            return False, f"requested A100 but got {act_name!r} (cc {act_cc!r})"
        if req_accel == "L4" and "L4" not in act_name.upper():
            return False, f"requested L4 but got {act_name!r} (cc {act_cc!r})"
        if req_accel == "T4" and "T4" not in act_name.upper():
            return False, f"requested T4 but got {act_name!r} (cc {act_cc!r})"
        if req_accel == "G4" and not (act_cc.startswith("12.") or "6000" in act_name.upper() or "BLACKWELL" in act_name.upper()):
            return False, f"requested G4 (RTX PRO 6000 Blackwell) but got {act_name!r} (cc {act_cc!r})"

    return True, None


def colab_prices_for(gpu_key: str, gpu_token: str) -> list[dict[str, Any]]:
    """Return non-USD subscription reference shapes matching a GPU query."""
    return _shape_rows(FAMILY_TO_SHAPES.get(gpu_key) or FAMILY_TO_SHAPES.get(gpu_token) or [])


def colab_shapes_with_cores(cores: int, mem_gb: float = 0) -> list[dict[str, Any]]:
    """Subscription shapes seen with at least this many cores, fewest units per hour first."""
    names = [n for n, s in COLAB_SHAPES.items() if (s["cores"] or 0) >= cores and s["ram_gb"] >= mem_gb]
    return _shape_rows(sorted(names, key=lambda n: COLAB_SHAPES[n]["cu_per_hr_ref"]))


def _shape_rows(shape_names: list[str]) -> list[dict[str, Any]]:
    rows = []
    for name in shape_names:
        s = COLAB_SHAPES[name]
        rows.append({
            "venue": "colab",
            "shape": name,
            "accelerator": s["accelerator"],
            "high_mem": s["high_mem"],
            "run_flags": f"--accelerator {name.removesuffix('_HM')}" + (" --high-mem" if name.endswith("_HM") else ""),
            "vram_gb": s["vram_gb"],
            "ram_gb": s["ram_gb"],
            "cores": s["cores"],
            "compute_cap": s["compute_cap"],
            "cu_per_hour_ref": s["cu_per_hr_ref"],
            "billing_surface": "colab_compute_units",
            "constraints": [
                "no Docker daemon (colabtools#3618)",
                "no deepfakes, remote proxies, or persistent web/media serving",
                "opportunistic capacity; verify live hardware after allocation",
            ],
        })
    return rows


def _claim_orphans(venue: dict[str, Any], remote_eps: set[str]) -> None:
    """Give a runtime no lease names back to the job that asked for it, so sweep can release it.

    Colab can grant a request after the process that sent it was killed (2026-12-24: a TPU
    runtime listed as external, traced to a killed run by its notebook hash).
    """
    leases = get_leases()
    unnamed = remote_eps - {lease.get("endpoint") for lease in leases.values()}
    for run_id, lease in leases.items():
        if not unnamed:
            return
        if (lease.get("endpoint") or lease.get("status") not in ("allocating", "ambiguous")
                or not lease.get("notebook_hash") or (lease.get("expires") or 0) < now_ts() - RUNTIME_MAX_S):
            continue
        with contextlib.suppress(ColabError):
            ep = _reconcile_endpoint(venue, lease)
            if ep in unnamed:
                upsert_lease(run_id, {"endpoint": ep, "status": "active"})
                unnamed.discard(ep)


def _reconcile_endpoint(venue: dict[str, Any], request: dict[str, Any]) -> str | None:
    """The runtime Colab holds for a request's notebook hash; reads only."""
    fields = {k: request[k] for k in ("notebook_hash", "variant", "accelerator", "high_mem")}
    return sdk_call("reconcile", fields, venue=venue, timeout=60).get("endpoint")


def list_resources(venue: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """List active remote Colab assignments, joined against our durable lease journal."""
    data = sdk_call("assignments", {}, venue=venue)
    remote = data.get("assignments") or []
    _claim_orphans(venue, {str(a.get("endpoint") or "") for a in remote})
    leases = get_leases()
    by_ep: dict[str, dict[str, Any]] = {}
    for lease in leases.values():
        ep = lease.get("endpoint")
        if not ep:
            continue
        if lease.get("status") in ("active", "releasing", "allocating", "ambiguous"):
            by_ep[ep] = lease

    found = []
    for a in remote:
        ep = str(a.get("endpoint") or "?")
        accel = str(a.get("accelerator") or "CPU")
        shape = str(a.get("machine_shape") or "STANDARD")
        variant = str(a.get("variant") or "DEFAULT")
        what = f"{accel} ({shape})" if accel not in ("NONE", "CPU") else f"CPU ({shape})"
        lease = by_ep.get(ep)
        found.append({
            "venue": venue["name"],
            "kind": "runtime",
            "id": ep,
            "where": "colab",
            "what": what,
            "state": (lease.get("status") if lease else "external"),
            "usd_per_hour": None,
            "started": lease.get("created_at") if lease else None,
            "owner": lease.get("owner") if lease else None,
            "expires": lease.get("expires") if lease else None,
            "label": (f"key={lease.get('key')}" if lease and lease.get("key") else None),
            "session": lease.get("session") if lease else None,
            "idle_now": None,
            "gpu_util": None,
            "cpu_util": None,
            "cpu_cores_effective": None,
            "billing_surface": "colab_compute_units",
            "variant": variant,
        })
    return found, []


def current_lease(venue: dict[str, Any], endpoint: str) -> tuple[str | None, int | None] | None:
    """Return (owner, expires) for an active Colab endpoint, or None if already released."""
    data = sdk_call("assignments", {}, venue=venue)
    remote_eps = {str(a.get("endpoint") or "") for a in (data.get("assignments") or [])}
    if endpoint not in remote_eps:
        lease = find_lease_by_endpoint(endpoint)
        if lease and lease.get("status") in ("active", "releasing"):
            upsert_lease(lease["run_id"], {"status": "released", "released_at": now_ts()})
        return None
    lease = find_lease_by_endpoint(endpoint)
    if not lease or lease.get("status") not in ("active", "releasing", "allocating"):
        return None, None
    return lease.get("owner"), lease.get("expires")


def destroy_runtime(venue: dict[str, Any], endpoint: str) -> tuple[int, str, str]:
    """Release an exact owned Colab endpoint and confirm removal from server."""
    lease = find_lease_by_endpoint(endpoint)
    if not lease or lease.get("owner") is None or lease.get("expires") is None:
        return 1, "", f"refusing to unassign unowned Colab endpoint {endpoint}"
    try:
        res = sdk_call("unassign", {"endpoint": endpoint}, venue=venue)
    except ColabError as exc:
        return 1, "", str(exc)
    if not res.get("released"):
        return 1, "", f"endpoint {endpoint} still present after unassign"
    upsert_lease(lease["run_id"], {"status": "released", "released_at": now_ts()})
    return 0, f"released {endpoint}", ""


def label_runtime(
    venue: dict[str, Any],
    endpoint: str,
    owner: str,
    expires: int,
    session: str | None = None,
) -> tuple[bool, str, str | None]:
    """Attach or renew a durable local lease for an active Colab endpoint."""
    data = sdk_call("assignments", {}, venue=venue)
    remote_eps = {str(a.get("endpoint") or ""): a for a in (data.get("assignments") or [])}
    if endpoint not in remote_eps:
        return False, f"colab has no active runtime {endpoint}", None
    existing = find_lease_by_endpoint(endpoint)
    kept_session = (existing.get("session") if existing else None) or session
    run_id = existing["run_id"] if existing else f"manual-{endpoint}"
    upsert_lease(
        run_id,
        {
            "endpoint": endpoint,
            "owner": owner,
            "expires": expires,
            "session": kept_session,
            "status": "active",
            "created_at": (existing.get("created_at") if existing else now_ts()),
        },
    )
    return True, "ok", kept_session


def usage_summary(venue: dict[str, Any]) -> dict[str, Any]:
    return sdk_call("usage", {}, venue=venue)


# ---------------------------------------------------------------------------
# Bounded Job Execution (fleet-compatible contract)
# ---------------------------------------------------------------------------

def _attempt_dir(attempt: str) -> Path:
    d = state_root() / "attempts" / attempt
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def _receipt_path(attempt: str) -> Path:
    return _attempt_dir(attempt) / "receipt.json"


def _request_path(key: str) -> Path:
    d = state_root() / "requests"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d / f"{key}.json"


def _read_receipt(attempt: str) -> dict[str, Any] | None:
    p = _receipt_path(attempt)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_receipt(attempt: str, doc: dict[str, Any]) -> None:
    _atomic_write_json(_receipt_path(attempt), doc)


def stage_inputs_tar(input_paths: list[str], transfer_limit: int) -> tuple[bytes, dict[str, str]]:
    """Bundle declared inputs into an in-memory gzip tarball and return (bytes, sha256_map)."""
    cap = min(int(transfer_limit), MAX_CONTENTS_TRANSFER_BYTES)
    seen_lower: set[str] = set()
    hashes: dict[str, str] = {}
    buf = io.BytesIO()

    def too_big(size: int, what: str) -> ColabRefused:
        way = ("add --transfer 64M" if size <= MAX_CONTENTS_TRANSFER_BYTES else
               "upload them once with `compute-pool dataset-put NAME FOLDER`, then give the job --dataset NAME "
               "and read them from $HOV_DATASETS_DIR/NAME")
        return ColabRefused(f"{what} {size / 2**20:.0f} MiB, and this job may carry {cap / 2**20:g} MiB: {way}")

    total = sum(Path(raw).stat().st_size for raw in input_paths if Path(raw).is_file())
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for raw in input_paths:
            p = Path(raw)
            if p.is_dir():
                raise ColabRefused(f"--input {raw} is a folder, and Colab takes files: pack it as one .tar, or use "
                                   "`compute-pool dataset-put NAME FOLDER` with --dataset NAME")
            if not p.is_file() or p.is_symlink():
                raise ColabRefused(f"--input must be a regular file: {raw!r}")
            name = safe_filename(p.name)
            if name.casefold() in seen_lower:
                raise ColabRefused(f"duplicate staged input filename: {name!r}")
            seen_lower.add(name.casefold())
            if total > cap:
                raise too_big(total, "the --input files come to")
            hashes[name] = sha256_file(p)
            tf.add(p, arcname=name, recursive=False)
    data = buf.getvalue()
    if len(data) > cap:
        raise too_big(len(data), "the --input files, packed, come to")
    return data, hashes


def submit_job(
    venue: dict[str, Any],
    spec: dict[str, Any],
    *,
    storage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bind a bounded Colab job idempotently by `--key`, then run inline or detached."""
    key = spec.get("key") or uuid.uuid4().hex
    if not JOB_ID_RE.fullmatch(key):
        raise ColabRefused("use a short alphanumeric job id (also . _ -)")

    argv = list(spec.get("argv") or [])
    if not argv or not argv[0] or str(argv[0]).startswith("-"):
        raise ColabRefused("expected an executable name after --")

    timeout = int(spec.get("timeout") or 600)
    if not 1 <= timeout <= 86400:
        raise ColabRefused("--timeout takes 1 to 86400 seconds")

    transfer = int(spec.get("transfer") or DEFAULT_TRANSFER_BYTES)
    if transfer < 1024 or transfer > MAX_CONTENTS_TRANSFER_BYTES:
        raise ColabRefused(
            f"--transfer for Colab ContentsClient must be between 1K and {MAX_CONTENTS_TRANSFER_BYTES // (1024 * 1024)}M"
        )

    outputs = [safe_filename(o) for o in (spec.get("outputs") or [])]
    tar_bytes, input_hashes = stage_inputs_tar(list(spec.get("inputs") or []), transfer)
    both = list(outputs) + list(input_hashes.keys())
    if len({b.casefold() for b in both}) != len(both):
        raise ColabRefused("input and output names must be distinct, including case")

    # Resolve streaming datasets & checkpoint metadata (no signed URLs persisted in bindings).
    dataset_specs = list(spec.get("datasets") or [])
    checkpoint_id = spec.get("checkpoint_id")
    if checkpoint_id and timeout + SIGN_ROOM_S > colab_storage.MAX_SIGN_TTL_S:
        raise ColabRefused(f"--checkpoint-id takes a --timeout of at most {(colab_storage.MAX_SIGN_TTL_S - SIGN_ROOM_S) // 60}m: "
                           "the machine's permission to upload ends after 12 hours. Run it in parts: the next run goes on from the last save")
    checkpoint_gen = spec.get("checkpoint_gen")
    if checkpoint_gen and not checkpoint_id:
        raise ColabRefused("--checkpoint-gen requires --checkpoint-id")
    if (dataset_specs or checkpoint_id) and not storage:
        raise ColabRefused(
            "streaming --dataset / --checkpoint-id requires top-level 'storage' config in compute-pool.json"
        )

    resolved_datasets: list[dict[str, Any]] = []
    seen_ds: dict[str, str] = {}
    for raw_ds in dataset_specs:
        try:
            mf = colab_storage.resolve_dataset_spec(storage, str(raw_ds))
        except colab_storage.StorageRefused as exc:
            raise ColabRefused(str(exc)) from exc
        except colab_storage.StorageError as exc:
            raise ColabError(str(exc)) from exc
        dname = mf["name"]
        if dname in seen_ds:
            if seen_ds[dname] != mf["digest"]:
                raise ColabRefused(f"conflicting duplicate --dataset {dname!r}")
            continue
        seen_ds[dname] = mf["digest"]
        resolved_datasets.append({
            "name": dname,
            "digest": mf["digest"],
            "size_bytes": int(mf["size_bytes"]),
            "format": mf.get("format") or "tar",
            "object_path": mf["object_path"],
        })

    checkpoint_meta: dict[str, Any] | None = None
    if checkpoint_id:
        try:
            clean_cid = colab_storage.validate_name(str(checkpoint_id), "checkpoint id")
            if checkpoint_gen is not None and not colab_storage.GEN_RE.fullmatch(str(checkpoint_gen)):
                raise colab_storage.StorageRefused(f"invalid --checkpoint-gen {checkpoint_gen!r}")
            existing_mf = colab_storage.checkpoint_show(storage, clean_cid)
            restore_entry = None
            if existing_mf is not None:
                restore_entry = colab_storage._select_generation(existing_mf, checkpoint_gen)
            elif checkpoint_gen is not None:
                raise colab_storage.StorageRefused(
                    f"checkpoint {clean_cid!r} does not exist yet; cannot pin --checkpoint-gen {checkpoint_gen!r}"
                )
        except colab_storage.StorageRefused as exc:
            raise ColabRefused(str(exc)) from exc
        except colab_storage.StorageError as exc:
            raise ColabError(str(exc)) from exc
        checkpoint_meta = {
            "checkpoint_id": clean_cid,
            "requested_gen": str(checkpoint_gen) if checkpoint_gen is not None else None,
            "restore_generation": restore_entry["generation"] if restore_entry else None,
            "restore_sha256": restore_entry["sha256"] if restore_entry else None,
            "restore_size_bytes": int(restore_entry["size_bytes"]) if restore_entry else None,
            "restore_object_path": restore_entry["object_path"] if restore_entry else None,
        }

    shape = resolve_shape(spec)

    owner = str(spec.get("owner") or "colab-job")
    ttl_s = int(spec.get("ttl_seconds") or max(timeout + 600, 1800))
    session = spec.get("session")

    canonical_req = {
        "argv": argv,
        "shape": shape["shape_name"],
        "accelerator": shape["accelerator"],
        "variant": shape["variant"],
        "high_mem": shape["high_mem"],
        "required_compute_cap": shape["required_compute_cap"],
        "mem_bytes": shape["requested_mem_bytes"],
        "gpu_mem_bytes": shape["requested_gpu_mem_bytes"],
        "cores": shape["requested_cores"],
        "needs": shape["needs"],
        "inputs": input_hashes,
        "outputs": outputs,
        "datasets": [{"name": d["name"], "digest": d["digest"]} for d in resolved_datasets],
        "checkpoint": {
            "checkpoint_id": checkpoint_meta["checkpoint_id"],
            "requested_gen": checkpoint_meta["requested_gen"],
            "restore_generation": checkpoint_meta["restore_generation"],
            "restore_sha256": checkpoint_meta["restore_sha256"],
        }
        if checkpoint_meta
        else None,
        "timeout": timeout,
        "transfer": transfer,
    }
    fp = request_fingerprint(canonical_req)
    req_file = _request_path(key)

    if req_file.is_file():
        existing = json.loads(req_file.read_text(encoding="utf-8"))
        if existing.get("fingerprint") != fp:
            return {
                "id": key,
                "owner": "colab",
                "state": "refused",
                "reason": "key conflict: request changed; choose a new key for a new job",
            }
        # Existing identical intent: return its receipt (wait if foreground and still active).
        attempt = existing["attempt"]
        if spec.get("detach"):
            return job_status(venue, key)
        return _wait_for_attempt(venue, key, attempt, timeout + 120)

    attempt = uuid.uuid4().hex
    notebook_hash = str(uuid.uuid5(NAMESPACE_COLAB, f"{key}:{attempt}"))
    created = now_ts()

    binding = {
        "id": key,
        "owner": "colab",
        "venue": venue.get("name", "colab"),
        "attempt": attempt,
        "fingerprint": fp,
        "notebook_hash": notebook_hash,
        "outputs": outputs,
        "input_hashes": input_hashes,
        "created": created,
        "session": session,
        "transfer": transfer,
        "lease_owner": owner,
        "ttl_seconds": ttl_s,
        "requested_hardware": shape,
        "datasets": resolved_datasets,
        "checkpoint": checkpoint_meta,
        "argv": argv,
        "timeout": timeout,
    }
    try:
        _publish_exclusive_json(req_file, binding)
    except FileExistsError:
        existing = json.loads(req_file.read_text(encoding="utf-8"))
        if existing.get("fingerprint") != fp:
            return {
                "id": key,
                "owner": "colab",
                "state": "refused",
                "reason": "key conflict: request changed; choose a new key for a new job",
            }
        return job_status(venue, key) if spec.get("detach") else _wait_for_attempt(venue, key, existing["attempt"], timeout + 120)

    # Save staged input tarball inside the attempt dir so a detached worker can read it.
    adir = _attempt_dir(attempt)
    tar_path = adir / "inputs.tgz"
    tar_path.write_bytes(tar_bytes)
    os.chmod(tar_path, 0o600)

    initial_receipt = {
        "id": key,
        "owner": "colab",
        "venue": venue.get("name", "colab"),
        "attempt": attempt,
        "fingerprint": fp,
        "notebook_hash": notebook_hash,
        "state": "starting",
        "phase": "queued",
        "billing_surface": "colab_compute_units",
        "requested_hardware": shape,
        "actual_hardware": None,
        "runtime_id": None,
        "started_at": iso_utc(created),
        "finished_at": None,
        "returncode": None,
        "stdout": "",
        "stderr": "",
        "stdout_truncated": False,
        "stderr_truncated": False,
        "input_hashes": input_hashes,
        "datasets": [
            {
                "name": d["name"],
                "digest": d["digest"],
                "size_bytes": d["size_bytes"],
                "staging_seconds": None,
            }
            for d in resolved_datasets
        ],
        "checkpoint": {
            "checkpoint_id": checkpoint_meta["checkpoint_id"],
            "restored_generation": checkpoint_meta["restore_generation"],
            "restored_sha256": checkpoint_meta["restore_sha256"],
            "committed_generation": None,
            "committed_sha256": None,
            "committed_size_bytes": None,
            "committed_file_count": None,
            "status": "pending",
        }
        if checkpoint_meta
        else None,
        "outputs": {},
        "cleanup_status": "not_allocated",
        "quota_observation": {"before": None, "after": None},
        "reason": None,
    }
    _write_receipt(attempt, initial_receipt)

    worker_payload = {
        "binding": binding,
        "venue": venue,
        "storage": storage,
        "tar_path": str(tar_path),
    }

    # The run lives in its own session whether or not the caller waits: a caller killed by its
    # shell's time limit used to take the run down between Colab's grant and the receipt.
    payload_file = adir / "worker_spec.json"
    _atomic_write_json(payload_file, worker_payload)
    with open(adir / "supervisor.log", "ab") as log_fh:
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "_worker", str(payload_file)],
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            start_new_session=True,
            env=dict(os.environ),
        )
    if spec.get("detach"):
        return initial_receipt
    print(f"waiting for {key}; if this shell ends first the run goes on: compute-pool job-status {key}", file=sys.stderr)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=timeout + 720)
    # A run stopped by job-cancel gets its last word from the cancel, which is still releasing the machine
    return _wait_for_attempt(venue, key, attempt, CANCEL_SETTLES_S)


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _worker_alive(receipt: dict[str, Any]) -> bool:
    """Whether the process that runs this attempt still exists, not another one that took its number."""
    pid = receipt.get("supervisor_pid")
    if not _pid_alive(pid):
        return False
    attempt = receipt.get("attempt") or "no attempt"
    if PROC.is_dir():
        try:
            return attempt.encode() in (PROC / str(pid) / "cmdline").read_bytes()
        except OSError:
            return False
    ps = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, check=False)
    return attempt in ps.stdout


def _wait_for_attempt(venue: dict[str, Any], key: str, attempt: str, max_wait_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + max(10.0, max_wait_s)
    while True:
        doc = job_status(venue, key)
        if doc.get("state") not in ACTIVE_STATES:
            return doc
        if time.monotonic() >= deadline:
            return {**doc, "state": "unknown", "reason": f"wait timed out; check status {key}"}
        time.sleep(1.0)


def _mint_stream_plan(
    storage: dict[str, Any] | None,
    binding: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Mint short-lived single-object signed URLs transiently (never written to disk)."""
    datasets = list(binding.get("datasets") or [])
    ckpt = binding.get("checkpoint")
    if not datasets and not ckpt:
        return None, None
    if not storage:
        raise ColabError("streaming storage configuration missing for job")

    sign_ttl = min(max(int(binding["timeout"]) + SIGN_ROOM_S, 1800), colab_storage.MAX_SIGN_TTL_S)
    ds_urls: list[dict[str, Any]] = []
    for d in datasets:
        url = colab_storage.sign_object_url(storage, d["object_path"], method="GET", duration_s=sign_ttl)
        ds_urls.append({
            "name": d["name"],
            "digest": d["digest"],
            "size_bytes": int(d["size_bytes"]),
            "format": d.get("format") or "tar",
            "get_url": url,
        })

    ckpt_restore = None
    ckpt_upload = None
    if ckpt:
        if ckpt.get("restore_object_path"):
            rurl = colab_storage.sign_object_url(
                storage, ckpt["restore_object_path"], method="GET", duration_s=sign_ttl
            )
            ckpt_restore = {
                "checkpoint_id": ckpt["checkpoint_id"],
                "generation": ckpt["restore_generation"],
                "sha256": ckpt["restore_sha256"],
                "size_bytes": int(ckpt["restore_size_bytes"]),
                "get_url": rurl,
            }
        ckpt_upload = colab_storage.prepare_checkpoint_upload(
            storage, ckpt["checkpoint_id"], binding["attempt"], duration_s=sign_ttl
        )
        ckpt_upload["save_every_s"] = float(os.environ.get("COLAB_SAVE_EVERY_S") or CHECKPOINT_SAVE_EVERY_S)

    plan = {
        "datasets": ds_urls,
        "checkpoint_restore": ckpt_restore,
        "checkpoint_upload": ckpt_upload,
    }
    upload_meta = (
        {
            "checkpoint_id": ckpt_upload["checkpoint_id"],
            "generation": ckpt_upload["generation"],
            "object_path": ckpt_upload["object_path"],
            "latest_at_start": ckpt_upload["latest_at_start"],
        }
        if ckpt_upload
        else None
    )
    return plan, upload_meta


def _keep_last_save(storage: dict[str, Any] | None, upload: dict[str, Any] | None, binding: dict[str, Any], receipt: dict[str, Any]) -> str | None:
    """What to add to the reason when a job ended without its last upload: a save from while it ran is committed, if there is one."""
    if not storage or not upload:
        return None
    if not isinstance(receipt.get("checkpoint"), dict):
        receipt["checkpoint"] = {"checkpoint_id": upload["checkpoint_id"]}
    again = f"; `compute-pool job-cancel {binding['id']}` tries again"
    try:
        if colab_storage.stat_object(storage, upload["object_path"]) is None:
            return None
    except (colab_storage.StorageError, colab_storage.StorageRefused, OSError, ValueError) as exc:
        return scrub_text(f"whether it saved anything while it ran could not be looked up: {exc}") + again
    try:
        kept = colab_storage.commit_last_save(
            storage, upload["checkpoint_id"], generation=upload["generation"], object_path=upload["object_path"],
            job_id=binding["id"], attempt=binding["attempt"], runtime_id=receipt.get("runtime_id"),
            latest_was=upload.get("latest_at_start"),
        )
    except (colab_storage.StorageError, colab_storage.StorageRefused, OSError, KeyError, ValueError) as exc:
        receipt["checkpoint"]["status"] = "commit_failed"
        return scrub_text(f"its last save while it ran could not be kept: {exc}") + again
    receipt["checkpoint"].update(
        status="committed", from_a_save_while_running=True, committed_generation=kept["generation"], committed_sha256=kept["sha256"],
        committed_size_bytes=kept["size_bytes"], committed_file_count=kept["file_count"],
    )
    said = f"its last save while it ran is kept as {upload['checkpoint_id']} generation {kept['generation']}"
    return said if kept["is_latest"] else (
        f"{said}, but another job has committed since this one started, and the next run starts from that unless it is given --checkpoint-gen {kept['generation']}")


def _mark_cancelled_unasked(receipt: dict[str, Any]) -> None:
    receipt.update(state="cancelled", phase="done", cleanup_status="not_allocated", finished_at=iso_utc(),
                   reason="cancelled before Colab was asked for a machine")


def _execute_worker_payload(worker_payload: dict[str, Any]) -> dict[str, Any]:
    binding = worker_payload["binding"]
    venue = worker_payload["venue"]
    storage = worker_payload.get("storage")
    attempt = binding["attempt"]
    key = binding["id"]
    nbh = binding["notebook_hash"]
    shape = binding["requested_hardware"]
    expires = now_ts() + int(binding["ttl_seconds"])

    try:
        stream_plan, ckpt_upload_meta = _mint_stream_plan(storage, binding)
    except (colab_storage.StorageError, colab_storage.StorageRefused, ColabError) as exc:
        receipt = _read_receipt(attempt) or {
            "id": key,
            "owner": "colab",
            "attempt": attempt,
            "fingerprint": binding["fingerprint"],
            "notebook_hash": nbh,
            "billing_surface": "colab_compute_units",
            "requested_hardware": shape,
        }
        receipt["state"] = "unknown"
        receipt["phase"] = "done"
        receipt["cleanup_status"] = "not_allocated"
        receipt["finished_at"] = iso_utc()
        receipt["reason"] = f"failed to sign streaming URLs: {scrub_text(str(exc))}"
        _write_receipt(attempt, receipt)
        return receipt
    if ckpt_upload_meta:  # for job-cancel, should this process be gone by then
        _atomic_write_json(_attempt_dir(attempt) / "save.json", ckpt_upload_meta)

    # Pre-allocation durable lease entry BEFORE calling assign().
    upsert_lease(
        attempt,
        {
            "run_id": attempt,
            "key": key,
            "attempt": attempt,
            "notebook_hash": nbh,
            "endpoint": None,
            "accelerator": shape["accelerator"],
            "variant": shape["variant"],
            "high_mem": shape["high_mem"],
            "owner": binding["lease_owner"],
            "expires": expires,
            "session": binding.get("session"),
            "created_at": now_ts(),
            "status": "allocating",
        },
    )

    try:
        sdk_res = sdk_call(
            "run_job",
            {
                "binding": binding,
                "tar_path": worker_payload["tar_path"],
                "attempt_dir": str(_attempt_dir(attempt)),
                "receipt_path": str(_receipt_path(attempt)),
                "cancel_flag": str(_attempt_dir(attempt) / "cancel.flag"),
                "expires": expires,
                "stream_plan": stream_plan,
            },
            venue=venue,
            timeout=int(binding["timeout"]) + 600,
        )
    except ColabError as exc:
        receipt = _read_receipt(attempt) or {
            "id": key,
            "owner": "colab",
            "attempt": attempt,
            "fingerprint": binding["fingerprint"],
            "notebook_hash": nbh,
            "billing_surface": "colab_compute_units",
            "requested_hardware": shape,
        }
        # Reconcile an ambiguous allocation failure without creating a new VM.
        ep = receipt.get("runtime_id")
        if not ep:
            try:
                ep = _reconcile_endpoint(venue, {**shape, "notebook_hash": nbh})
                if ep:
                    receipt["runtime_id"] = ep
                    upsert_lease(attempt, {"endpoint": ep, "status": "ambiguous"})
                    # Attempt immediate release of recovered orphaned runtime.
                    un = sdk_call("unassign", {"endpoint": ep}, venue=venue, timeout=60)
                    if un.get("released"):
                        receipt["cleanup_status"] = "released"
                        upsert_lease(attempt, {"endpoint": ep, "status": "released", "released_at": now_ts()})
                    else:
                        receipt["cleanup_status"] = "release_failed"
                        upsert_lease(attempt, {"endpoint": ep, "status": "releasing"})
                else:
                    receipt["cleanup_status"] = "not_allocated"
                    # Colab may still grant a request that was in flight: `ls` and `sweep` look again
                    upsert_lease(attempt, {"status": "ambiguous", "expires": now_ts()})
            except ColabError:
                receipt["cleanup_status"] = "unknown"
                upsert_lease(attempt, {"status": "ambiguous"})
        receipt["state"] = "unknown"
        receipt["finished_at"] = iso_utc()
        kept = _keep_last_save(storage, ckpt_upload_meta, binding, receipt)
        receipt["reason"] = scrub_text(str(exc)) + (f"; {kept}" if kept else "")
        _write_receipt(attempt, receipt)
        return receipt

    receipt = sdk_res.get("receipt") or _read_receipt(attempt) or {}
    # Control-plane independent GCS verification & atomic manifest commit for checkpoints.
    if ckpt_upload_meta and storage:
        ckpt_report = sdk_res.get("checkpoint_upload") or {}
        ckpt_rcpt = receipt.setdefault(
            "checkpoint",
            {
                "checkpoint_id": ckpt_upload_meta["checkpoint_id"],
                "restored_generation": (binding.get("checkpoint") or {}).get("restore_generation"),
                "restored_sha256": (binding.get("checkpoint") or {}).get("restore_sha256"),
                "committed_generation": None,
                "committed_sha256": None,
                "committed_size_bytes": None,
                "committed_file_count": None,
                "status": "pending",
            },
        )
        if ckpt_report.get("uploaded"):
            try:
                committed = colab_storage.commit_checkpoint_generation(
                    storage,
                    ckpt_upload_meta["checkpoint_id"],
                    generation=ckpt_upload_meta["generation"],
                    object_path=ckpt_upload_meta["object_path"],
                    reported_sha256=str(ckpt_report["sha256"]),
                    reported_md5_b64=str(ckpt_report["md5_b64"]),
                    reported_size_bytes=int(ckpt_report["size_bytes"]),
                    file_count=int(ckpt_report.get("file_count") or 0),
                    job_id=key,
                    attempt=attempt,
                    runtime_id=receipt.get("runtime_id"),
                )
                ckpt_rcpt["committed_generation"] = committed["generation"]
                ckpt_rcpt["committed_sha256"] = committed["sha256"]
                ckpt_rcpt["committed_size_bytes"] = committed["size_bytes"]
                ckpt_rcpt["committed_file_count"] = committed["file_count"]
                ckpt_rcpt["upload_seconds"] = ckpt_report.get("upload_seconds")
                ckpt_rcpt["status"] = "committed"
            except (colab_storage.StorageError, colab_storage.StorageRefused, KeyError, ValueError) as exc:
                err_s = scrub_text(f"checkpoint commit verification failed: {exc}")
                ckpt_rcpt["status"] = "commit_failed"
                if receipt.get("state") == "succeeded":
                    receipt["state"] = "incomplete"
                receipt["reason"] = f"{receipt['reason']}; {err_s}" if receipt.get("reason") else err_s
        elif ckpt_report.get("error"):
            err_s = scrub_text(f"checkpoint upload failed: {ckpt_report['error']}")
            ckpt_rcpt["status"] = "upload_failed"
            if receipt.get("state") == "succeeded":
                receipt["state"] = "incomplete"
            receipt["reason"] = f"{receipt['reason']}; {err_s}" if receipt.get("reason") else err_s
        elif ckpt_rcpt.get("status") == "pending":
            ckpt_rcpt["status"] = "no_output"
        if not ckpt_report.get("uploaded"):
            kept = _keep_last_save(storage, ckpt_upload_meta, binding, receipt)
            if kept:
                receipt["reason"] = f"{receipt['reason']}; {kept}" if receipt.get("reason") else kept

    ep = receipt.get("runtime_id")
    cleanup = receipt.get("cleanup_status")
    if cleanup == "released":
        upsert_lease(attempt, {"endpoint": ep, "status": "released", "released_at": now_ts()})
    elif ep:
        upsert_lease(attempt, {"endpoint": ep, "status": "releasing" if cleanup == "release_failed" else "active"})
    elif cleanup == "not_allocated" and not receipt.get("grant_unsettled"):
        upsert_lease(attempt, {"status": "released"})
    else:
        upsert_lease(attempt, {"status": "ambiguous", "expires": now_ts()})
    _write_receipt(attempt, receipt)
    return receipt


def list_jobs() -> list[dict[str, Any]]:
    d = state_root() / "requests"
    if not d.is_dir():
        return []
    out = []
    for p in d.glob("*.json"):
        try:
            row = json.loads(p.read_text(encoding="utf-8"))
            out.append(row)
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: r.get("created") or 0, reverse=True)


NO_JOB = "no job under this key on Colab from this machine"
NO_MACHINE = "Colab gave no machine, as it does when none of that kind is free"


def refusal(code: int | None, said: str) -> str:
    """Colab's no in words. Its 503 is a web page, whose HTML used to be the whole answer."""
    said = " ".join(re.sub(r"\(?<!DOCTYPE[\s\S]*|<(?!url-redacted>)[^>]*>", " ", said, flags=re.IGNORECASE).split())
    return f"{NO_MACHINE if code in (502, 503, 504) else 'Colab allocation unavailable'} (HTTP {code}: {said})"


def has_job(key: str) -> bool:
    return _request_path(key).is_file()


def job_status(venue: dict[str, Any], key: str) -> dict[str, Any]:
    req_file = _request_path(key)
    if not req_file.is_file():
        return {"id": key, "owner": "colab", "state": "unknown", "reason": NO_JOB}
    binding = json.loads(req_file.read_text(encoding="utf-8"))
    attempt = binding["attempt"]
    receipt = _read_receipt(attempt)
    if not receipt:
        return {
            "id": key,
            "owner": "colab",
            "attempt": attempt,
            "fingerprint": binding["fingerprint"],
            "state": "unknown",
            "reason": "missing attempt receipt",
        }
    def orphaned(doc: dict[str, Any]) -> bool:
        starting = not doc.get("supervisor_pid") and (binding.get("created") or 0) >= now_ts() - STARTUP_GRACE_S
        return doc.get("state") in ACTIVE_STATES and not starting and not _worker_alive(doc)

    if orphaned(receipt):
        receipt = _read_receipt(attempt) or receipt  # it may have finished between the two looks
    if orphaned(receipt):
        with contextlib.suppress(OSError):
            if time.time() - (_attempt_dir(attempt) / "cancel.flag").stat().st_mtime < CANCEL_SETTLES_S:
                return {**receipt, "state": "stopping", "reason": "job-cancel is releasing the machine"}
        # Supervisor died unexpectedly; mark unknown and retain lease for reconcile/sweep.
        receipt["state"] = "unknown"
        receipt["reason"] = ("local colab supervisor process exited without writing terminal receipt; a machine it was "
                             "granted shows in `compute-pool ls --venue colab`, and job-cancel releases it and keeps its last save")
        _write_receipt(attempt, receipt)
    if (receipt.get("checkpoint") or {}).get("status") == "pending" and receipt.get("state") not in ACTIVE_STATES and _worker_alive(receipt):
        return {**receipt, "state": "stopping", "reason": "its checkpoint is being put away; a run started now would not find it"}
    return receipt


def job_logs(venue: dict[str, Any], key: str) -> dict[str, Any]:
    doc = job_status(venue, key)
    return {
        "id": doc.get("id", key),
        "owner": "colab",
        "attempt": doc.get("attempt"),
        "fingerprint": doc.get("fingerprint"),
        "state": doc.get("state", "unknown"),
        "stdout": doc.get("stdout", ""),
        "stderr": doc.get("stderr", ""),
        "stdout_truncated": bool(doc.get("stdout_truncated")),
        "stderr_truncated": bool(doc.get("stderr_truncated")),
        "reason": doc.get("reason"),
    }


def job_result(venue: dict[str, Any], key: str, into: str | None = None) -> dict[str, Any]:
    doc = job_status(venue, key)
    if not into or doc.get("state") != "succeeded":
        return doc
    dest = Path(into)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"expected a new directory: {dest}")
    attempt = doc["attempt"]
    out_dir = _attempt_dir(attempt) / "outputs"
    expected_outputs: dict[str, str] = doc.get("outputs") or {}
    # Verify every declared output exists and matches its recorded SHA-256 before publishing dest.
    for name, expected_sha in expected_outputs.items():
        src = out_dir / safe_filename(name)
        if not src.is_file():
            raise ValueError(f"missing collected output file: {name}")
        actual_sha = sha256_file(src)
        if actual_sha != expected_sha:
            raise ValueError(f"output SHA-256 mismatch for {name}: expected {expected_sha}, got {actual_sha}")
    dest.mkdir(mode=0o700)
    for name in expected_outputs:
        src = out_dir / safe_filename(name)
        try:
            os.link(src, dest / name)
        except OSError:
            shutil.copy2(src, dest / name)
    kept = _read_receipt(attempt)
    if kept and not _worker_alive(kept):  # so that job-status stops saying to collect it
        _write_receipt(attempt, {**kept, "collected_into": str(dest.resolve())})
    res = dict(doc)
    res["directory"] = str(dest)
    return res


def job_cancel(venue: dict[str, Any], key: str, *, storage: dict[str, Any] | None = None) -> dict[str, Any]:
    req_file = _request_path(key)
    if not req_file.is_file():
        return {"id": key, "owner": "colab", "state": "unknown", "reason": NO_JOB}
    binding = json.loads(req_file.read_text(encoding="utf-8"))
    attempt = binding["attempt"]
    flag = _attempt_dir(attempt) / "cancel.flag"
    flag.write_text(iso_utc() + "\n", encoding="utf-8")
    receipt = _read_receipt(attempt) or {
        "id": key,
        "owner": "colab",
        "attempt": attempt,
        "fingerprint": binding["fingerprint"],
        "state": "unknown",
    }

    def worker_exits(within_s: float) -> bool:
        deadline = time.monotonic() + within_s
        while _worker_alive(receipt):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
        return True

    # Before the grant there is nothing to save and the request must stop now. After it, the run sees the
    # flag by itself, collects its logs and releases the machine.
    waits_s = 0 if receipt.get("phase") in ("queued", "allocating") else CANCEL_COLLECTS_S
    if not worker_exits(waits_s):
        # The worker leads its own process group; its child is the one asking Colab, and would go on asking.
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with contextlib.suppress(OSError):
                os.killpg(receipt["supervisor_pid"], sig)
            if worker_exits(3):
                break

    # Refresh receipt; if a runtime is still known (or recoverable by notebook_hash), release it directly.
    receipt = _read_receipt(attempt) or receipt
    ep = receipt.get("runtime_id")
    shape = binding["requested_hardware"]
    # "not_allocated" is only settled once the run reached its end with an answer; until then a grant can come
    in_flight = receipt.get("cleanup_status") != "released" and (
        receipt.get("phase") != "done" or bool(receipt.get("grant_unsettled")))
    if not ep and in_flight:
        try:
            ep = _reconcile_endpoint(venue, {**shape, "notebook_hash": binding["notebook_hash"]})
            if ep:
                receipt["runtime_id"] = ep
        except ColabError as exc:
            receipt["cleanup_status"] = "unknown"
            receipt["reason"] = f"cancel reconcile failed: {scrub_text(str(exc))}"
            _write_receipt(attempt, receipt)
            return receipt

    if ep and receipt.get("cleanup_status") != "released":
        try:
            un = sdk_call("unassign", {"endpoint": ep}, venue=venue, timeout=60)
            if un.get("released"):
                receipt["cleanup_status"] = "released"
                upsert_lease(attempt, {"endpoint": ep, "status": "released", "released_at": now_ts()})
            else:
                receipt["cleanup_status"] = "release_failed"
                upsert_lease(attempt, {"endpoint": ep, "status": "releasing"})
        except ColabError as exc:
            receipt["cleanup_status"] = "release_failed"
            receipt["reason"] = f"unassign failed: {scrub_text(str(exc))}"
    elif not ep:
        receipt["cleanup_status"] = "not_allocated"
        # Colab may still grant a request that was in flight: `ls` and `sweep` look again, and it is past its use.
        # No lease means the worker never got as far as asking.
        if in_flight and attempt in get_leases():
            upsert_lease(attempt, {"status": "ambiguous", "expires": now_ts()})

    if (receipt.get("checkpoint") or {}).get("status") != "committed":  # the worker died, or was stopped above, before it could
        with contextlib.suppress(FileNotFoundError):
            plan = json.loads((_attempt_dir(attempt) / "save.json").read_text(encoding="utf-8"))
            kept = _keep_last_save(storage, plan, binding, receipt)
            if kept:
                receipt["reason"] = f"{receipt['reason']}; {kept}" if receipt.get("reason") else kept
    if receipt.get("state") in ACTIVE_STATES or receipt.get("state") == "unknown":
        receipt["state"] = "cancelled"
        receipt["finished_at"] = receipt.get("finished_at") or iso_utc()
    _write_receipt(attempt, receipt)
    return receipt


# ---------------------------------------------------------------------------
# Live Colab SDK Entry Points (runs inside google-colab-cli's Python venv)
# ---------------------------------------------------------------------------

def _build_sdk_client():
    from colab_cli.auth import AuthProvider, get_credentials
    from colab_cli.client import Client, Prod

    creds = get_credentials(provider=AuthProvider.ADC)
    return Client(Prod(), creds, use_public_api=False)


def _extract_consumption_info(info: Any) -> dict[str, Any]:
    bal = getattr(info, "paid_compute_units_balance", getattr(info, "balance", None))
    rate = getattr(info, "consumption_rate_hourly", getattr(info, "usage_rate", None))
    cnt = getattr(info, "assignments_count", None)
    return {
        "balance_cu": round(float(bal), 2) if bal is not None else None,
        "usage_rate_per_hr": round(float(rate), 4) if rate is not None else None,
        "active_assignments": int(cnt) if cnt is not None else None,
        "observed_at": iso_utc(),
    }


def _sdk_usage() -> dict[str, Any]:
    client = _build_sdk_client()
    return _extract_consumption_info(client.get_consumption_user_info())


def _list_assignments_with_eof_retry(client):
    outer = sys.exc_info()[1]  # a failed unassign is not the cause of a failed GET
    for attempt in range(3):
        try:
            return client.list_assignments() or []
        except OSError as exc:
            if attempt == 2:
                raise
            # Requests and urllib3 wrap SSLEOFError even when they make only one attempt.
            cause: BaseException | None = exc
            seen = {id(outer)}
            while cause is not None and id(cause) not in seen:
                if isinstance(cause, ssl.SSLEOFError) or (cause.args and isinstance(cause.args[0], ssl.SSLEOFError)):
                    break
                seen.add(id(cause))
                cause = cause.__cause__ or cause.__context__
            else:
                raise
            time.sleep(2 ** attempt)


def _sdk_assignments() -> dict[str, Any]:
    client = _build_sdk_client()
    items = _list_assignments_with_eof_retry(client)
    out = []
    for a in items:
        accel = getattr(a.accelerator, "value", str(a.accelerator))
        variant = getattr(a.variant, "name", str(a.variant))
        shape = getattr(a.machine_shape, "name", str(a.machine_shape))
        out.append({
            "endpoint": a.endpoint,
            "accelerator": accel,
            "variant": variant,
            "machine_shape": shape,
        })
    return {"assignments": out, "observed_at": iso_utc()}


def _sdk_resolve_enums(variant_s: str, accel_s: str, high_mem: bool):
    from colab_cli.client import Accelerator, Variant, resolve_assign_shape

    variant = Variant(variant_s)
    accelerator = Accelerator(accel_s)
    shape = resolve_assign_shape(accelerator, high_mem=high_mem)
    return variant, accelerator, shape


def _sdk_reconcile(payload: dict[str, Any]) -> dict[str, Any]:
    from colab_cli.client import Assignment

    client = _build_sdk_client()
    nbh = uuid.UUID(payload["notebook_hash"])
    variant, accelerator, shape = _sdk_resolve_enums(
        payload["variant"], payload["accelerator"], bool(payload.get("high_mem"))
    )
    res = client._get_assignment(nbh, variant, accelerator, shape)
    if isinstance(res, Assignment):
        return {"found": True, "endpoint": res.endpoint}
    return {"found": False, "endpoint": None}


def _sdk_unassign(payload: dict[str, Any]) -> dict[str, Any]:
    endpoint = str(payload["endpoint"])
    client = _build_sdk_client()
    try:
        client.unassign(endpoint)
    except Exception as exc:  # noqa: BLE001  # colab_cli / requests / urllib3 raise heterogeneous errors
        # Check if it's already gone before failing.
        remaining = {a.endpoint for a in _list_assignments_with_eof_retry(client)}
        if endpoint not in remaining:
            return {"released": True, "already_gone": True}
        return {"released": False, "error": scrub_text(str(exc))}
    # Verify release against live server listing.
    for _ in range(3):
        remaining = {a.endpoint for a in _list_assignments_with_eof_retry(client)}
        if endpoint not in remaining:
            return {"released": True}
        time.sleep(1.0)
    return {"released": False}


def _extract_stream_text(outputs: list[dict[str, Any]]) -> tuple[str, str]:
    out_parts, err_parts = [], []
    for o in outputs or []:
        otype = o.get("output_type")
        if otype == "stream":
            txt = o.get("text") or ""
            if isinstance(txt, list):
                txt = "".join(txt)
            if o.get("name") == "stderr":
                err_parts.append(txt)
            else:
                out_parts.append(txt)
        elif otype == "error":
            err_parts.append(f"{o.get('ename', 'Error')}: {o.get('evalue', '')}\n")
    return "".join(out_parts), "".join(err_parts)


def _extract_sentinel_json(text: str, prefix: str) -> dict[str, Any] | None:
    for line in reversed((text or "").splitlines()):
        idx = line.find(prefix)
        if idx != -1:
            raw = line[idx + len(prefix) :].strip()
            try:
                val = json.loads(raw)
                if isinstance(val, dict):
                    return val
            except ValueError:
                continue
    return None


def _build_remote_probe_code() -> str:
    return (
        "import json, os, platform, subprocess\n"
        "mem = 0\n"
        "try:\n"
        "  for ln in open('/proc/meminfo'):\n"
        "    if ln.startswith('MemTotal:'):\n"
        "      mem = int(ln.split()[1]) * 1024; break\n"
        "except Exception: pass\n"
        "gpus = []\n"
        "try:\n"
        "  p = subprocess.run(['nvidia-smi', '--query-gpu=name,compute_cap,memory.total,driver_version', '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=15)\n"
        "  if p.returncode == 0:\n"
        "    for ln in p.stdout.strip().splitlines():\n"
        "      parts = [x.strip() for x in ln.split(',')]\n"
        "      if len(parts) >= 3:\n"
        "        gpus.append({'name': parts[0], 'compute_cap': parts[1], 'memory_total_mib': int(float(parts[2])), 'driver_version': parts[3] if len(parts) > 3 else None})\n"
        "except Exception: pass\n"
        "nvcc = None\n"
        "try:\n"
        "  p = subprocess.run(['nvcc', '--version'], capture_output=True, text=True, timeout=10)\n"
        "  if p.returncode == 0: nvcc = p.stdout.strip().splitlines()[-1]\n"
        "except Exception: pass\n"
        "info = {'machine': platform.machine(), 'cpus': os.cpu_count(), 'mem_total_bytes': mem, 'gpus': gpus, 'python': platform.python_version(), 'nvcc': nvcc}\n"
        "print('HOV' + 'PROBE:' + json.dumps(info))\n"
    )


def _build_remote_supervisor_script() -> str:
    return r'''#!/usr/bin/env python3
import base64, hashlib, json, os, re, subprocess, sys, tarfile, threading, time
from pathlib import Path

cfg_path = Path(sys.argv[1])
cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
job_dir = Path(cfg["job_dir"])
work_dir = job_dir / "work"
done_file = job_dir / ("DONE-" + cfg["token"])
meta_file = job_dir / "meta.json"
stdout_file = job_dir / "stdout.log"
stderr_file = job_dir / "stderr.log"
urls_file = job_dir / "urls.json"

URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s\"'<>]+")

def scrub(s: str) -> str:
    return URL_RE.sub("<url-redacted>", str(s or ""))

stream_plan = {}
if urls_file.is_file():
    try:
        stream_plan = json.loads(urls_file.read_text(encoding="utf-8"))
    finally:
        try:
            urls_file.unlink()
        except OSError:
            pass

def hash_dual(p: Path):
    h_sha = hashlib.sha256()
    h_md5 = hashlib.md5()
    sz = 0
    with open(p, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h_sha.update(b)
            h_md5.update(b)
            sz += len(b)
    return h_sha.hexdigest(), base64.b64encode(h_md5.digest()).decode("ascii"), sz

def safe_extract(archive_path: Path, dest_dir: Path) -> int:
    dest_dir.mkdir(parents=True, exist_ok=True)
    cnt = 0
    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        for m in members:
            mp = Path(m.name)
            if mp.is_absolute() or ".." in mp.parts:
                raise RuntimeError(f"unsafe tar path: {m.name!r}")
            if m.issym() or m.islnk() or m.isdev():
                raise RuntimeError(f"disallowed special tar entry: {m.name!r}")
            if m.isfile():
                cnt += 1
        try:
            tf.extractall(dest_dir, members=members, filter="data")
        except TypeError:
            tf.extractall(dest_dir, members=members)
    return cnt

def curl_get(url: str, dst: Path) -> None:
    p = subprocess.run(
        ["curl", "--fail", "--location", "--retry", "3", "--retry-delay", "2", "--silent", "--show-error", "-o", str(dst), url],
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"curl GET failed (exit {p.returncode}): {scrub(p.stderr or p.stdout)}")

def curl_put(url: str, src: Path, retries: int = 3, stall_s: int = 120) -> None:
    p = subprocess.run(
        ["curl", "--fail", "--connect-timeout", "30", "--speed-limit", "1024", "--speed-time", str(stall_s), "--retry", str(retries), "--retry-delay", "2", "--silent", "--show-error", "-X", "PUT",
         "-H", "Content-Type: application/octet-stream", "--upload-file", str(src), url],
        capture_output=True,
        text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"curl PUT failed (exit {p.returncode}): {scrub(p.stderr or p.stdout)}")

def package_dir_gz(src_dir: Path, dst_arc: Path, stop=None) -> int:
    def _reset(ti):
        ti.uid = 0
        ti.gid = 0
        ti.uname = ""
        ti.gname = ""
        ti.mtime = 0
        return ti
    cnt = 0
    with tarfile.open(dst_arc, "w:gz", dereference=True) as tf:  # a hard link as a file: restoring refuses links
        for root, dirs, files in os.walk(src_dir):
            dirs.sort()
            files.sort()
            rp = Path(root)
            for fn in files:
                fp = rp / fn
                if stop and stop.is_set():
                    raise RuntimeError("the job ended")
                if fp.is_symlink() or not fp.is_file():
                    continue
                rel = fp.relative_to(src_dir).as_posix()
                tf.add(fp, arcname=rel, recursive=False, filter=_reset)
                cnt += 1
    return cnt

datasets_dir = work_dir / "datasets"
ckpt_in_dir = work_dir / "checkpoint_in"
ckpt_out_dir = work_dir / "checkpoint_out"
staging_error = None
dataset_timings = {}
ckpt_restore_seconds = None

try:
    for ds in stream_plan.get("datasets") or []:
        t0 = time.monotonic()
        dname = ds["name"]
        arc = job_dir / f"ds-{dname}.tar"
        try:
            curl_get(ds["get_url"], arc)
            got_sha, _md5, got_sz = hash_dual(arc)
            if got_sha != ds["digest"]:
                raise RuntimeError(f"dataset {dname} SHA-256 mismatch: {got_sha} != {ds['digest']}")
            safe_extract(arc, datasets_dir / dname)
        finally:
            try:
                arc.unlink()
            except OSError:
                pass
        dataset_timings[dname] = round(time.monotonic() - t0, 3)

    ckpt_r = stream_plan.get("checkpoint_restore")
    if ckpt_r:
        t0 = time.monotonic()
        arc = job_dir / "ckpt-restore.tar.gz"
        try:
            curl_get(ckpt_r["get_url"], arc)
            got_sha, _md5, _sz = hash_dual(arc)
            if got_sha != ckpt_r["sha256"]:
                raise RuntimeError(f"checkpoint restore SHA-256 mismatch: {got_sha} != {ckpt_r['sha256']}")
            safe_extract(arc, ckpt_in_dir)
        finally:
            try:
                arc.unlink()
            except OSError:
                pass
        ckpt_restore_seconds = round(time.monotonic() - t0, 3)
except Exception as exc:
    staging_error = scrub(f"{type(exc).__name__}: {exc}")

if cfg.get("checkpoint_id"):
    ckpt_in_dir.mkdir(parents=True, exist_ok=True)
    ckpt_out_dir.mkdir(parents=True, exist_ok=True)

saves = {"count": 0, "error": None}
job_ended = threading.Event()

def ckpt_files():
    out = []
    for p in ckpt_out_dir.rglob("*"):
        if p.is_file() and not p.is_symlink():
            st = p.stat()
            out.append((p.relative_to(ckpt_out_dir).as_posix(), st.st_size, st.st_mtime_ns))
    return sorted(out)

def save_while_running(up):
    # Colab can take the machine away at any time. While .complete says that checkpoint_out is good to resume from,
    # it is uploaded again and again to the one object; a new upload replaces the last one only when it is whole.
    every = float(up.get("save_every_s") or 900)
    quiet = min(10.0, every / 2)
    sent, due = None, 0.0
    try:
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
    except (AttributeError, OSError):
        pass
    arc = job_dir / "ckpt-running.tar.gz"
    while not job_ended.wait(min(15.0, every / 4)):
        if time.monotonic() < due or not (ckpt_out_dir / ".complete").is_file():
            continue
        try:
            seen = ckpt_files()
            if len(seen) < 2 or seen == sent or time.time() - max(m for _, _, m in seen) / 1e9 < quiet:
                continue
            package_dir_gz(ckpt_out_dir, arc, stop=job_ended)
            if ckpt_files() != seen:  # it was written to meanwhile
                continue
            curl_put(up["put_url"], arc, retries=0, stall_s=int(min(60, max(3, every))))  # the job's end waits for it
            sent = seen
            saves["count"] += 1
            due = time.monotonic() + every
        except Exception as exc:  # the job goes on, and the next round tries again
            if job_ended.is_set():
                break
            saves["error"] = scrub(f"{type(exc).__name__}: {exc}")
            due = time.monotonic() + min(every, 60.0)
        finally:
            try:
                arc.unlink()
            except OSError:
                pass

saver = None
if staging_error is None and stream_plan.get("checkpoint_upload"):
    saver = threading.Thread(target=save_while_running, args=(stream_plan["checkpoint_upload"],), daemon=True)
    saver.start()

rc = 1
err_note = None
if staging_error is None:
    child_env = dict(os.environ)
    child_env["HOV_DATASETS_DIR"] = str(datasets_dir)
    child_env["HOV_CHECKPOINT_IN"] = str(ckpt_in_dir)
    child_env["HOV_CHECKPOINT_OUT"] = str(ckpt_out_dir)
    if cfg.get("checkpoint_id"):
        child_env["HOV_CHECKPOINT_ID"] = str(cfg["checkpoint_id"])
    if cfg.get("restored_generation"):
        child_env["HOV_CHECKPOINT_GEN"] = str(cfg["restored_generation"])
    try:
        with open(stdout_file, "wb") as out_f, open(stderr_file, "wb") as err_f:
            proc = subprocess.Popen(
                cfg["argv"],
                cwd=str(work_dir),
                env=child_env,
                stdout=out_f,
                stderr=err_f,
                stdin=subprocess.DEVNULL,
            )
            (job_dir / "child_pid").write_text(str(proc.pid), encoding="utf-8")
            rc = proc.wait()
    except Exception as exc:
        err_note = scrub(f"{type(exc).__name__}: {exc}")
        with open(stderr_file, "ab") as err_f:
            err_f.write((err_note + "\n").encode("utf-8", errors="replace"))
        rc = 127
else:
    err_note = staging_error
    with open(stderr_file, "ab") as err_f:
        err_f.write((staging_error + "\n").encode("utf-8", errors="replace"))

job_ended.set()
if saver:
    saver.join()  # or a late save could land on top of the last upload

output_hashes = {}
missing_outputs = []
if staging_error is None:
    for name in cfg.get("outputs") or []:
        p = work_dir / name
        if p.is_file():
            output_hashes[name] = hash_dual(p)[0]
        else:
            missing_outputs.append(name)

ckpt_upload_res = {"uploaded": False}
ckpt_up = stream_plan.get("checkpoint_upload")
if staging_error is None and ckpt_up and ckpt_out_dir.is_dir():
    has_files = any(p.is_file() and not p.is_symlink() for p in ckpt_out_dir.rglob("*"))
    allow_commit = (rc == 0) or (ckpt_out_dir / ".complete").is_file()
    if has_files and allow_commit:
        t0 = time.monotonic()
        arc = job_dir / "ckpt-upload.tar.gz"
        try:
            fcnt = package_dir_gz(ckpt_out_dir, arc)
            sha_hex, md5_b64, sz = hash_dual(arc)
            curl_put(ckpt_up["put_url"], arc)
            ckpt_upload_res = {
                "uploaded": True,
                "generation": ckpt_up["generation"],
                "sha256": sha_hex,
                "md5_b64": md5_b64,
                "size_bytes": sz,
                "file_count": fcnt,
                "upload_seconds": round(time.monotonic() - t0, 3),
            }
        except Exception as exc:
            ckpt_upload_res = {"uploaded": False, "error": scrub(f"{type(exc).__name__}: {exc}")}
        finally:
            try:
                arc.unlink()
            except OSError:
                pass

meta = {
    "returncode": rc,
    "output_hashes": output_hashes,
    "missing_outputs": missing_outputs,
    "staging_error": staging_error,
    "dataset_timings": dataset_timings,
    "checkpoint_restore_seconds": ckpt_restore_seconds,
    "checkpoint_upload": ckpt_upload_res,
    "checkpoint_saves": saves,
    "finished_at": time.time(),
    "error": err_note,
}
tmp = meta_file.with_suffix(".tmp")
tmp.write_text(json.dumps(meta), encoding="utf-8")
os.replace(tmp, meta_file)
done_file.write_text("done\n", encoding="utf-8")
'''


def _sdk_run_job(payload: dict[str, Any]) -> dict[str, Any]:
    from colab_cli.client import (
        ColabRequestError,
        PostAssignmentResponse,
        TooManyAssignmentsError,
    )
    from colab_cli.contents import ContentsClient
    from colab_cli.runtime import ColabRuntime
    from colab_cli.state import SessionState

    binding = payload["binding"]
    tar_path = Path(payload["tar_path"])
    attempt_dir = Path(payload["attempt_dir"])
    receipt_path = Path(payload["receipt_path"])
    cancel_flag = Path(payload["cancel_flag"])
    expires = int(payload["expires"])

    attempt = binding["attempt"]
    nbh = uuid.UUID(binding["notebook_hash"])
    shape = binding["requested_hardware"]
    timeout_s = int(binding["timeout"])
    outputs_decl = list(binding.get("outputs") or [])
    input_hashes = dict(binding.get("input_hashes") or {})
    argv = list(binding["argv"])

    receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
    client = _build_sdk_client()

    def save_receipt():
        _atomic_write_json(receipt_path, receipt)

    def read_cu() -> dict[str, Any] | None:
        try:
            return _extract_consumption_info(client.get_consumption_user_info())
        except Exception:  # noqa: BLE001  # telemetry probe must never abort job execution
            return None

    receipt.setdefault("quota_observation", {})["before"] = read_cu()
    receipt["phase"] = "allocating"
    save_receipt()

    variant, accelerator, assign_shape = _sdk_resolve_enums(
        shape["variant"], shape["accelerator"], bool(shape.get("high_mem"))
    )

    endpoint = None
    proxy_url = None
    proxy_token = None
    runtime = None
    session_state = None

    def make_runtime():
        nonlocal runtime, session_state
        if runtime is not None:
            with contextlib.suppress(Exception):
                runtime.stop()
        session_state = SessionState(
            name=f"hov-{attempt[:8]}",
            token=proxy_token,
            url=proxy_url,
            endpoint=endpoint,
            variant=variant.value,
            accelerator=accelerator.value,
            machine_shape=assign_shape.name,
        )
        runtime = ColabRuntime(proxy_url, proxy_token)
        return runtime

    def refresh_proxy() -> bool:
        nonlocal proxy_url, proxy_token
        with contextlib.suppress(Exception):
            for a in client.list_assignments() or []:
                if a.endpoint == endpoint and a.runtime_proxy_info:
                    proxy_url = a.runtime_proxy_info.url
                    proxy_token = a.runtime_proxy_info.token
                    return True
        return False

    def exec_with_retry(code: str, call_timeout: float = 60.0, retries: int = 3) -> tuple[str, str]:
        last_err = None
        for i in range(retries):
            try:
                if runtime is None:
                    make_runtime()
                outs = runtime.execute_code(code, timeout=call_timeout)
                return _extract_stream_text(outs)
            except Exception as exc:  # noqa: BLE001  # websocket / Jupyter / HTTP errors retry
                last_err = exc
                if i < retries - 1:
                    refresh_proxy()
                    make_runtime()
                    time.sleep(2.0 * (i + 1))
        raise ColabError(f"kernel execution failed after {retries} attempts: {scrub_text(str(last_err))}")

    try:
        # 1. Allocate with persisted deterministic notebook_hash.
        if cancel_flag.is_file():
            _mark_cancelled_unasked(receipt)
            save_receipt()
            return {"receipt": receipt}
        try:
            res = client.assign(nbh, variant=variant, accelerator=accelerator, shape=assign_shape)
        except TooManyAssignmentsError as exc:
            receipt["state"] = "refused"
            receipt["phase"] = "done"
            receipt["cleanup_status"] = "not_allocated"
            receipt["finished_at"] = iso_utc()
            receipt["reason"] = (
                "Colab refused: this account already holds as many runtimes as it may (HTTP 412; it has held "
                f"{CPU_RUNTIMES_AT_ONCE} CPU runtimes at once, never more). `compute-pool ls --venue colab` shows them; "
                f"run again when one ends: {scrub_text(str(exc))}")
            save_receipt()
            return {"receipt": receipt}
        except ColabRequestError as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            body_snippet = scrub_text(str(getattr(exc, "response_body", "") or "").strip().replace("\n", " ")[:200])
            receipt["state"] = "refused" if code in (400, 502, 503, 504) else "unknown"
            receipt["phase"] = "done"
            receipt["cleanup_status"] = "not_allocated"
            # Only a 4xx is a no. After a 5xx or a broken connection the machine can still be granted.
            receipt["grant_unsettled"] = not (code and 400 <= code < 500)
            receipt["finished_at"] = iso_utc()
            receipt["reason"] = refusal(code, scrub_text(str(exc)) + (f" ({body_snippet})" if body_snippet else ""))
            save_receipt()
            return {"receipt": receipt}
        except Exception:
            # A read timeout or a dropped connection is no answer at all: the machine can still be granted.
            receipt["grant_unsettled"] = True
            raise

        if isinstance(res, PostAssignmentResponse):
            endpoint = res.endpoint
            proxy_url = res.runtime_proxy_info.url
            proxy_token = res.runtime_proxy_info.token
        else:
            endpoint = res.endpoint
            proxy_url = res.runtime_proxy_info.url
            proxy_token = res.runtime_proxy_info.token

        receipt["runtime_id"] = endpoint
        receipt["cleanup_status"] = "active"
        receipt["phase"] = "verifying_hardware"
        save_receipt()
        upsert_lease(
            attempt,
            {
                "endpoint": endpoint,
                "status": "active",
                "expires": expires,
            },
        )

        # 2. Verify live hardware BEFORE staging or running workload.
        out_txt, _err_txt = exec_with_retry(_build_remote_probe_code(), call_timeout=60.0)
        actual_hw = _extract_sentinel_json(out_txt, "HOVPROBE:")
        receipt["actual_hardware"] = actual_hw
        ok_hw, hw_reason = verify_hardware(shape, actual_hw or {})
        if not ok_hw:
            receipt["state"] = "refused"
            receipt["reason"] = f"hardware verification failed: {hw_reason}"
            save_receipt()
            return {"receipt": receipt}

        # 3. Stage inputs and verify SHA-256 on the VM.
        receipt["phase"] = "staging"
        save_receipt()
        job_dir = f"/content/hov-job-{attempt}"
        prep_code = (
            f"import os\n"
            f"os.makedirs({job_dir!r} + '/work', exist_ok=True)\n"
            f"print('HOV' + 'PREP:' + '{{\"ok\": true}}')\n"
        )
        exec_with_retry(prep_code, call_timeout=45.0)

        contents = ContentsClient(session_state)
        if tar_path.is_file():
            contents.upload(str(tar_path), f"{job_dir}/inputs.tgz")

        sup_src = _build_remote_supervisor_script()
        token = str(time.time_ns())
        ckpt_bind = binding.get("checkpoint") or {}
        cfg_obj = {
            "job_dir": job_dir,
            "token": token,
            "argv": argv,
            "outputs": outputs_decl,
            "checkpoint_id": ckpt_bind.get("checkpoint_id"),
            "restored_generation": ckpt_bind.get("restore_generation"),
        }
        stream_plan = payload.get("stream_plan")
        urls_write_stmt = ""
        if stream_plan:
            urls_b64 = base64.b64encode(json.dumps(stream_plan).encode("utf-8")).decode("ascii")
            urls_write_stmt = (
                f"up = job_dir / 'urls.json'\n"
                f"up.write_bytes(base64.b64decode({urls_b64!r}))\n"
                f"os.chmod(up, 0o600)\n"
            )
        unpack_and_launch = (
            "import base64, hashlib, json, os, subprocess, tarfile\n"
            "from pathlib import Path\n"
            f"job_dir = Path({job_dir!r})\n"
            "work_dir = job_dir / 'work'\n"
            "tar_p = job_dir / 'inputs.tgz'\n"
            "if tar_p.is_file():\n"
            "  with tarfile.open(tar_p, 'r:gz') as tf:\n"
            "    try: tf.extractall(work_dir, filter='data')\n"
            "    except TypeError: tf.extractall(work_dir)\n"
            f"expected = json.loads({json.dumps(input_hashes)!r})\n"
            "for name, want in expected.items():\n"
            "  p = work_dir / name\n"
            "  if not p.is_file(): raise RuntimeError('missing staged input ' + name)\n"
            "  h = hashlib.sha256(p.read_bytes()).hexdigest()\n"
            "  if h != want: raise RuntimeError(f'input hash mismatch {name}: {h} != {want}')\n"
            f"(job_dir / 'supervisor.py').write_bytes(base64.b64decode({base64.b64encode(sup_src.encode()).decode()!r}))\n"
            f"(job_dir / 'cfg.json').write_text({json.dumps(cfg_obj)!r}, encoding='utf-8')\n"
            + urls_write_stmt
            + "pgid_file = job_dir / 'pgid'\n"
            "if not pgid_file.is_file():\n"
            "  p = subprocess.Popen(['python3', str(job_dir / 'supervisor.py'), str(job_dir / 'cfg.json')], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
            "  pgid_file.write_text(str(p.pid), encoding='utf-8')\n"
            "print('HOV' + 'LAUNCH:' + json.dumps({'pgid': int(pgid_file.read_text().strip())}))\n"
        )
        launch_out, launch_err = exec_with_retry(unpack_and_launch, call_timeout=90.0)
        launch_info = _extract_sentinel_json(launch_out, "HOVLAUNCH:")
        if not launch_info or not launch_info.get("pgid"):
            raise ColabError(f"failed to confirm detached job launch: {scrub_text(launch_err or launch_out)}")

        receipt["state"] = "running"
        receipt["phase"] = "running"
        save_receipt()

        # 4. Poll detached job until completion, wall-clock deadline, or cancel.
        deadline = time.monotonic() + timeout_s
        poll_code = (
            "import json, os\n"
            "from pathlib import Path\n"
            f"job_dir = Path({job_dir!r})\n"
            f"done = (job_dir / 'DONE-{token}').is_file()\n"
            "pgid = int((job_dir / 'pgid').read_text().strip()) if (job_dir / 'pgid').is_file() else 0\n"
            "alive = False\n"
            "if pgid > 1:\n"
            "  try:\n"
            "    os.kill(pgid, 0); alive = True\n"
            "  except OSError: alive = False\n"
            "state = 'DONE' if done else ('RUNNING' if alive else 'DEAD')\n"
            "print('HOV' + 'POLL:' + json.dumps({'state': state, 'pgid': pgid}))\n"
        )
        kill_code = (
            "import os, signal, time\n"
            "from pathlib import Path\n"
            f"p = Path({job_dir!r}) / 'pgid'\n"
            "pgid = int(p.read_text().strip()) if p.is_file() else 0\n"
            "if pgid > 1:\n"
            "  for sig in (signal.SIGTERM, signal.SIGKILL):\n"
            "    try: os.killpg(pgid, sig)\n"
            "    except OSError: pass\n"
            "    time.sleep(1.0)\n"
            "print('HOV' + 'KILL:{\"ok\":true}')\n"
        )

        final_status = "running"
        while True:
            if cancel_flag.is_file():
                final_status = "cancelled"
                try:
                    exec_with_retry(kill_code, call_timeout=30.0, retries=1)
                except ColabError:
                    pass
                break
            if time.monotonic() >= deadline:
                final_status = "timeout"
                try:
                    exec_with_retry(kill_code, call_timeout=30.0, retries=1)
                except ColabError:
                    pass
                break
            p_out, _ = exec_with_retry(poll_code, call_timeout=45.0, retries=3)
            poll_info = _extract_sentinel_json(p_out, "HOVPOLL:")
            if poll_info:
                st = poll_info.get("state")
                if st == "DONE":
                    final_status = "done"
                    break
                if st == "DEAD":
                    final_status = "dead"
                    break
            sleep_s = min(DEFAULT_POLL_INTERVAL_S, max(0.5, deadline - time.monotonic()))
            time.sleep(sleep_s)

        # 5. Collect bounded stdout/stderr, metadata, and declared outputs BEFORE teardown.
        receipt["phase"] = "collecting"
        save_receipt()
        collect_code = (
            "import base64, json\n"
            "from pathlib import Path\n"
            f"job_dir = Path({job_dir!r})\n"
            f"limit = {DEFAULT_LOG_BYTES}\n"
            "def read_tail(p):\n"
            "  if not p.is_file(): return '', False\n"
            "  raw = p.read_bytes()\n"
            "  trunc = len(raw) > limit\n"
            "  return base64.b64encode(raw[-limit:]).decode('ascii'), trunc\n"
            "out_b64, out_t = read_tail(job_dir / 'stdout.log')\n"
            "err_b64, err_t = read_tail(job_dir / 'stderr.log')\n"
            "meta = json.loads((job_dir / 'meta.json').read_text(encoding='utf-8')) if (job_dir / 'meta.json').is_file() else None\n"
            "print('HOV' + 'COLLECT:' + json.dumps({'stdout_b64': out_b64, 'stdout_truncated': out_t, 'stderr_b64': err_b64, 'stderr_truncated': err_t, 'meta': meta}))\n"
        )
        c_out, _ = exec_with_retry(collect_code, call_timeout=60.0, retries=2)
        c_info = _extract_sentinel_json(c_out, "HOVCOLLECT:") or {}
        stdout_raw = base64.b64decode(c_info.get("stdout_b64") or "").decode("utf-8", errors="replace")
        stderr_raw = base64.b64decode(c_info.get("stderr_b64") or "").decode("utf-8", errors="replace")
        receipt["stdout"] = scrub_text(stdout_raw)
        receipt["stderr"] = scrub_text(stderr_raw)
        receipt["stdout_truncated"] = bool(c_info.get("stdout_truncated"))
        receipt["stderr_truncated"] = bool(c_info.get("stderr_truncated"))

        meta = c_info.get("meta") or {}
        ds_timings = meta.get("dataset_timings") or {}
        if ds_timings and isinstance(receipt.get("datasets"), list):
            for entry in receipt["datasets"]:
                if entry.get("name") in ds_timings:
                    entry["staging_seconds"] = ds_timings[entry["name"]]
        if meta.get("checkpoint_restore_seconds") is not None and isinstance(receipt.get("checkpoint"), dict):
            receipt["checkpoint"]["restore_seconds"] = meta["checkpoint_restore_seconds"]
        if meta.get("checkpoint_saves") and isinstance(receipt.get("checkpoint"), dict):
            receipt["checkpoint"]["saves_while_running"] = meta["checkpoint_saves"]

        ckpt_upload_report = meta.get("checkpoint_upload") or {}
        if final_status == "cancelled":
            receipt["state"] = "cancelled"
            receipt["reason"] = "cancelled by caller"
        elif final_status == "timeout":
            receipt["state"] = "timeout"
            receipt["reason"] = f"exceeded wall-clock timeout ({timeout_s}s)"
        elif final_status == "dead":
            receipt["state"] = "incomplete"
            receipt["reason"] = "remote job supervisor died before writing completion marker"
        elif meta.get("staging_error"):
            receipt["state"] = "incomplete"
            receipt["reason"] = scrub_text(f"streaming staging failed: {meta['staging_error']}")
        else:
            rc = meta.get("returncode")
            receipt["returncode"] = rc
            missing = meta.get("missing_outputs") or []
            remote_hashes = meta.get("output_hashes") or {}
            out_dir = attempt_dir / "outputs"
            out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            verified_outputs: dict[str, str] = {}
            transfer_err = None
            if rc == 0:
                if missing:
                    transfer_err = f"declared output(s) missing on runtime: {', '.join(missing)}"
                else:
                    for name in outputs_decl:
                        local_dst = out_dir / safe_filename(name)
                        try:
                            contents.download(f"{job_dir}/work/{name}", str(local_dst))
                            os.chmod(local_dst, 0o600)
                            got_sha = sha256_file(local_dst)
                            want_sha = remote_hashes.get(name)
                            if want_sha and got_sha != want_sha:
                                transfer_err = f"downloaded SHA-256 mismatch for {name}: {got_sha} != {want_sha}"
                                break
                            verified_outputs[name] = got_sha
                        except Exception as exc:  # noqa: BLE001  # capture any ContentsClient / IO error
                            transfer_err = f"failed to download output {name}: {scrub_text(str(exc))}"
                            break
            receipt["outputs"] = verified_outputs
            if rc == 0 and not transfer_err:
                receipt["state"] = "succeeded"
            elif transfer_err:
                receipt["state"] = "incomplete"
                receipt["reason"] = transfer_err
            else:
                receipt["state"] = "failed"
                receipt["reason"] = meta.get("error") or f"command exited {rc}"

        receipt["finished_at"] = iso_utc()
        save_receipt()
        return {"receipt": receipt, "checkpoint_upload": ckpt_upload_report}

    finally:
        if runtime is not None:
            with contextlib.suppress(Exception):
                runtime.stop()
        if endpoint:
            receipt["phase"] = "releasing"
            save_receipt()
            un_res = _sdk_unassign({"endpoint": endpoint})
            if un_res.get("released"):
                receipt["cleanup_status"] = "released"
                upsert_lease(attempt, {"endpoint": endpoint, "status": "released", "released_at": now_ts()})
            else:
                receipt["cleanup_status"] = "release_failed"
                upsert_lease(attempt, {"endpoint": endpoint, "status": "releasing"})
                err_msg = un_res.get("error") or f"endpoint {endpoint} remained listed after unassign"
                receipt["reason"] = (
                    f"{receipt['reason']}; cleanup failed: {err_msg}"
                    if receipt.get("reason")
                    else f"cleanup failed: {err_msg}"
                )
        receipt["phase"] = "done"
        receipt.setdefault("quota_observation", {})["after"] = read_cu()
        if not receipt.get("finished_at"):
            receipt["finished_at"] = iso_utc()
        save_receipt()


def _run_sdk_cli(op: str) -> int:
    raw = sys.stdin.read()
    req = json.loads(raw) if raw.strip() else {}
    payload = req.get("payload") or {}
    try:
        if op == "usage":
            res = _sdk_usage()
        elif op == "assignments":
            res = _sdk_assignments()
        elif op == "reconcile":
            res = _sdk_reconcile(payload)
        elif op == "unassign":
            res = _sdk_unassign(payload)
        elif op == "run_job":
            res = _sdk_run_job(payload)
        else:
            res = {"error": f"unknown sdk op {op!r}"}
    except Exception as exc:  # noqa: BLE001  # CLI JSON error boundary
        print(json.dumps({"error": scrub_text(f"{type(exc).__name__}: {exc}")}))
        return 1
    print(json.dumps(res))
    return 0


def rpc_dispatch(
    venue: dict[str, Any],
    op: str,
    payload: dict[str, Any],
    *,
    storage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Handle one fleet-compatible JSON RPC request for Colab."""
    if op == "start":
        return submit_job(venue, payload, storage=storage)
    if op == "status":
        return job_status(venue, str(payload["key"]))
    if op == "logs":
        return job_logs(venue, str(payload["key"]))
    if op == "result":
        return job_result(venue, str(payload["key"]), payload.get("into"))
    if op == "cancel":
        return job_cancel(venue, str(payload["key"]), storage=storage)
    if op == "jobs":
        return {"jobs": list_jobs()}
    raise ColabRefused(f"unknown rpc op {op!r}")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["_sdk"] and len(argv) == 2:
        return _run_sdk_cli(argv[1])
    if argv[:1] == ["_worker"] and len(argv) == 2:
        payload = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
        attempt = payload["binding"]["attempt"]
        _write_receipt(attempt, {**(_read_receipt(attempt) or {}), "supervisor_pid": os.getpid()})
        # Number first, then the flag; job-cancel sets the flag, then reads the number. One of them sees the other.
        if (_attempt_dir(attempt) / "cancel.flag").is_file():
            receipt = _read_receipt(attempt) or {}
            _mark_cancelled_unasked(receipt)
            _write_receipt(attempt, receipt)
            return 0
        _execute_worker_payload(payload)
        return 0
    if argv[:1] == ["_rpc"]:
        req = json.loads(sys.stdin.read() or "{}")
        try:
            res = rpc_dispatch(
                req.get("venue") or {"name": "colab"},
                req["op"],
                req.get("payload") or {},
                storage=req.get("storage"),
            )
        except (ColabRefused, FileExistsError, ValueError) as exc:
            print(json.dumps({"state": "refused", "reason": str(exc)}))
            return 0
        except ColabError as exc:
            print(json.dumps({"state": "unknown", "reason": scrub_text(str(exc))}))
            return 0
        print(json.dumps(res))
        return 0

    parser = argparse.ArgumentParser(prog="colab_runner.py")
    parser.add_argument("action", choices=("usage", "assignments"))
    args = parser.parse_args(argv)
    print(json.dumps(sdk_call(args.action)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
