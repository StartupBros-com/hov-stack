#!/usr/bin/env python3
"""Streaming dataset staging and generation-manifest checkpoints for compute-pool.

Design invariants:
- No `rclone` inside Colab VMs (google-colab-cli#364 revokes runtimes running rclone).
  Remote runtimes stream immutable datasets and checkpoint generations strictly via
  `curl` against short-lived, single-object V4 Signed URLs.
- No static service-account JSON keys: URL signing uses keyless IAM impersonation
  (`gcloud storage sign-url --impersonate-service-account=...`).
- Immutable content-addressed datasets (`datasets/<name>/<sha256[:16]>/package.tar[.gz]`):
  uploading identical content deduplicates; conflicting overwrites refuse unless
  `--replace` is explicitly passed, while old digest blobs remain intact.
- Atomic generation-manifest checkpoints: the remote VM only writes a new generation
  blob via a single-object PUT URL; the local control plane independently verifies
  object existence, byte size, and server-computed MD5 in GCS before publishing
  `checkpoints/<id>/manifest.json` and retains all previous completed generations.
- Signed URLs are never persisted in job bindings, manifests, or receipts.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tarfile
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UTC = timezone.utc  # noqa: UP017  # Python 3.9 compatibility

NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
GEN_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
SHA_PREFIX_RE = re.compile(r"^[0-9a-f]{7,64}$")
BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,61}[a-z0-9]$")
MAX_SIGN_TTL_S = 43200  # 12h max for keyless IAM impersonated V4 signed URLs
DEFAULT_SIGN_TTL_S = 3600
STORAGE_TIMEOUT_S = int(os.environ.get("COMPUTE_POOL_STORAGE_TIMEOUT", "1800"))


class StorageError(RuntimeError):
    """Transient or transport failure talking to the staging bucket."""


class StorageRefused(ValueError):
    """Validation, policy, or missing-configuration refusal."""


def _now_ts() -> int:
    override = os.environ.get("COMPUTE_POOL_NOW")
    return int(override) if override else int(time.time())


def _iso_utc(ts: float | None = None) -> str:
    if ts is None:
        ts = _now_ts()
    return datetime.fromtimestamp(float(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_name(value: str, label: str = "name") -> str:
    if not isinstance(value, str) or not NAME_RE.fullmatch(value):
        raise StorageRefused(f"invalid {label} {value!r}: use 1-64 alphanumeric, '.', '_', or '-' chars")
    if value in (".", "..") or ".." in value:
        raise StorageRefused(f"invalid {label} {value!r}")
    return value


def validate_storage_config(cfg: Any, where: str = "storage") -> dict[str, Any]:
    """Validate optional top-level `storage` block from compute-pool.json."""
    if not isinstance(cfg, dict):
        raise StorageRefused(f"{where}: expected an object")
    provider = cfg.get("provider", "gcs")
    if provider != "gcs":
        raise StorageRefused(f"{where}: unsupported provider {provider!r} (only 'gcs' is supported)")
    bucket = cfg.get("bucket")
    if not isinstance(bucket, str) or not BUCKET_RE.fullmatch(bucket):
        raise StorageRefused(f"{where}: 'bucket' must be a valid GCS bucket name")
    project = cfg.get("project")
    if not isinstance(project, str) or not project.strip():
        raise StorageRefused(f"{where}: 'project' must be a non-empty GCP project id")
    signer_sa = cfg.get("signer_sa")
    if not isinstance(signer_sa, str) or "@" not in signer_sa or not signer_sa.strip():
        raise StorageRefused(f"{where}: 'signer_sa' must be a service account email for keyless signed URLs")
    account = cfg.get("account")
    if account is not None and (not isinstance(account, str) or not account.strip()):
        raise StorageRefused(f"{where}: 'account' must be a non-empty string or null")
    region = cfg.get("region") or "us-central1"
    if not isinstance(region, str) or not region.strip():
        raise StorageRefused(f"{where}: 'region' must be a non-empty string")
    ttl = cfg.get("sign_ttl_seconds", DEFAULT_SIGN_TTL_S)
    if not isinstance(ttl, int) or isinstance(ttl, bool) or not 60 <= ttl <= MAX_SIGN_TTL_S:
        raise StorageRefused(f"{where}: 'sign_ttl_seconds' must be an integer between 60 and {MAX_SIGN_TTL_S}")
    return {
        "provider": "gcs",
        "bucket": bucket,
        "project": project.strip(),
        "account": account.strip() if isinstance(account, str) else None,
        "signer_sa": signer_sa.strip(),
        "region": region.strip(),
        "sign_ttl_seconds": ttl,
    }


def _fake_root() -> Path | None:
    raw = os.environ.get("COMPUTE_POOL_STORAGE_FAKE_DIR")
    return Path(raw) if raw else None


def _fake_base_url() -> str | None:
    raw = os.environ.get("COMPUTE_POOL_STORAGE_FAKE_URL")
    return raw.rstrip("/") if raw else None


def _hash_file_dual(path: Path) -> tuple[str, str, int]:
    """Return (sha256_hex, md5_base64, size_bytes) streaming in 1 MiB chunks."""
    h_sha = hashlib.sha256()
    h_md5 = hashlib.md5()  # GCS object integrity header uses MD5 alongside our SHA-256
    size = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h_sha.update(chunk)
            h_md5.update(chunk)
            size += len(chunk)
    return h_sha.hexdigest(), base64.b64encode(h_md5.digest()).decode("ascii"), size


def _safe_tar_members(tf: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = tf.getmembers()
    for m in members:
        p = Path(m.name)
        if p.is_absolute() or ".." in p.parts:
            raise StorageRefused(f"unsafe tar entry path: {m.name!r}")
        if m.issym() or m.islnk() or m.isdev():
            raise StorageRefused(f"disallowed special tar entry: {m.name!r}")
    return members


def safe_extract_tar(archive_path: Path, dest_dir: Path) -> int:
    """Safely extract a .tar or .tar.gz archive into `dest_dir`, returning regular file count."""
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    count = 0
    with tarfile.open(archive_path, "r:*") as tf:
        members = _safe_tar_members(tf)
        for m in members:
            if m.isfile():
                count += 1
        try:
            tf.extractall(dest_dir, members=members, filter="data")
        except TypeError:
            tf.extractall(dest_dir, members=members)
    return count


def package_archive(source_path: Path, dst_path: Path, *, gzip_compress: bool = False) -> dict[str, Any]:
    """Package a local file or directory into a deterministic tar[.gz] archive and hash it."""
    src = source_path.resolve()
    if not src.exists():
        raise StorageRefused(f"source path does not exist: {source_path}")
    if source_path.is_symlink():
        raise StorageRefused(f"source path must not be a symlink: {source_path}")

    mode = "w:gz" if gzip_compress else "w"
    file_count = 0

    def _reset_info(ti: tarfile.TarInfo) -> tarfile.TarInfo:
        ti.uid = 0
        ti.gid = 0
        ti.uname = ""
        ti.gname = ""
        ti.mtime = 0
        return ti

    with tarfile.open(dst_path, mode) as tf:
        if src.is_file():
            tf.add(src, arcname=src.name, recursive=False, filter=_reset_info)
            file_count = 1
        elif src.is_dir():
            for root, dirs, files in os.walk(src):
                dirs.sort()
                files.sort()
                root_p = Path(root)
                for dname in list(dirs):
                    dp = root_p / dname
                    if dp.is_symlink():
                        raise StorageRefused(f"refusing symlink inside dataset source: {dp}")
                for fname in files:
                    fp = root_p / fname
                    if fp.is_symlink():
                        raise StorageRefused(f"refusing symlink inside dataset source: {fp}")
                    if not fp.is_file():
                        continue
                    rel = fp.relative_to(src).as_posix()
                    tf.add(fp, arcname=rel, recursive=False, filter=_reset_info)
                    file_count += 1
            if file_count == 0:
                raise StorageRefused(f"source directory contains no regular files: {source_path}")
        else:
            raise StorageRefused(f"source path must be a regular file or directory: {source_path}")

    sha256_hex, md5_b64, size_bytes = _hash_file_dual(dst_path)
    return {
        "sha256": sha256_hex,
        "md5_b64": md5_b64,
        "size_bytes": size_bytes,
        "file_count": file_count,
        "format": "tar.gz" if gzip_compress else "tar",
    }


# ---------------------------------------------------------------------------
# Backend Operations (Real GCS via gcloud storage, or Local Fake for CI tests)
# ---------------------------------------------------------------------------


def _gcloud_base(storage: dict[str, Any]) -> list[str]:
    gcloud = shutil.which("gcloud")
    if not gcloud:
        raise StorageError("gcloud CLI not found on PATH")
    cmd = [gcloud, "--quiet"]
    if storage.get("account"):
        cmd.append(f"--account={storage['account']}")
    cmd.append(f"--project={storage['project']}")
    return cmd


def _gcs_uri(storage: dict[str, Any], object_path: str) -> str:
    return f"gs://{storage['bucket']}/{object_path.lstrip('/')}"


def _run_gcloud(cmd: list[str], *, input_bytes: bytes | None = None, timeout: int = STORAGE_TIMEOUT_S) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            cmd,
            input=input_bytes,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise StorageError("gcloud CLI not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise StorageError(f"gcloud storage command timed out after {timeout}s") from exc


def _crc32c_b64_pure(path: Path) -> str:
    """Compute base64-encoded big-endian Castagnoli CRC32C (used in offline fake mode)."""
    poly = 0x82F63B78
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ poly if (c & 1) else (c >> 1)
        table.append(c)
    crc = 0xFFFFFFFF
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            for b in chunk:
                crc = table[(crc ^ b) & 0xFF] ^ (crc >> 8)
    val = crc ^ 0xFFFFFFFF
    return base64.b64encode(struct.pack(">I", val)).decode("ascii")


def local_crc32c_b64(storage: dict[str, Any], path: Path) -> str:
    """Compute base64-encoded GCS CRC32C via native `gcloud storage hash` (or stdlib in fake mode)."""
    if _fake_root() is not None:
        return _crc32c_b64_pure(path)
    cmd = [*_gcloud_base(storage), "storage", "hash", "--skip-md5", "--format=json", str(path)]
    proc = _run_gcloud(cmd, timeout=STORAGE_TIMEOUT_S)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise StorageError(f"gcloud storage hash failed for {path.name}: {err[:300]}")
    try:
        parsed = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise StorageError(f"invalid JSON from gcloud storage hash: {exc}") from exc
    item = parsed[0] if isinstance(parsed, list) and parsed else (parsed if isinstance(parsed, dict) else {})
    val = item.get("crc32c_hash") or item.get("crc32c")
    if not isinstance(val, str) or not val:
        raise StorageError(f"gcloud storage hash returned no crc32c_hash for {path.name}")
    return val


def _remote_blob_matches(
    storage: dict[str, Any],
    meta: dict[str, Any] | None,
    *,
    size_bytes: int,
    md5_b64: str,
    local_path: Path,
) -> bool:
    """Verify GCS object size and integrity hash (MD5 on single objects, CRC32C on composite objects)."""
    if not meta or meta.get("size") != size_bytes:
        return False
    remote_md5 = meta.get("md5_hash")
    if remote_md5 is not None:
        return remote_md5 == md5_b64
    remote_crc = meta.get("crc32c_hash")
    if remote_crc is not None:
        return remote_crc == local_crc32c_b64(storage, local_path)
    return False


def stat_object(storage: dict[str, Any], object_path: str) -> dict[str, Any] | None:
    """Return {'size': int, 'md5_hash': str|None, 'crc32c_hash': str|None} or None if not found."""
    fake = _fake_root()
    if fake is not None:
        fp = fake / object_path.lstrip("/")
        if not fp.is_file():
            return None
        _sha, md5_b64, size = _hash_file_dual(fp)
        crc_b64 = _crc32c_b64_pure(fp)
        composite = os.environ.get("COMPUTE_POOL_STORAGE_FAKE_COMPOSITE") == "1"
        return {
            "size": size,
            "md5_hash": None if composite else md5_b64,
            "crc32c_hash": crc_b64,
            "name": object_path.lstrip("/"),
        }

    uri = _gcs_uri(storage, object_path)
    cmd = [*_gcloud_base(storage), "storage", "objects", "describe", uri, "--format=json"]
    proc = _run_gcloud(cmd, timeout=60)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        if "matched no objects" in err.lower() or "not found" in err.lower() or "404" in err:
            return None
        raise StorageError(f"gcloud storage objects describe failed: {err[:300]}")
    try:
        meta = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise StorageError(f"invalid JSON from gcloud objects describe: {exc}") from exc
    size_val = meta.get("size")
    return {
        "size": int(size_val) if size_val is not None else None,
        "md5_hash": meta.get("md5_hash") or meta.get("md5Hash"),
        "crc32c_hash": meta.get("crc32c_hash") or meta.get("crc32c"),
        "name": meta.get("name") or object_path.lstrip("/"),
    }


def read_json_object(storage: dict[str, Any], object_path: str) -> dict[str, Any] | None:
    """Read and parse a JSON object from storage, or return None if missing."""
    fake = _fake_root()
    if fake is not None:
        fp = fake / object_path.lstrip("/")
        if not fp.is_file():
            return None
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StorageError(f"corrupt JSON at {object_path}: {exc}") from exc
        if not isinstance(data, dict):
            raise StorageError(f"expected JSON object at {object_path}")
        return data

    uri = _gcs_uri(storage, object_path)
    cmd = [*_gcloud_base(storage), "storage", "cat", uri]
    proc = _run_gcloud(cmd, timeout=60)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        if "matched no objects" in err.lower() or "not found" in err.lower() or "404" in err:
            return None
        raise StorageError(f"gcloud storage cat failed for {object_path}: {err[:300]}")
    try:
        data = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise StorageError(f"corrupt JSON at {object_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise StorageError(f"expected JSON object at {object_path}")
    return data


def write_json_object(storage: dict[str, Any], object_path: str, data: dict[str, Any]) -> None:
    """Write a JSON object atomically to storage."""
    raw = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fake = _fake_root()
    if fake is not None:
        fp = fake / object_path.lstrip("/")
        fp.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = fp.with_name(f".{fp.name}.{os.getpid()}.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, fp)
        return

    uri = _gcs_uri(storage, object_path)
    cmd = [*_gcloud_base(storage), "storage", "cp", "--content-type=application/json", "-", uri]
    proc = _run_gcloud(cmd, input_bytes=raw, timeout=60)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise StorageError(f"gcloud storage cp failed writing {object_path}: {err[:300]}")


def upload_file(storage: dict[str, Any], local_path: Path, object_path: str) -> None:
    """Stream-upload a local file to storage."""
    fake = _fake_root()
    if fake is not None:
        fp = fake / object_path.lstrip("/")
        fp.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = fp.with_name(f".{fp.name}.{os.getpid()}.tmp")
        shutil.copyfile(local_path, tmp)
        os.replace(tmp, fp)
        return

    uri = _gcs_uri(storage, object_path)
    cmd = [*_gcloud_base(storage), "storage", "cp", str(local_path), uri]
    proc = _run_gcloud(cmd, timeout=STORAGE_TIMEOUT_S)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise StorageError(f"gcloud storage cp failed uploading {object_path}: {err[:300]}")


def download_file(storage: dict[str, Any], object_path: str, local_path: Path) -> None:
    """Stream-download an object from storage to local disk."""
    fake = _fake_root()
    if fake is not None:
        fp = fake / object_path.lstrip("/")
        if not fp.is_file():
            raise StorageError(f"object not found in fake storage: {object_path}")
        shutil.copyfile(fp, local_path)
        return

    uri = _gcs_uri(storage, object_path)
    cmd = [*_gcloud_base(storage), "storage", "cp", uri, str(local_path)]
    proc = _run_gcloud(cmd, timeout=STORAGE_TIMEOUT_S)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise StorageError(f"gcloud storage cp failed downloading {object_path}: {err[:300]}")


def copy_object(storage: dict[str, Any], src: str, dst: str) -> None:
    """Copy one object to another name inside the bucket."""
    fake = _fake_root()
    if fake is not None:
        upload_file(storage, fake / src.lstrip("/"), dst)
        return
    proc = _run_gcloud([*_gcloud_base(storage), "storage", "cp", _gcs_uri(storage, src), _gcs_uri(storage, dst)], timeout=STORAGE_TIMEOUT_S)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise StorageError(f"gcloud storage cp failed copying {src}: {err[:300]}")


def list_prefix_manifests(storage: dict[str, Any], root_prefix: str) -> list[str]:
    """List `<root_prefix>/<name>/manifest.json` object paths under the staging bucket."""
    prefix = root_prefix.strip("/")
    fake = _fake_root()
    if fake is not None:
        base = fake / prefix
        if not base.is_dir():
            return []
        found = []
        for entry in sorted(base.iterdir()):
            mf = entry / "manifest.json"
            if entry.is_dir() and mf.is_file():
                found.append(f"{prefix}/{entry.name}/manifest.json")
        return found

    pattern = _gcs_uri(storage, f"{prefix}/*/manifest.json")
    cmd = [*_gcloud_base(storage), "storage", "ls", pattern]
    proc = _run_gcloud(cmd, timeout=60)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        if "matched no objects" in err.lower() or "not found" in err.lower():
            return []
        raise StorageError(f"gcloud storage ls failed: {err[:300]}")
    bucket_prefix = f"gs://{storage['bucket']}/"
    out = []
    for line in proc.stdout.decode("utf-8", errors="replace").splitlines():
        s = line.strip()
        if s.startswith(bucket_prefix) and s.endswith("/manifest.json"):
            out.append(s[len(bucket_prefix) :])
    return sorted(out)


def sign_object_url(
    storage: dict[str, Any],
    object_path: str,
    *,
    method: str = "GET",
    duration_s: int | None = None,
    content_type: str | None = None,
) -> str:
    """Mint a short-lived, single-object V4 Signed URL via keyless IAM impersonation."""
    verb = method.upper()
    if verb not in ("GET", "PUT"):
        raise StorageRefused(f"unsupported sign-url HTTP verb: {method!r}")
    ttl = int(duration_s or storage.get("sign_ttl_seconds") or DEFAULT_SIGN_TTL_S)
    ttl = max(60, min(ttl, MAX_SIGN_TTL_S))
    clean_obj = object_path.lstrip("/")

    fake_url = _fake_base_url()
    if fake_url is not None:
        quoted = urllib.parse.quote(clean_obj, safe="/")
        qs = urllib.parse.urlencode({"method": verb, "exp": _now_ts() + ttl, "X-Goog-Signature": "fake-sig-0123456789"})
        return f"{fake_url}/{quoted}?{qs}"

    uri = _gcs_uri(storage, clean_obj)
    cmd = [
        *_gcloud_base(storage),
        "storage",
        "sign-url",
        uri,
        f"--http-verb={verb}",
        f"--duration={ttl}s",
        f"--region={storage['region']}",
        f"--impersonate-service-account={storage['signer_sa']}",
        "--format=json",
    ]
    if content_type:
        cmd.append(f"--headers=content-type={content_type}")
    proc = _run_gcloud(cmd, timeout=60)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).decode("utf-8", errors="replace").strip()
        raise StorageError(f"gcloud storage sign-url failed ({verb} {clean_obj}): {err[:300]}")
    try:
        parsed = json.loads(proc.stdout.decode("utf-8"))
    except ValueError as exc:
        raise StorageError(f"invalid JSON from gcloud storage sign-url: {exc}") from exc
    if isinstance(parsed, list) and parsed:
        item = parsed[0]
    elif isinstance(parsed, dict):
        item = parsed
    else:
        raise StorageError("unexpected output structure from gcloud storage sign-url")
    url = item.get("signed_url") or item.get("signedUrl")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise StorageError("gcloud storage sign-url returned no https signed_url")
    return url


# ---------------------------------------------------------------------------
# High-Level Dataset API
# ---------------------------------------------------------------------------


def dataset_put(
    storage: dict[str, Any],
    name: str,
    source_path: str | Path,
    *,
    gzip_compress: bool = False,
    replace: bool = False,
    note: str | None = None,
) -> dict[str, Any]:
    """Package `source_path` and upload once as an immutable content-addressed dataset."""
    clean_name = validate_name(name, "dataset name")
    src = Path(source_path)
    ext = "tar.gz" if gzip_compress else "tar"

    with tempfile.TemporaryDirectory(prefix="hov-dataset-pkg-") as tdir:
        pkg_path = Path(tdir) / f"package.{ext}"
        info = package_archive(src, pkg_path, gzip_compress=gzip_compress)
        digest = info["sha256"]
        object_path = f"datasets/{clean_name}/{digest[:16]}/package.{ext}"
        manifest_path = f"datasets/{clean_name}/manifest.json"

        existing = read_json_object(storage, manifest_path)
        if existing is not None:
            if existing.get("digest") == digest and stat_object(storage, existing.get("object_path", object_path)):
                return {**existing, "deduplicated": True}
            if not replace and existing.get("digest") != digest:
                raise StorageRefused(
                    f"dataset {clean_name!r} already exists with digest {existing.get('digest', '?')[:16]} "
                    f"(new digest {digest[:16]}); pass --replace to update the manifest while keeping the old blob immutable"
                )

        # Deduplicate blob upload if exact digest blob already exists in GCS.
        existing_blob = stat_object(storage, object_path)
        dedup_blob = _remote_blob_matches(
            storage,
            existing_blob,
            size_bytes=info["size_bytes"],
            md5_b64=info["md5_b64"],
            local_path=pkg_path,
        )
        if not dedup_blob:
            upload_file(storage, pkg_path, object_path)
            verified = stat_object(storage, object_path)
            if not _remote_blob_matches(
                storage,
                verified,
                size_bytes=info["size_bytes"],
                md5_b64=info["md5_b64"],
                local_path=pkg_path,
            ):
                raise StorageError(
                    f"uploaded dataset blob failed server-side integrity check for {object_path}: "
                    f"expected size={info['size_bytes']} md5={info['md5_b64']}, got {verified}"
                )

        manifest = {
            "schema_version": 1,
            "name": clean_name,
            "digest": digest,
            "md5_b64": info["md5_b64"],
            "size_bytes": info["size_bytes"],
            "format": info["format"],
            "file_count": info["file_count"],
            "object_path": object_path,
            "gcs_uri": _gcs_uri(storage, object_path),
            "source_note": note,
            "created_at": _iso_utc(),
        }
        write_json_object(storage, manifest_path, manifest)
        return {**manifest, "deduplicated": dedup_blob}


def dataset_ls(storage: dict[str, Any]) -> list[dict[str, Any]]:
    """List all dataset manifests in the staging bucket."""
    out = []
    for path in list_prefix_manifests(storage, "datasets"):
        mf = read_json_object(storage, path)
        if mf:
            out.append(mf)
    return out


def dataset_show(storage: dict[str, Any], name: str) -> dict[str, Any]:
    clean_name = validate_name(name, "dataset name")
    mf = read_json_object(storage, f"datasets/{clean_name}/manifest.json")
    if mf is None:
        raise StorageRefused(f"dataset {clean_name!r} not found in gs://{storage['bucket']}")
    return mf


def parse_dataset_spec(spec: str) -> tuple[str, str | None]:
    """Parse `NAME` or `NAME@SHA_PREFIX`."""
    raw = str(spec or "").strip()
    if "@" in raw:
        name_part, sha_part = raw.split("@", 1)
        clean_name = validate_name(name_part, "dataset name")
        sha_low = sha_part.strip().lower()
        if not SHA_PREFIX_RE.fullmatch(sha_low):
            raise StorageRefused(f"invalid dataset digest pin {sha_part!r} (expected 7-64 lowercase hex chars)")
        return clean_name, sha_low
    return validate_name(raw, "dataset name"), None


def resolve_dataset_spec(storage: dict[str, Any], spec: str) -> dict[str, Any]:
    """Resolve `NAME[@SHA_PREFIX]` to its verified immutable dataset manifest."""
    name, pin = parse_dataset_spec(spec)
    mf = dataset_show(storage, name)
    digest = str(mf.get("digest") or "")
    if not digest or len(digest) != 64:
        raise StorageError(f"dataset {name!r} manifest missing valid sha256 digest")
    if pin and not digest.startswith(pin):
        raise StorageRefused(
            f"dataset {name!r} digest {digest[:16]} does not match pinned prefix {pin!r}"
        )
    return mf


# ---------------------------------------------------------------------------
# High-Level Checkpoint API (Generation-Manifest Protocol)
# ---------------------------------------------------------------------------


def checkpoint_ls(storage: dict[str, Any]) -> list[dict[str, Any]]:
    """List checkpoint families and their latest verified generation."""
    out = []
    for path in list_prefix_manifests(storage, "checkpoints"):
        mf = read_json_object(storage, path)
        if mf:
            out.append(mf)
    return out


def checkpoint_show(storage: dict[str, Any], checkpoint_id: str) -> dict[str, Any] | None:
    clean_id = validate_name(checkpoint_id, "checkpoint id")
    return read_json_object(storage, f"checkpoints/{clean_id}/manifest.json")


def _select_generation(manifest: dict[str, Any], generation: str | None) -> dict[str, Any]:
    gens = manifest.get("generations") or []
    target = generation or manifest.get("latest_generation")
    if not target:
        raise StorageRefused(f"checkpoint {manifest.get('checkpoint_id')!r} has no committed generations")
    for entry in reversed(gens):
        if entry.get("generation") == target:
            return entry
    raise StorageRefused(
        f"checkpoint {manifest.get('checkpoint_id')!r} has no generation {target!r}"
    )


def prepare_checkpoint_restore(
    storage: dict[str, Any],
    checkpoint_id: str,
    *,
    generation: str | None = None,
    duration_s: int | None = None,
) -> dict[str, Any] | None:
    """Resolve a prior completed checkpoint generation and mint its single-object GET URL.

    Returns None when the checkpoint family does not yet exist and no explicit generation was pinned.
    """
    clean_id = validate_name(checkpoint_id, "checkpoint id")
    if generation is not None and not GEN_RE.fullmatch(generation):
        raise StorageRefused(f"invalid checkpoint generation {generation!r}")
    mf = checkpoint_show(storage, clean_id)
    if mf is None:
        if generation is not None:
            raise StorageRefused(
                f"checkpoint {clean_id!r} does not exist yet; cannot pin --checkpoint-gen {generation!r}"
            )
        return None
    entry = _select_generation(mf, generation)
    obj_path = str(entry["object_path"])
    get_url = sign_object_url(storage, obj_path, method="GET", duration_s=duration_s)
    return {
        "checkpoint_id": clean_id,
        "generation": entry["generation"],
        "sha256": entry["sha256"],
        "size_bytes": int(entry["size_bytes"]),
        "object_path": obj_path,
        "get_url": get_url,
    }


def prepare_checkpoint_upload(
    storage: dict[str, Any],
    checkpoint_id: str,
    attempt: str,
    *,
    duration_s: int | None = None,
) -> dict[str, Any]:
    """Allocate a fresh monotonic generation ID and mint a single-object PUT Signed URL."""
    clean_id = validate_name(checkpoint_id, "checkpoint id")
    mf = checkpoint_show(storage, clean_id)
    prev_count = len((mf or {}).get("generations") or [])
    seq = prev_count + 1
    generation = f"{seq:06d}-{attempt[:8]}"
    object_path = f"checkpoints/{clean_id}/gen-{generation}/checkpoint.tar.gz"
    put_url = sign_object_url(
        storage,
        object_path,
        method="PUT",
        duration_s=duration_s,
        content_type="application/octet-stream",
    )
    return {
        "checkpoint_id": clean_id,
        "generation": generation,
        "object_path": object_path,
        "put_url": put_url,
        "latest_at_start": (mf or {}).get("latest_generation"),
    }


def commit_checkpoint_generation(
    storage: dict[str, Any],
    checkpoint_id: str,
    *,
    generation: str,
    object_path: str,
    reported_sha256: str,
    reported_md5_b64: str,
    reported_size_bytes: int,
    file_count: int,
    job_id: str,
    attempt: str,
    runtime_id: str | None,
    latest_was: Any = ...,
) -> dict[str, Any]:
    """Independently verify uploaded checkpoint blob in GCS, then publish manifest.json.

    Retains all previously committed generations in `generations[]`. With `latest_was`, this one becomes the latest
    only if that is still the latest: another job may have gone further meanwhile.
    """
    clean_id = validate_name(checkpoint_id, "checkpoint id")
    meta = stat_object(storage, object_path)
    if meta is None:
        raise StorageError(f"checkpoint blob missing in storage after upload: {object_path}")
    if meta.get("size") != int(reported_size_bytes):
        raise StorageError(
            f"checkpoint blob size mismatch in storage for {object_path}: "
            f"gcs={meta.get('size')} != reported={reported_size_bytes}"
        )
    if not reported_md5_b64 or meta.get("md5_hash") != reported_md5_b64:
        raise StorageError(
            f"checkpoint blob MD5 mismatch in storage for {object_path}: "
            f"gcs={meta.get('md5_hash')} != reported={reported_md5_b64}"
        )

    manifest_path = f"checkpoints/{clean_id}/manifest.json"
    existing = read_json_object(storage, manifest_path) or {
        "schema_version": 1,
        "checkpoint_id": clean_id,
        "latest_generation": None,
        "generations": [],
    }
    generations = list(existing.get("generations") or [])
    entry = {
        "generation": generation,
        "object_path": object_path,
        "gcs_uri": _gcs_uri(storage, object_path),
        "sha256": reported_sha256,
        "md5_b64": reported_md5_b64,
        "size_bytes": int(reported_size_bytes),
        "file_count": int(file_count),
        "job_id": job_id,
        "attempt": attempt,
        "runtime_id": runtime_id,
        "committed_at": _iso_utc(),
    }
    # Replace only if exact same generation is idempotently re-committed; never drop prior generations.
    generations = [g for g in generations if g.get("generation") != generation]
    generations.append(entry)
    latest = existing.get("latest_generation")
    if latest_was is ... or latest in (latest_was, generation):
        latest = generation
    manifest = {
        "schema_version": 1,
        "checkpoint_id": clean_id,
        "latest_generation": latest,
        "generations": generations,
        "updated_at": _iso_utc(),
    }
    write_json_object(storage, manifest_path, manifest)
    return {**entry, "is_latest": latest == generation}


def commit_last_save(
    storage: dict[str, Any],
    checkpoint_id: str,
    *,
    generation: str,
    object_path: str,
    job_id: str,
    attempt: str,
    runtime_id: str | None,
    latest_was: str | None,
) -> dict[str, Any]:
    """Commit what a machine uploaded while it ran and could not report.

    It is copied first: a machine we lost touch with may be alive, and its URL still lets it write to object_path."""
    kept = f"{object_path.rsplit('/', 1)[0]}/kept.tar.gz"
    copy_object(storage, object_path, kept)
    with tempfile.TemporaryDirectory(prefix="hov-ckpt-kept-") as tdir:
        arc = Path(tdir) / "checkpoint.tar.gz"
        download_file(storage, kept, arc)
        sha, md5_b64, size = _hash_file_dual(arc)
        try:
            with tarfile.open(arc, "r:*") as tf:
                file_count = sum(m.isfile() for m in _safe_tar_members(tf))
        except (tarfile.TarError, EOFError, OSError) as exc:
            raise StorageError(f"the save in {object_path} is not a whole archive: {exc}") from exc
    return commit_checkpoint_generation(
        storage, checkpoint_id, generation=generation, object_path=kept, reported_sha256=sha, reported_md5_b64=md5_b64,
        reported_size_bytes=size, file_count=file_count, job_id=job_id, attempt=attempt, runtime_id=runtime_id,
        latest_was=latest_was,
    )


def checkpoint_pull(
    storage: dict[str, Any],
    checkpoint_id: str,
    into_dir: str | Path,
    *,
    generation: str | None = None,
) -> dict[str, Any]:
    """Download a committed checkpoint generation, verify SHA-256, and unpack into a new directory."""
    clean_id = validate_name(checkpoint_id, "checkpoint id")
    dest = Path(into_dir)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(f"expected a new directory: {dest}")
    mf = checkpoint_show(storage, clean_id)
    if mf is None:
        raise StorageRefused(f"checkpoint {clean_id!r} not found in gs://{storage['bucket']}")
    entry = _select_generation(mf, generation)
    obj_path = str(entry["object_path"])
    want_sha = str(entry["sha256"])

    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hov-ckpt-pull-", dir=str(dest.parent)) as tdir:
        arc = Path(tdir) / "checkpoint.tar.gz"
        download_file(storage, obj_path, arc)
        got_sha, _md5, got_size = _hash_file_dual(arc)
        if got_sha != want_sha:
            raise StorageError(
                f"downloaded checkpoint SHA-256 mismatch for {clean_id}/{entry['generation']}: "
                f"{got_sha} != {want_sha}"
            )
        stage = Path(tdir) / "unpacked"
        file_count = safe_extract_tar(arc, stage)
        os.rename(stage, dest)
    return {
        "checkpoint_id": clean_id,
        "generation": entry["generation"],
        "sha256": got_sha,
        "size_bytes": got_size,
        "file_count": file_count,
        "directory": str(dest),
    }
