#!/usr/bin/env python3
"""GPU jobs on Azure Container Apps, behind `compute-pool run --venue azure`.

Why not a VM: a sponsored subscription gets no GPU VM quota (Microsoft support, 2026-12-24), but
the same subscription's Container Apps environments came with 2 A100 80GB and 2 T4 each, with no
request; two A100s ran at once that day, about 2 to 3 minutes after they were asked for.

Every job shares one standing environment, made on first use (about 3 minutes) and free while nothing
runs in it; its GPU limits are the venue's. A job of its own is one resource group carrying the pool
tags `compute-pool ls` and `sweep` read, plus pool-job=<key>, with a storage account and one
manual-trigger job in it. Everything a later command needs is in Azure, so any session can ask for a
job by its key. The GPU bills only while the container runs, and the wrapper below ends the command
at --timeout, so a finished job left alone costs storage only, until the sweep deletes the group.

The wrapper saves as the job goes: every few minutes, and at every ending, each declared output goes to
storage on its own. A job that is cut off leaves its last save. A cancel is a note in that storage which
the wrapper acts on, because Azure's own stop leaves a container about 30 seconds, too few for a large file.

Nothing at Azure ends a job when the credit runs out: use past it is charged to the card. So a start counts
the most it, every uncollected job and every running machine can cost (`committed`), and is refused unless
the credit left covers all of it.

Two halves. The functions `compute_pool.py` calls run here and start this file again inside
`<tool> --exec`, where `az` is signed in; `main` is that inner half.
"""

import contextlib
import fcntl
import hashlib
import http.client
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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
SUBMIT = 1800            # the longest one start may take: the environment, the upload, the job
CUT_OFF = SUBMIT + 900   # a group this old with no run in it: the command that was starting it died
STOPPING = 120           # after Azure says Stopped, the container may still be writing its last save
MISSES = 6               # failed reads in a row before a wait gives up; the job goes on without it
KEEP = 86400             # how long results wait to be collected after the longest the job can run
SAVE_EVERY = 300
TAG_JOB, TAG_GPU, TAG_MADE, TAG_USD, TAG_RATE = "pool-job", "pool-gpu", "pool-made", "pool-usd", "pool-rate"
ACTIVE = ("starting", "running")
REPORT_LAG = 86400       # Azure's cost report runs up to this far behind
PRICE_KEEP = 86400
PRICES_URL = "https://prices.azure.com/api/retail/prices"
PRICE_WAIT = 40          # seconds for all price questions of one listing together
LIST_WAIT = 90           # for one page of a list, so a hung one is an error in the answer, not the end of it
# An hour, for a machine whose list price never came: over every CPU size we had on 2026-12-25, and over the
# dearest GPU size looked up that day (ND96isr_H100_v5, $98.32 for 96 threads). Too much refuses a job; too little pays
THREAD_USD, GPU_THREAD_USD = 0.07, 1.1
TAR = re.compile(r"out-\d+-[01]\.tar")
POLL = float(os.environ.get("COMPUTE_POOL_AZURE_POLL", "10"))


class JobRefused(ValueError):
    """The request cannot run as asked; nothing was started."""


class JobError(RuntimeError):
    """Azure answered with an error."""


# This program runs in the container, with only the standard library of whatever image it is

