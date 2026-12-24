#!/usr/bin/env python3
"""GPU jobs on Azure Container Apps, behind `compute-pool run --venue azure`.

Why not a VM: a sponsored subscription gets no GPU VM quota (Microsoft support, 2026-12-24), but
the same subscription's Container Apps environments came with 2 A100 80GB and 2 T4 each, with no
request; two A100s ran at once that day, about 2 to 3 minutes after they were asked for.

Every job shares one standing environment, made on first use (4 to 5 minutes) and free while nothing
runs in it; its GPU limits are the venue's. A job of its own is one resource group carrying the pool
tags `compute-pool ls` and `sweep` read, plus pool-job=<key>, with a storage account and one
manual-trigger job in it. Everything a later command needs is in Azure, so any session can ask for a
job by its key. The GPU bills only while the container runs, and the wrapper below ends the command
at --timeout, so a finished job left alone costs storage only, until the sweep deletes the group.

The wrapper saves as the job goes: every few minutes, and when the container is told to stop, the
declared outputs go to storage. A job that is cut off leaves its last save.

Two halves. The functions `compute_pool.py` calls run here and start this file again inside
`<tool> --exec`, where `az` is signed in; `main` is that inner half.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

API = "2024-10-02-preview"
# accelerator -> (workload profile, most threads, most GB, GB asked by default, price meter, limit's name)
GPUS = {
    "A100": ("Consumption-GPU-NC24-A100", 24, 220, 32, "Standard NC A100 v4 GPU Usage", "ManagedEnvironmentConsumptionNCA100Gpus"),
    "T4": ("Consumption-GPU-NC8as-T4", 8, 56, 16, "Standard NC T4 v3 GPU Usage", "ManagedEnvironmentConsumptionT4Gpus"),
}
GPU_GB = {"A100": 80, "T4": 16}
CORES = 4
IMAGE = "docker.io/pytorch/pytorch:2.14.1-cuda12.6-cudnn9-runtime"
KEY = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,58}[a-z0-9])?")
MAX_TIMEOUT = 6 * 86400  # the platform took a 7-day limit (2026-12-24); leave room for START_GRACE
START_GRACE = 1800       # pulling the image and fetching the input count against the platform's limit
CUT_OFF = 1200           # a group this old with no run in it: the command that was starting it died
KEEP = 86400             # how long results wait to be collected after the longest the job can run
SAVE_EVERY = 300
TAG_JOB, TAG_GPU, TAG_MADE = "pool-job", "pool-gpu", "pool-made"
ACTIVE = ("starting", "running")
POLL = float(os.environ.get("COMPUTE_POOL_AZURE_POLL", "10"))


class JobRefused(ValueError):
    """The request cannot run as asked; nothing was started."""


class JobError(RuntimeError):
    """Azure answered with an error."""


# ---- in the container -----------------------------------------------------------------------

WRAPPER = r'''
import base64, hashlib, json, os, signal, subprocess, sys, tarfile, threading, time, urllib.request
J = json.loads(os.environ.pop("HOV_JOB"))
BASE, SAS = os.environ.pop("HOV_STORE").split("?", 1)
W, TMP = J.get("work", "/work"), J.get("tmp", "/tmp")
LOG = os.path.join(TMP, "hov-log.txt")
stopped, last = [], {"sha": None, "receipt": {}, "slot": 0}

def call(method, name, data=None, query="", headers=None):
    for turn in range(5):
        try:
            q = urllib.request.Request(BASE + "/" + name + "?" + query + SAS, data=data, method=method, headers=headers or {})
            return urllib.request.urlopen(q, timeout=300)
        except Exception:
            if turn == 4:
                raise
            time.sleep(2 ** turn)

def put_small(name, data):
    call("PUT", name, data, headers={"x-ms-blob-type": "BlockBlob"})

def put_file(name, path):
    ids = []
    with open(path, "rb") as f:
        while True:
            block = f.read(32 << 20)
            if not block and ids:
                break
            ids.append(base64.b64encode(b"%08d" % len(ids)).decode())
            call("PUT", name, block, "comp=block&blockid=" + ids[-1].replace("=", "%3D") + "&")
            if not block:
                break
    call("PUT", name, ("<BlockList>" + "".join("<Latest>%s</Latest>" % i for i in ids) + "</BlockList>").encode(), "comp=blocklist&")

def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

def save(final=False, **more):
    # Two names in turn, and the receipt written last: a save cut off half way leaves the one before it whole
    tar, there = os.path.join(TMP, "hov-out.tar"), [n for n in J["outputs"] if os.path.exists(os.path.join(W, n))]
    r = {"outputs": there, "missing": [n for n in J["outputs"] if n not in there]}
    if there:
        with tarfile.open(tar, "w", dereference=True) as t:
            for n in there:
                t.add(os.path.join(W, n), arcname=n)
        digest = sha(tar)
        if digest == last["sha"]:
            r.update({k: last["receipt"][k] for k in ("tar", "sha256", "bytes")})
        else:
            name = "out-%d.tar" % last["slot"]
            put_file(name, tar)
            r.update(tar=name, sha256=digest, bytes=os.path.getsize(tar))
            last["slot"], last["sha"] = 1 - last["slot"], digest
    r.update(more, final=final, saved_at=int(time.time()), gpu=gpu)
    last["receipt"] = r
    put_small("receipt.json", json.dumps(r).encode())

def put_log():
    try:
        with open(LOG, "rb") as f:
            f.seek(max(0, os.path.getsize(LOG) - (4 << 20)))
            put_small("log.txt", f.read())
    except Exception as e:
        print("hov: log not saved:", e, flush=True)

def logs():
    seen = -1
    while True:
        time.sleep(J.get("log_every", 20))
        if os.path.exists(LOG) and os.path.getsize(LOG) != seen:
            seen = os.path.getsize(LOG)
            put_log()

def tee(pipe):
    with open(LOG, "ab", buffering=0) as f:
        for chunk in iter(lambda: pipe.read1(65536), b""):
            f.write(chunk)
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()

def end(sig):
    try:
        os.killpg(p.pid, sig)
    except ProcessLookupError:
        pass

try:
    gpu = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()
except OSError:
    gpu = ""
os.makedirs(W, exist_ok=True)
if J.get("input_sha256"):
    got = os.path.join(TMP, "hov-in.tar")
    with call("GET", "in.tar") as src, open(got, "wb") as dst:
        for b in iter(lambda: src.read(1 << 20), b""):
            dst.write(b)
    if sha(got) != J["input_sha256"]:
        sys.exit("hov: the input arrived damaged")
    with tarfile.open(got) as t:
        t.extractall(W)
    os.remove(got)
signal.signal(signal.SIGTERM, lambda *_: stopped.append(1))
open(LOG, "ab").close()
start = time.time()
put_small("started.json", json.dumps({"started": int(start), "gpu": gpu}).encode())
p = subprocess.Popen(J["argv"], cwd=W, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
reader = threading.Thread(target=tee, args=(p.stdout,), daemon=True)
reader.start()
threading.Thread(target=logs, daemon=True).start()
due, why = start + J["save_every"], {}
while p.poll() is None:
    if stopped or time.time() - start > J["timeout"]:
        why = {"stopped": True} if stopped else {"timed_out": True}
        end(signal.SIGTERM)
        try:
            p.wait(10)
        except subprocess.TimeoutExpired:
            end(signal.SIGKILL)
            p.wait()
        break
    if time.time() > due:
        try:
            save()
        except Exception as e:  # a file written while it was read; the next save takes it
            print("hov: this save failed:", e, flush=True)
        due = time.time() + J["save_every"]
    time.sleep(0.5)
end(signal.SIGKILL)  # what the command left running would hold the log open
reader.join(5)
put_log()
save(final=True, exit_code=p.returncode, ran_seconds=int(time.time() - start), **why)
sys.exit(124 if why.get("timed_out") else 143 if why else p.returncode if p.returncode >= 0 else 128 - p.returncode)
'''


# ---- the outer half: what compute_pool.py calls ---------------------------------------------

def _inner(tool, op, payload, timeout=600):
    """Run one operation of `main` with `az` signed in. The payload goes by file: it can name a
    command line, and argv is world-readable."""
    with tempfile.TemporaryDirectory(prefix="compute-pool-azure-job-") as d:
        path = Path(d) / "request.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        try:
            p = subprocess.run(tool + ["--exec", sys.executable, str(Path(__file__).resolve()), op, str(path)],
                               check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout)
        except FileNotFoundError:
            raise JobError(f"{tool[0]}: not found")
        except subprocess.TimeoutExpired:
            raise JobError(f"no answer after {timeout} s; ask again with `compute-pool job-status`")
    try:
        doc = json.loads((p.stdout or "").strip().splitlines()[-1])
    except (IndexError, ValueError):
        lines = [ln for ln in (p.stderr or "").strip().splitlines() if ln.strip()]
        raise JobError(lines[-1][:300] if lines else f"exit {p.returncode}")
    if doc.get("error"):
        raise JobError(doc["error"])
    return doc


def check_key(key):
    if not KEY.fullmatch(key or ""):
        raise JobRefused(f"--key {key!r}: lowercase letters, digits and '-', at most 60, naming this job for good")
    return key


def plan(accelerator, cores=None, mem_gb=None):
    """(accelerator, threads, GB) for one container, or a refusal that names the limit."""
    name = (accelerator or "").upper()
    if name not in GPUS:
        raise JobRefused(f"--accelerator {accelerator}: Azure jobs run on {' or '.join(GPUS)}")
    _, most_cores, most_gb, gb, *_ = GPUS[name]
    cores, mem = cores or CORES, mem_gb or gb
    if cores > most_cores or mem > most_gb:
        raise JobRefused(f"one {name} container takes at most {most_cores} threads and {most_gb} GB")
    return name, cores, int(mem) if mem == int(mem) else mem


def hourly(rates, name, cores, mem_gb):
    """Dollars an hour for one container; None when a price is missing."""
    parts = [rates.get(GPUS[name][4]), rates.get("Standard vCPU Active Usage"), rates.get("Standard Memory Active Usage")]
    return None if not all(parts) else round(3600 * (parts[0] + parts[1] * cores + parts[2] * mem_gb), 3)


def pack(inputs, dest):
    """One tar of the inputs, each under its own name; its sha256."""
    names = set()
    with tarfile.open(dest, "w", dereference=True) as t:
        for raw in inputs:
            path = Path(raw).expanduser()
            if not path.exists():
                raise JobRefused(f"--input {raw}: no such file or directory")
            name = path.resolve().name
            if not name or name in names:
                raise JobRefused(f"--input {raw}: two inputs would both land at {name!r}")
            names.add(name)
            t.add(path, arcname=name)
    return _sha(dest)


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def check_outputs(outputs):
    for raw in outputs:
        parts = PurePosixPath(raw)
        if not raw or parts.is_absolute() or ".." in parts.parts or str(parts) == ".":
            raise JobRefused(f"--output {raw!r}: a path inside the job's folder, such as results or out/model.pt")
    return [str(PurePosixPath(o)) for o in outputs]


def submit(tool, spec, wait=True):
    """Start one job; with wait, return once it has ended."""
    with tempfile.TemporaryDirectory(prefix="compute-pool-azure-in-") as d:
        payload = dict(spec, outputs=check_outputs(spec["outputs"]))
        if spec.get("inputs"):
            payload["input_tar"] = str(Path(d) / "in.tar")
            payload["input_sha256"] = pack(spec["inputs"], payload["input_tar"])
        doc = _inner(tool, "submit", payload, timeout=1800)
    if not wait or doc["state"] not in ACTIVE:
        return doc
    return _inner(tool, "wait", {"key": spec["key"], "timeout": spec["timeout"] + START_GRACE},
                  timeout=spec["timeout"] + START_GRACE + 300)


def status(tool, key):
    return _inner(tool, "status", {"key": check_key(key)})


def logs(tool, key):
    return _inner(tool, "logs", {"key": check_key(key)})


def cancel(tool, key):
    return _inner(tool, "cancel", {"key": check_key(key)})


def jobs(tool):
    return _inner(tool, "jobs", {})["jobs"]


def _unpack(tar, into):
    """Plain files and folders inside `into`, nothing else: the tar was written by whatever ran in the container."""
    with tarfile.open(tar) as t:
        for m in t:
            parts = PurePosixPath(m.name)
            if parts.is_absolute() or ".." in parts.parts or not (m.isfile() or m.isdir()):
                raise JobError(f"refused {m.name!r} in the job's output: not a plain file inside it")
            dest = into / parts
            if m.isdir():
                dest.mkdir(parents=True, exist_ok=True)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with t.extractfile(m) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            os.chmod(dest, 0o755 if m.mode & 0o100 else 0o644)


def result(tool, key, into):
    """Bring the outputs home, then delete the job's group. Every ending but `running` has something to
    bring: the log, and the last save of a job that was cut off."""
    if not into:
        raise JobRefused("job-result needs --into DIR, a new directory for the outputs")
    into = Path(into).expanduser()
    if into.exists():
        raise JobRefused(f"--into {into} already exists; name a new directory")
    into.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{into.name}-", dir=into.parent) as d:
        doc = _inner(tool, "fetch", {"key": check_key(key), "dir": d}, timeout=7200)
        if doc["state"] in ACTIVE or doc["state"] == "unknown":
            return doc
        out = Path(d) / "out"
        out.mkdir()
        saved = doc.get("saved") or {}
        if saved.get("tar"):
            tar = Path(d) / saved["tar"]
            if _sha(tar) != saved["sha256"]:
                raise JobError(f"the output of {key} arrived damaged; it is still in {doc['group']}, so ask again")
            _unpack(tar, out)
        for name in ("log.txt", "receipt.json"):
            if (Path(d) / name).exists() and not (out / name).exists():
                shutil.copyfile(Path(d) / name, out / name)
        if not any(out.iterdir()):
            doc["reason"] = f"{doc.get('reason') or ''} nothing was saved; the group is kept until {doc['expires_utc']}".strip()
            return doc
        out.rename(into)
    doc["into"] = str(into)
    try:
        doc["cleanup_status"] = _inner(tool, "delete", {"group": doc["group"], "key": key})["cleanup_status"]
    except JobError as exc:
        doc["cleanup_status"] = f"group kept, the sweep deletes it after {doc['expires_utc']}: {exc}"
    return doc


# ---- the inner half: runs with `az` signed in -----------------------------------------------

def az(*args, timeout=300, env=None):
    p = subprocess.run(["az", *args, "-o", "json", "--only-show-errors"], check=False, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=timeout, env=dict(os.environ, **env) if env else None)
    if p.returncode:
        lines = [ln for ln in (p.stderr or p.stdout or "").strip().splitlines() if ln.strip()]
        first = next((ln for ln in lines if ln.startswith("ERROR")), lines[-1] if lines else f"exit {p.returncode}")
        raise JobError(f"az {' '.join(args[:3])}: {first[:400]}")
    return json.loads(p.stdout) if p.stdout.strip() else None


def arm(method, path, body=None):
    """One Azure management call. A body goes by a private file: a job's body holds its storage link."""
    args = ["rest", "--method", method, "--url", f"https://management.azure.com{path}?api-version={API}"]
    if body is None:
        return az(*args)
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as f:  # made with mode 600
        json.dump(body, f)
        f.flush()
        return az(*args, "--body", f"@{f.name}")


def settled(path, tries=120):
    for _ in range(tries):
        item = arm("get", path)
        state = (item.get("properties") or {}).get("provisioningState")
        if state in ("Succeeded", None):
            return item
        if state in ("Failed", "Canceled"):
            raise JobError(f"{path.rsplit('/', 1)[-1]}: Azure says {state}")
        time.sleep(POLL / 2)
    raise JobError(f"{path.rsplit('/', 1)[-1]}: not ready after {int(tries * POLL / 2)} s")


def environment(group, region):
    """The id of the standing environment every job of this region runs in; made when it is not there."""
    home = az("group", "show", "--name", group)
    path = f"{home['id']}/providers/Microsoft.App/managedEnvironments/gpu-jobs-{region}"
    try:
        state = arm("get", path)["properties"].get("provisioningState")
    except JobError as exc:
        if "NotFound" not in str(exc) and "not found" not in str(exc):
            raise
        state = None
    if state in (None, "Failed", "Canceled"):
        try:
            arm("put", path, {"location": region, "properties": {
                "appLogsConfiguration": {"destination": None},
                "workloadProfiles": [{"name": "Consumption", "workloadProfileType": "Consumption"}]
                + [{"name": name.lower(), "workloadProfileType": spec[0]} for name, spec in GPUS.items()]}})
        except JobError as exc:
            if "OperationInProgress" not in str(exc):  # another session's first job is making it now
                raise
    if state != "Succeeded":
        settled(path)
    return path