WRAPPER = r'''
import base64, hashlib, json, os, signal, stat, subprocess, sys, tarfile, threading, time, traceback, urllib.request
J = json.loads(os.environ.pop("HOV_JOB"))
BASE, SAS = os.environ.pop("HOV_STORE").split("?", 1)
TMP = J.get("tmp", "/tmp")  # the one place any image's user can write: PyTorch's runs as user 10000 here
W = os.path.join(TMP, "work")
LOG = os.path.join(TMP, "hov-log.txt")
stopped, last, held = [], {}, {}  # each output's newest save as the stored receipt has it, and the names in it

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

def add(t, path, name, above, left_out):
    # Plain files and folders, links followed. What cannot be read is left out and named: one bad file must not stop a save
    mark = t.offset
    try:
        mode, real = os.stat(path).st_mode, os.path.realpath(path)
        if stat.S_ISDIR(mode):
            if real in above:
                raise ValueError("a link back to a folder it is in")
            inside = sorted(os.listdir(path))
            t.add(path, arcname=name, recursive=False)
            for n in inside:
                add(t, os.path.join(path, n), name + "/" + n, above + (real,), left_out)
        elif stat.S_ISREG(mode):
            t.add(path, arcname=name, recursive=False)
        else:
            raise ValueError("not a plain file")
    except Exception as e:
        t.offset = mark  # a file that shrank while it was read leaves half an entry
        t.fileobj.seek(mark)
        t.fileobj.truncate()
        left_out[name] = getattr(e, "strerror", None) or str(e)

def save(final=False, **more):
    # Each output has two names in turn, and the receipt is written last: a save cut off half way leaves the one before it whole
    rows, names, missing, gone, notes = dict(last), {}, [], [], []
    tar = os.path.join(TMP, "hov-out.tar")
    for i, n in enumerate(J["outputs"]):
        path, old = os.path.join(W, n), last.get(n)
        if not os.path.exists(path):
            (gone if old else missing).append(n)
            continue
        try:
            left_out = {}
            with tarfile.open(tar, "w", dereference=True) as t:
                add(t, path, n, (), left_out)
                lost = tuple(x for x in left_out if x in held.get(n, ()))
                if lost:  # caught while it was being rewritten, say: take it from the save this one replaces
                    with call("GET", old["tar"]) as src, tarfile.open(fileobj=src, mode="r|") as before:
                        for m in before:
                            if any(m.name == x or m.name.startswith(x + "/") for x in lost):
                                t.addfile(m, before.extractfile(m) if m.isfile() else None)
                names[n] = set(t.getnames())
            notes += ["%s (%s%s)" % (x, why, "; its earlier save is kept" if x in lost else "") for x, why in left_out.items()]
            digest = sha(tar)
            if not old or old["sha256"] != digest:
                name = "out-%d-%d.tar" % (i, 1 - int(old["tar"][-5]) if old else 0)
                put_file(name, tar)
                rows[n] = {"tar": name, "sha256": digest, "bytes": os.path.getsize(tar)}
        except Exception as e:
            names.pop(n, None)
            notes.append("%s (not saved this time: %s)" % (n, e))
    if os.path.exists(tar):
        os.remove(tar)
    put_small("receipt.json", json.dumps(dict(more, outputs=rows, missing=missing, gone=gone, left_out=notes[:20], left_out_count=len(notes),
                                              final=final, saved_at=int(time.time()), gpu=gpu)).encode())
    last.update(rows)
    held.update(names)

def put_log():
    try:
        with open(LOG, "rb") as f:
            f.seek(max(0, os.path.getsize(LOG) - (4 << 20)))
            put_small("log.txt", f.read())
    except Exception as e:
        print("hov: log not saved:", e, flush=True)

def watch():
    seen = -1
    while True:
        time.sleep(J.get("log_every", 20))
        try:
            urllib.request.urlopen(BASE + "/stop?" + SAS, timeout=60).close()
            stopped.append(1)  # job-cancel left the note
        except Exception:
            pass
        if os.path.exists(LOG) and os.path.getsize(LOG) != seen:  # the command can clear /tmp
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
signal.signal(signal.SIGTERM, lambda *_: stopped.append(1))
open(LOG, "ab").close()
try:
    os.makedirs(W, exist_ok=True)
    if not os.access(os.path.expanduser("~"), os.W_OK):  # pip and model downloads keep things there
        os.environ["HOME"] = os.path.join(TMP, "home")
        os.makedirs(os.environ["HOME"], exist_ok=True)
    os.environ.setdefault("PIP_BREAK_SYSTEM_PACKAGES", "1")  # else pip refuses this image; it installs under HOME
    os.environ["PATH"] = os.environ.get("PATH", os.defpath) + ":" + os.path.expanduser("~/.local/bin")
    if J.get("input_sha256"):
        got = os.path.join(TMP, "hov-in.tar")
        with call("GET", "in.tar") as src, open(got, "wb") as dst:
            for b in iter(lambda: src.read(1 << 20), b""):
                dst.write(b)
        if sha(got) != J["input_sha256"]:
            raise ValueError("the input arrived damaged")
        with tarfile.open(got) as t:
            t.extractall(W)
        os.remove(got)
    start = time.time()
    p = subprocess.Popen(J["argv"], cwd=W, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    put_small("started.json", json.dumps({"started": int(start), "gpu": gpu}).encode())
except Exception as e:
    traceback.print_exc()
    why = "the command did not start: %s: %s" % (type(e).__name__, e)
    with open(LOG, "a") as f:
        f.write("hov: " + why + "\n")
    put_log()
    save(final=True, error=why)
    sys.exit(70)
reader = threading.Thread(target=tee, args=(p.stdout,), daemon=True)
reader.start()
threading.Thread(target=watch, daemon=True).start()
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


# The outer half: what compute_pool.py calls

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
            raise JobError(f"no answer after {timeout:g} s; ask again with `compute-pool job-status`")
    try:
        doc = json.loads((p.stdout or "").strip().splitlines()[-1])
    except (IndexError, ValueError):
        lines = [ln for ln in (p.stderr or "").strip().splitlines() if ln.strip()]
        raise JobError(lines[-1][:300] if lines else f"exit {p.returncode}")
    if doc.get("error"):
        raise JobError(doc["error"])
    return doc


def check_key(key):
    if not key:
        raise JobRefused("an Azure job needs --key NAME, the name job-status, job-logs and job-result take: --key train-1")
    if not KEY.fullmatch(key):
        fixed = re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")[:60].strip("-")
        raise JobRefused(f"--key {key!r}: lowercase letters, digits and '-', at most 60" + (f"; try --key {fixed}" if fixed else ""))
    return key


def plan(accelerator, cores=None, mem_gb=None):
    """(accelerator, threads, GB) for one container, or a refusal that names the limit."""
    name = (accelerator or "").upper()
    if name not in GPUS:
        cards = " or ".join(f"--accelerator {n} ({gb} GB)" for n, gb in GPU_GB.items())
        raise JobRefused((f"no {accelerator} here" if accelerator else "say which GPU") + f": Azure jobs take {cards}"
                         + (f". `compute-pool prices --gpu {shlex.quote(accelerator)}` lists who has it" if accelerator else ""))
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
        doc = _inner(tool, "submit", payload, timeout=SUBMIT)
    if not wait or doc["state"] not in ACTIVE:
        return doc
    return _inner(tool, "wait", {"key": spec["key"], "timeout": spec["timeout"] + START_GRACE},
                  timeout=spec["timeout"] + START_GRACE + 300)


def status(tool, key, timeout=600):
    return _inner(tool, "status", {"key": check_key(key)}, timeout)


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
        doc = status(tool, key)
        if doc["state"] not in ACTIVE and doc["state"] != "unknown":
            doc["reason"] = "; ".join(filter(None, [doc.get("reason"), "nothing collected yet: name a new folder with --into"]))
        return doc
    into = Path(into).expanduser()
    if into.exists():
        raise JobRefused(f"--into {into} already exists; name a new folder")
    into.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f".{into.name}-", dir=into.parent) as d:
        doc = _inner(tool, "fetch", {"key": check_key(key), "dir": d}, timeout=7200)
        if doc["state"] in ACTIVE or doc["state"] == "unknown":
            return doc
        out = Path(d) / "out"
        out.mkdir()
        for name, row in (doc.get("saved") or {}).get("outputs", {}).items():
            tar = Path(d) / row["tar"]
            if not tar.exists() or _sha(tar) != row["sha256"]:
                raise JobError(f"output {name} of {key} arrived damaged; it is still in {doc['group']}, so ask again")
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


# The inner half: runs with `az` signed in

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


def everywhere(path, version):
    """Every item of a list over the whole subscription. `az vm list` and `az resource list` do not give that here:
    the sign-in helper sets a default resource group, and they then list that one alone. On 2026-12-25 they showed
    0 of 16 machines."""
    url = f"https://management.azure.com/subscriptions/{{subscriptionId}}/{path}{'&' if '?' in path else '?'}api-version={version}"
    items = []
    while url:
        page = az("rest", "--method", "get", "--url", url, timeout=LIST_WAIT) or {}
        items += [{**i, "resourceGroup": i["id"].split("/")[4]} for i in page.get("value") or []]
        url = page.get("nextLink")
    return items


def groups():
    return az("group", "list", timeout=LIST_WAIT) or []


def machines():
    """Every VM on the subscription in the shape of `az vm list -d`, which asks once per VM: 24 s for a group of three."""
    path = "providers/Microsoft.Compute/virtualMachines"
    with ThreadPoolExecutor(2) as ex:
        vms, states = ex.map(lambda p: everywhere(p, "2024-07-01"), (path, path + "?statusOnly=true"))
    power = {vm["id"].lower(): next((s.get("displayStatus") for s in ((vm.get("properties") or {}).get("instanceView") or {}).get("statuses") or []
                                     if str(s.get("code")).startswith("PowerState/")), None) for vm in states}
    return [{**vm, **{k: (vm.get("properties") or {}).get(k) for k in ("hardwareProfile", "priority", "timeCreated")},
             "powerState": power.get(vm["id"].lower())} for vm in vms]


def _size(vm):
    return (vm.get("hardwareProfile") or {}).get("vmSize") or "?", (vm.get("location") or "").lower(), "Spot" if vm.get("priority") == "Spot" else "Regular"


def price(vms):
    """Give each VM that bills its dollars an hour: the list price, the last one known when none comes, or an
    estimate from its threads. Every listing, the sweep's too, passes here, so no answer about prices may stop it."""
    bills = [vm for vm in vms if "deallocat" not in (vm.get("powerState") or "")]
    # The list takes about ten questions a minute from all of us together, and refuses one that names 14 pairs
    kept = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "compute-pool" / "azure-vm-prices.json"
    try:
        found = {k: v for k, v in json.loads(kept.read_text(encoding="utf-8")).items() if v[0] > 0 and v[1] > 0}
    except (OSError, ValueError, TypeError, LookupError, AttributeError):
        found = {}
    lack = sorted({_size(vm)[:2] for vm in bills if not 0 <= time.time() - found.get("|".join(_size(vm)), (0, 0))[1] < PRICE_KEEP})
    until = time.monotonic() + PRICE_WAIT
    with contextlib.suppress(OSError, ValueError, LookupError, TypeError, AttributeError, http.client.HTTPException):
        for some in (lack[i:i + 6] for i in range(0, len(lack), 6)):
            each = " or ".join(f"(armSkuName eq '{size}' and armRegionName eq '{region}')" for size, region in some)
            url = os.environ.get("COMPUTE_POOL_AZURE_PRICES_URL") or PRICES_URL + "?" + urllib.parse.urlencode(
                {"$filter": f"serviceName eq 'Virtual Machines' and priceType eq 'Consumption' and ({each})"})
            while url and time.monotonic() < until:
                with urllib.request.urlopen(url, timeout=10) as answer:
                    page = json.load(answer)
                for i in page.get("Items") or []:
                    sku, usd = i.get("skuName") or "", i.get("retailPrice")
                    if "Windows" not in (i.get("productName") or "") and not sku.endswith("Low Priority") and usd:
                        found["|".join((i["armSkuName"], i["armRegionName"], "Spot" if sku.endswith(" Spot") else "Regular"))] = [usd, time.time()]
                url = page.get("NextPageLink")
    if lack:
        with contextlib.suppress(OSError):
            kept.parent.mkdir(parents=True, exist_ok=True)
            fresh = kept.with_name(f"{kept.name}.{os.getpid()}")
            fresh.write_text(json.dumps(found), encoding="utf-8")
            fresh.replace(kept)
    for vm in bills:
        size = _size(vm)[0].split("_", 1)[-1]
        threads = re.search(r"\d+", size)
        guess = (GPU_THREAD_USD if size.startswith("N") else THREAD_USD) * int(threads.group() if threads else 64)
        vm["usd_per_hour"] = found.get("|".join(_size(vm)), [0])[0] or round(guess, 3)
    return bills


def committed(but=None):
    """What is already started on the subscription can still take from the credit: each job's most, and each running
    machine from a day ago, which the cost report may not show yet, to its own expiry. One with no expiry counts a
    day ahead, one being deleted nothing ahead."""
    now = int(os.environ.get("COMPUTE_POOL_NOW") or time.time())
    with ThreadPoolExecutor(2) as ex:
        all_groups, vms = ex.submit(groups), ex.submit(lambda: price(machines()))
        all_groups, vms = all_groups.result(), vms.result()
    going = {g["name"].lower() for g in all_groups if (g.get("properties") or {}).get("provisioningState") == "Deleting"}
    expiry = {g["name"].lower(): now if g["name"].lower() in going else _tag(g, "pool-expires") for g in all_groups}
    jobs = [g for g in all_groups if g["name"].lower() not in going and _tag(g, TAG_JOB) not in (None, but)]
    usd = sum(float(_tag(g, TAG_USD) or 0) for g in jobs)
    for vm in vms:
        ends = expiry.get(vm["resourceGroup"].lower()) or _tag(vm, "pool-expires")
        ends = int(ends) if str(ends).isdigit() else now + REPORT_LAG
        usd += vm["usd_per_hour"] * (max(ends, now) - max(_ts(vm.get("timeCreated")) or 0, now - REPORT_LAG)) / 3600
    return {"usd": round(usd, 2), "machines": len(vms), "machines_per_hour": round(sum(vm["usd_per_hour"] for vm in vms), 2),
            "jobs": len(jobs)}


def in_words(held):
    """`committed`, for a sentence."""
    return " and ".join(f"{n} {what}{'s' * (n != 1)}" for n, what in ((held["machines"], "machine"), (held["jobs"], "job")) if n)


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
    plain = [{"name": "Consumption", "workloadProfileType": "Consumption"}]
    wanted = plain + [{"name": name.lower(), "workloadProfileType": spec[0]} for name, spec in GPUS.items()]

    def change(method, body):
        try:
            arm(method, path, body)
        except JobError as exc:
            if "OperationInProgress" not in str(exc):  # another session's first job is at the same step
                raise

    if state in (None, "Failed", "Canceled"):
        change("put", {"location": region, "properties": {"appLogsConfiguration": {"destination": None}, "workloadProfiles": plain}})
    # The GPU types go in second: asked for at creation, the same environment took 15 minutes, not 3 (2026-12-24)
    for _ in range(3):
        have = {w["name"] for w in settled(path)["properties"].get("workloadProfiles") or []}
        if have >= {w["name"] for w in wanted}:
            return path
        change("patch", {"properties": {"workloadProfiles": wanted}})
        time.sleep(POLL / 2)
    raise JobError(f"{path.rsplit('/', 1)[-1]}: its GPU types did not stay on")


def gpus_in_use(env_path, accelerator):
    rows = {r["name"]["value"]: r for r in arm("get", env_path + "/usages").get("value") or []}
    row = rows.get(GPUS[accelerator][5]) or {}
    return int(row.get("currentValue") or 0), int(row.get("limit") or 0)


def find(key):
    """The job's group: the newest one, should two sessions have raced."""
    groups = [g for g in az("group", "list", "--tag", f"{TAG_JOB}={key}") or []
              if (g.get("properties") or {}).get("provisioningState") != "Deleting"]
    return max(groups, key=lambda g: int((g.get("tags") or {}).get("pool-expires") or 0), default=None)


def job_path(group):
    """Jobs in one environment cannot share a name, even in different groups; a group's last 6 characters are its own."""
    return f"{group['id']}/providers/Microsoft.App/jobs/job-{group['name'][-6:]}"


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


def read_receipt(env):
    """What the container last saved. The job could have written this file itself, and its `tar` becomes a path here."""
    r = read_json(env, "receipt.json")
    if r is None:
        return {}
    rows = r.get("outputs") if isinstance(r, dict) else None
    if not (isinstance(rows, dict) and isinstance(r.get("saved_at"), int) and all(
            isinstance(s, dict) and isinstance(s.get("tar"), str) and TAR.fullmatch(s["tar"]) and isinstance(s.get("sha256"), str)
            for s in rows.values())):
        raise JobError("receipt.json in the job's storage is not what its container writes, so nothing was collected or deleted")
    return r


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
        runs = arm("get", job_path(group) + "/executions").get("value") or []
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
            # 2026-12-24: four starts at the same moment all found both A100s free; Azure ran two and held two back for 5 minutes
            doc["reason"] = ("fetching the image; about 2 to 3 minutes for the default one" if waited < 240 else
                             f"not started after {waited // 60} minutes. Azure holds a job back while others have every {doc['accelerator']} "
                             "(`compute-pool jobs` shows them)" + ("" if waited < 900 else
                             ". If none does: is the image public, and is its name right? `compute-pool job-cancel` ends the wait"))
    saved = read_receipt(env)
    if saved:
        doc["saved"], doc["gpu"] = saved, saved.get("gpu")
    if doc["state"] == "running" and saved:
        doc["reason"] = f"last saved {iso(saved['saved_at'])}"
    if status == "Stopped" and begun and not saved.get("final") and doc["ended"] and time.time() - doc["ended"] < STOPPING:
        doc["state"], doc["reason"] = "running", "stopping; its last save may still be on the way"
    elif status in ("Succeeded", "Failed", "Stopped"):
        code, kept = saved.get("exit_code"), "what it had written is saved" if saved.get("outputs") else "nothing was saved"
        if saved.get("timed_out"):
            doc["state"], doc["reason"] = "timeout", f"ended at its --timeout after {saved.get('ran_seconds')} s; {kept}"
        elif status == "Stopped" or saved.get("stopped"):
            doc["state"], doc["reason"] = "cancelled", f"stopped; {kept}"
        elif saved.get("error"):
            doc["state"], doc["reason"] = "failed", str(saved["error"])[:300]
        elif status == "Succeeded" and saved.get("final"):
            doc["state"] = "succeeded"
        elif saved.get("final"):
            doc["state"], doc["reason"] = "failed", f"the command exited {code}"
        else:
            doc["state"] = "incomplete"
            doc["reason"] = ("the container ended before the command did; " + (
                f"its last save is from {iso(saved['saved_at'])}" if saved.get("outputs") else "nothing was saved") if begun else
                "the command never started and left no word: does the image have python3?")
        doc["exit_code"] = code
        rate = float(tags.get(TAG_RATE) or 0)
        if rate and doc["started"] and doc["ended"]:
            # Azure bills the container's seconds and says how many a day later. The command's own are the least it
            # can be; the whole run, with any wait for a GPU and the fetching of the image, the most
            ran, whole = saved.get("ran_seconds") or 0, doc["ended"] - doc["started"]
            doc["usd_used"] = {"least": round(rate * ran / 3600, 2), "most": round(rate * whole / 3600, 2),
                               "command_seconds": ran, "whole_seconds": whole}
        notes = [f"{text}: {', '.join(map(str, saved[k][:3]))}" + (f" and {more} more" if more > 0 else "") for k, text, more in (
            (k, text, (saved.get(count) if count else len(saved.get(k) or [])) - 3) for k, text, count in (
                ("missing", "not written", None), ("gone", "gone by the end, so you get its save before that", None),
                ("left_out", "left out", "left_out_count")) if saved.get(k))]
        if notes:
            doc["reason"] = "; ".join([doc.get("reason") or "done", *notes])
    return doc


NO_JOB = "no job under this key on Azure (never started, or already collected and deleted)"


def _unknown(key):
    return {"id": key, "venue": "azure", "state": "unknown", "cleanup_status": "none",
            "reason": NO_JOB}


@contextlib.contextmanager
def _one_start_at_a_time(path):
    """Two starts on this host cannot both take one key, or both spend the credit that is left: the group that
    says so is made before the next one looks. Starts on two hosts in the same seconds still could."""
    with open(path, "a", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def _job_groups():
    return [g for g in az("group", "list", "--tag", TAG_JOB) or [] if (g.get("properties") or {}).get("provisioningState") != "Deleting"]


def _tag(group, name):
    return (group.get("tags") or {}).get(name)


def claim(p):
    """(the new job's group, None), or (None, why there is none): this key's job, or credit that would not cover it."""
    group = find(p["key"])
    if group:
        doc = describe(group)
        if doc["state"] != "incomplete" or doc.get("started"):
            doc["reason"] = f"this key already names a job, so nothing new was started. {doc.get('reason') or ''}".strip()
            return None, doc
        az("group", "delete", "--name", group["name"], "--yes", "--no-wait")
    # Jobs not yet collected or swept count, ended ones too: the cost report has not caught up with them. Machines count
    # as well: on 2026-12-25 fifteen of them used $41 an hour, over three times what the jobs did
    held = committed(but=p["key"])
    if p["usd_at_most"] + held["usd"] + p["credit_reserve"] > p["credit_left"]:
        return None, {"id": p["key"], "venue": "azure", "state": "refused", "cleanup_status": "none", "reason":
                      f"this job can cost up to ${p['usd_at_most']:,.2f}. Of the ${p['credit_left']:,.2f} of credit left, "
                      f"${p['credit_reserve']:,.2f} is kept back because Azure reports use up to a day late"
                      + (f", and what is already started may still use ${held['usd']:,.2f} ({in_words(held)}; `compute-pool ls --venue azure` names them)" if held["usd"] else "")
                      + ". Use past the credit is charged to the card: give it less time, or use another venue"}
    tags = dict(p["tags"], **{TAG_JOB: p["key"], TAG_GPU: p["accelerator"], TAG_MADE: str(int(time.time())), TAG_USD: str(p["usd_at_most"]),
                              TAG_RATE: str(p["usd_per_hour"])})
    pairs = [f"{k}={v}" for k, v in tags.items()]
    return az("group", "create", "--name", p["group"], "--location", p["region"], "--tags", *pairs), None


def do_submit(p):
    with _one_start_at_a_time(p["lock"]):
        group, instead = claim(p)
    if instead:
        return instead
    tags = group["tags"]
    pairs = [f"{k}={v}" for k, v in tags.items()]
    try:
        env_path = environment(p["env_group"], p["region"])
        used, limit = gpus_in_use(env_path, p["accelerator"])
        if used >= limit:
            holding = [_tag(g, TAG_JOB) for g in _job_groups()
                       if _tag(g, TAG_GPU) == p["accelerator"] and g["name"] != group["name"] and describe(g)["state"] in ACTIVE]
            az("group", "delete", "--name", group["name"], "--yes", "--no-wait")
            return {"id": p["key"], "venue": "azure", "state": "busy" if limit else "refused", "cleanup_status": "none",
                    "accelerator": p["accelerator"],
                    "reason": f"{used} of {limit} {p['accelerator']} in use, so nothing was started"
                              + (f"; held by {', '.join(holding)}" if holding else "")}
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
        path = job_path(group)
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
    end, missed = time.time() + p["timeout"], 0
    while True:
        try:
            group = find(p["key"])
            doc, missed = describe(group) if group else _unknown(p["key"]), 0
            if doc["state"] not in ACTIVE or time.time() > end:
                return doc
        except (JobError, subprocess.TimeoutExpired) as exc:
            missed += 1
            if missed >= MISSES:
                raise JobError(f"lost sight of the job, which goes on without this command: ask with job-status. {exc}")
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
    env = store(group)[1]
    with tempfile.TemporaryDirectory() as d:
        note = Path(d) / "stop"
        asked = env and blob(env, "stop", note)
        if doc["state"] == "running" and not asked:
            note.write_text("job-cancel")
            az("storage", "blob", "upload", "-c", "job", "-n", "stop", "-f", str(note), "--no-progress", env=env)
        else:  # no command to save for yet, or it was asked before and is still there
            arm("post", job_path(group) + "/stop")
    for _ in range(12):
        time.sleep(POLL)
        doc = describe(group, env)
        if doc["state"] not in ACTIVE:
            return doc
    doc["reason"] = "asked to stop; it ends once it has saved. Cancel it again to end it without waiting for that"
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
    for name in ("log.txt", "receipt.json", *(row["tar"] for row in (doc.get("saved") or {}).get("outputs", {}).values())):
        if env:
            blob(env, name, Path(p["dir"]) / name)
    return doc


def do_delete(p):
    """The group of a job already collected. The tag is read again: the name alone does not prove it is this job's."""
    group = find(p["key"])
    if not group or group["name"] != p["group"]:
        raise JobError(f"{p['group']} no longer carries {TAG_JOB}={p['key']}")
    az("group", "delete", "--name", group["name"], "--yes", "--no-wait")
    # 2026-12-24: this said "group deleted", `ls` still showed it, and four of six test agents waited to see it go
    return {"cleanup_status": "Azure is deleting it, which takes a few minutes; nothing left to do or to wait for (the sweep looks again)"}


def do_jobs(_):
    def row(g):
        try:
            doc = describe(g)
        except (JobError, OSError, LookupError, ValueError, TypeError, AttributeError, subprocess.SubprocessError) as exc:  # one job with a damaged file must not hide the others, which may be billing
            doc = {"state": "unknown", "reason": f"could not be read: {str(exc)[:200] or type(exc).__name__}"}
        return {"id": _tag(g, TAG_JOB), "venue": "azure", "attempt": g["name"], "accelerator": _tag(g, TAG_GPU),
                "usd_at_most": float(_tag(g, TAG_USD) or 0), "created": int(_tag(g, TAG_MADE) or 0),
                "expires": int(_tag(g, "pool-expires") or 0), "state": doc["state"], "reason": doc.get("reason")}
    with ThreadPoolExecutor(8) as ex:
        return {"jobs": list(ex.map(row, _job_groups()))}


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