def gpus_in_use(env_path, accelerator):
    rows = {r["name"]["value"]: r for r in arm("get", env_path + "/usages").get("value") or []}
    row = rows.get(GPUS[accelerator][5]) or {}
    return int(row.get("currentValue") or 0), int(row.get("limit") or 0)


def find(key):
    """The job's group: the newest one, should two sessions have raced."""
    groups = [g for g in az("group", "list", "--tag", f"{TAG_JOB}={key}") or []
              if (g.get("properties") or {}).get("provisioningState") != "Deleting"]
    return max(groups, key=lambda g: int((g.get("tags") or {}).get("pool-expires") or 0), default=None)


def app(group, kind, name):
    return f"{group['id']}/providers/Microsoft.App/{kind}/{name}"


def store(group):
    """(account, environment that lets `az storage` in). The key stays out of argv."""
    rows = az("storage", "account", "list", "-g", group["name"]) or []
    if not rows:
        return None, None
    name = rows[0]["name"]
    return name, _store_env(name, group["name"])


def _store_env(name, group):
    keys = az("storage", "account", "keys", "list", "-n", name, "-g", group)
    return {"AZURE_STORAGE_ACCOUNT": name, "AZURE_STORAGE_KEY": keys[0]["value"]}


def blob(env, name, dest):
    """Download one blob; False when it is not there."""
    try:
        az("storage", "blob", "download", "-c", "job", "-n", name, "-f", str(dest), "--no-progress", env=env, timeout=7200)
        return True
    except JobError as exc:
        if "BlobNotFound" in str(exc) or "ContainerNotFound" in str(exc) or "does not exist" in str(exc):
            Path(dest).unlink(missing_ok=True)
            return False
        raise


def read_json(env, name):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / name
        return json.loads(path.read_text()) if env and blob(env, name, path) else None


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%MZ")


def _ts(text):
    try:
        return int(datetime.fromisoformat(re.sub(r"\.\d+", "", text).replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return None


def describe(group, env=None):
    """Where a job stands, from its run in Azure and the receipt its container wrote."""
    tags = group.get("tags") or {}
    expires = int(tags.get("pool-expires") or 0)
    doc = {"id": tags.get(TAG_JOB), "venue": "azure", "accelerator": tags.get(TAG_GPU), "group": group["name"],
           "region": group.get("location"), "expires": expires, "expires_utc": iso(expires), "state": "starting",
           "cleanup_status": f"the sweep deletes it after {iso(expires)}"}
    try:
        runs = arm("get", app(group, "jobs", "job") + "/executions").get("value") or []
    except JobError as exc:
        if "NotFound" not in str(exc) and "not found" not in str(exc):
            raise
        runs = []
    if not runs:
        if time.time() - int(tags.get(TAG_MADE) or 0) > CUT_OFF:
            doc["state"], doc["reason"] = "incomplete", "never started: the command starting it was cut off. Run it again under the same key"
        return doc
    run = max(runs, key=lambda r: (r.get("properties") or {}).get("startTime") or "")["properties"]
    doc["started"], doc["ended"] = _ts(run.get("startTime")), _ts(run.get("endTime"))
    status = run.get("status")
    if env is None:
        env = store(group)[1]
    begun = read_json(env, "started.json")
    doc["gpu"] = (begun or {}).get("gpu")
    if status not in ("Succeeded", "Failed", "Stopped"):
        doc["state"] = "running" if begun else "starting"
        if not begun:
            waited = int(time.time()) - (doc["started"] or int(time.time()))
            doc["reason"] = ("fetching the image; about 2 to 3 minutes for the default one" if waited < 900 else
                             f"no sign of the container after {waited // 60} minutes: is the image public, and is its name right? "
                             "`compute-pool job-cancel` ends the wait")
    saved = read_json(env, "receipt.json")
    if saved:
        doc["saved"], doc["gpu"] = saved, saved.get("gpu")
    if doc["state"] == "running" and saved:
        doc["reason"] = f"last saved {iso(saved['saved_at'])}"
    if status in ("Succeeded", "Failed", "Stopped"):
        saved = saved or {}
        code = saved.get("exit_code")
        if saved.get("timed_out"):
            doc["state"], doc["reason"] = "timeout", f"ended at its --timeout after {saved.get('ran_seconds')} s; what it had written is saved"
        elif status == "Stopped" or saved.get("stopped"):
            doc["state"], doc["reason"] = "cancelled", "stopped; " + ("what it had written is saved" if saved.get("tar") else "nothing was saved")
        elif status == "Succeeded" and saved.get("final"):
            doc["state"] = "succeeded"
        elif saved.get("final"):
            doc["state"], doc["reason"] = "failed", f"the command exited {code}"
        else:
            doc["state"] = "incomplete"
            doc["reason"] = ("the container ended before the command did; " + (
                f"its last save is from {iso(saved['saved_at'])}" if saved.get("tar") else "nothing was saved") if begun else
                "the command never started: the image needs python3 on its PATH")
        doc["exit_code"] = code
        if saved.get("missing"):
            doc["reason"] = f"{doc.get('reason') or 'done'}; not written: {', '.join(saved['missing'])}"
    return doc


def _unknown(key):
    return {"id": key, "venue": "azure", "state": "unknown", "cleanup_status": "none",
            "reason": "no job under this key (never started here, or already collected and deleted)"}


def do_submit(p):
    group = find(p["key"])
    if group:
        doc = describe(group)
        if doc["state"] != "incomplete" or doc.get("started"):
            doc["reason"] = f"this key already names a job, so nothing new was started. {doc.get('reason') or ''}".strip()
            return doc
        az("group", "delete", "--name", group["name"], "--yes", "--no-wait")
    env_path = environment(p["env_group"], p["region"])
    used, limit = gpus_in_use(env_path, p["accelerator"])
    if used >= limit:
        running = [j["id"] for j in do_jobs(None)["jobs"] if j["accelerator"] == p["accelerator"]]
        return {"id": p["key"], "venue": "azure", "state": "busy" if limit else "refused", "cleanup_status": "none",
                "reason": f"{used} of {limit} {p['accelerator']} in use, so nothing was started" + (f"; jobs: {', '.join(running)}" if running else "")}
    tags = dict(p["tags"], **{TAG_JOB: p["key"], TAG_GPU: p["accelerator"], TAG_MADE: str(int(time.time()))})
    pairs = [f"{k}={v}" for k, v in tags.items()]
    group = az("group", "create", "--name", p["group"], "--location", p["region"], "--tags", *pairs)
    try:
        account = "pool" + secrets.token_hex(9)
        az("storage", "account", "create", "-n", account, "-g", group["name"], "-l", p["region"], "--sku", "Standard_LRS",
           "--allow-blob-public-access", "false", "--min-tls-version", "TLS1_2", "--tags", *pairs)
        env = _store_env(account, group["name"])
        az("storage", "container", "create", "-n", "job", env=env)
        if p.get("input_tar"):
            az("storage", "blob", "upload", "-c", "job", "-n", "in.tar", "-f", p["input_tar"], "--no-progress", env=env, timeout=1500)
        until = datetime.fromtimestamp(int(time.time()) + p["timeout"] + START_GRACE + 3600, timezone.utc)
        sas = az("storage", "container", "generate-sas", "-n", "job", "--permissions", "rcw", "--https-only",
                 "--expiry", until.strftime("%Y-%m-%dT%H:%MZ"), env=env)
        link = f"https://{account}.blob.core.windows.net/job?{sas}"
        job = {"argv": p["argv"], "outputs": p["outputs"], "timeout": p["timeout"], "save_every": p.get("save_every") or SAVE_EVERY,
               "input_sha256": p.get("input_sha256")}
        path = app(group, "jobs", "job")
        arm("put", path, {"location": p["region"], "tags": tags, "properties": {
            "environmentId": env_path, "workloadProfileName": p["accelerator"].lower(),
            "configuration": {"triggerType": "Manual", "replicaTimeout": p["timeout"] + START_GRACE, "replicaRetryLimit": 0,
                              "manualTriggerConfig": {"parallelism": 1, "replicaCompletionCount": 1},
                              "secrets": [{"name": "store", "value": link}, {"name": "job", "value": json.dumps(job)}]},
            "template": {"containers": [{
                "name": "main", "image": p.get("image") or IMAGE, "command": ["python3", "-u", "-c", WRAPPER],
                "env": [{"name": "HOV_STORE", "secretRef": "store"}, {"name": "HOV_JOB", "secretRef": "job"}],
                "resources": {"cpu": p["cores"], "memory": f"{p['mem_gb']}Gi"}}]}}})
        settled(path)
        arm("post", path + "/start")
    except BaseException as exc:
        # Nothing runs yet, so the half-made group has nothing to keep
        try:
            az("group", "delete", "--name", group["name"], "--yes", "--no-wait")
        except JobError as also:
            raise JobError(f"{exc}; and its group {group['name']} was not deleted ({also}): the sweep takes it at its expiry")
        raise
    return describe(group, env)


def do_wait(p):
    end = time.time() + p["timeout"]
    while True:
        group = find(p["key"])
        doc = describe(group) if group else _unknown(p["key"])
        if doc["state"] not in ACTIVE or time.time() > end:
            return doc
        time.sleep(POLL)


def do_status(p):
    group = find(p["key"])
    return describe(group) if group else _unknown(p["key"])


def do_logs(p):
    group = find(p["key"])
    if not group:
        return _unknown(p["key"])
    env = store(group)[1]
    doc = describe(group, env)
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "log.txt"
        doc["stdout"] = path.read_text(encoding="utf-8", errors="replace") if env and blob(env, "log.txt", path) else ""
    return doc


def do_cancel(p):
    group = find(p["key"])
    if not group:
        return _unknown(p["key"])
    doc = describe(group)
    if doc["state"] not in ACTIVE:
        return doc
    arm("post", app(group, "jobs", "job") + "/stop")
    for _ in range(12):
        time.sleep(POLL)
        doc = describe(group)
        if doc["state"] not in ACTIVE:
            break
    return doc


def do_fetch(p):
    group = find(p["key"])
    if not group:
        return _unknown(p["key"])
    env = store(group)[1]
    doc = describe(group, env)
    if doc["state"] in ACTIVE:
        doc["reason"] = f"still {doc['state']}; {doc.get('reason') or 'nothing to collect yet'}"
        return doc
    for name in filter(None, ("log.txt", "receipt.json", (doc.get("saved") or {}).get("tar"))):
        if env:
            blob(env, name, Path(p["dir"]) / name)
    return doc


def do_delete(p):
    """The group of a job already collected. The tag is read again: the name alone does not prove it is this job's."""
    group = find(p["key"])
    if not group or group["name"] != p["group"]:
        raise JobError(f"{p['group']} no longer carries {TAG_JOB}={p['key']}")
    az("group", "delete", "--name", group["name"], "--yes", "--no-wait")
    return {"cleanup_status": "group deleted"}


def do_jobs(_):
    return {"jobs": [{"id": (g.get("tags") or {}).get(TAG_JOB), "venue": "azure", "attempt": g["name"],
                      "accelerator": (g.get("tags") or {}).get(TAG_GPU),
                      "created": int((g.get("tags") or {}).get(TAG_MADE) or 0), "expires": int((g.get("tags") or {}).get("pool-expires") or 0)}
                     for g in az("group", "list", "--tag", TAG_JOB) or []
                     if (g.get("properties") or {}).get("provisioningState") != "Deleting"]}


OPS = {"submit": do_submit, "wait": do_wait, "status": do_status, "logs": do_logs, "cancel": do_cancel,
       "fetch": do_fetch, "delete": do_delete, "jobs": do_jobs}


def main(argv):
    try:
        print(json.dumps(OPS[argv[0]](json.loads(Path(argv[1]).read_text(encoding="utf-8")))))
    except (JobError, OSError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"error": str(exc)[:600]}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
