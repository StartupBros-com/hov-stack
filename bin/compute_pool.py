#!/usr/bin/env python3
"""compute-pool -- every compute venue the fleet can spend on: what it costs, what is rented, and work run on it.

  up, each, wait, down
                   a named set of rented machines (compute_sets.py): bought, kept at its size, used by hand or
                   for a list of commands, and ended for you, on vast.ai or on the Azure credit

  status           every venue the host knows: whether an agent can use it today,
                   the tool that rents there, credit left and when it expires (live
                   where the venue has a read, else the hand-entered figure with its
                   as-of date), allowed use, and the human steps still missing
  ls               every billable machine, disk or job on the wired venues, with the
                   owner and expiry written on it at create time; UNLABELLED and
                   EXPIRED rows are flagged. A venue with "list_adapter": "aws" is listed too:
                   its machines, disks and snapshots, read only. With "stop_expired": true, `label` works
                   there and `sweep --apply` stops a machine past its end; its disks stay. With
                   "delete_expired_snapshots": true it also deletes a snapshot past its own end, where AWS's
                   Recycle Bin keeps it for a week or more
  prices           the cheapest live single-GPU offers on the wired venues (vast.ai
                   on-demand and interruptible floor, Nebius preemptible spot, Azure
                   Spot and pay-as-you-go list prices per GPU, with the vCPUs each size
                   takes from quota, Azure and Modal containers by the second), beside the credit
                   held at each venue and the credit not yet spendable. prices --cores N ranks machines for CPU
                   work by price per thread-hour instead
  stamp            the labels to add when creating a machine, for each venue:
                   compute-pool stamp --owner <campaign> --ttl 3h
  label            write owner and expiry onto a machine that was created without them
  run, job-*       a bounded job on Kaggle, Colab, on a vast machine of its own or, as a container on one A100 or T4, on Azure:
                   inputs up, outputs down and checked, the machine released
  sweep            list the labelled resources whose own expiry has passed (by more
                   than --grace, default 0); with --apply, destroy them through the
                   venue's tool. Unlabelled resources are reported, never destroyed. A set's
                   machines are left to its keeper for six hours past theirs; --apply starts a
                   keeper that is not running

The venue list is the host's own (amounts, expiry dates, tool paths), so it lives in
the overlay, never in this tree: COMPUTE_POOL_FILE, then $HOV_STACK_OVERLAY/
compute-pool.json, then ${XDG_CONFIG_HOME:-~/.config}/hov-stack/compute-pool.json.
Shape: config/compute-pool.example.json.

Labels. vast.ai takes one free-text label per instance; compute-pool writes
"owner=<owner>;expires=<unix seconds>;.s-<session>", with "set=<name>.<id>.<attempt>;" before the
expiry on a machine of a set (the tag pool-set on Azure). Nebius takes key=value labels on
instances, disks and jobs; compute-pool writes pool-owner=<owner>, pool-expires=<unix
seconds> and pool-session=<session>. Azure carries the same three as tags, on a
resource group made for the rental ("pool-<owner>-<expires>", listed and swept as one
row with everything in it) or on a VM, disk, snapshot or public IP outside such a
group. AWS carries them as tags on the machine or snapshot. A Modal app carries them in its name, pool-<owner>-<expires>-s<session>, which cannot
change once it runs, so `label` refuses there. An owner is lowercase letters, digits and "-" (a
campaign slug, or a session id). The session is the first 8 hex characters of the
renting agent session's id (CLAUDE_CODE_SESSION_ID, else CODEX_COMPANION_SESSION_ID, else
ANTIGRAVITY_CONVERSATION_ID), left out when none is set; `label` keeps the one already on the machine. Other tools
read these keys and the trailing ".s-" token, so changing the format is a breaking change.

Exit status: 0 ok; 1 a venue read failed (the rows that did read are still printed);
2 usage or a bad venue file. --json on every read verb.

Guide: harness/data-source-clis.md, "compute-pool".
"""

import argparse
import contextlib
import decimal
import difflib
import fcntl
import fnmatch
import importlib.util
import json
import math
import os
import random
import re
import secrets
import shlex
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

UTC = timezone.utc  # datetime.UTC needs Python 3.11; a host's python3 may be 3.9


def _load_sibling(name):
    spec = importlib.util.spec_from_file_location(f"compute_pool_{name}", Path(__file__).resolve().parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[f"compute_pool_{name}"] = mod
    spec.loader.exec_module(mod)
    return mod


cost = _load_sibling("compute_cost")
outcomes = _load_sibling("compute_outcomes")
pull = _load_sibling('compute_pull')
colab_runner = _load_sibling("colab_runner")
azure_jobs = _load_sibling("azure_jobs")
kaggle = _load_sibling("kaggle_jobs")
sets = _load_sibling("compute_sets")
split = _load_sibling("compute_split")


class _ThisModule:
    """What compute_sets calls here, looked up when it is called."""

    def __getattr__(self, name):
        try:
            return globals()[name]
        except KeyError:
            raise AttributeError(name) from None


sets.pool = _ThisModule()
colab_storage = colab_runner.colab_storage

POOL_NAME = "compute-pool.json"
POOL_ENV = "COMPUTE_POOL_FILE"
OWNER = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
TTL = re.compile(r"^(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?$")
VAST_LABEL = re.compile(r"(?:^|[;,\s])owner=([a-z0-9-]+)\b.*?(?:^|[;,\s])expires=(\d{9,11})\b|"
                        r"(?:^|[;,\s])expires=(\d{9,11})\b.*?(?:^|[;,\s])owner=([a-z0-9-]+)\b")
PLAIN_IMAGE = re.compile(r"(?:docker\.io/)?(?:library/)?(?:ubuntu|debian|python|alpine|gcc|rust|golang)(?::|\Z)")
VAST_SET = re.compile(r"(?:^|;)set=([a-z0-9.-]+)(?:;|\Z)")  # the machine is one of a compute set (compute_sets.py)
AZURE_SET = "pool-set"
VAST_SESSION = re.compile(r"\.s-([0-9a-f]{8})\Z")
SESSION_HEX = re.compile(r"[0-9a-f]{8}")
SESSION_ENVS = ("CLAUDE_CODE_SESSION_ID", "CODEX_COMPANION_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID")
NEBIUS_OWNER = "pool-owner"
NEBIUS_EXPIRES = "pool-expires"
NEBIUS_SESSION = "pool-session"
MODAL_NAME = re.compile(r"pool-(.+)-(\d{10})(?:-s([0-9a-f]{8}))?")  # 10 digits: a date in a hand-made name is no expiry
MODAL_MAX_CORES = 64  # physical cores one CPU container may ask for (docs, guide/resources, 2026-12-24)
ADAPTERS = ("vast", "nebius", "azure", "colab", "modal", "kaggle")
LIST_ADAPTERS = ("aws",)  # `ls` reads these. With "stop_expired": true, `label` works there too and `sweep` stops machines
STATES = ("wired", "granted", "applied", "paid", "off")
SIZE_RE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)([kmgt]?)(i?b)?$", re.IGNORECASE)
SIZE_UNITS = {"": 1, "k": 2**10, "m": 2**20, "g": 2**30, "t": 2**40}
CALL_TIMEOUT = int(os.environ.get("COMPUTE_POOL_CALL_TIMEOUT", "180"))
LOCK_WAIT = float(os.environ.get("COMPUTE_POOL_LOCK_WAIT", "120"))
VAST_PASSES = max(1, int(os.environ.get("COMPUTE_POOL_VAST_PASSES", "6")))
# On HTTP 429 the vendor backs off for ~0.4 s by default (3 tries), ~5 s with 8 tries.
VAST_READ_ATTEMPTS = "8"
# How long `sweep` keeps asking for its list after that. Every chat here shares one key, and each try to reach a machine
# that is still starting reads the same list. On 2026-12-29 a sweep gave up after its 5 s while one chat was trying four
# such machines, three of which took another minute or so to answer.
VAST_LIST_WAIT = float(os.environ.get("COMPUTE_POOL_VAST_LIST_WAIT", "300"))
VAST_RATE_LIMITED = re.compile(r'"status_code": 429\b')
SOON_DAYS = 14


class UsageError(Exception):
    pass



def pool_file():
    override = os.environ.get(POOL_ENV)
    if override:
        return Path(override)
    overlay = os.environ.get("HOV_STACK_OVERLAY")
    if overlay:
        return Path(overlay) / POOL_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "hov-stack" / POOL_NAME


def load_pool():
    """The host's venue list. A missing file is an empty list (status says where to
    put one); a malformed one is a usage error naming the file and the bad field."""
    path = pool_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return path, []
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read the venue file {path}: {exc} (shape: config/compute-pool.example.json)")
    venues = data.get("venues") if isinstance(data, dict) else None
    if not isinstance(venues, list):
        raise UsageError(f'{path}: expected {{"venues": [...]}} (shape: config/compute-pool.example.json)')
    seen = set()
    for i, v in enumerate(venues):
        where = f"{path}: venues[{i}]"
        if not isinstance(v, dict) or not isinstance(v.get("name"), str) or not v["name"]:
            raise UsageError(f"{where}: each venue needs a non-empty \"name\"")
        if v["name"] in seen:
            raise UsageError(f"{where}: duplicate venue {v['name']!r}")
        seen.add(v["name"])
        if v.get("state", "wired") not in STATES:
            raise UsageError(f"{where}: state must be one of {', '.join(STATES)}")
        # Older installations ignore job-only venues rather than rejecting the
        # entire map (including the rental sweep) on an unfamiliar adapter.
        if "job_adapter" in v:
            if v.get("adapter") is not None or v["job_adapter"] != "kaggle":
                raise UsageError(f"{where}: job_adapter must be kaggle, without a rental adapter")
            v["adapter"] = v["job_adapter"]
        # A key of its own for the same reason, and so that `sweep` cannot pick the venue up
        if v.get("list_adapter") is not None:
            if v["list_adapter"] not in LIST_ADAPTERS or v.get("adapter") is not None or not isinstance(v.get("tool"), str):
                raise UsageError(f"{where}: list_adapter must be {' or '.join(LIST_ADAPTERS)}, with a \"tool\" and without a rental adapter")
            v["adapter"] = None
        if not isinstance(v.get("stop_expired", False), bool) or v.get("stop_expired") and not v.get("list_adapter"):
            raise UsageError(f"{where}: \"stop_expired\" is true or false, on a venue with a list_adapter")
        if not isinstance(v.get("delete_expired_snapshots", False), bool) or v.get("delete_expired_snapshots") and not v.get("stop_expired"):
            raise UsageError(f"{where}: \"delete_expired_snapshots\" is true or false, on a venue with \"stop_expired\": true")
        adapter = v.get("adapter")
        if adapter is not None and adapter not in ADAPTERS:
            raise UsageError(f"{where}: adapter must be one of {', '.join(ADAPTERS)} or null")
        if adapter and not isinstance(v.get("tool"), str):
            raise UsageError(f"{where}: an adapter venue needs \"tool\" (the command that rents there)")
        if adapter == "kaggle" and any(w.get("adapter") == "kaggle" and w.get("account") == v.get("account") for w in venues[:i]):
            raise UsageError(f"{where}: duplicate Kaggle account")
        if adapter == "kaggle" and (not isinstance(v.get("account"), str) or
                                    not re.fullmatch(r"[a-zA-Z0-9_-]+", v["account"])):
            raise UsageError(f'{where}: Kaggle needs "account" (the account slug, not a token)')
        adc_path = v.get("adc_path")
        if adc_path is not None and not (isinstance(adc_path, str) and adc_path.strip()):
            raise UsageError(f"{where}: \"adc_path\" must be a non-empty path string or null")
        regions = v.get("regions")
        if regions is not None and not (isinstance(regions, list) and all(isinstance(r, str) and r for r in regions)):
            raise UsageError(f"{where}: \"regions\" is a list of region names, e.g. [\"eastus\"]")
        monthly = v.get("monthly_credit_usd")
        if monthly is not None and (not _reading(monthly) or monthly < 0):
            raise UsageError(f"{where}: \"monthly_credit_usd\" is a number of dollars or null")
        if not isinstance(v.get("cpu_only", False), bool):
            raise UsageError(f"{where}: \"cpu_only\" is true or false")
        jobs = v.get("gpu_jobs")
        if jobs is not None and not (adapter == "azure" and isinstance(jobs, dict)
                                     and all(isinstance(jobs.get(k), str) and jobs[k] for k in ("region", "group"))
                                     and isinstance(jobs.get("cards", []), list) and set(jobs.get("cards", [])) <= set(azure_jobs.GPUS)):
            raise UsageError(f"{where}: \"gpu_jobs\" is {{\"region\": NAME, \"group\": the resource group that keeps the "
                             f"environment jobs run in, \"cards\": those Azure lets us have, of {', '.join(azure_jobs.GPUS)}}}, on the azure venue")
        for c in v.get("credit", []) or []:
            if not isinstance(c, dict):
                raise UsageError(f"{where}: credit entries are objects")
            for key in ("expires", "as_of", "since"):
                if c.get(key) is not None and not _is_date(c[key]):
                    raise UsageError(f"{where}: credit {key} must be YYYY-MM-DD or null")
            if not isinstance(c.get("gpu", True), bool):
                raise UsageError(f"{where}: credit gpu is true or false")
            levels = c.get("page_at")
            if levels is not None and not (adapter == "azure" and c.get("since") and isinstance(levels, list) and levels
                                           and all(_reading(x) and 0 < x < 1 for x in levels)):
                raise UsageError(f'{where}: credit "page_at" is a list of shares left, e.g. [0.2, 0.05], on an azure credit with a "since"')
    if data.get("storage") is not None:
        try:
            colab_storage.validate_storage_config(data["storage"], where=f"{path}: storage")
        except colab_storage.StorageRefused as exc:
            raise UsageError(str(exc)) from exc
    return path, venues


def load_storage_config(required=False):
    """Return validated top-level `storage` config from compute-pool.json, or None."""
    path = pool_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if required:
            raise UsageError(f"missing venue file {path}; configure top-level 'storage' first")
        return None
    except (OSError, ValueError) as exc:
        raise UsageError(f"cannot read the venue file {path}: {exc}")
    raw = data.get("storage") if isinstance(data, dict) else None
    if raw is None:
        if required:
            raise UsageError(
                f"{path}: no top-level 'storage' section configured "
                "(shape: config/compute-pool.example.json)"
            )
        return None
    try:
        return colab_storage.validate_storage_config(raw, where=f"{path}: storage")
    except colab_storage.StorageRefused as exc:
        raise UsageError(str(exc)) from exc


def _is_date(value):
    try:
        datetime.strptime(value, "%Y-%m-%d")
        return True
    except (TypeError, ValueError):
        return False


def tool_argv(venue):
    """The venue's tool as argv. A bare name is looked up on PATH; a path is used as is."""
    parts = shlex.split(venue["tool"])
    if not parts:
        raise UsageError(f"venue {venue['name']}: empty tool")
    return parts



def now():
    override = os.environ.get("COMPUTE_POOL_NOW")  # tests pin the clock
    return int(override) if override else int(time.time())


def duration(text, flag):
    m = TTL.fullmatch(text or "")
    if not m or not any(m.groups()):
        raise UsageError(f"bad {flag} {text!r}: use forms like 45m, 3h, 1h30m, 2d")
    d, h, mi = (int(g or 0) for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60


def parse_ttl(text):
    seconds = duration(text, "--ttl")
    if seconds <= 0:
        raise UsageError("--ttl must be more than zero")
    return seconds


def parse_grace(text):
    """How long past its own expiry `sweep` leaves a resource alone: 0, or a --ttl form."""
    return 0 if text == "0" else duration(text, "--grace")


def check_owner(owner):
    if not OWNER.fullmatch(owner or ""):
        raise UsageError(f"bad --owner {owner!r}: lowercase letters, digits and '-', at most 40, "
                         "starting with a letter or digit (a campaign slug or a session id)")
    return owner


def session_token():
    """The first 8 hex characters of this agent session's id; None outside an agent shell."""
    for name in SESSION_ENVS:
        head = (os.environ.get(name) or "")[:8]
        if SESSION_HEX.fullmatch(head):
            return head
    return None


def vast_label(owner, expires, session=None, set_tag=None):
    return f"owner={owner};" + (f"set={set_tag};" if set_tag else "") + f"expires={expires}" + (f";.s-{session}" if session else "")


def parse_vast_set(label):
    m = VAST_SET.search(label) if isinstance(label, str) else None
    return m.group(1) if m else None


def parse_vast_session(label):
    m = VAST_SESSION.search(label) if isinstance(label, str) else None
    return m.group(1) if m else None


def nebius_label_value(owner, expires, session=None):
    return f"{NEBIUS_OWNER}={owner},{NEBIUS_EXPIRES}={expires}" + (f",{NEBIUS_SESSION}={session}" if session else "")


def _reading(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def load_unreported(status, mem_limit):
    """True when vast sends zeros for a running rental because it has no readings.

    Every one of 14 rentals with real readings, idle ones included, reported its memory
    limit (23 to 528 GB); a host that reported 0.0 for it read 0% CPU at load 384 (2026-12-24).
    """
    return status == "running" and _reading(mem_limit) and mem_limit == 0


def idle_now(status, gpu_util, cpu_util, cores):
    """True when a running vast rental reads GPU 0% and CPU under half of one of its cores.

    cpu_util is a percentage of the rental's own effective cores, not the host's: a rental
    of 3 cores read 0.24 idle, 33.6 with one busy process and 66.7 with two (2026-12-06).
    None when the rental is not running or a reading is missing or unusable.
    """
    if status != "running" or not _reading(gpu_util) or gpu_util < 0:
        return None
    if gpu_util > 0:
        return False
    if not _reading(cpu_util) or cpu_util < 0 or not _reading(cores) or cores <= 0:
        return None
    return cpu_util < 50.0 / cores


# Threads working over three seconds, and the GPU's load, asked of the machine itself. The container's own CPU counter
# (cgroup v2, or v1 in nanoseconds) keeps the time of processes that ended in between, which a sum over /proc loses.
# `wait` is the share of the last minute in which something in the container had no processor to run on; `net` is MB a second, both ways.
THREADS_CMD = ("awk '/^some/{sub(\"avg60=\",\"\",$3); printf \"wait %.2f \",$3}' /sys/fs/cgroup/cpu.pressure 2>/dev/null; "
               "c() { awk '/^usage_usec/{print $2}' /sys/fs/cgroup/cpu.stat 2>/dev/null | grep . || "
               "awk '{printf \"%.0f\\n\",$1/1000}' /sys/fs/cgroup/cpuacct/cpuacct.usage 2>/dev/null; }; "
               "n() { awk 'NR>2&&$1!~/^lo/{sub(\":\",\" \");s+=$2+$10}END{printf \"%.0f\",s}' /proc/net/dev 2>/dev/null; }; "
               "p=$(n); a=$(c); sleep 3; b=$(c); q=$(n); echo \"$p $q\" | awk 'NF==2{printf \"net %.2f \",($2-$1)/3e6}'; "
               "echo \"$a $b\" | awk 'NF==2{printf \"threads %.1f gpu \",($2-$1)/3e6}'; "
               # the busiest card; one that holds under 64 MiB does nothing, whatever it reads (compute_runner.py, gpus)
               "nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits 2>/dev/null | "
               "awk -F, '$1!~/^ *[0-9]+ *$/{e=1;print;exit} {v=$2~/^ *[0-9]+ *$/&&$2+0<64?0:$1+0; if(v>=m)m=v; n=1} END{if(n&&!e)print m+0}'")
# A machine that is sent its data, or fetches a model, does its job with hardly a thread: 128 MB/s on one, and at most 0.02 on
# seven others (2026-12-29).
MOVING = 0.2
FEW_THREADS = 0.25   # under this share of a many-core rental, most of what it costs buys nothing
MANY_CORES = 64      # below it, a GPU job between two steps looks the same
# Under three quarters of the threads paid for, while work waits: the host's other tenants have the rest. On 2026-12-27 that
# machine waited 45% of the time; 20 others, full ones included, 6% or less.
MOST_THREADS, LONG_WAIT = 0.75, 25


def vast_ssh(venue):
    tool = tool_argv(venue)[0]
    return Path(tool).with_name('vast-ssh') if '/' in tool else Path(__file__).resolve().with_name('vast-ssh')


def ask_threads(venue, rid, urls=(), *, quota_for=None):
    """(threads working, GPU % or None, % of time work waited or None, MB/s or None) from the machine itself; None when it did not say.

    `urls` are its ssh addresses from the list just read, its own port first, then vast's relay: vast answers 429 when it is
    asked for each one, and then names the direct port even where that never answers (68299934, 2026-12-27)."""
    ssh = vast_ssh(venue)
    if not ssh.exists():
        return None
    # On ls only, read a hard limit in the same probe. Load by itself never tells us capacity.
    prefix = "awk 'NF==2{print \"quota\",$1,$2}' /sys/fs/cgroup/cpu.max 2>/dev/null; " if quota_for is not None else ""
    ask = [str(ssh), rid, "--", prefix + THREADS_CMD]
    # with no address listed vast is asked, and never the address the caller's shell holds
    for how, limit in [(f"VAST_SSH_URL={u}", 12 if n == 0 and len(urls) > 1 else 20) for n, u in enumerate(urls)] or [("--unset=VAST_SSH_URL", 20)]:
        rc, out, _ = run(["env", how, *ask], timeout=limit)
        if rc == 0:
            break
    # nvidia-smi prints its errors where the number belongs: a GPU that cannot be read is not an idle one
    m = re.search(r"(?:wait ([0-9]{1,3}\.[0-9]{2}) )?(?:net ([0-9]{1,6}\.[0-9]{2}) )?threads ([0-9]{1,5}\.[0-9]) gpu(?: ([0-9]{1,3})\s*$)?", out)
    wait, net, threads, gpu = (float(x) if x else None for x in m.groups()) if rc == 0 and m else (None,) * 4
    if threads is not None and quota_for is not None:
        limit = re.search(r"(?m)^quota ([1-9][0-9]{0,14}) ([1-9][0-9]{0,8})$", out)
        if limit:
            quota_for["quota_cores"] = int(limit[1]) / int(limit[2])
    return None if threads is None else (threads, gpu, wait, net)


def nothing_done(said):
    """True when ask_threads found a machine at rest, None when it could not tell. Work shows without the GPU's reading; rest does not."""
    threads, gpu, _, net = said
    return False if threads >= 0.5 or gpu or (net or 0) >= MOVING else True if gpu == 0 else None


def _look_inside(r):
    """True when vast's reading of a running rental is missing, or says that much of what it costs is unused, or that its
    card works without a program to feed it (75% on 2026-12-30, on a machine where nothing ran). It is often
    wrong: on 2026-12-27 it was 0% CPU for three machines whose 208 and 384 threads were all busy."""
    if r["state"] != "running":
        return False
    cores, cpu = r.get("cpu_cores_effective"), r.get("cpu_util")
    return bool(r.get("load_unreported") or r["idle_now"]
                or (r["gpu_util"] and cores and cpu is not None and cpu * cores < 50)
                or (r["gpu_util"] == 0 and cores and cores >= MANY_CORES and cpu is not None and cpu < MOST_THREADS * 100))


def count_threads(rows, venues, *, learn=False):
    """Give each vast row `threads_in_use`, `underused` and `crowded`, asking the machines whose readings cannot be taken as they are."""
    by_name = {v["name"]: v for v in venues if v["adapter"] == "vast"}
    asked = [r for r in rows if r["venue"] in by_name and _look_inside(r)]
    if asked:
        def inspect(r):
            manual = learn and r.get("owner") and not r.get("set")
            return ask_threads(by_name[r["venue"]], r["id"], r.get("ssh_urls") or (), quota_for=r if manual else None)

        with ThreadPoolExecutor(max_workers=16) as workers:
            for r, said in zip(asked, workers.map(inspect, asked)):
                if said:
                    r["threads_in_use"], r["gpu_util"], r["cpu_wait"], r["net_mb_s"] = said
                    if r.get("quota_cores") and r.get("cpu_cores_effective"):
                        sets.remember_cpu(sets.cpu_shape(r), r["cpu_cores_effective"], r["quota_cores"])
                    r["idle_now"] = nothing_done(said)
                    r["load_from"] = "machine"
    for r in rows:
        if r["venue"] in by_name:
            r.setdefault("load_from", "vast")
        cores, cpu = r.get("cpu_cores_effective"), r.get("cpu_util")
        if "threads_in_use" not in r:
            known = r["venue"] in by_name and r["state"] == "running" and cores and cpu is not None and cpu >= 0
            r["threads_in_use"] = round(cpu * cores / 100, 1) if known else None
        used = r["threads_in_use"]
        computes = r["idle_now"] is False and r["gpu_util"] == 0 and (r.get("net_mb_s") or 0) < MOVING  # else few threads are no sign
        r["underused"] = bool(used is not None and computes
                              and cores and cores >= MANY_CORES and used < FEW_THREADS * cores)
        r["crowded"] = bool(not r["underused"] and computes and cores and cores >= MANY_CORES
                            and used is not None and used < MOST_THREADS * cores and (r.get("cpu_wait") or 0) > LONG_WAIT)


def parse_vast_label(label):
    m = VAST_LABEL.search(label or "")
    if not m:
        return None, None
    if m.group(1):
        return m.group(1), int(m.group(2))
    return m.group(4), int(m.group(3))


def parse_nebius_labels(labels):
    labels = labels or {}
    owner = labels.get(NEBIUS_OWNER)
    exp = labels.get(NEBIUS_EXPIRES)
    try:
        exp = int(exp) if exp is not None else None
    except ValueError:
        exp = None
    return owner, exp


def parse_nebius_session(labels):
    value = (labels or {}).get(NEBIUS_SESSION)
    return value if isinstance(value, str) and SESSION_HEX.fullmatch(value) else None


def iso(ts):
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d %H:%MZ")


def span(seconds):
    seconds = abs(int(seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d{h}h"
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m"



def run(argv, timeout=CALL_TIMEOUT):
    """Run a venue tool; return (rc, stdout, stderr). Never raises on a tool failure."""
    try:
        proc = subprocess.run(argv, check=False, capture_output=True, text=True, errors="replace", timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "", f"{argv[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{argv[0]}: timed out after {timeout}s"
    return proc.returncode, proc.stdout, proc.stderr


def last_line(text):
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    # the vastai wrapper closes with its own note ("vastai: the vendor reported an API error and
    # exited 0; exiting 1 instead."); the vendor's message, e.g. the 429, is the line before it
    if len(lines) > 1 and lines[-1].startswith("vastai: the vendor reported"):
        lines.pop()
    return lines[-1][:300] if lines else ""


def parse_json(text):
    """The JSON value in a tool's stdout. vastai --raw prints one value; tolerate a
    leading non-JSON line (a vendor notice) by starting at the first [ or {."""
    text = (text or "").strip()
    for i, ch in enumerate(text):
        if ch in "[{":
            return json.loads(text[i:])
    raise ValueError("no JSON in output")



VAST_REFILLS = 4  # an hour at most: of 86 refills on 2026-12-26 and -27, 84 came 1, 16, 31 or 46 minutes past the hour
REFILL_FIRST, REFILL_LATEST = 71, 180  # seconds past a quarter of an hour: when all 99 automatic refills of 2026-12-26 and -27 began, and had ended
REFILL_SHARE = 0.9  # the rest is for what the hourly rates leave out: downloads, and the disks of stopped machines


def vast_account(venue):
    """(credit, the $/h its automatic refills can carry, error); None for the second when it has none, 0 when the last one failed.
    One check adds one amount, and only when it finds the credit under the threshold, so what a quarter of an hour costs has
    to stay under both. Past that the credit runs out and every rental stops: four times on 2026-12-25 and -26."""
    rc, out, err = run(tool_argv(venue) + ["show", "user", "--raw"], timeout=60)
    if rc != 0:
        return None, None, last_line(err) or f"exit {rc}"
    try:
        user = parse_json(out)
        credit = float(user["credit"])
    except (ValueError, KeyError, TypeError) as exc:
        return None, None, f"unexpected show user output ({exc.__class__.__name__})"
    refill = min(_float(user.get("autobill_amount")) or 0, _float(user.get("autobill_threshold")) or 0)
    return credit, None if refill <= 0 else 0.0 if user.get("billing_failed") else VAST_REFILLS * refill, None


def vast_balance(venue):
    credit, _, err = vast_account(venue)
    return credit, err


def vast_limit(credit, carries):
    """The $/h that all rentals on an account can come to without emptying it within a day; None when it has no automatic refills."""
    return None if carries is None else carries * REFILL_SHARE + max(credit, 0) / 24


def vast_on(r):
    """Whether a machine in vast's list costs its hourly rate, or will as soon as it has started."""
    return "stopped" not in (r.get("intended_status"), r.get("cur_state"))


def next_refill(t, credit, amount):
    """When the next check that can add to the credit is over. In the two minutes in which one may be over already, a credit
    of less than it adds says that it is not."""
    quarter, past = int(t // 900) * 900, t % 900
    pending = past < REFILL_FIRST or past < REFILL_LATEST and credit < amount
    return quarter + REFILL_LATEST + (0 if pending else 900)


def refill_line(name, credit, carries, rate):
    """What `ls` says about a prepaid account that rentals at `rate` $/h are drawing on. The average can fit while the credit
    does not last until the next refill: 93 GB of models took $3.60 at once and left $3.87 at $24.80/h (2026-12-27)."""
    if not carries:
        return (f"{'WARNING: the last refill of ' + name + ' failed. Its' if carries == 0 else name} credit: ${credit:.2f}" +
                (f", {span(credit / rate * 3600)} at this rate" if rate and credit > 0 else "") + ", and nothing refills it. At zero every rental there stops."
                " Downloads come out of it too and are not counted here: 100 GB costs up to about $5.50, depending on the host.")
    at = next_refill(now(), credit, carries / VAST_REFILLS)
    by, left, room = f"by {iso(at)[11:16]} UTC", credit - rate * (at - now()) / 3600, vast_limit(credit, carries) - rate
    if left < 1:  # vast posts what was spent a minute or two late
        lasts = f"(${credit:.2f}) lasts {span(credit / rate * 3600)} at ${rate:.2f}/h" if credit > 0 and rate else f"is ${credit:.2f}" if credit > 0 else "is used up"
        return (f"WARNING: the credit on {name} {lasts}, and the next refill comes {by}. Start no download and rent nothing before then: at zero every "
                "rental there stops, everyone's." + (f" The refills carry ${carries:.0f}/h at most, less than the rentals cost: end what you can." if room <= 0 else ""))
    if room <= 0:
        return (f"WARNING: rentals on {name} cost ${rate:.2f}/h and its automatic refills carry ${carries:.0f}/h at most. Rent nothing more there, start no "
                f"download and end what you can: when the credit (${credit:.2f}) is gone, every rental stops, everyone's.")
    spare = left - rate / VAST_REFILLS - 1  # that check may come before a download is posted, find enough credit and add nothing
    downloads = (" Downloads come out of it too: " + (f"started now, they can cost about ${spare:.2f} in all" if spare >= 0.5 else
                 f"there is no room for a large one now, so look again after the next check for a refill, {by}") + " (100 GB costs up to about $5.50, depending on the host).")
    return (f"Room on {name}: about ${room:.2f}/h more. Its automatic refills carry ${carries:.0f}/h at most, and when the credit "
            f"(${credit:.2f}) is gone every rental stops, everyone's." + downloads)


def _vast_inventory(venue, noun, *args):
    """What vast holds. While it limits requests, ask again for as long as `may_wait` allows, which only `sweep` calls."""
    argv = tool_argv(venue) + ["--retry", VAST_READ_ATTEMPTS, "show", noun, *args, "--raw"]
    wait, left = venue.get("rate_limit_wait", (0, 0))
    began, told = time.monotonic(), False
    while True:
        rc, out, err = run(argv)
        if rc == 0 or not VAST_RATE_LIMITED.search(err):
            break
        pause = wait * random.uniform(1 / 60, 1 / 20)  # uneven, so that it falls out of step with the other callers
        if time.monotonic() - began + pause >= left:
            break
        if not told:
            told = True
            print(f"{venue['name']} is limiting requests: asking again for up to {left:.0f} s", file=sys.stderr, flush=True)
        time.sleep(pause)
    if told:
        venue["rate_limit_wait"] = wait, max(0.0, left - (time.monotonic() - began))
    if rc != 0:
        raise RuntimeError((last_line(err) or f"exit {rc}") + (f" (asked for {time.monotonic() - began:.0f} s)" if told else ""))
    try:
        return parse_json(out)
    except ValueError as exc:
        raise RuntimeError(f"unexpected show {noun} output ({exc})")


def may_wait(venues, seconds):
    """Let the reads that follow wait out a rate limit, for `seconds` in all and not each."""
    for v in venues:
        v["rate_limit_wait"] = seconds, seconds


def vast_relay(row):
    host = (row.get('ssh_host') or '').strip()
    port = int(_float(row.get('ssh_port')) or 0)
    if not port or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]*', host):
        return None
    port += 'jupyter' in (row.get('image_runtype') or '')  # match Vast's ssh-url
    return f'ssh://root@{host}:{port}' if 0 < port < 65536 else None


def vast_resources(venue):
    rows = _vast_inventory(venue, "instances")
    if isinstance(rows, dict):
        rows = rows.get("instances", [])
    found = []
    for r in rows or []:
        owner, expires = parse_vast_label(r.get("label"))
        gpus = r.get("num_gpus")
        gpu = f"{gpus}x {r.get('gpu_name')}" if gpus and r.get("gpu_name") else (r.get("gpu_name") or "cpu")
        state = r.get("actual_status") or r.get("cur_state") or "?"
        gpu_util, cpu_util, cores = (r.get(k) if _reading(r.get(k)) else None
                                     for k in ("gpu_util", "cpu_util", "cpu_cores_effective"))
        unreported = load_unreported(r.get("actual_status"), r.get("mem_limit"))
        if unreported:
            gpu_util = cpu_util = None
        port = next((p.get("HostPort") for p in (r.get("ports") or {}).get("22/tcp") or []), None)
        direct = f"ssh://root@{r['public_ipaddr'].strip()}:{port}" if port and r.get('public_ipaddr') else None
        found.append({
            "venue": venue["name"], "kind": "instance", "id": str(r.get("id")),
            "ssh_urls": [url for url in (direct, vast_relay(r)) if url],
            "where": r.get("geolocation") or "",
            "what": gpu + (" interruptible" if r.get("is_bid") else ""),
            "state": state, "switched_on": vast_on(r),
            "num_gpus": int(gpus) if _reading(gpus) and gpus > 0 and gpus == int(gpus) and r.get("gpu_name") else None,
            "usd_per_hour": _rate(r.get("dph_total")),
            "started": _int(r.get("start_date")), "listing_ends": _int(r.get("end_date")),
            "owner": owner, "expires": expires, "label": r.get("label"),
            "session": parse_vast_session(r.get("label")), "set": parse_vast_set(r.get("label")),
            "idle_now": idle_now(r.get("actual_status"), gpu_util, cpu_util, cores),
            "load_unreported": unreported,
            "machine_id": r.get("machine_id"), "cpu_name": r.get("cpu_name"),
            "gpu_util": gpu_util, "cpu_util": cpu_util, "cpu_cores_effective": cores,
        })
    return found


def vast_current(venue, res):
    """(owner, expires) as vast holds the instance's label now; None when it is gone."""
    inst = vast_show(venue, res["id"])
    return None if inst is None else parse_vast_label(inst.get("label"))


def vast_show(venue, res_id):
    """The instance as vast holds it now; None when it is gone."""
    data = _vast_inventory(venue, "instance", res_id)
    inst = data.get("instances") if isinstance(data, dict) and "instances" in data else data
    if not inst:
        return None
    if isinstance(inst, dict):
        return inst
    raise RuntimeError("unexpected show instance output (not one instance)")


def vast_destroy(venue, res):
    return run(tool_argv(venue) + ["destroy", "instance", res["id"], "-y"])


def vast_label_cmd(venue, res_id, owner, expires, session=None, set_tag=None):
    return tool_argv(venue) + ["label", "instance", res_id, vast_label(owner, expires, session, set_tag)]



def nebius_projects(venue):
    rc, out, err = run(tool_argv(venue) + ["--projects"])
    if rc != 0:
        raise RuntimeError(last_line(err) or f"--projects exit {rc}")
    projects = []
    for line in out.splitlines():
        parts = line.strip().split("\t")
        if len(parts) >= 2 and parts[0] and not parts[0].startswith("#"):
            projects.append((parts[0], parts[1]))
    if not projects:
        raise RuntimeError("--projects listed no projects")
    return projects


def nebius_dump(projects_json):
    """Runs inside `<tool> --exec`, with an authenticated `nebius` on PATH: one sign-in
    for the whole listing instead of one per call."""
    projects = json.loads(projects_json)
    out = {"items": [], "errors": []}
    listings = (("instance", ["compute", "instance", "list"]),
                ("disk", ["compute", "disk", "list"]),
                ("job", ["ai", "job", "list"]))
    for region, project in projects:
        for kind, args in listings:
            rc, stdout, stderr = run(["nebius", "--format", "json"] + args + ["--parent-id", project, "--page-size", "999"],
                                     timeout=90)
            if rc != 0:
                out["errors"].append(f"{region} {kind}: {last_line(stderr) or f'exit {rc}'}")
                continue
            try:
                items = (json.loads(stdout or "{}") or {}).get("items") or []
            except ValueError:
                out["errors"].append(f"{region} {kind}: unreadable JSON")
                continue
            for item in items:
                out["items"].append({"region": region, "kind": kind, "item": item})
    print(json.dumps(out))
    return 0


def nebius_resources(venue):
    projects = nebius_projects(venue)
    argv = tool_argv(venue) + ["--exec", sys.executable, str(Path(__file__).resolve()),
                               "_nebius-dump", json.dumps(projects)]
    rc, out, err = run(argv, timeout=max(CALL_TIMEOUT, 60 * len(projects)))
    if rc != 0:
        raise RuntimeError(last_line(err) or f"exit {rc}")
    try:
        dump = parse_json(out)
    except ValueError as exc:
        raise RuntimeError(f"unexpected listing ({exc})")
    found = []
    for entry in dump.get("items", []):
        item, kind = entry["item"], entry["kind"]
        meta, spec, status = item.get("metadata") or {}, item.get("spec") or {}, item.get("status") or {}
        owner, expires = parse_nebius_labels(meta.get("labels"))
        if kind == "instance":
            res = spec.get("resources") or {}
            what = f"{res.get('platform', '?')} {res.get('preset', '')}".strip()
            if spec.get("preemptible") is not None:
                what += " preemptible"
        elif kind == "disk":
            what = f"disk {spec.get('size_gibibytes') or spec.get('size_bytes') or '?'}" + (
                " GiB" if spec.get("size_gibibytes") else "")
        else:
            what = f"job {spec.get('platform', '')} {spec.get('preset', '')}".strip()
        found.append({
            "venue": venue["name"], "kind": kind, "id": meta.get("id") or "?",
            "where": entry["region"], "what": what,
            "state": status.get("state") or "?", "usd_per_hour": None,
            "started": _iso_to_ts(meta.get("created_at")),
            "owner": owner, "expires": expires, "label": meta.get("name"),
            "session": parse_nebius_session(meta.get("labels")), "idle_now": None,
            "gpu_util": None, "cpu_util": None, "cpu_cores_effective": None,
        })
    errors = dump.get("errors") or []
    return found, errors


NEBIUS_NOUNS = {"instance": ["compute", "instance"], "disk": ["compute", "disk"], "job": ["ai", "job"]}


def nebius_current(venue, res):
    """(owner, expires) as Nebius holds the resource's labels now; None when it is gone."""
    rc, out, err = run(tool_argv(venue) + NEBIUS_NOUNS[res["kind"]] + ["get", "--id", res["id"], "--format", "json"])
    if rc != 0:
        if "ResourceNotFound" in (err or "") or "ResourceNotFound" in (out or ""):
            return None
        raise RuntimeError(last_line(err) or f"exit {rc}")
    try:
        item = parse_json(out)
    except ValueError as exc:
        raise RuntimeError(f"unexpected get output ({exc})")
    return parse_nebius_labels(((item or {}).get("metadata") or {}).get("labels"))


def nebius_destroy(venue, res):
    return run(tool_argv(venue) + NEBIUS_NOUNS[res["kind"]] + ["delete", "--id", res["id"]])


def nebius_label_cmd(venue, res_id, owner, expires, kind="instance"):
    noun = {"instance": ["compute", "instance"], "disk": ["compute", "disk"]}[kind]
    # --labels-add touches only the keys it names, so a pool-session already there stays
    return tool_argv(venue) + noun + ["update", "--id", res_id, "--labels-add", nebius_label_value(owner, expires)]


# Azure: the venue's tool runs `az` as the agents' identity and takes `--exec CMD...` to run
# CMD with `az` signed in. Owner, expiry and session are tags with the Nebius keys. A rental
# goes in a resource group of its own carrying those tags (see `stamp`): deleting the group
# takes the VM, its disks, NIC and public IP with it, which deleting the VM alone does not.
AZURE_KINDS = {
    "microsoft.compute/virtualmachines": "vm",
    "microsoft.compute/virtualmachinescalesets": "vmss",
    "microsoft.compute/disks": "disk",
    "microsoft.compute/snapshots": "snapshot",
    "microsoft.network/publicipaddresses": "ip",
    "microsoft.app/containerapps": "app",
    "microsoft.app/jobs": "job",
}


def azure_dump():
    """Runs inside `<tool> --exec`, with a signed-in `az` on PATH: one sign-in for the listing."""
    out = {"errors": [], "read": []}
    reads = {"groups": azure_jobs.groups,
             "resources": lambda: azure_jobs.everywhere("resources", "2021-04-01"),
             "vms": azure_jobs.machines,
             "disks": lambda: [{**d, **(d.get("properties") or {})} for d in
                               azure_jobs.everywhere("providers/Microsoft.Compute/disks", "2024-03-02")]}
    with ThreadPoolExecutor(len(reads)) as ex:
        asked = {key: ex.submit(read) for key, read in reads.items()}
    for key, answer in asked.items():
        try:
            out[key] = answer.result() or []
            out["read"].append(key)
        except (azure_jobs.JobError, OSError, ValueError, LookupError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
            out["errors"].append(f"{key}: {str(exc) or type(exc).__name__}")
            out[key] = []
    azure_jobs.price(out["vms"])
    print(json.dumps(out))
    return 0


def _by_id(items):
    # Azure spells one id in more than one case (resource group names come back upper-cased)
    return {(i.get("id") or "").lower(): i for i in items or []}


def _pool_tagged(tags):
    tags = tags or {}
    return NEBIUS_OWNER in tags or NEBIUS_EXPIRES in tags


def _azure_what(kind, item, vm, disk):
    if kind in ("vm", "vmss"):
        size = ((vm or {}).get("hardwareProfile") or {}).get("vmSize") or (item.get("sku") or {}).get("name") or "?"
        prio = (vm or {}).get("priority")
        return f"{kind} {size}" + (f" {prio}" if prio and prio != "Regular" else "")
    if kind == "disk":
        size = (disk or {}).get("diskSizeGB")
        return f"disk {size} GiB" if size else "disk"
    return {"snapshot": "snapshot", "ip": "public IP", "app": "container app", "job": "container job"}.get(kind, kind)


def azure_resources(venue):
    argv = tool_argv(venue) + ["--exec", sys.executable, str(Path(__file__).resolve()), "_azure-dump"]
    rc, out, err = run(argv)
    if rc != 0:
        raise RuntimeError(last_line(err) or f"exit {rc}")
    try:
        dump = parse_json(out)
    except ValueError as exc:
        raise RuntimeError(f"unexpected listing ({exc})")
    vms, disks = _by_id(dump.get("vms")), _by_id(dump.get("disks"))
    errors = list(dump.get("errors") or [])
    pool_groups = {(g.get("name") or "").lower(): g for g in dump.get("groups") or [] if _pool_tagged(g.get("tags"))}
    inside, rates = {name: [] for name in pool_groups}, {}
    found = []
    resources = list(dump.get("resources") or [])
    listed = _by_id(resources)
    for kind, items in (("Microsoft.Compute/virtualMachines", vms), ("Microsoft.Compute/disks", disks)):
        resources += [{**item, "type": kind} for rid, item in items.items() if rid and rid not in listed]
    if "groups" not in (dump.get("read") or []) and resources:
        # Without the group list a VM inside a renewed rental group would read as a loose
        # resource with its own (stale) tags, and sweep would delete it: list none of them.
        errors.append(f"{len(resources)} resources not listed: without the group list, a resource "
                      "inside a rental group cannot be told from a loose one")
        resources = []
    for item in resources:
        kind = AZURE_KINDS.get((item.get("type") or "").lower())
        if not kind:
            continue  # networks, NICs, security groups: no charge of their own
        rid = item.get("id") or "?"
        vm, disk = vms.get(rid.lower()), disks.get(rid.lower())
        what = _azure_what(kind, item, vm, disk)
        group = (item.get("resourceGroup") or "").lower()
        if group in inside:
            inside[group].append(what + (" (switched off)" if "deallocated" in ((vm or {}).get("powerState") or "") else ""))
            rates[group] = rates.get(group, 0) + ((vm or {}).get("usd_per_hour") or 0)
            continue
        state = ((vm or {}).get("powerState") or (disk or {}).get("diskState")
                 or (item.get("provisioningState")) or "?")
        owner, expires = parse_nebius_labels(item.get("tags"))
        found.append({
            "venue": venue["name"], "kind": kind, "id": rid, "where": item.get("location") or "?",
            "what": what, "state": state, "usd_per_hour": (vm or {}).get("usd_per_hour"),
            "started": _iso_to_ts((vm or disk or {}).get("timeCreated")),
            "owner": owner, "expires": expires, "label": item.get("name"),
            "session": parse_nebius_session(item.get("tags")), "idle_now": None,
            "gpu_util": None, "cpu_util": None, "cpu_cores_effective": None,
        })
    for name, g in pool_groups.items():
        owner, expires = parse_nebius_labels(g.get("tags"))
        held = inside[name]
        tags = g.get("tags") or {}
        if tags.get(azure_jobs.TAG_JOB):  # said by the group's own tags: the resource list may not have a new job yet
            held = [f"{tags.get(azure_jobs.TAG_GPU) or 'GPU'} job {tags[azure_jobs.TAG_JOB]}"] + [h for h in held if h != "container job"]
        found.append({
            "venue": venue["name"], "kind": "group", "id": g.get("id") or name, "where": g.get("location") or "?",
            "what": "resource group: " + (", ".join(held) if held else "nothing billable"),
            "state": ((g.get("properties") or {}).get("provisioningState")) or "?", "usd_per_hour": rates.get(name) or None,
            "started": None, "owner": owner, "expires": expires, "label": g.get("name"), "set": tags.get(AZURE_SET),
            "session": parse_nebius_session(g.get("tags")), "idle_now": None,
            "gpu_util": None, "cpu_util": None, "cpu_cores_effective": None,
        })
    return found, errors


class KeepResource(Exception):
    """The re-check found a reason to keep a resource that is not a failure (sweep: `kept:`)."""


def _azure_tags_now(venue, rid):
    """The tags Azure holds on `rid` now; None when it is gone."""
    rc, out, err = run(tool_argv(venue) + ["tag", "list", "--resource-id", rid, "-o", "json"])
    if rc != 0:
        text = f"{err or ''}{out or ''}"
        if "ResourceNotFound" in text or "ResourceGroupNotFound" in text:
            return None
        raise RuntimeError(last_line(err) or f"exit {rc}")
    try:
        item = parse_json(out)
    except ValueError as exc:
        raise RuntimeError(f"unexpected tag output ({exc})")
    return ((item or {}).get("properties") or {}).get("tags") or {}


def _azure_group_id(rid):
    """The resource group id a resource id sits in; None for a group id itself."""
    head, sep, _ = rid.partition("/providers/")
    return head if sep and "/resourcegroups/" in head.lower() else None


def azure_current(venue, res):
    """(owner, expires) as Azure holds the tags now; None when the group or resource is gone.
    A loose resource found inside a rental group is kept: the group's tags rule it."""
    group_id = _azure_group_id(res["id"]) if res["kind"] != "group" else None
    if group_id:
        group_tags = _azure_tags_now(venue, group_id)
        if group_tags is None:
            return None
        if _pool_tagged(group_tags):
            raise KeepResource(f"inside the rental group {group_id}, which its own tags govern")
    tags = _azure_tags_now(venue, res["id"])
    return None if tags is None else parse_nebius_labels(tags)


def azure_destroy(venue, res):
    if res["kind"] == "group":
        # the group's contents go with it; --no-wait: a GPU VM takes minutes to delete
        return run(tool_argv(venue) + ["group", "delete", "--name", res["label"], "--yes", "--no-wait"])
    # waits, so a disk listed after its VM is detached by the time its own delete runs
    return run(tool_argv(venue) + ["resource", "delete", "--ids", res["id"]], timeout=max(CALL_TIMEOUT, 900))


def azure_tags(owner, expires, session=None):
    tags = [f"{NEBIUS_OWNER}={owner}", f"{NEBIUS_EXPIRES}={expires}"]
    return tags + ([f"{NEBIUS_SESSION}={session}"] if session else [])


def azure_label_cmd(venue, res_id, owner, expires):
    # Merge touches only the tags it names, so a pool-session already there stays
    return tool_argv(venue) + ["tag", "update", "--resource-id", res_id, "--operation", "Merge",
                               "--tags"] + azure_tags(owner, expires)


def colab_resources(venue):
    try:
        return colab_runner.list_resources(venue)
    except colab_runner.ColabError as exc:
        raise RuntimeError(str(exc)) from exc


def colab_current(venue, res):
    try:
        return colab_runner.current_lease(venue, res["id"])
    except colab_runner.ColabError as exc:
        raise RuntimeError(str(exc)) from exc


def colab_destroy(venue, res):
    return colab_runner.destroy_runtime(venue, res["id"])


def colab_balance_credits(venue, t):
    try:
        info = colab_runner.usage_summary(venue)
    except colab_runner.ColabError as exc:
        return [{"what": "Colab compute units", "error": str(exc)}], True
    bal = info.get("balance_cu")
    rate = info.get("usage_rate_per_hr")
    active = info.get("active_assignments")
    parts = [f"{bal:.2f} CU" if bal is not None else "balance unknown"]
    if rate is not None:
        parts.append(f"rate {rate:.2f}/hr")
    if active is not None:
        parts.append(f"{active} active")
    return [{
        "what": "Colab compute units",
        "amount": ", ".join(parts),
        "balance_cu": bal,
        "usage_rate_per_hr": rate,
        "active_assignments": active,
        "billing_surface": "colab_compute_units",
        "as_of": datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d"),
        "observed_at": info.get("observed_at"),
        "source": "live: compute-pool status",
    }], False


def vast_balance_credits(venue, t):
    bal, err = vast_balance(venue)
    if err:
        return [{"what": "prepaid balance", "error": err}], True
    return [{
        "what": "prepaid balance",
        "usd": round(bal, 2),
        "as_of": datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d"),
        "source": "live: show user",
    }], False


# Modal: serverless, so nothing is rented; what bills is a running app's containers. The venue's
# tool runs `modal` signed in as the agents' token and takes `--exec CMD...`. An app has no labels
# a listing shows, so owner, expiry and session are its name, given at `modal run --name`.
AWS_LIVE = "pending,running,stopping,stopped"
AWS_LATE = 86400  # an end further off than this lets a forgotten machine bill for days: `ls` says so, and `sweep --tell-idle` tells its chat
AWS_READS = {
    "Reservations": ["ec2", "describe-instances", "--filters", f"Name=instance-state-name,Values={AWS_LIVE}"],
    "Volumes": ["ec2", "describe-volumes"],
    "Snapshots": ["ec2", "describe-snapshots", "--owner-ids", "self"],
}


def aws_read(venue, region, *args):
    rc, out, err = run(tool_argv(venue) + [*args, "--region", region, "--output", "json"], timeout=60)
    if rc != 0:
        raise RuntimeError(f"{region} {args[1]}: {last_line(err) or f'exit {rc}'}")
    try:
        return parse_json(out)
    except ValueError as exc:
        raise RuntimeError(f"{region} {args[1]}: unexpected output ({exc})")


def aws_time(ts):
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def aws_tags(item):
    """(owner, expires, session, name) from the tags: ours, else a plain `owner` and an `expires` date."""
    tags = {t.get("Key"): t.get("Value") for t in item.get("Tags") or []}
    owner, expires = parse_nebius_labels(tags)
    if NEBIUS_EXPIRES not in tags and _is_date(tags.get("expires")):  # a pool-expires nobody can read is no reason to go by an older date
        expires = int(datetime.strptime(tags["expires"], "%Y-%m-%d").replace(tzinfo=UTC).timestamp()) + 86400  # that day included
    if expires is not None and not 1_600_000_000 < expires < 253402300800:  # 0 for "never", 20270115, 24 hours, milliseconds: no end that is meant
        expires = None
    return owner or tags.get("owner"), expires, parse_nebius_session(tags), tags.get("Name")


def aws_rate(venue, region, machine):
    """USD an hour for a running machine: its zone's Spot price now, else the list price."""
    size, place = machine.get("InstanceType"), machine.get("Placement") or {}
    tenancy = {"default": "Shared", "dedicated": "Dedicated"}.get(place.get("Tenancy") or "default")
    if machine.get("InstanceLifecycle") == "spot":
        rows = aws_read(venue, region, "ec2", "describe-spot-price-history", "--instance-types", size,
                        "--availability-zone", place["AvailabilityZone"], "--product-descriptions", machine.get("PlatformDetails") or "Linux/UNIX", "--start-time", aws_time(now()))["SpotPriceHistory"]
        prices = {float(max(rows, key=lambda x: x["Timestamp"])["SpotPrice"])} if rows else set()
    elif not tenancy:
        raise RuntimeError(f"{region} {machine['InstanceId']}: on a {place['Tenancy']}, which bills whole and is not listed here")
    else:
        want = {"instanceType": size, "regionCode": region, "operation": machine.get("UsageOperation") or "RunInstances",
                "tenancy": tenancy, "capacitystatus": "Used"}
        found = aws_read(venue, "us-east-1", "pricing", "get-products", "--service-code", "AmazonEC2", "--filters",
                         *(f"Type=TERM_MATCH,Field={k},Value={x}" for k, x in want.items()))["PriceList"]
        prices = {float(d["pricePerUnit"]["USD"]) for text in found for term in json.loads(text)["terms"].get("OnDemand", {}).values()
                  for d in term["priceDimensions"].values()}
    if len(prices) != 1:
        raise RuntimeError(f"{region} {machine['InstanceId']}: {'no price' if not prices else f'{len(prices)} prices'} for {size}, so its cost is not counted")
    return prices.pop()


def aws_cpu(venue, region, machine):
    """The machine's CPU % over the last hour, as CloudWatch has it; None without a reading."""
    points = aws_read(venue, region, "cloudwatch", "get-metric-statistics", "--namespace", "AWS/EC2", "--metric-name", "CPUUtilization",
                      "--dimensions", f"Name=InstanceId,Value={machine['InstanceId']}", "--start-time", aws_time(now() - 3600),
                      "--end-time", aws_time(now()), "--period", "3600", "--statistics", "Average")["Datapoints"]
    return max(points, key=lambda x: x["Timestamp"])["Average"] if points else None


def aws_regions(venue):
    if venue.get("regions"):
        return venue["regions"]
    answer = aws_read(venue, "us-east-1", "ec2", "describe-regions")
    try:
        return [r["RegionName"] for r in answer["Regions"]]
    except (LookupError, TypeError) as exc:
        raise RuntimeError(f"no list of regions in the answer ({type(exc).__name__}: {exc})") from exc


def aws_ends_late(state, expires):
    return bool(state == "running" and expires and expires - now() > AWS_LATE)


def aws_machines(venue, states, rid=None, regions=None):
    """(machines in one of `states`, errors), each as AWS has it now: what `label` and `sweep` need, without the price and the load."""
    ask = ["ec2", "describe-instances", "--filters", f"Name=instance-state-name,Values={states}"] + ([f"Name=instance-id,Values={rid}"] if rid else [])

    def read(region):
        try:
            found = []
            for m in (m for group in aws_read(venue, region, *ask)["Reservations"] for m in group["Instances"]):
                owner, expires, session, _ = aws_tags(m)
                found.append({"venue": venue["name"], "kind": "vm", "id": m["InstanceId"], "where": region, "what": f"vm {m.get('InstanceType')}",
                              "type": m["InstanceType"], "state": m["State"]["Name"], "owner": owner, "expires": expires, "session": session,
                              "group": next((t.get("Value") for t in m.get("Tags") or [] if t.get("Key") == "aws:autoscaling:groupName"), None)})
            return found, None
        except RuntimeError as exc:
            return [], str(exc)
        except (LookupError, TypeError, AttributeError) as exc:
            return [], f"{region}: unexpected answer ({type(exc).__name__}: {exc})"
    with ThreadPoolExecutor(8) as ex:
        answers = list(ex.map(read, regions or aws_regions(venue)))
    return [m for found, _ in answers for m in found], [e for _, e in answers if e]


def aws_snapshots(venue, rid=None, regions=None):
    """(our snapshots, errors), each as AWS has it now."""
    def read(region):
        try:
            found = []
            for item in aws_read(venue, region, *AWS_READS["Snapshots"], *(["--snapshot-ids", rid] if rid else []))["Snapshots"]:
                owner, expires, session, _ = aws_tags(item)
                found.append({"venue": venue["name"], "kind": "snapshot", "id": item["SnapshotId"], "where": region,
                              "what": f"snapshot of a {item.get('VolumeSize')} GiB disk", "owner": owner, "expires": expires, "session": session})
            return found, None
        except RuntimeError as exc:
            return [], None if rid and "(InvalidSnapshot.NotFound)" in str(exc) else str(exc)
        except (LookupError, TypeError, AttributeError) as exc:
            return [], f"{region}: unexpected answer ({type(exc).__name__}: {exc})"
    with ThreadPoolExecutor(8) as ex:
        answers = list(ex.map(read, regions or aws_regions(venue)))
    return [s for found, _ in answers for s in found], [e for _, e in answers if e]


def aws_bin_days(venue, region):
    """How many days the region's Recycle Bin keeps any snapshot that is deleted; 0 without a rule for all of them."""
    days = [0]
    for rule in aws_order(venue, region, "rbin", "list-rules", "--resource-type", "EBS_SNAPSHOT")["Rules"]:
        rule = aws_order(venue, region, "rbin", "get-rule", "--identifier", rule["Identifier"])
        if rule["Status"] == "available" and not rule.get("ResourceTags") and not rule.get("ExcludeResourceTags"):
            days.append(rule["RetentionPeriod"]["RetentionPeriodValue"])  # DAYS is the only unit AWS has
    return max(days)


AWS_NEVER = re.compile(r"\((UnsupportedOperation|OperationNotPermitted|UnauthorizedOperation|AccessDenied\w*|SnapshotLocked)\)")


class CannotStop(RuntimeError):
    """No later sweep could stop this machine, or delete this snapshot, either."""


def aws_order(venue, region, *args):
    """aws_read, with CannotStop for an answer that stays the same: a one-time Spot machine, stop protection, a right that is missing."""
    try:
        return aws_read(venue, region, *args)
    except RuntimeError as exc:
        if AWS_NEVER.search(str(exc)):
            raise CannotStop(str(exc).rstrip(".")) from exc
        raise


def aws_stop(venue, r):
    """Stop a machine: its disks stay and go on billing, and it can be started again. CannotStop when stopping would lose something
    or AWS never does it for such a machine; RuntimeError for a failure the next sweep may not see."""
    if r["group"]:
        raise CannotStop(f"it is in the Auto Scaling group {r['group']}, which deletes a machine that stops")
    answer = aws_order(venue, r["where"], "ec2", "describe-instance-types", "--instance-types", r["type"])
    try:
        wiped = answer["InstanceTypes"][0]["InstanceStorageSupported"]
    except (LookupError, TypeError) as exc:
        raise RuntimeError(f"AWS did not say whether a {r['type']} has disks of its own ({type(exc).__name__}: {exc})") from exc
    if wiped is not False:
        raise CannotStop(f"a {r['type']} has disks of its own, and AWS wipes them when the machine stops")
    answer = aws_order(venue, r["where"], "ec2", "stop-instances", "--instance-ids", r["id"])
    try:
        state = next(x["CurrentState"]["Name"] for x in answer["StoppingInstances"] if x["InstanceId"] == r["id"])
    except (LookupError, TypeError, StopIteration) as exc:
        raise RuntimeError(f"AWS did not say whether it stops ({type(exc).__name__}: {exc})") from exc
    if state not in ("stopping", "stopped"):
        raise RuntimeError(f"AWS says it is {state}")


def aws_resources(venue):
    """Machines, disks and snapshots in the venue's `regions`, or in every region the account has on."""
    regions = aws_regions(venue)
    found, errors, running = [], [], []

    def ask(fn, *args):
        try:
            return fn(venue, *args), None
        except (RuntimeError, LookupError, ValueError, TypeError, AttributeError) as exc:
            return None, str(exc) if isinstance(exc, RuntimeError) else f"{args[0]}: unexpected answer ({type(exc).__name__}: {exc})"

    def row(kind, region, item, rid, what, state, started):
        owner, expires, session, name = aws_tags(item)
        found.append({
            "venue": venue["name"], "kind": kind, "id": rid, "where": region, "what": what, "state": state or "?", "usd_per_hour": None,
            "started": _iso_to_ts(started), "owner": owner, "expires": expires, "label": name, "session": session,
            "idle_now": None, "gpu_util": None, "cpu_util": None, "cpu_cores_effective": None,
        })
        return found[-1]

    with ThreadPoolExecutor(8) as ex:
        reads = [(region, key, ex.submit(ask, aws_read, region, *args)) for region in regions for key, args in AWS_READS.items()]
        for region, key, answer in reads:
            page, failed = answer.result()
            if failed or not isinstance(page, dict) or not isinstance(page.get(key), list):
                errors.append(failed or f"{region}: no {key} in the answer")
                continue
            for item in page[key]:
                try:
                    if key == "Volumes":
                        held = ", ".join(a.get("InstanceId") or "?" for a in item.get("Attachments") or [])
                        row("disk", region, item, item["VolumeId"], f"disk {item.get('Size')} GiB {item.get('VolumeType')}"
                            + (f" of {held}" if held else ", attached to nothing"), item.get("State"), item.get("CreateTime"))
                    elif key == "Snapshots":
                        row("snapshot", region, item, item["SnapshotId"], f"snapshot of a {item.get('VolumeSize')} GiB disk", item.get("State"),
                            item.get("StartTime"))
                    else:
                        for m in item["Instances"]:
                            spot = " Spot" if m.get("InstanceLifecycle") == "spot" else ""
                            state = (m.get("State") or {}).get("Name")
                            made = row("vm", region, m, m["InstanceId"], f"vm {m.get('InstanceType')}{spot}", state, m.get("LaunchTime"))
                            made["ends_late"] = bool(venue.get("stop_expired")) and aws_ends_late(state, made["expires"])
                            if state == "running":
                                running.append((made, ex.submit(ask, aws_rate, region, m), ex.submit(ask, aws_cpu, region, m)))
                except (LookupError, TypeError, AttributeError) as exc:  # one odd row must not hide the other venues
                    errors.append(f"{region}: a row of {key} not understood ({type(exc).__name__}: {exc})")
        for made, rate, cpu in running:
            made["usd_per_hour"], no_rate = rate.result()
            made["cpu_util"], no_cpu = cpu.result()
            errors += [e for e in (no_rate, no_cpu) if e]
            if made["cpu_util"] is not None:
                made["what"] += f", CPU {made['cpu_util']:.0f}% over the last hour"
    return found, errors


def modal_name(owner, expires, session=None):
    name = f"pool-{owner}-{expires}"
    full = f"{name}-s{session}" if session else name
    return full if len(full) <= 64 else name  # Modal's own limit; only an owner of 39 or 40 loses the session


def parse_modal_name(name):
    """(owner, expires, session) from an app name `stamp` made; all None for any other name."""
    m = MODAL_NAME.fullmatch(name or "")
    if not m or not OWNER.fullmatch(m.group(1)):
        return None, None, None
    return m.group(1), int(m.group(2)), m.group(3)


MODAL_READS = {"rates": ["billing", "rates"], "summary": ["billing", "summary"], "apps": ["app", "list"]}


def modal_dump(names):
    """Runs inside `<tool> --exec`, with `modal` signed in: one key read for several answers."""
    def ask(*argv):
        rc, stdout, stderr = run(["modal", *argv, "--json"], timeout=90)
        if rc != 0:
            raise RuntimeError(last_line(stderr) or last_line(stdout) or f"exit {rc}")
        try:
            return parse_json(stdout)
        except ValueError:
            raise RuntimeError("unreadable JSON")

    def read(name):
        try:
            if name != "apps":
                return name, ask(*MODAL_READS[name]), None
            # `app list` names one environment's apps and says nothing about the others
            envs = [e["name"] for e in ask("environment", "list")]
            return name, [app for env in envs for app in ask(*MODAL_READS[name], "--env", env)], None
        except RuntimeError as exc:
            return name, None, str(exc)
    out = {"errors": {}}
    with ThreadPoolExecutor(max_workers=len(names)) as ex:
        for name, data, err in ex.map(read, names):
            if err:
                out["errors"][name] = err
            else:
                out[name] = data
    print(json.dumps(out))
    return 0


def modal_read(venue, *names):
    argv = tool_argv(venue) + ["--exec", sys.executable, str(Path(__file__).resolve()), "_modal-dump", *names]
    rc, out, err = run(argv)
    if rc != 0:
        raise RuntimeError(last_line(err) or f"exit {rc}")
    try:
        return parse_json(out)
    except ValueError as exc:
        raise RuntimeError(f"unexpected answer ({exc})")


def modal_apps(venue):
    dump = modal_read(venue, "apps")
    if dump["errors"]:
        raise RuntimeError(f"app list: {dump['errors']['apps']}")
    return [a for a in dump["apps"] if a.get("state") != "stopped"]


def modal_resources(venue):
    found = []
    for app in modal_apps(venue):
        tasks, state = _int(app.get("tasks")) or 0, app.get("state") or "?"
        owner, expires, session = parse_modal_name(app.get("description"))
        if state == "deployed" and not tasks and expires is None:
            continue  # someone's service waiting for a call: nothing bills. One of ours can still wake after its expiry
        found.append({
            "venue": venue["name"], "kind": "app", "id": app.get("app_id") or "?", "where": "modal",
            "what": f"{app.get('description') or 'unnamed'}, {tasks} container" + ("" if tasks == 1 else "s"),
            "state": state, "usd_per_hour": None, "started": _iso_to_ts(app.get("created_at")),
            "owner": owner, "expires": expires, "label": app.get("description"), "session": session,
            "idle_now": None, "gpu_util": None, "cpu_util": None, "cpu_cores_effective": None,
        })
    return found, []


def modal_current(venue, res):
    """(owner, expires) from the app's name while it runs; None once it has stopped."""
    app = next((a for a in modal_apps(venue) if a.get("app_id") == res["id"]), None)
    return None if app is None else parse_modal_name(app.get("description"))[:2]


def modal_destroy(venue, res):
    return run(tool_argv(venue) + ["app", "stop", res["id"], "--yes"])


def modal_credit(venue, summary, t):
    """What is left of the plan's monthly credit. Modal prints what it has used, never what is left."""
    used = _float(((summary or {}).get("adjustments") or {}).get("credits"))
    if used is None:
        raise RuntimeError("billing summary names no credits")
    row = {"as_of": datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%d"), "source": "live: modal billing summary"}
    monthly = venue.get("monthly_credit_usd")
    if monthly is None:
        return {"what": "credit used this month", "amount": f"${abs(used):,.2f}", **row}
    return {"what": f"free credit left this month, of ${monthly:,.0f}", "usd": round(max(0.0, monthly - abs(used)), 2), **row}


def modal_balance_credits(venue, t):
    try:
        dump = modal_read(venue, "summary")
        if dump["errors"]:
            raise RuntimeError(dump["errors"]["summary"])
        return [modal_credit(venue, dump["summary"], t)], False
    except RuntimeError as exc:
        return [{"what": "monthly free credit", "error": str(exc)}], True


def modal_rates(venue):
    """(rates, dollars of free credit left or None, errors). Puts the live credit on the venue, so
    `prices` names what is left today and not a figure someone typed."""
    try:
        dump = modal_read(venue, "rates", "summary")
    except RuntimeError as exc:
        return {}, None, [f"{venue['name']} prices: {exc}"]
    errors = [f"{venue['name']} billing {k}: {v}" for k, v in sorted(dump["errors"].items())]
    left = None
    if "summary" in dump:
        try:
            row = modal_credit(venue, dump["summary"], now())
            left = row.get("usd")
            venue["credit"] = ([row] if left else []) + (venue.get("credit") or [])
        except RuntimeError as exc:
            errors.append(f"{venue['name']}: {exc}")
    rates = dump.get("rates") or {}
    if "rates" in dump and not (rates.get("cpu_hour_cost") and rates.get("mem_gib_hour_cost")
                                and any(k.startswith("gpu_hour_cost_") for k in rates)):
        errors.append(f"{venue['name']} billing rates: no GPU, CPU or memory price under the names this reads")
    return rates, left, errors


def modal_prices(venue, key, token, limit):
    rates, left, errors = modal_rates(venue)
    cpu, mem = _float(rates.get("cpu_hour_cost")), _float(rates.get("mem_gib_hour_cost"))
    extra = f"plus ${cpu:.3f} per core-hour and ${mem:.3f} per GiB-hour of memory" if cpu and mem else "CPU and memory extra"
    rows = []
    for name, value in rates.items():
        model = name.removeprefix("gpu_hour_cost_")
        base, price = model.split("_")[0], _float(value)
        spellings = {key, token, key.replace("pro", "")}  # Modal's rtx6000 is the RTX PRO 6000
        if model == name or not price or not ({base, base.removeprefix("rtx"), base.removesuffix("g")} & spellings):
            continue
        rows.append({
            "venue": venue["name"], "tier": "serverless", "usd_per_gpu_hour": price,
            "gpu": model.upper().replace("_", " "), "where": "any region", "offer": None, "reliability": None,
            "basis": f"GPU alone, by the second, {extra}; may be restarted, so save as you go"
                     + ("; this month's free credit is used up" if left == 0 and not live_credit(venue) else ""),
        })
    rows.sort(key=lambda r: r["usd_per_gpu_hour"])
    return rows[:limit], errors


def modal_cpu_option(venue, threads, mem_gb):
    """The free credit as CPU time for a job of this size: (option or None, errors). Not a rental row:
    past the credit a thread costs about seven times vast's (2026-12-24)."""
    cores = (threads + 1) // 2  # Modal counts physical cores, two threads each
    if cores > MODAL_MAX_CORES:
        return None, []
    rates, _, errors = modal_rates(venue)
    cpu, mem = _float(rates.get("cpu_hour_cost")), _float(rates.get("mem_gib_hour_cost"))
    left, as_of = credit_total(venue)
    if not left or not cpu or mem is None:
        return None, errors
    per_hour = round(cores * cpu + mem_gb * mem, 3)
    return {"venue": venue["name"], "threads": cores * 2, "mem_gb": mem_gb, "usd_per_hour": per_hour,
            "credit_left_usd": left, "credit_as_of": as_of, "hours_left": round(left / per_hour, 1),
            "run_as": f"cpu={cores}" + (f", memory={mem_gb * 1024:.0f}" if mem_gb else ", memory extra")}, errors


def _dispatch(table, adapter, action):
    fn = table.get(adapter)
    if fn is None:
        raise UsageError(f"unsupported adapter {adapter!r} for {action}")
    return fn


def parse_size(text):
    m = SIZE_RE.match((text or "").strip())
    if not m or (not m.group(2) and not m.group(3)):
        raise UsageError(f"{text!r} is not a size: use a number with K, M, G or T (binary), e.g. 8G or 512M")
    return int(float(m.group(1)) * SIZE_UNITS[m.group(2).lower()])



# GPU families the fleet has rented, as vast.ai spells them in `search offers`
# (spaces become "_" in a query). Anything else passes through as one vast name.
VAST_FAMILIES = {
    "h100": ["H100_SXM", "H100_PCIE", "H100_NVL"],
    "h200": ["H200", "H200_NVL"],
    "b200": ["B200"],
    "a100": ["A100_SXM4", "A100_PCIE"],
    "l40s": ["L40S"],
    "rtx4090": ["RTX_4090"],
    "rtx5090": ["RTX_5090"],
    # three cards, one chip and 96 GB each; asked for as "RTX PRO 6000" it matched none of them (2026-12-24)
    "rtxpro6000": ["RTX_PRO_6000_S", "RTX_PRO_6000_WS", "RTX_PRO_6000_Max-Q"],
    "rtx6000ada": ["RTX_6000Ada"],
}
NEBIUS_SPOT_URL = "https://api.nebius.cloud/billing/v1alpha1/spot-price"


def gpu_family(text):
    key = re.sub(r"[\s_-]", "", (text or "").lower())
    if not key:
        raise UsageError("--gpu is empty: use a family such as H100, H200, B200, A100, L40S, RTX4090")
    names = VAST_FAMILIES.get(key) or [re.sub(r"\s+", "_", text.strip())]
    # Nebius platforms read like gpu-h100-sxm: match on the model token (h100, l40s)
    if key in VAST_FAMILIES:
        token = re.sub(r"^rtx", "", key)
    else:
        m = re.match(r"[a-z]*\d+", re.sub(r"^rtx", "", key))
        token = m.group(0) if m else key
    return key, names, token


def card_query(names):
    """The cards of a vast search. `any` is every card that runs current libraries (Ampere, of 2020, or newer) on an ordinary processor,
    with memory no slower than the slowest one `card_speeds` was tried on."""
    if names == ["any"]:
        return "gpu_arch=nvidia compute_cap>=800 cpu_arch=amd64 gpu_mem_bw>=500"
    return f"gpu_name in [{','.join(names)}]"


def cut_down(offer):
    """A mining card keeps the memory of the card it was cut from, and little of its arithmetic."""
    return str(offer.get("gpu_name")).startswith("CMP")


def card_gb(offer):
    return round((_float(offer.get("gpu_ram")) or 0) / 1024)


def card_speeds(offers):
    """{offer id: how fast its card should be next to the others}, or None where vast says too little of all of them.

    On 2026-12-31 eleven kinds of card did four language-model jobs, and eight did a search. Taking the lowest price an hour cost 13% more
    than the best choice on the first and 22% on the second; this cost 4% and 19%. Its ratio of two cards was off by a quarter as a rule.
    The speed of the memory or vast's score for deep learning, each taken whole, promise two to three times too much of a big card.
    A host that reads low is taken at its word, one that reads high is not. A card without figures counts as the slowest here, so that
    only its price can speak for it."""
    seen = {}
    for o in offers:
        memory, score = _rate(o.get("gpu_mem_bw")), (_rate(o.get("dlperf")) or 0) / (_float(o.get("num_gpus")) or 1)
        if memory and score:
            seen.setdefault((o.get("gpu_name"), card_gb(o)), []).append((memory, score))
    usual = {card: [statistics.median(x) for x in zip(*v)] for card, v in seen.items()}
    least = min(((m * s) ** 0.3 for m, s in usual.values()), default=None)

    def rated(o):
        if (o.get("gpu_name"), card_gb(o)) not in usual:
            return least
        memory, score = usual[o.get("gpu_name"), card_gb(o)]
        return round((min(memory, _rate(o.get("gpu_mem_bw")) or memory) * score) ** 0.3, 3)
    return {o["id"]: rated(o) for o in offers}


def _vast_machine(offer):
    return offer.get("machine_id") or ("offer", offer.get("id"))


def _rate(value):
    """Bad provider data is not free compute, and must not become NaN in JSON."""
    try:
        rate = cost.amount(value)  # don't round a small per-GB rate before multiplying
    except (ValueError, TypeError, OverflowError):
        return None
    return rate if rate >= 0 else None


def _run_cost(rate, hours, gb=0, down=None):
    try:
        return cost.quote(rate, hours, gb, down)
    except ValueError as exc:
        raise UsageError(str(exc)) from None


def _vast_cost(args, tier, rate, offer):
    hours = args.duration / 3600 if args.duration else 1
    if tier == "interruptible":
        hours /= args.bid_yield or 1
    return _run_cost(rate, hours, args.download_gb, _rate(offer.get("inet_down_cost")))


def vast_search(venue, query, args, size="num_gpus", tiers=("on-demand", "interruptible"), more=()):
    """Merged searches of each vast tier: (tier, [(price, offer, estimate), cheapest first], searches answered),
    plus the errors of a tier that never answered. One entry per machine and `size` on offer."""
    wanted, tiers, errors = tiers, [], []
    for tier, extra in (("on-demand", [*more]), ("interruptible", ["--type", "bid", *more])):
        if tier not in wanted:
            continue
        # vast answers each search with a different subset of the matching machines
        # (2026-12-08, RTX 4090: 55 per search, 135 across six), so one search shows the
        # cheapest of a sample. Merge several; each misses a given machine about 60% of the time.
        # Eight tries got 36 of 36 searches in three back-to-back reads, vs 28 with the default.
        argv = tool_argv(venue) + ["--retry", VAST_READ_ATTEMPTS, "search", "offers", "--raw",
                                   "--limit", "5000", "-o", "dph_total"] + extra + [query]
        with ThreadPoolExecutor(max_workers=3) as workers:
            results = list(workers.map(run, [argv] * VAST_PASSES))
        # one entry per machine and size, at its cheapest offer: a machine shows up under several offer
        # ids (one per GPU slot; 182 ids for 135 machines), which would fill the top N with one host
        best, failures, answered = {}, [], 0
        for rc, out, err in results:
            if rc != 0:
                failures.append(last_line(err) or f"exit {rc}")
                continue
            try:
                found = parse_json(out) or []
            except ValueError as exc:
                failures.append(f"unexpected search output ({exc})")
                continue
            answered += 1
            for o in found:
                price = _rate(o.get("min_bid") if tier == "interruptible" else o.get("dph_total"))
                if price is None:
                    continue
                key = (_vast_machine(o), o.get(size))
                # Include staging before merging slots of one host or taking the top N.
                estimate = _vast_cost(args, tier, price, o)
                rank = (estimate if estimate is not None else math.inf, price)
                if key not in best or rank < best[key][0]:
                    best[key] = (rank, price, o, estimate)
        if not answered:
            errors.append(f"{venue['name']} {tier}: {failures[0]}")
            continue
        tiers.append((tier, [item[1:] for item in sorted(best.values(), key=lambda p: p[0])], answered))
    return tiers, errors


def _vast_offer_row(venue, tier, o, answered, machines):
    basis = ("min_bid: the machine's floor; bid above it, an outbid instance is stopped"
             if tier == "interruptible" else "dph_total: GPU plus the offer's default disk")
    return {
        "venue": venue["name"], "tier": tier, "where": o.get("geolocation") or "",
        "offer": str(o.get("id")), "reliability": _float(o.get("reliability2") or o.get("reliability")),
        "usd_per_gb_down": _rate(o.get("inet_down_cost")), "listing_ends": _int(o.get("end_date")),
        "searches": answered, "searches_tried": VAST_PASSES, "machines_seen": machines,
        "basis": f"{basis}; {answered} of {VAST_PASSES} searches merged, {machines} machines seen",
    }


GOOD_HOST = "num_gpus=1 verified=true rentable=true reliability>0.98"


def vast_prices(venue, names, args):
    tiers, errors = vast_search(venue, f"{card_query(names)} {GOOD_HOST}", args)
    speed = card_speeds([o for _, priced, _ in tiers for _, o, _ in priced if "id" in o])
    return [{**_vast_offer_row(venue, tier, o, answered, len(priced)), "usd_per_gpu_hour": price, "gpu": o.get("gpu_name"),
             "gpu_gb": card_gb(o) or None, "speed": speed.get(o.get("id")), **({"run_usd": estimate} if args.duration else {})}
            for tier, priced, answered in tiers for price, o, estimate in priced[:args.limit]], errors


def vast_cards(venue, count=1, disk=None):
    """One search for every card on offer, in machines of `count`, priced with `disk` GB. It is only advice, so what it misses, or a failure, is no error."""
    rc, out, _ = run(tool_argv(venue) + ["--retry", VAST_READ_ATTEMPTS, "search", "offers", "--raw", "--limit", "5000", "-o", "dph_total",
                                         *(["--storage", f"{disk:g}"] if disk else []),
                                         f"{card_query(['any'])} {GOOD_HOST.replace('num_gpus=1', f'num_gpus={count}')}" + (f" disk_space>={disk:g}" if disk else "")])
    try:
        return [o for o in (parse_json(out) if rc == 0 else []) if "id" in o and all(_rate(o.get(k)) for k in ("dph_total", "gpu_mem_bw", "dlperf")) and not cut_down(o)]
    except (ValueError, TypeError, AttributeError):
        return []


def better_buys(asked, offers):
    """Cards that should do the work of the cheapest row asked for at 15% less or better, the largest memory first. Down to two fifths
    of its memory, since few jobs need all of it, and none that another one here beats on both memory and price."""
    asked = min((r for r in asked if r.get("speed") and r["usd_per_gpu_hour"]), key=lambda r: r["usd_per_gpu_hour"] / r["speed"], default=None)
    speed, found = card_speeds(offers), []
    if not asked:
        return found
    whole = asked["usd_per_gpu_hour"] / asked["speed"]
    best = whole * 0.85
    for gb, price, o in sorted(((card_gb(o), _rate(o["dph_total"]) / speed[o["id"]], o) for o in offers if speed[o["id"]]), key=lambda x: (-x[0], x[1])):
        if gb >= 0.4 * (asked["gpu_gb"] or 0) and price <= best:
            best = price * 0.9
            found.append({"gpu": o["gpu_name"], "gpu_gb": gb, "usd_per_gpu_hour": _rate(o["dph_total"]), "offer": str(o["id"]), "where": o.get("geolocation") or "",
                          "less_pct": round(100 * (1 - price / whole)), "than": asked["gpu"], "than_usd": asked["usd_per_gpu_hour"], "than_gb": asked["gpu_gb"]})
    return found


def advise(rental):
    """Tell the chat that rented this vast machine which cards should do its work for clearly less, and return what it was told, or None.

    It is sent rather than printed: of 112 machines rented by hand in the last days of 2026, two in three were made by a command whose
    printed advice would have gone into a file, a pipe or someone's JSON. Once a day for each kind of card a chat rents, since one that
    keeps its card after reading this has a reason. A machine whose image has no GPU software was rented for its processor."""
    venue = next((v for v in load_pool()[1] if v["adapter"] == "vast"), None)
    row = {}
    for wait in (0, 5, 10, 20):  # a machine is listed some seconds after it is made
        time.sleep(wait * LOOK_GAP / 20)
        with contextlib.suppress(RuntimeError, AttributeError, TypeError):
            row = _vast_inventory(venue, "instance", rental) if venue else {}
            row = row.get("instances") or row
            if row.get("gpu_name") and _rate(row.get("dph_total")):
                break
    session, tag, count = parse_vast_session(row.get("label")), sets.read_tag(parse_vast_set(row.get("label"))), _int(row.get("num_gpus"))
    if not (session and count and _rate(row.get("dph_total"))) or row.get("is_bid") or PLAIN_IMAGE.match(row.get("image_uuid") or ""):
        return None
    if tag and ((sets.read_json(sets.root() / tag[0] / "spec.json") or {}).get("gpu") or ["any"]) == ["any"]:
        return None  # it chose among all of them, or counts threads
    offers, price = vast_cards(venue, count, _rate(row.get("disk_space"))), row["dph_total"]  # its price has its disk in it: so must theirs
    mine = {"gpu": row["gpu_name"], "gpu_gb": card_gb(row), "usd_per_gpu_hour": price, "speed": card_speeds([*offers, {**row, "id": "mine"}])["mine"]}
    better = [b for b in better_buys([mine], offers) if b["less_pct"] >= 25 and b["less_pct"] / 100 * price >= 0.25 and b["gpu_gb"] >= mine["gpu_gb"] / 2]
    better = better[:2] + better[2:][-1:]
    if not better:
        return None
    once = sets.root().parent / "advised" / f"{session}-{re.sub(r'[^A-Za-z0-9]+', '-', row['gpu_name'])}x{count}-{now() // 86400}"
    try:
        once.parent.mkdir(parents=True, exist_ok=True)
        once.open("x").close()
    except OSError:
        return None
    each = f"{count}x " if count > 1 else ""
    text = (f"{f'The set {tag[0]}' if tag else 'You'} just rented {each}{row['gpu_name']} ({mine['gpu_gb']} GB) at ${price:.2f}/h, vast {rental}. By vast's figures for the cards, "
            "give or take a quarter, these on offer now should do the same work for less: "
            + "; ".join(f"{each}{b['gpu']} ({b['gpu_gb']} GB) at ${b['usd_per_gpu_hour']:.2f}/h, offer {b['offer']}, about {b['less_pct']}% less in "
                        f"{price * (1 - b['less_pct'] / 100) / b['usd_per_gpu_hour']:.1f} times the hours" for b in better) + ". "
            + ("If the job fits them, type the command again with --gpu any --gpu-mem and the GB it needs: what the set buys from then on is chosen that way. "
               if tag else f"If the job fits one, changing costs least now, before the set-up: rent it, then vastai destroy instance {rental} -y. ")
            + "If it needs this card or this host, keep it. This message is automatic and needs no answer.")
    stored, _ = tell_chat(session, f"Other cards should do the work of your {row['gpu_name']} for about {better[-1]['less_pct']}% less", text)
    if not stored:
        once.unlink(missing_ok=True)
        return None
    return text


def vast_names_like(venue, key):
    """What vast.ai calls the cards nearest this name, for a search that found none: its names match whole or not at all."""
    rc, out, _ = run(tool_argv(venue) + ["search", "offers", "--raw", "--limit", "1000", "num_gpus=1 rentable=true"])
    try:
        names = sorted({str(o["gpu_name"]) for o in (parse_json(out) if rc == 0 else []) if o.get("gpu_name")})
    except (ValueError, TypeError, AttributeError):
        return []
    flat = {re.sub(r"[\s_-]", "", n.lower()): n for n in names}
    near = [n for f, n in flat.items() if key in f or f in key]
    return (near + [flat[f] for f in difflib.get_close_matches(key, flat, 6, 0.6) if flat[f] not in near])[:6]


def _vast_machine_row(o):
    """The processor side of an offer, and the cards that come with it."""
    return {
        "threads": int(_float(o.get("cpu_cores_effective")) or 0),
        "cpu": " ".join((o.get("cpu_name") or "CPU not named").split()), "ghz": _float(o.get("cpu_ghz")),
        "ram_gb": round((_float(o.get("cpu_ram")) or 0) / 1024),
        "cards": int(_float(o.get("num_gpus")) or 0), "gpu": o.get("gpu_name"),
    }


def vast_cpu_prices(venue, args, tiers=("on-demand", "interruptible")):
    """One size per host, by total for a fixed duration, otherwise per thread-hour
    plus the cheapest machine per hour. Unverified hosts are marked."""
    cores, mem_gb, limit = args.cores, args.mem, args.limit
    query = f"cpu_cores_effective>={cores} cpu_ram>={mem_gb:g} verified=any rentable=true reliability>0.95"
    tiers, errors = vast_search(venue, query, args, size="cpu_cores_effective", tiers=tiers)
    limits = sets.cpu_limits()
    rows = []
    for tier, priced, answered in tiers:
        found, machines = [], len({_vast_machine(o) for _, o, _ in priced})
        for price, o, estimate in priced:
            threads = _float(o.get("cpu_cores_effective"))
            if not threads:
                continue
            observation = limits.get(sets.cpu_shape(o))
            usable = min(threads, observation['cores']) if observation else threads
            found.append({
                **_vast_offer_row(venue, tier, o, answered, machines), "usd_per_hour": price,
                "machine": o.get("machine_id"), **({"run_usd": estimate} if args.duration else {}),
                **_vast_machine_row(o), "usd_per_thread_hour": round(price / usable, 5),
                **({"observed_cores": usable, "observed_at": observation["at"], "below_request": usable < cores} if observation else {}),
                "verified": o.get("verification") == "verified",
            })
        best = {}
        for r in sorted(found, key=_cpu_rank):
            best.setdefault(r["machine"] or r["offer"], r)
        picked = list(best.values())[:limit]
        cheapest = next((r for r in found if not r.get("below_request")), None)
        if cheapest and cheapest not in picked:
            picked.append(cheapest)
        rows += picked
    return rows, errors


def vast_pair_prices(venue, names, args):
    """Machines with these cards and at least this many threads: per tier the best for each number of cards, fewest cards first.
    `usd_apart` is what as many cards, and as many equally fast threads, cost in on-demand rentals of their own.
    2026-12-27: four 5090s and 128 threads were $1.878/h together, and both jobs ran at full speed."""
    cards = f"gpu_name in [{','.join(names)}] verified=true rentable=true reliability>0.98"
    every = argparse.Namespace(**{**vars(args), "limit": sys.maxsize})
    with ThreadPoolExecutor(max_workers=3) as workers:
        # vast answers with a sample, so the threads belong in the search: filtering a plain one missed the cheapest machine
        both = workers.submit(vast_search, venue, f"{cards} cpu_cores_effective>={args.cores} cpu_ram>={args.mem:g}", args)
        alone = workers.submit(vast_search, venue, cards, args, tiers=("on-demand",))
        cpus = workers.submit(vast_cpu_prices, venue, every, ("on-demand",))
    (tiers, errors), (plain, more), (cpu_rows, most) = both.result(), alone.result(), cpus.result()
    thread = min((r["usd_per_thread_hour"] / sets.thread_speed(r["cpu"]) for r in cpu_rows if r["verified"] and not r.get("below_request")), default=None)
    by_count = {}
    for _, priced, _ in plain:
        for price, o, _ in priced:
            by_count.setdefault(int(_float(o.get("num_gpus")) or 0), []).append(price)

    def cards_alone(n):
        single = sorted(by_count.get(1, []))[:n]
        return min(by_count.get(n, []) + ([sum(single)] if len(single) == n else []), default=None)

    rows = []
    limits = sets.cpu_limits()
    for tier, priced, answered in tiers:
        machines, best = len({_vast_machine(o) for _, o, _ in priced}), {}
        for price, o, _ in priced:
            r = {**_vast_offer_row(venue, tier, o, answered, machines), "machine": o.get("machine_id"), "usd_per_hour": price, **_vast_machine_row(o)}
            available = limits.get(sets.cpu_shape(o), {}).get("cores", r["threads"])
            if min(r["threads"], available) < args.cores or r["ram_gb"] < args.mem or not r["cards"]:
                continue
            card = cards_alone(r["cards"])
            if tier == "on-demand" and card and thread:  # a bid's floor is not a price to set against these
                r["usd_cards_alone"] = round(card, 3)
                r["usd_apart"] = round(card + thread * args.cores * sets.thread_speed(r["cpu"]), 3)
            gain = r.get("usd_apart", 0) - price
            if r["cards"] not in best or gain > best[r["cards"]][0]:
                best[r["cards"]] = (gain, r)
        rows += [best[n][1] for n in sorted(best)]
    return rows, list(dict.fromkeys(errors + more + most)), thread


def nebius_prices(venue, token, limit):
    url = os.environ.get("COMPUTE_POOL_NEBIUS_SPOT_URL", NEBIUS_SPOT_URL)
    try:
        # The endpoint answers urllib's default User-Agent with 403 (seen live 2026-12-08)
        req = urllib.request.Request(url, headers={"User-Agent": "compute-pool/1", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        return [], [f"{venue['name']} spot-price: {exc}"]
    picked = []
    for item in data.get("items") or []:
        platform = ((item.get("computeInstance") or {}).get("platform") or "")
        if token not in platform.lower().split("-"):
            continue
        price = _rate((item.get("price") or {}).get("value"))
        if price is None:
            continue
        picked.append({
            "venue": venue["name"], "tier": "preemptible", "usd_per_gpu_hour": price,
            "gpu": platform, "where": item.get("region") or "", "offer": None, "reliability": None,
            "basis": f"spot price per GPU hour since {item.get('effectiveTime') or '?'}; disk extra; "
                     "set a max-price policy at or above it",
        })
    picked.sort(key=lambda r: r["usd_per_gpu_hour"])
    return picked[:limit], []


# Azure GPU sizes: armSkuName -> (GPU model token, GPUs, vCPUs, GPU memory per GPU in GB),
# from the Learn size pages (2026-12-08). Whole-GPU sizes only; the vCPUs are what the size
# takes from the region's Spot (or family) quota, so a quota below that cannot start it.
AZURE_SIZES = {
    "Standard_NC24ads_A100_v4": ("a100", 1, 24, 80),
    "Standard_NC48ads_A100_v4": ("a100", 2, 48, 80),
    "Standard_NC96ads_A100_v4": ("a100", 4, 96, 80),
    "Standard_ND96asr_v4": ("a100", 8, 96, 40),
    "Standard_ND96amsr_A100_v4": ("a100", 8, 96, 80),
    "Standard_NC40ads_H100_v5": ("h100", 1, 40, 94),
    "Standard_NC80adis_H100_v5": ("h100", 2, 80, 94),
    "Standard_ND96isr_H100_v5": ("h100", 8, 96, 80),
    "Standard_ND96isr_H200_v5": ("h200", 8, 96, 141),
    "Standard_ND96isr_MI300X_v5": ("mi300x", 8, 96, 192),
    "Standard_NV36ads_A10_v5": ("a10", 1, 36, 24),
    "Standard_NV72ads_A10_v5": ("a10", 2, 72, 24),
    "Standard_NC4as_T4_v3": ("t4", 1, 4, 16),
    "Standard_NC8as_T4_v3": ("t4", 1, 8, 16),
    "Standard_NC16as_T4_v3": ("t4", 1, 16, 16),
    "Standard_NC64as_T4_v3": ("t4", 4, 64, 16),
    "Standard_NC6s_v3": ("v100", 1, 6, 16),
    "Standard_NC12s_v3": ("v100", 2, 12, 16),
    "Standard_NC24s_v3": ("v100", 4, 24, 16),
}
AZURE_PRICES_URL = "https://prices.azure.com/api/retail/prices"
AZURE_PRICE_PAGES = 5
AZURE_COST_KEEP = 3600
AZURE_COST_STALE = 86400   # a start is not held against a reading older than this
AZURE_RESERVE = 0.05       # of a credit, kept from jobs: machines that ended may not be in the cost report for a day


# Sizes for CPU work: the series, its CPU and its memory per thread in GB. A 64-thread als_v6 started on
# 2026-12-24; als_v7 (EPYC 9005, same price) had no capacity that day. New subscriptions stop at 65 vCPUs a region.
AZURE_CPU_SERIES = {"als_v6": ("AMD EPYC 9004", 2), "as_v6": ("AMD EPYC 9004", 4)}
AZURE_CPU_THREADS = (2, 4, 8, 16, 32, 48, 64)


def azure_sizes_for(key, token):
    return sorted(s for s, (model, *_rest) in AZURE_SIZES.items() if model in (key, token))


def azure_prices_url(sizes, regions):
    """One filtered query per family: the Retail Prices API allows a handful of requests a
    minute (x-ms-ratelimit-remaining-retailprices-requests read 9 on 2026-12-08)."""
    clauses = ["serviceName eq 'Virtual Machines'", "priceType eq 'Consumption'",
               "(" + " or ".join(f"armSkuName eq '{s}'" for s in sizes) + ")"]
    if regions:
        clauses.append("(" + " or ".join(f"armRegionName eq '{r}'" for r in regions) + ")")
    return AZURE_PRICES_URL + "?" + urllib.parse.urlencode({"$filter": " and ".join(clauses)})


def azure_retail_items(venue, sizes, regions, url=None):
    """(price items of these sizes, or at this query, errors) from the public list."""
    url = url or os.environ.get("COMPUTE_POOL_AZURE_PRICES_URL") or azure_prices_url(sizes, regions)
    items = []
    for _ in range(AZURE_PRICE_PAGES):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "compute-pool/1", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            wait = exc.headers.get("x-ms-ratelimit-retailprices-retry-after") if exc.headers else None
            return [], [f"{venue['name']} retail prices: HTTP {exc.code}"
                        + (f", retry after {wait} s" if wait else "")]
        except (OSError, ValueError) as exc:
            return [], [f"{venue['name']} retail prices: {exc}"]
        items += data.get("Items") or []
        url = data.get("NextPageLink")
        if not url:
            return items, []
    narrow = "set the venue's \"regions\" to narrow the query"
    return [], [f"{venue['name']} retail prices: more than {AZURE_PRICE_PAGES} pages; {narrow}"]


def azure_job_rates(venue):
    """(dollars per second by meter, errors) for containers in the venue's job region, from the public list."""
    clauses = ["serviceName eq 'Azure Container Apps'", "priceType eq 'Consumption'",
               f"armRegionName eq '{venue['gpu_jobs']['region']}'"]
    url = AZURE_PRICES_URL + "?" + urllib.parse.urlencode({"$filter": " and ".join(clauses)})
    items, errors = azure_retail_items(venue, [], [], os.environ.get("COMPUTE_POOL_AZURE_JOB_PRICES_URL") or url)
    rates = {}
    for item in items:
        price = item.get("retailPrice")  # not _float: it rounds, and a GiB-second costs $0.000003
        if _reading(price) and price > 0 and str(item.get("unitOfMeasure") or "").endswith("Second"):
            rates[item.get("meterName")] = max(price, rates.get(item.get("meterName"), 0))
    return rates, errors


def azure_cards(venue):
    """The GPUs this venue runs jobs on: all that `run` knows, or those the host's file names."""
    jobs = venue.get("gpu_jobs")
    return sorted(jobs.get("cards", azure_jobs.GPUS)) if jobs else []


def azure_job_prices(venue, key, token):
    """One row for a GPU container of the size `run` asks for by default, when Azure has that GPU as a job."""
    gpu = next((g for g in azure_cards(venue) if g.lower() in (key, token)), None)
    if not gpu:
        return [], []
    rates, errors = azure_job_rates(venue)
    name, cores, mem = azure_jobs.plan(gpu)
    price = azure_jobs.hourly(rates, name, cores, mem)
    if price is None:
        return [], errors or [f"{venue['name']} container prices: no {gpu}, CPU or memory price under the names this reads"]
    return [{
        "venue": venue["name"], "tier": "job", "usd_per_gpu_hour": price, "gpu": f"{gpu} {azure_jobs.GPU_GB[gpu]}GB",
        "where": venue["gpu_jobs"]["region"], "offer": None, "reliability": None,
        "basis": f"with {cores} threads and {mem} GB, by the second; more of either costs more",
        "start": f"compute-pool run --venue {venue['name']} --accelerator {gpu} --key NAME --timeout 2h --output PATH -- COMMAND",
    }], errors


def azure_live_credit(venue):
    """Take what was used since a credit began, and what is already started can still use, off its amount, on the
    venue itself, so no reader sees a figure that stays put while the money goes: with the spending limit off, use
    past the credit is charged to the card. A credit entry says when it began with "since". Returns errors; on one,
    the last reading stands, or the typed figure when there is none."""
    entry = next((c for c in live_credit(venue) if c.get("since")), None)
    if not entry:
        return []
    today = datetime.fromtimestamp(now(), UTC).strftime("%Y-%m-%d")
    # The report refuses more than a few reads a minute, from every session together, and changes a few times a day
    kept = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "compute-pool" / f"{venue['name']}-used.json"
    try:
        last = json.loads(kept.read_text(encoding="utf-8"))
        last = last if last["since"] == entry["since"] and _reading(last["used"]) and _reading(last["at"]) else None
    except (OSError, ValueError, KeyError, TypeError):
        last = None

    def take(used, at, held):
        whole, rate = entry["usd"], held.get("machines_per_hour")
        unspent = round(max(0.0, whole - used), 2)
        entry.update(read_at=at, whole=whole, unspent=unspent, usd_per_hour=rate,
                     what=f"{entry.get('what', 'credit')}: ${whole:,.2f} less ${used:,.2f} used since {entry['since']}"
                          + (f" and ${held['usd']:,.2f} that {azure_jobs.in_words(held)} already started may still use" if held.get("usd") else ""),
                     usd=round(max(0.0, unspent - (held.get("usd") or 0)), 2), as_of=datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d"),
                     source=f"Azure's cost report, read {iso(at)}; it runs up to a day behind"
                            + (f". The machines use ${rate:,.2f} an hour: kept up, that is all of it in {span(unspent / rate * 3600)}, "
                               "and then the card is charged" if rate else ""))

    if last and 0 <= now() - last["at"] < AZURE_COST_KEEP:
        take(last["used"], last["at"], last.get("held") or {})
        return []
    body = {"type": "ActualCost", "timeframe": "Custom", "dataset": {"granularity": "None", "aggregation": {
                "total": {"name": "Cost", "function": "Sum"}}},
            "timePeriod": {"from": f"{entry['since']}T00:00:00Z", "to": f"{today}T23:59:59Z"}}
    with tempfile.TemporaryDirectory(prefix="compute-pool-azure-cost-") as d:
        path = Path(d) / "query.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        argv = tool_argv(venue) + ["--exec", sys.executable, str(Path(__file__).resolve()), "_azure-cost", str(path)]
        rc, out, err = run(argv)
    try:
        if rc != 0:
            raise ValueError(last_line(err) or f"exit {rc}")
        read = parse_json(out)
        used, held = read["used"], read["held"]
    except (ValueError, KeyError, TypeError) as exc:
        if last:
            take(last["used"], last["at"], last.get("held") or {})
            if 0 <= now() - last["at"] < AZURE_COST_STALE:  # good enough to start a job on, so it is no failed read
                return []
        return [f"{venue['name']} use of the credit: {exc}"]
    take(used, now(), held)
    with contextlib.suppress(OSError):  # without the copy the next read asks Azure again
        kept.parent.mkdir(parents=True, exist_ok=True)
        fresh = kept.with_name(f"{kept.name}.{os.getpid()}")
        fresh.write_text(json.dumps({"since": entry["since"], "used": used, "at": now(), "held": held}), encoding="utf-8")
        fresh.replace(kept)
    return []


def azure_cost(path, *, breakdown=False):
    """Runs inside `<tool> --exec`: the subscription's cost over the period in the query file, and what is
    already started there can still add to it."""
    rc, out, err = run(["az", "account", "show", "--query", "id", "-o", "tsv"], timeout=60)
    url = (f"https://management.azure.com/subscriptions/{out.strip()}/providers/Microsoft.CostManagement/query"
           "?api-version=2023-11-01")
    for turn in range(3 if rc == 0 else 0):  # the cost API answers 429 to a few calls in a minute
        rc, out, err = run(["az", "rest", "--method", "post", "--url", url, "--body", f"@{path}", "-o", "json"], timeout=60)
        if rc == 0:
            break
        time.sleep(5 * (turn + 1) if turn < 2 else 0)
    if rc != 0:
        print(last_line(err) or f"exit {rc}", file=sys.stderr)
        return 1
    props = parse_json(out)["properties"]
    try:
        cost.validate_azure_report(props)
    except (TypeError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    if breakdown:
        print(json.dumps(props))
        return 0
    index, currency = ([c["name"] for c in props["columns"]].index(n) for n in ("Cost", "Currency"))
    odd = {r[currency] for r in props["rows"]} - {"USD"}
    if odd:
        print(f"billed in {', '.join(sorted(odd))}, not USD", file=sys.stderr)
        return 1
    try:
        used = cost.amount(sum(cost.amount(r[index]) for r in props["rows"]))
    except (ValueError, TypeError, LookupError, OverflowError):
        print("invalid Azure cost report: expected finite costs", file=sys.stderr)
        return 1
    try:
        held = azure_jobs.committed()
    except (azure_jobs.JobError, OSError, ValueError, LookupError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        print(f"what runs there: {str(exc) or type(exc).__name__}", file=sys.stderr)
        return 1
    print(json.dumps({"used": round(used, 2), "held": held}))
    return 0


def azure_cpu_option(venue, threads, mem_gb):
    """The credit on file as CPU time for a job of this size: (option or None, errors). Not a rental
    row: past the credit a thread costs about seven times vast's (2026-12-24)."""
    left, as_of = credit_total(venue)
    fits = {}
    for series, (cpu, gb) in AZURE_CPU_SERIES.items():
        size = next((n for n in AZURE_CPU_THREADS if n >= threads and n * gb >= mem_gb), None)
        if size:
            fits[f"Standard_D{size}{series}"] = (cpu, size, size * gb)
    if not left or not fits:
        return None, []
    regions = venue.get("cpu_regions") or venue.get("regions") or []
    items, errors = azure_retail_items(venue, sorted(fits), regions)
    found = []
    for item in items:
        name, price = item.get("armSkuName"), _rate(item.get("retailPrice"))
        if (name not in fits or not price or "Windows" in (item.get("productName") or "")
                or (item.get("skuName") or "").endswith((" Spot", "Low Priority"))
                or (regions and item.get("armRegionName") not in regions)):
            continue
        found.append((price, list(fits).index(name), name, item.get("armRegionName") or ""))
    if not found:
        return None, errors
    price, _, name, region = min(found)
    cpu, size, ram = fits[name]
    return {"venue": venue["name"], "threads": size, "mem_gb": ram, "usd_per_hour": price, "credit_left_usd": left,
            "credit_as_of": as_of, "hours_left": round(left / price, 1), "run_as": f"{name} in {region}, {cpu}, {ram} GB",
            "size": name, "region": region}, errors


def azure_prices(venue, key, token, limit, *, whole_vm=False):
    sizes = azure_sizes_for(key, token)
    if not sizes:
        return [], []
    regions = venue.get("regions") or []
    items, errors = azure_retail_items(venue, sizes, regions)
    if errors:
        return [], errors
    best = {}
    for item in items:
        size, sku = item.get("armSkuName"), item.get("skuName") or ""
        if size not in sizes or "Windows" in (item.get("productName") or "") or sku.endswith("Low Priority"):
            continue
        if regions and item.get("armRegionName") not in regions:
            continue
        try:
            price = float(item.get("retailPrice"))  # unrounded: it is divided by the GPU count next
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or price <= 0:
            continue
        model, gpus, vcpus, mem = AZURE_SIZES[size]
        tier = "spot" if sku.endswith(" Spot") else "on-demand"
        row = {
            "venue": venue["name"], "tier": tier, "usd_per_gpu_hour": round(price / gpus, 4),
            "gpu": f"{size} ({gpus}x {model.upper()} {mem}GB, {vcpus} vCPU)", "where": item.get("armRegionName") or "",
            "offer": None, "reliability": None, "vcpus": vcpus, "usd_per_vm_hour": price,
            # the lowest --max-price Azure takes at today's price: it allows five decimals and
            # refuses a ceiling under the current price, so round up, never to nearest
            "max_price": (float(decimal.Decimal(str(price)).quantize(decimal.Decimal("0.00001"), decimal.ROUND_CEILING))
                          if tier == "spot" else None),
            "basis": ("list price per GPU hour, whole VM / GPUs; Linux; disk extra. "
                      + ("Spot: needs the size's vCPUs free in the region's Spot quota (az vm list-usage); "
                         "--max-price at or above the row's max_price (--json)" if tier == "spot" else
                         "on-demand: needs the size's vCPUs free in its family quota")),
        }
        k = (tier, size, row["where"])
        if k not in best or price < best[k]["usd_per_vm_hour"]:
            best[k] = row
    picked = []
    rate = "usd_per_vm_hour" if whole_vm else "usd_per_gpu_hour"
    for tier in ("spot", "on-demand"):
        # at one price per GPU, the size that takes fewer vCPUs of quota first
        rows = sorted((r for r in best.values() if r["tier"] == tier), key=lambda r: (r[rate], r["vcpus"]))
        picked += rows[:limit]
    return picked, []


def live_credit(venue):
    """The venue's credit entries in dollars that have not expired."""
    today = datetime.fromtimestamp(now(), UTC).strftime("%Y-%m-%d")
    return [c for c in venue.get("credit") or [] if _reading(c.get("usd")) and (c.get("expires") or today) >= today]


def credit_total(venue):
    """(dollars left, date of the oldest reading in it). A typed figure does not fall as we spend."""
    held = live_credit(venue)
    return round(sum(c["usd"] for c in held), 2), min((c["as_of"] for c in held if c.get("as_of")), default=None)


def credit_on_file(venue):
    """The venue's credit that can still pay for a GPU, as text: not expired, not $0, not marked "gpu": false."""
    today = datetime.fromtimestamp(now(), UTC).strftime("%Y-%m-%d")
    out = []
    for c in venue.get("credit", []) or []:
        if c.get("gpu") is False or (c.get("expires") or today) < today:
            continue
        if isinstance(c.get("usd"), (int, float)):
            if c["usd"] <= 0:
                continue
            out.append(f"${c['usd']:,.2f} {c.get('what', 'credit')}"
                       + (f", expires {c['expires']}" if c.get("expires") else "")
                       + (f" (as of {c['as_of']})" if c.get("as_of") else ""))
        elif c.get("amount"):
            out.append(f"{c['amount']} {c.get('what', 'credit')}")
    return out


def _vast_prices_dispatch(venue, key, names, token, args):
    return vast_prices(venue, names, args), []


def _nebius_prices_dispatch(venue, key, names, token, args):
    return nebius_prices(venue, token, args.limit), []


def _azure_max_cost(price, timeout):
    return math.ceil(price * (timeout + azure_jobs.START_GRACE) / 36) / 100


def _azure_prices_dispatch(venue, key, names, token, args):
    rows, errors = azure_job_prices(venue, key, token)
    if rows and args.duration:
        if not 60 <= args.duration <= azure_jobs.MAX_TIMEOUT:
            rows = []  # an Azure job cannot accept this timeout
        else:
            for row in rows:
                row["run_usd"] = _azure_max_cost(row["usd_per_gpu_hour"], args.duration)
                row["basis"] += f"; estimate includes up to {azure_jobs.START_GRACE // 60} minutes to start and save"
                row["start"] = row["start"].replace("--timeout 2h", f"--timeout {args.duration}")
    if not venue.get("cpu_only"):
        more, failed = azure_prices(venue, key, token, args.limit, whole_vm=bool(args.duration))
        rows, errors = rows + more, errors + failed
    return (rows, errors), []


def _colab_prices_dispatch(venue, key, names, token, args):
    opts = colab_runner.colab_prices_for(key, token)
    for row in opts:
        row["venue"] = venue["name"]
    return ([], []), opts


def _modal_prices_dispatch(venue, key, names, token, args):
    return modal_prices(venue, key, token, args.limit), []


PRICE_ADAPTERS = {
    "vast": _vast_prices_dispatch,
    "nebius": _nebius_prices_dispatch,
    "azure": _azure_prices_dispatch,
    "colab": _colab_prices_dispatch,
    "modal": _modal_prices_dispatch,
    "kaggle": kaggle.prices,
}


def _cpu_rank(row):
    price = row.get("run_usd", row["usd_per_thread_hour"])
    return row.get("below_request", False), price if price is not None else math.inf


def _run_text(row):
    if "run_usd" not in row:
        return ""
    if row["run_usd"] is None:
        return "  transfer rate unknown"
    kind = "floor" if row.get("tier") == "interruptible" else "estimate"
    return f"  run {kind} ${row['run_usd']:.3f}"


def _print_costs(payload):
    try:
        print(json.dumps(payload, indent=1, allow_nan=False))
    except ValueError as exc:
        raise UsageError(f"cannot report nonfinite provider data: {exc}") from None


def _estimate_inputs(args):
    if not args.duration:
        return {}
    return {"estimate": {"duration_seconds": args.duration, "vast_download_gb": args.download_gb,
                         "vast_bid_relative_yield": args.bid_yield or 1}}


def _covered(venue, row, args, *, gpu):
    """Prefer only credit usable through the run; don't promise stale Azure funds."""
    if row["run_usd"] is None or row.get("tier") == "interruptible":
        return False  # the actual bid must exceed this floor
    if venue["adapter"] == "modal" and (gpu or not args.mem):
        return False  # GPU-only or CPU without memory: required costs are missing
    seconds = args.duration
    job = row.get("tier") == "job" and venue["adapter"] == "azure"
    if job:
        seconds += azure_jobs.START_GRACE
    through = datetime.fromtimestamp(now() + seconds - 1, UTC).date().isoformat()
    left = 0
    for entry in live_credit(venue):
        if (gpu and entry.get("gpu") is False) or (entry.get("expires") or through) < through:
            continue
        if venue["adapter"] == "azure":
            if job and not entry.get("since"):
                continue
            if entry.get("since") and now() - entry.get("read_at", 0) > AZURE_COST_STALE:
                continue
        left += entry["usd"] - round((entry.get("whole") or 0) * AZURE_RESERVE, 2)
    return left > 0 and left >= row["run_usd"]


def _assumptions(args):
    if args.duration:
        print(f"Run estimate: {args.duration / 3600:g} h, one {args.download_gb:g} GB download on Vast, "
              f"bid work per billed hour {args.bid_yield or 1:g}× on-demand. Other venues: compute only. "
              "Excludes extra disk, re-downloads and uploads.")


def cmd_cpu_prices(args):
    _, venues = load_pool()
    rows, errors, sub_opts, free = [], [], [], []
    chosen = adapter_venues(venues, args.venue)
    if args.venue and not any(v["adapter"] in ("vast", "colab", "modal", "azure") for v in chosen):
        raise UsageError(f"no CPU prices for {args.venue}: --cores reads vast, colab, modal and azure")
    for v in chosen:
        if v["adapter"] == "vast":
            r, e = vast_cpu_prices(v, args)
            rows += r
            errors += e
        elif v["adapter"] == "colab":
            sub_opts += [{**o, "venue": v["name"]} for o in colab_runner.colab_shapes_with_cores(args.cores, args.mem)]
        elif v["adapter"] in ("modal", "azure"):
            errors += azure_live_credit(v) if v["adapter"] == "azure" else []
            option, e = (modal_cpu_option if v["adapter"] == "modal" else azure_cpu_option)(v, args.cores, args.mem)
            if option and args.duration:
                option["run_usd"] = _run_cost(option["usd_per_hour"], args.duration / 3600)
                option["credit_covers_estimate"] = _covered(v, option, args, gpu=False)
            free += [option] if option else []
            errors += e
    if args.duration:
        rows.sort(key=_cpu_rank)
    else:
        rows.sort(key=lambda r: r.get("below_request", False))
    if args.json:
        _print_costs({**_estimate_inputs(args), "cores": args.cores, "mem_gb": args.mem, "rows": rows,
                      "subscription_options": sub_opts, "free_credit_options": free, "errors": errors})
        return 1 if errors else 0
    own = own_machines(f"--cores {args.cores}" + (f" --mem {args.mem:g}G" if args.mem else ""))
    if own:
        print(own)
    for s in sub_opts[:2]:
        print(f"Paid for already: {s['venue']}, {s['cores']} threads, {s['ram_gb']} GB, {s['cu_per_hour_ref']} CU/h: "
              f"compute-pool run --venue {s['venue']} {s['run_flags']} ...")
    today = datetime.fromtimestamp(now(), UTC).strftime("%Y-%m-%d")
    for f in free:
        label = "Free while the credit lasts" if f.get("credit_covers_estimate", True) else "Full run not covered by known credit"
        print(f"{label}: {f['venue']}, {f['threads']} threads ({f['run_as']}) use "
              f"${f['usd_per_hour']:.2f} an hour of the ${f['credit_left_usd']:.2f} on file"
              + (f" (read {f['credit_as_of']}; use since then is not counted)" if f["credit_as_of"] and f["credit_as_of"] != today else "")
              + f", about {f['hours_left']:g} h" + _run_text(f))
        floor = min((r["usd_per_thread_hour"] / sets.thread_speed(r["cpu"]) for r in rows if r["tier"] == "on-demand" and r["verified"] and not r.get("below_request")), default=None)
        times = f["usd_per_hour"] / f["threads"] / floor if floor else 0
        if times >= 2:  # measured 2026-12-27: the same work took 7.3 times as many dollars on Azure as on vast
            print(f"  For the same work that is about {times:.0f} times the cheapest rental, but it is credit and a rental is cash: "
                  "use it first for work that can wait, unless something only this credit can pay for is planned."
                  + (f" A list: compute-pool each NAME FILE --venue {f['venue']} --cores N -- COMMAND" if f["venue"] == "azure" else ""))
    _assumptions(args)
    order = "for the stated duration" if args.duration else "per thread-hour"
    print(f"Rentals with {args.cores} threads or more, cheapest {order} first, read {iso(now())}:")
    if not rows and not errors:
        print("  no offers matched")
    for r in rows if args.duration else sorted(rows, key=_cpu_rank):
        rel = f"  rel {r['reliability']:.3f}" if r["reliability"] is not None else ""
        ghz = f" {r['ghz']:.1f} GHz" if r["ghz"] else ""
        cards = f", {r['cards']}x {r['gpu']}" if r["cards"] and r["gpu"] else ""
        print(f"  ${r['usd_per_thread_hour']:.4f}/thread-h  ${r['usd_per_hour']:6.3f}/h  {r['threads']:>3} threads  "
              f"{r['tier']:<13} {r['cpu']}{ghz}, {r['ram_gb']} GB{cards}  {r['where']}  offer {r['offer']}{rel}"
              + _down_cost(r) + _offer_ends(r, args) + _run_text(r) + ("" if r["verified"] else "  UNVERIFIED host")
              + (f"  last quota {r['observed_cores']:g} threads (used for thread price)" if "observed_cores" in r else "")
              + ("  BELOW REQUEST" if r.get("below_request") else ""))
    if rows:
        print("Threads differ by CPU: EPYC 9xxx and Xeon Scalable have AVX-512, EPYC 7xxx does not, and a Xeon Phi splits "
              "each slow 1.5 GHz core in four. Time a short piece of the job on ours, then size the rental from that.")
        print("Save each finished piece. Bid only if the job resumes and costs less per saved unit including restarts.")
        print("Offer ids churn within minutes: search again right before `create instance`.")
        print(f"If we rent cards as well, look for one machine that does both jobs: compute-pool prices --gpu CARD --cores {args.cores}")
    for e in errors:
        print(f"READ FAILED  {e}", file=sys.stderr)
    return 1 if errors else 0


def cmd_pair_prices(args):
    if args.duration:
        raise UsageError("--duration compares a card or a CPU machine, not both: leave it out with --gpu and --cores together")
    _, venues = load_pool()
    chosen = [v for v in adapter_venues(venues, args.venue) if v["adapter"] == "vast"]
    if not chosen:
        raise UsageError("--gpu and --cores together read vast only: price them one at a time elsewhere")
    key, names, _ = gpu_family(args.gpu)
    rows, errors, thread = vast_pair_prices(chosen[0], names, args)
    if args.json:
        _print_costs({"gpu": key, "vast_names": names, "cores": args.cores, "mem_gb": args.mem, "rows": rows,
                      "usd_per_thread_hour_alone": thread, "errors": errors})
        return 1 if errors else 0
    own = own_machines(f"--gpu cuda --gpu-mem SIZE --cores {args.cores}")
    if own:
        print(own)
    print(f"Machines with {args.gpu} and {args.cores} threads or more, the best for each number of cards, read {iso(now())}:")
    if not rows and not errors:
        print("  no offers matched")
    for r in rows:
        rel = f"  rel {r['reliability']:.3f}" if r["reliability"] is not None else ""
        gain = r["usd_apart"] - r["usd_per_hour"] if r.get("usd_apart") else None
        apart = "" if gain is None else f"  ${abs(gain):.2f}/h {'less' if gain >= 0 else 'more'} than apart"
        print(f"  ${r['usd_per_hour']:6.3f}/h  {r['cards']:>2}x {r['gpu']}  {r['threads']:>3} threads  {r['tier']:<13} {r['cpu']}, {r['ram_gb']} GB"
              f"  {r['where']}  offer {r['offer']}{rel}{_down_cost(r)}{_offer_ends(r, args)}{apart}")
    if any(r.get("usd_apart") for r in rows):
        print(f"Apart: the cheapest rental of as many cards, or of single ones, and {args.cores} equally fast threads at the cheapest "
              "CPU machine's rate. One machine pays only while both jobs run: leave the GPU job the threads it needs, and refill or end the machine when either job stops.")
    print(f"Credit that covers a card alone: compute-pool prices --gpu {shlex.quote(args.gpu)}")
    for e in errors:
        print(f"READ FAILED  {e}", file=sys.stderr)
    return 1 if errors else 0


def _down_cost(row):
    """Vast hosts bill downloads apart from the hourly price, $0 to $0.05 per GB: 58 GB of weights
    cost $2.26 of a $4.91 rental (2026-12-15)."""
    down = row.get("usd_per_gb_down")
    return f"  download ${down:.3f}/GB" if down is not None and down >= 0.005 else ""


def listing_ends_first(ends, expires, running=True, in_set=False):
    """How a vast rental ends before its label does, or "". Vast stops it when the host's listing runs out, full price
    or not: a machine that four others copied from stopped mid-work, seven hours before its label (2026-12-27).
    A set's label is a lease of a few hours that its keeper renews, so there the last day counts."""
    left = None if ends is None else ends - now()
    if left is None or ends >= (now() + 86400 if expires is None or in_set else expires):
        return ""
    if left <= 0:
        return f"its host's listing ended {span(left)} ago, so it may not start again"
    if not running:
        how = ("start it with `compute-pool up NAME`, and a higher `--count` if the set is already full," if in_set  # by hand, the set stops it again
               else "start it")
        return f"its host's listing ends in {span(left)}: {how} before then for anything you still need from it"
    return (f"STOPS in {span(left)}, when its host's listing ends: "
            + ("copy off what you put on it yourself before then; its set moves only listed work" if in_set else "copy its results off before then"))


def _offer_ends(row, args):
    """Marks an offer that ends within a day, or before a run of --duration would be over on it."""
    ends, seconds = row.get("listing_ends"), args.duration or 0
    if row["tier"] == "interruptible":
        seconds /= getattr(args, "bid_yield", None) or 1
    return f"  LISTING ENDS in {span(max(0, ends - now()))}" if ends is not None and ends < now() + max(86400, seconds) else ""


def cmd_prices(args):
    if (args.download_gb or args.bid_yield is not None) and not args.duration:
        raise UsageError("--download-gb and --bid-yield need --duration, e.g. --duration 2h")
    if args.bid_yield is not None and (args.cores or not 0.000001 <= args.bid_yield <= 1000):
        raise UsageError("--bid-yield needs --gpu and a work ratio between 0.000001 and 1000, e.g. 0.6")
    if args.duration and args.duration > 10 * 366 * 86400 * min(1, args.bid_yield or 1):
        raise UsageError("estimated duration exceeds ten years; check --duration and --bid-yield")
    if args.cores:
        return (cmd_cpu_prices if args.gpu is None else cmd_pair_prices)(args)
    if args.mem:
        raise UsageError("--mem goes with --cores; a GPU offer is picked by --gpu alone")
    _, venues = load_pool()
    key, names, token = gpu_family(args.gpu)
    rows, errors, sub_opts = [], [], []
    def no_gpu(v):
        return v.get("cpu_only") and not {key, token} & {g.lower() for g in azure_cards(v)}

    for v in adapter_venues(venues):  # every venue's credit is printed, whichever has the GPU
        failed = azure_live_credit(v) if v["adapter"] == "azure" else []
        if args.venue in (None, v["name"]):
            errors += failed
        elif failed:  # not what was asked for, so it does not fail the answer
            print(f"compute-pool: READ FAILED  {'; '.join(failed)}", file=sys.stderr)
    with ThreadPoolExecutor(1) as beside:
        cards = [beside.submit(vast_cards, v) for v in adapter_venues(venues, args.venue) if v["adapter"] == "vast"]
        for v in adapter_venues(venues, args.venue):
            if no_gpu(v):
                continue
            fn = _dispatch(PRICE_ADAPTERS, v["adapter"], "prices")
            (r, e), s_opts = fn(v, key, names, token, args)
            rows += r
            errors += e
            sub_opts += s_opts
        better = better_buys([r for r in rows if r["tier"] == "on-demand"], [o for c in cards for o in c.result()])
    wired = {v["name"] for v in adapter_venues(venues) if not no_gpu(v)}
    idle = [{"venue": v["name"], "state": v.get("state", "wired"), "credit": credit_on_file(v),
             "missing": v.get("missing") or [], "gpu_jobs": azure_cards(v)}
            for v in venues if v["name"] not in wired and (credit_on_file(v) or v.get("cpu_only"))
            and v.get("state", "wired") in ("granted", "wired")]
    by_name = {v["name"]: v for v in venues if v["name"] in wired}
    credit = {name: credit_on_file(v) for name, v in by_name.items()}
    for r in rows:
        venue = by_name[r["venue"]]
        held = [c for c in live_credit(venue) if c.get("gpu") is not False and c["usd"] > 0]
        # `run` keeps a share of an Azure credit back, so the hours are of what it will spend
        usd = max(0.0, sum(c["usd"] - (c.get("whole") or 0) * AZURE_RESERVE for c in held))
        rate = r.get("usd_per_vm_hour", r["usd_per_gpu_hour"]) if args.duration else r["usd_per_gpu_hour"]
        r["credit_hours"] = round(usd / rate, 1) if held and rate else None
        if args.duration:
            if "run_usd" not in r:
                r["run_usd"] = _run_cost(rate, args.duration / 3600)
            r["credit_covers_estimate"] = _covered(venue, r, args, gpu=True)
    # Put covered offers first where consumers actually choose: the sorted rows.
    if args.duration:
        rows.sort(key=lambda r: (not r["credit_covers_estimate"], r["run_usd"] is None, r["run_usd"]))
    else:
        rows.sort(key=lambda r: (r["credit_hours"] is None or r["credit_hours"] < 1, r["usd_per_gpu_hour"]))
    no_vast = [v for v in adapter_venues(venues, args.venue) if v["adapter"] == "vast" and not errors
               and not any(r["venue"] == v["name"] for r in rows)]
    like = {v["name"]: vast_names_like(v, key) for v in no_vast}
    floors = {}
    for r in rows:
        k = (r["venue"], r["tier"])
        floors[k] = min(floors.get(k, r["usd_per_gpu_hour"]), r["usd_per_gpu_hour"])
    comparisons = {}
    for v in adapter_venues(venues, args.venue):
        if v["adapter"] == "vast":
            comparison = cost.bid_comparison([r for r in rows if r["venue"] == v["name"]],
                                             args.duration / 3600 if args.duration else 1, args.download_gb, args.bid_yield or 1)
            if comparison:
                comparisons[v["name"]] = comparison
    od, bid = floors.get(("vast", "on-demand")), floors.get(("vast", "interruptible"))
    under = round((1 - bid / od) * 100) if od and bid is not None and bid < od else None
    weekly = [o for o in sub_opts if o.get("billing_surface") == "weekly_hours"]
    sub_opts = [o for o in sub_opts if o.get("billing_surface") != "weekly_hours"]
    if args.json:
        payload = {"gpu": key, "vast_names": names, "rows": rows, "credit_on_file": credit,
                   "credit_not_wired": idle, "vast_interruptible_pct_under_on_demand": under,
                   "errors": errors}
        payload.update(_estimate_inputs(args), bid_comparisons=comparisons)
        if better:
            payload["less_for_the_work"] = better
        if like:
            payload["vast_names_like_it"] = like
        if weekly:
            payload["weekly_options"] = weekly
        if sub_opts:
            payload["subscription_options"] = sub_opts
        _print_costs(payload)
        return 1 if errors else 0
    own = own_machines("--gpu cuda --gpu-mem SIZE")
    if own:
        print(own)
    _assumptions(args)
    def show(r, more=""):
        rel = f"  rel {r['reliability']:.3f}" if r["reliability"] is not None else ""
        offer = f"  offer {r['offer']}" if r["offer"] else ""
        print(f"  ${r['usd_per_gpu_hour']:7.3f}/h  {r['venue']:<8} {r['tier']:<13} {r['gpu']}  {r['where']}{offer}{rel}{_down_cost(r)}{_offer_ends(r, args)}{_run_text(r)}{more}")

    for offer in weekly:
        if offer["reason"]:
            print(f"{offer['venue']}: {offer['reason']}")
        else:
            hours = offer["hours"]
            print(f"{offer['venue']}: {offer['devices']} × {offer['shape']}, {hours['remaining']:g} free hours left; "
                  f"resets {hours['refresh']}. Private offline script, 512 KiB input; quota does not guarantee a slot.")
            print(f"  start it with compute-pool run --venue {offer['venue']} {offer['run_flags']} --timeout {args.duration or 600} -- COMMAND")
    # 2026-12-15 and -16: this credit was printed under the prices, and two H200 jobs it covered went on the card
    paid = [r for r in rows if credit.get(r["venue"]) and r.get('credit_covers_estimate', True)]
    tools = {v["name"]: v.get("tool") for v in venues}
    for name in dict.fromkeys(r["venue"] for r in paid):
        print(f"Spend credit before cash: {name} holds " + "; ".join(credit[name]))
        for r in [r for r in paid if r["venue"] == name]:
            show(r, "  CREDIT ON FILE" + (f", {r['credit_hours']:,.0f} h of it" if (r["credit_hours"] or 0) >= 1 else
                                          ", under an hour of it" if r["credit_hours"] is not None else ""))
        start = next((r["start"] for r in paid if r["venue"] == name and r.get("start")), None)
        print(f"  start it with {start or tools[name] + ' (skill data-source-clis)'}")
    for i in [i for i in idle if i["gpu_jobs"]]:
        cards = " or ".join(f"{g} ({azure_jobs.GPU_GB[g]} GB)" for g in i["gpu_jobs"])
        print(f"No {args.gpu} at {i['venue']}, but if {'an' if cards[0] == 'A' else 'a'} {cards} would do" + (f", its credit pays: {'; '.join(i['credit'])}" if i["credit"] else "")
              + f". See `compute-pool prices --gpu {i['gpu_jobs'][0]}`")
    if sub_opts:
        print("Paid for by subscription, in compute units (`compute-pool status` shows how many are left):")
        for o in sub_opts:
            cc = f", cc {o['compute_cap']}" if o.get("compute_cap") else ""
            print(f"  ~{o['cu_per_hour_ref']:5.2f} CU/h  {o['venue']:<8} {o['shape']:<10} "
                  f"{o['vram_gb']}GB VRAM, {o['ram_gb']}GB RAM{cc}  (no Docker; no deepfake/proxy serving)")
        print(f"  start it with compute-pool run --venue {sub_opts[0]['venue']} {sub_opts[0]['run_flags']} --key NAME --timeout 2h "
              "--output FILE -- COMMAND")
    heading = "run estimates without full credit (Azure VMs priced whole)" if args.duration else "one GPU, in cash"
    print(f"{args.gpu}, {heading}, cheapest per venue and tier, read {iso(now())}:")
    cash = [r for r in rows if r not in paid]
    if not cash and not errors:
        print("  no cash offers matched" if weekly else "  no offers matched")
    for r in cash:
        if r["tier"] == "job" and args.duration:
            show(r, "  insufficient or unverified credit; check status before starting")
            continue
        show(r)
        if r.get("start"):
            print(f"  start it with {r['start']}")
    if better:
        b = better[0]
        print(f"The same work for less than on the {b['than']}{' (%d GB)' % b['than_gb'] if b['than_gb'] else ''} at ${b['than_usd']:.3f}, give or take a quarter. "
              "Take one your job fits, and time a piece on it first:")
    for b in better:
        print(f"  ${b['usd_per_gpu_hour']:7.3f}/h  vast     on-demand     {b['gpu']} ({b['gpu_gb']} GB)  {b['where']}  offer {b['offer']}  about {b['less_pct']}% less for the work")
    if better:
        print(f"  for a list of jobs, `compute-pool each NAME units.txt --gpu-mem {better[-1]['gpu_gb'] - 1}` picks among all cards by that measure")
    for name, near in like.items():
        print(f"  {name} has no {args.gpu} to rent now"
              + (f". Cards it lists with a name like that: {', '.join(near)} (put one in --gpu)" if near else ""))
    seen = set()
    for r in rows:
        if (r["venue"], r["tier"]) not in seen:
            seen.add((r["venue"], r["tier"]))
            print(f"  ({r['venue']} {r['tier']}: {r['basis']})")
    for name, entries in sorted(credit.items()):
        if entries and not any(r["venue"] == name for r in paid):
            print(f"credit on file at {name}: " + "; ".join(entries))
    for i in [i for i in idle if not i["gpu_jobs"]]:
        print((f"credit not spendable on GPUs yet at {i['venue']} [{i['state']}]: " + "; ".join(i["credit"])
               if i["credit"] else f"no GPUs yet at {i['venue']} [{i['state']}]")
              + (f" -- missing: {'; '.join(i['missing'])}" if i["missing"] else ""))
    if under is not None and not args.duration:
        print(f"vast interruptible floor is {under}% under on-demand. Bid when the job saves progress AND costs less per saved unit.")
    for name, c in comparisons.items():
        need = c["min_relative_yield_at_floor"]
        if need is None:
            print(f"{name}: the bid's download alone costs at least the on-demand run.")
        else:
            print(f"{name} bid {c['bid_offer']} vs on-demand {c['on_demand_offer']}: even at the floor, save more than "
                  f"{need:.1%} as much work per billed hour. At {args.bid_yield or 1:g}× yield, actual rate must beat "
                  f"${c['break_even_usd_per_hour']:.4f}/h. Include retries; outbid disks keep billing.")
    if not args.duration and rows:
        print("For a run estimate, add --duration 2h and, for a Vast download, --download-gb 50.")
    print("Offer ids churn within minutes: search again right before `create instance`.")
    for e in errors:
        print(f"READ FAILED  {e}", file=sys.stderr)
    return 1 if errors else 0



def _positive_int(text):
    if not text.isdigit() or int(text) == 0:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number above 0")
    return int(text)


def _download_gb(text):
    rate = _rate(text)
    if rate is None:
        raise argparse.ArgumentTypeError(f"{text!r} is not a nonnegative number of GB")
    return rate


def _positive_float(text):
    value = _float(text.lower().removesuffix("gb").removesuffix("g"))
    if value is None or not 0 < value < math.inf:
        raise argparse.ArgumentTypeError(f"{text!r} is not a size in GB")
    return value


def _float(v):
    try:
        return round(float(v), 4) if v is not None else None
    except (TypeError, ValueError):
        return None


def _int(v):
    try:
        return int(float(v)) if v is not None else None
    except (TypeError, ValueError):
        return None


def _iso_to_ts(text):
    if not text:
        return None
    s = str(text).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # before Python 3.11, fromisoformat takes no "Z" and at most six fraction digits
    s = re.sub(r"(\.\d{6})\d+", r"\1", s)
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def lock_path():
    explicit = os.environ.get("COMPUTE_POOL_LOCK")
    if explicit:
        return Path(explicit)
    return Path(os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()) / f"compute-pool-{os.getuid()}.lock"


@contextlib.contextmanager
def label_lock():
    """Held by `label` and around each re-check and delete in `sweep --apply`, so a
    relabel through this tool cannot land between the check and the delete."""
    path = lock_path()
    with open(path, "a", encoding="utf-8") as fh:
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise UsageError(f"another compute-pool label or sweep still holds {path}; try again")
                time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def adapter_venues(venues, only=None, listing=False):
    """The wired venues; `listing` adds those `ls` can only read, whatever step their rentals still miss."""
    picked = [v for v in venues if (v.get("adapter") and v.get("state", "wired") == "wired")
              or (listing and v.get("list_adapter") and v.get("state") != "off")]
    if only:
        names = {v["name"] for v in picked}
        if only not in names:
            raise UsageError(f"{only!r} is not a wired venue with a listing adapter; wired: {', '.join(sorted(names)) or 'none'}")
        picked = [v for v in picked if v["name"] == only]
    return picked


def _vast_resources_dispatch(venue):
    return vast_resources(venue), []


RESOURCE_ADAPTERS = {
    "vast": _vast_resources_dispatch,
    "nebius": nebius_resources,
    "azure": azure_resources,
    "colab": colab_resources,
    "modal": modal_resources,
    "kaggle": lambda v: ([], []),  # no billable lease; runs live under jobs, never sweep
    "aws": aws_resources,
}

BALANCE_ADAPTERS = {
    "vast": vast_balance_credits,
    "colab": colab_balance_credits,
    "modal": modal_balance_credits,
    "kaggle": kaggle.credits,
}


def stop_venues(venues, only=None):
    """The venues that are only read, but for the machines `sweep` may stop there."""
    return [v for v in venues if v.get("stop_expired") and v.get("state") != "off" and only in (None, v["name"])]


def gather(venues, only=None, listing=False):
    """Every resource on the wired venues, plus per-venue read errors."""
    rows, errors = [], []
    for v in adapter_venues(venues, only, listing):
        fn = _dispatch(RESOURCE_ADAPTERS, v["adapter"] or v["list_adapter"], "ls/sweep")
        try:
            found, errs = fn(v)
            rows += found
            errors += [f"{v['name']}: {e}" for e in errs]
        except RuntimeError as exc:
            errors.append(f"{v['name']}: {exc}")
    t = now()
    for r in rows:
        r["flag"] = ("UNLABELLED" if r["owner"] is None or r["expires"] is None
                     else "EXPIRED" if r["expires"] <= t else "")
    return rows, errors



def own_machines(need):
    """The line that comes before any price, on a host that has `fleet`; else nothing."""
    return f"Our own machines cost nothing: `fleet {need}` says which can take the job now." if shutil.which("fleet") else ""


def cmd_status(args):
    path, venues = load_pool()
    t = now()
    rc = 0
    out = []
    for v in venues:
        row = {k: v.get(k) for k in ("name", "state", "adapter", "tool", "rents", "allowed", "missing", "notes")}
        row["state"] = v.get("state", "wired")
        row["tool_found"] = None
        if v.get("tool"):
            row["tool_found"] = bool(shutil.which(tool_argv(v)[0]))
        credits = []
        if v.get("adapter") == "azure" and row["state"] == "wired" and not args.offline:
            failed = azure_live_credit(v)
            credits += [{"what": "use of the credit", "error": e} for e in failed]
            rc = 1 if failed else rc
        for c in v.get("credit", []) or []:
            c = dict(c)
            if c.get("expires"):
                left = (datetime.strptime(c["expires"], "%Y-%m-%d").replace(tzinfo=UTC).timestamp() - t) / 86400
                c["days_left"] = int(left // 1)
            credits.append(c)
        bal_fn = BALANCE_ADAPTERS.get(v.get("adapter"))
        if bal_fn and row["state"] == "wired" and not args.offline:
            live_credits, failed = bal_fn(v, t)
            if failed:
                rc = 1
            credits = live_credits + credits
        row["credit"] = credits
        out.append(row)
    if args.json:
        print(json.dumps({"file": str(path), "venues": out}, indent=1))
        return rc
    if not venues:
        print(f"No venues configured: {path} is missing or empty (shape: config/compute-pool.example.json).")
        return 0
    # Here because this is the step sessions take: from 2026-12-08 to 12-23 they ran `status` 11 times
    # and `prices` twice, and 7 of the 8 that searched vast saw only its on-demand price
    print(" ".join(filter(None, [
        "Before a rental:", own_machines("--cores N --mem SIZE"),
        "`compute-pool prices --gpu H100` (or `--cores 64`) sets vast on-demand and bids beside every other wired venue."])))
    order = {s: i for i, s in enumerate(STATES)}
    for row in sorted(out, key=lambda r: (order.get(r["state"], 9), r["name"])):
        tool = row["tool"] or "-"
        if row["tool_found"] is False:
            tool += " (NOT FOUND)"
        print(f"{row['name']}  [{row['state']}]  tool: {tool}")
        if row.get("rents"):
            print(f"  rents:   {row['rents']}")
        for c in row["credit"]:
            if c.get("error"):
                print(f"  credit:  {c['what']}: read failed: {c['error']}")
                continue
            amount = f"${c['usd']:,.2f}" if isinstance(c.get("usd"), (int, float)) else (c.get("amount") or "amount unknown")
            exp = ""
            if c.get("expires"):
                dl = c.get("days_left")
                exp = f", expires {c['expires']}" + (" (EXPIRED)" if dl is not None and dl < 0
                                                     else f" ({dl}d left{', USE SOON' if dl is not None and dl <= SOON_DAYS else ''})")
            src = f"; {c['source']}" if c.get("source") else ""
            asof = f"; as of {c['as_of']}" if c.get("as_of") else ""
            print(f"  credit:  {c.get('what', 'credit')}: {amount}{exp}{asof}{src}")
        if row.get("allowed"):
            print(f"  allowed: {row['allowed']}")
        for step in row.get("missing") or []:
            print(f"  missing: {step}")
        if row.get("notes"):
            print(f"  notes:   {row['notes']}")
    return rc


def posted_charges(venue, dates):
    if venue["adapter"] == "vast":
        def fetch(day, token):
            more = ["--next-token", token] if token else []
            return _vast_inventory(venue, "invoices-v1", "--charges", "--start-date", day, "--end-date", day,
                                   "--limit", "100", *more)
        return cost.rollup(cost.vast_charges(fetch, dates, parse_vast_label))
    if venue.get("list_adapter") == "aws":  # the whole account, every region; AWS asks one cent for the answer
        day_after = (datetime.strptime(dates[-1], "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        return cost.rollup(cost.aws_charges(aws_read(
            venue, "us-east-1", "ce", "get-cost-and-usage", "--time-period", f"Start={dates[0]},End={day_after}", "--granularity", "MONTHLY",
            "--metrics", "UnblendedCost", "--group-by", "Type=DIMENSION,Key=SERVICE",
            "--filter", json.dumps({"Not": {"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Credit", "Refund"]}}}))))
    body = {"type": "ActualCost", "timeframe": "Custom",
            "timePeriod": {"from": dates[0] + "T00:00:00Z", "to": dates[-1] + "T23:59:59Z"},
            "dataset": {"granularity": "None", "aggregation": {"total": {"name": "Cost", "function": "Sum"}},
                        "grouping": [{"type": "Dimension", "name": field} for field in ("ResourceGroup", "ServiceName")]}}
    with tempfile.TemporaryDirectory(prefix="compute-pool-cost-") as temp:
        path = Path(temp) / "query.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        rc, out, err = run(tool_argv(venue) + ["--exec", sys.executable, str(Path(__file__).resolve()),
                                              "_azure-breakdown", str(path)])
    if rc:
        raise RuntimeError(last_line(err) or f'exit {rc}')
    return cost.rollup(cost.azure_charges(parse_json(out)))


def cmd_pull(args):
    _, venues = load_pool()
    sources = [v for v in adapter_venues(venues) if v['adapter'] == 'vast' and v['name'] == 'vast']
    if len(sources) != 1:
        raise UsageError('pull needs a wired Vast venue named vast for billing')
    def relay(instance):
        row = vast_show(sources[0], instance)
        return vast_relay(row) if row and str(row.get('id')) == instance else None

    try:
        result = pull.receive(args, vast_ssh(sources[0]), sets, outcomes, iso(now()), relay)
    except (ValueError, OverflowError, RuntimeError) as exc:
        raise UsageError(f'pull: {exc}') from None
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'compute-pool pull: {exc}', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result))
    else:
        print(f"{result['instance']}: {result['files']} files and origin.json in {result['folder']}")
        if args.check:
            print('Checked. See `compute-pool ls --venue vast --days 7` for posted costs.' if result['recorded'] else
                  'Not combined with previous results. Use `compute-pool outcome` for a complete local snapshot.')
    return 0


def cmd_outcome(args):
    try:
        result = outcomes.record(sets, args, iso(now())[:10])
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        raise UsageError(f'outcome: {exc}') from None
    if args.json:
        print(json.dumps(result))
    else:
        print(f"Saved {result['cases']} cases for {args.instance}; `compute-pool ls --venue vast --days 7` prices the latest posting.")
    return 0


def recent_usage(chosen, dates, errors):
    usage = {"from": dates[0], "through": dates[-1], "venues": {}, "unsupported": [], "recorded_use": recorded_use(dates)}
    for v in chosen:
        name = v["name"]
        if (v["adapter"] or v.get("list_adapter")) not in ("vast", "azure", "aws"):
            usage["unsupported"].append(name)
            continue
        try:
            owners = posted_charges(v, dates)
            usage["venues"][name] = {"usd": round(sum(r["usd"] for r in owners), 6), "owners": owners, "provisional": True}
            if name == 'vast' and v['adapter'] == 'vast':
                try:
                    outcomes.join(sets, owners, dates[0])
                except (OSError, ValueError, TypeError, LookupError, ArithmeticError, RecursionError) as exc:
                    errors.append(f'{name} outcomes unavailable: {exc}')
        except (OSError, RuntimeError, ValueError, LookupError, TypeError, AttributeError, OverflowError) as exc:
            errors.append(f'{name} usage unavailable: {exc}')
    return usage


def show_usage(usage):
    print(f"Posted usage {usage['from']} to {usage['through']} UTC (partial; before credits, not payments; Vast can revise closed rentals, Azure and AWS can lag a day):")
    for name, details in usage["venues"].items():
        print(f"  {name} ${details['usd']:,.2f}")
        for row in details["owners"]:
            parts = ', '.join(f'{service} ${usd:,.2f}' for service, usd in sorted(row['services'].items(), key=lambda i: -i[1]))
            print(f"    ${row['usd']:,.2f}  {row['owner'] or 'unattributed'}  ({parts})")
            for instance, result in row.get('outcomes', {}).items():
                print('      ' + outcomes.describe(instance, result))
    if usage["unsupported"]:
        print("  No usage adapter: " + ", ".join(usage["unsupported"]))
    if usage["recorded_use"]:
        print("What the money for vast machines did, by the clean-up's looks at them:")
        for o in usage["recorded_use"]:
            print(f"  {o['owner'] or 'unattributed'}: {o['worked_share']:.0%} went to work ({o['looks']} looks, idle at {o['idle_looks']})")


def cmd_ls(args):
    _, venues = load_pool()
    chosen = adapter_venues(venues, args.venue, listing=True)
    vast_names = {v["name"] for v in chosen if v["adapter"] == "vast"}
    t = now()
    rows, errors = gather(venues, args.venue, listing=True)
    count_threads(rows, chosen, learn=True)
    groups = cost.exposure(rows, vast_names, t)
    scale = cost.scale_checks(rows, vast_names)
    payload = {"resources": rows, "errors": errors, "exposure": groups, "scale_checks": scale, "as_of": t}
    if args.days:
        payload["usage"] = recent_usage(chosen, cost.window(t, args.days), errors)
    refills = []
    for v in (v for v in chosen if v["adapter"] == "vast"):
        if any(e.startswith(f"{v['name']}: ") for e in errors):
            continue  # what its rentals cost is not known
        rate = sum(r["usd_per_hour"] or 0 for r in rows if r["venue"] == v["name"] and r["switched_on"])
        credit, carries, err = vast_account(v)
        payload.setdefault("prepaid", {})[v["name"]] = {"credit": credit, "refills_carry_usd_per_hour": carries, "rentals_usd_per_hour": round(rate, 4), "error": err}
        refills.append(f"{v['name']} credit not read ({err}), so nothing here says whether its refills keep up." if err
                       else refill_line(v["name"], credit, carries, rate))
    if args.json:
        _print_costs(payload)
        return 1 if errors else 0
    if not rows and not errors:
        print("Nothing billable on " + ", ".join(v["name"] for v in chosen) + ".")
    burn = sum(g["usd_per_hour"] for g in groups)
    idle_burn = 0.0
    idle = 0
    blind = []
    for r in sorted(rows, key=lambda r: (r["flag"] != "EXPIRED", r["flag"] != "UNLABELLED", r["venue"], r["id"])):
        if r["idle_now"]:
            idle += 1
            idle_burn += r["usd_per_hour"] or 0.0
        rate = f"${r['usd_per_hour']:.3f}/h" if r["usd_per_hour"] is not None else "rate n/a"
        if r["venue"] in vast_names and r["state"] != "running":
            rate = "compute not counted; disk may bill"
        age = f"up {span(t - r['started'])}" if r["started"] else ""
        if r["expires"] is not None:
            when = (f"expired {span(t - r['expires'])} ago" if r["expires"] <= t
                    else f"expires in {span(r['expires'] - t)}")
        else:
            when = "no expiry label"
        owner = r["owner"] or "no owner label"
        session = f", session {r['session']}" if r["session"] else ""
        if r.get("set"):
            session = f", set {r['set'].split('.')[0]}{session}"
        flag = f"{r['flag']}  " if r["flag"] else ""
        busy = {True: "  IDLE NOW", False: "  busy"}.get(r["idle_now"], "")
        if r["idle_now"] and r.get("load_from") == "vast":
            busy += " by vast's reading; the machine did not say"
        if r.get("load_from") == "machine" and r["gpu_util"] is None:
            busy = f"  {r['threads_in_use']:.0f} of {r['cpu_cores_effective'] or 0:g} threads in use, GPU not readable"
        if r["venue"] == "azure" and r["state"] == "Deleting":
            busy = " already, nothing to do"
        if r["underused"]:
            busy = f"  {r['threads_in_use']:.0f} of {r['cpu_cores_effective']:g} threads in use, GPU 0%"
            if r["load_from"] == "vast":
                busy += " by vast's reading; the machine did not say"
        if r["crowded"]:
            busy = f"  {r['threads_in_use']:.0f} of {r['cpu_cores_effective']:g} threads in use, more are waiting"
        if r.get("load_unreported") and r["threads_in_use"] is None:
            busy = "  load not reported"
            blind.append(r["id"])
        if r.get("quota_cores") and r["quota_cores"] < (r.get("cpu_cores_effective") or 0):
            busy += f"  CPU quota {r['quota_cores']:g} of {r['cpu_cores_effective']:g} threads"
        if r.get("ends_late"):
            when += ", so nothing stops it before then if it is forgotten"
        print(f"{flag}{r['venue']} {r['kind']} {r['id']}  {r['where']}  {r['what']}  {r['state']}{busy}  {rate}  {age}  "
              f"owner {owner}{session}, {when}" + (f"  {early}" if (early := listing_ends_first(r.get("listing_ends"), r["expires"], r.get("switched_on"), bool(r.get("set")))) else ""))
    if burn:
        print(f"Known burn: ${burn:.2f}/h in machine rates before credits. To expiry assumes no renewals or early stops;")
        print("  excludes unpriced rows, separate storage, network, model calls and time past expiry.")
    for line in refills:
        print(line)
    for g in groups:
        if g["priced"]:
            missing = g["without_future_expiry"]
            print(f"  {g['venue']} {g['owner'] or 'unattributed'}: {g['priced']} priced row(s), ${g['usd_per_hour']:.2f}/h, "
                  f"${g['usd_to_expiry']:.2f} to expiry" + (f" ({missing} without future expiry excluded)" if missing else ''))
    for c in scale:
        print(f"  {c['venue']} {c['owner']} ({c['shape']}, {c['threads']:g} threads, session {c['session']}): "
              f"{c['workers']} vs cheapest {c['baseline_workers']} costs "
              f"+${c['extra_usd_per_hour']:.2f}/h. For the same work, need {c['break_even_speedup']:.2f}× "
              "the saved output per hour to match machine cost per unit.")
    if args.days:
        show_usage(payload["usage"])
    elif rows:
        print("Before scaling: `compute-pool ls --days 3` adds posted Vast, Azure and AWS charges, including model calls.")
    if idle:
        print(f"Idle now: {idle} running vast rental(s) billing ${idle_burn:.2f}/h read GPU 0% and CPU under half "
              "of one core. That is one short look, and a program between two batches reads the same: look again in a minute "
              "before you end one.")
    few = [r for r in rows if r["underused"]]
    if few:
        paid = sum(r["usd_per_hour"] or 0.0 for r in few)
        unused = sum((r["usd_per_hour"] or 0.0) * (1 - r["threads_in_use"] / r["cpu_cores_effective"]) for r in few)
        print(f"Unused threads: {len(few)} running vast rental(s) use under a quarter of {MANY_CORES} or more paid threads, "
              f"${unused:.2f}/h of their ${paid:.2f}/h. Threads that wait for one lock, or the end of a list, look like this: "
              "look twice (`vast-ssh ID -- top -bn1`), then run the program as several processes with a share each, "
              "or end the machine if its work is done.")
    crowded = [r for r in rows if r["crowded"]]
    if crowded:
        paid = sum(r["usd_per_hour"] or 0.0 for r in crowded)
        lost = sum((r["usd_per_hour"] or 0.0) * (1 - r["threads_in_use"] / r["cpu_cores_effective"]) for r in crowded)
        print(f"Crowded hosts: {len(crowded)} running vast rental(s) get under three quarters of the threads they pay for while work "
              f"waits, ${lost:.2f}/h of their ${paid:.2f}/h. Other tenants of the host have the rest, and it may pass: look again in "
              "ten minutes, then move the work to a machine on another host and end this one.")
    for rid in blind:
        print(f"vast sends no load readings for {rid}, so it may be busy or idle: vast-ssh {rid} -- uptime")
    for e in errors:
        print(f"READ FAILED  {e}", file=sys.stderr)
    return 1 if errors else 0


def aws_tag_text(owner, expires, session=None):
    """For `aws ec2 run-instances --tag-specifications`: the same tags on the machine and on its disks."""
    tags = [{"Key": key, "Value": value} for key, _, value in (t.partition("=") for t in azure_tags(owner, expires, session))]
    return json.dumps([{"ResourceType": kind, "Tags": tags} for kind in ("instance", "volume")], separators=(",", ":"))


def cmd_stamp(args):
    owner = check_owner(args.owner)
    expires = now() + parse_ttl(args.ttl)
    session = session_token()
    _, venues = load_pool()
    lines = {"owner": owner, "expires": expires, "expires_utc": iso(expires), "session": session,
             "vast": f"--label '{vast_label(owner, expires, session)}'",
             "nebius": f"--labels {nebius_label_value(owner, expires, session)}",
             "nebius_boot_disk": f"--boot-disk-managed-disk-labels {nebius_label_value(owner, expires, session)}",
             # random suffix: sessions share an owner, so two stamps can land in the same second,
             # and Azure's group create is create-or-update; the tags, not the name, carry meaning
             "azure_group": f"pool-{owner}-{expires}-{secrets.token_hex(3)}",
             "azure_tags": "--tags " + " ".join(azure_tags(owner, expires, session)),
             "modal_name": modal_name(owner, expires, session),
             "aws_tags": aws_tag_text(owner, expires, session)}
    if args.venue:
        # the label and nothing else, for --label "$(...)": pasting the whole report as a label cost a second rental
        print({"vast": vast_label, "nebius": nebius_label_value, "modal": modal_name, "aws": aws_tag_text}[args.venue](owner, expires, session), flush=True)
        if not one_pipe():
            ask_for_speed(owner, session)
        return 0
    if args.json:
        print(json.dumps(lines, indent=1))
        return 0
    print(f"owner {owner}, expires {iso(expires)} ({expires}), "
          + (f"session {session}" if session else "no session (no agent session id in the environment)"))
    print(f"vastai create instance ... {lines['vast']}")
    print(f"nebius compute instance create ... {lines['nebius']} {lines['nebius_boot_disk']}")
    print(f"nebius ai job create ... {lines['nebius']}   (also pass --timeout {args.ttl})")
    group = lines["azure_group"]
    print(f"az group create --name {group} --location <region> {lines['azure_tags']}")
    print(f"az vm create --resource-group {group} ... {lines['azure_tags']} --priority Spot --eviction-policy Delete "
          "--max-price <USD/h ceiling> --os-disk-delete-option Delete --nic-delete-option Delete")
    print("  CPU work: --size and --location as `compute-pool prices --cores N` names them, and no --priority, "
          "--eviction-policy or --max-price")
    print(f"  when the job ends: HOV_GUARD_REMOVE={group} az group delete --name {group} --yes --no-wait   (sweep deletes the group once expired)")
    print(f"modal run --detach --name {lines['modal_name']} job.py   (the name cannot change later: "
          "give --ttl more than the function's timeout=)")
    print(f"aws ec2 run-instances ... --tag-specifications '{lines['aws_tags']}'")
    if not adapter_venues(venues):
        print("(no wired venues in the venue file; the flags above are still valid)")
    return 0


def _label_vast(venue, args, owner, expires):
    # vast keeps one label, so carry the session token already on it: a renewal by
    # another session must not change who rented the machine
    try:
        inst = vast_show(venue, args.id)
    except RuntimeError as exc:
        return 1, None, f"label failed: could not read the current label, so nothing was written: {exc}"
    if inst is None:
        return 1, None, f"label failed: {venue['name']} has no instance {args.id}"
    session = parse_vast_session(inst.get("label"))
    rc, out, err = run(vast_label_cmd(venue, args.id, owner, expires, session, parse_vast_set(inst.get("label"))))
    if rc != 0:
        return 1, None, f"label failed: {last_line(err) or last_line(out) or f'exit {rc}'}"
    if early := listing_ends_first(_int(inst.get("end_date")), expires, vast_on(inst), bool(parse_vast_set(inst.get("label")))):
        print(f"{venue['name']} {args.id} {early}. The new label does not change that.", file=sys.stderr)
    return 0, session, None


def _label_nebius(venue, args, owner, expires):
    rc, out, err = run(nebius_label_cmd(venue, args.id, owner, expires, args.kind))
    if rc != 0:
        return 1, None, f"label failed: {last_line(err) or last_line(out) or f'exit {rc}'}"
    return 0, None, None


def _label_azure(venue, args, owner, expires):
    # sweep reads only a rental group's tags, so tags on a resource inside one would
    # report a renewal that protects nothing: renew the group instead
    group_id = _azure_group_id(args.id)
    try:
        group_tags = _azure_tags_now(venue, group_id) if group_id else {}
    except RuntimeError as exc:
        return 1, None, f"label failed: could not read the resource's group, so nothing was written: {exc}"
    if group_tags is None:
        return 1, None, f"label failed: {venue['name']} has no group {group_id}"
    if _pool_tagged(group_tags):
        return 2, None, (
            f"label refused: {args.id} is inside the rental group {group_id}, and sweep goes by the "
            f"group's tags; renew the group: compute-pool label {venue['name']} {group_id} "
            f"--owner {owner} --ttl {args.ttl}"
        )
    rc, out, err = run(azure_label_cmd(venue, args.id, owner, expires))
    if rc != 0:
        return 1, None, f"label failed: {last_line(err) or last_line(out) or f'exit {rc}'}"
    return 0, None, None


def _label_colab(venue, args, owner, expires):
    try:
        ok, msg, session = colab_runner.label_runtime(venue, args.id, owner, expires, session_token())
    except colab_runner.ColabError as exc:
        return 1, None, f"label failed: {exc}"
    if not ok:
        return 1, None, f"label failed: {msg}"
    return 0, session, None


def _label_modal(venue, args, owner, expires):
    return 2, None, (f"label refused: a Modal app keeps the name it started with, so {args.id} cannot be renewed. "
                     f"It ends at its functions' own timeout; to end it now: {venue['tool']} app stop {args.id} --yes")


def _label_aws(venue, args, owner, expires):
    copy = args.id.startswith("snap-")
    if not re.fullmatch(r"(i|snap)-\w+", args.id):
        return 1, None, f"label failed: {args.id!r} is no machine's or snapshot's id (i-0123abcd..., snap-0123abcd...)"

    def read(regions=None):
        return aws_snapshots(venue, args.id, regions) if copy else aws_machines(venue, AWS_LIVE, args.id, regions)
    try:
        found, errors = read()
    except RuntimeError as exc:
        found, errors = [], [str(exc)]
    if not found:
        return 1, None, f"label failed: {'; '.join(errors) or venue['name'] + (' has no snapshot ' if copy else ' has no machine ') + args.id + ' in the regions it lists'}"
    m = found[0]
    tags = azure_tags(owner, expires, m["session"] or session_token())  # one made by hand carries no session yet, and a message needs one
    rc, out, err = run(tool_argv(venue) + ["ec2", "create-tags", "--resources", args.id, "--tags",
                                           *("Key={},Value={}".format(*t.split("=", 1)) for t in tags), "--region", m["where"]])
    if rc != 0:
        return 1, None, f"label failed: {last_line(err) or last_line(out) or f'exit {rc}'}"
    for _ in range(5):  # AWS can show the old tag for a moment, and a sweep that waits for this lock would go by it
        seen, _ = read([m["where"]])
        if not seen or seen[0]["expires"] == expires:
            break
        time.sleep(LOOK_GAP / 20)
    return 0, m["session"], None


LABEL_ADAPTERS = {
    "aws": _label_aws,
    "vast": _label_vast,
    "nebius": _label_nebius,
    "azure": _label_azure,
    "colab": _label_colab,
    "modal": _label_modal,
}


def cmd_label(args):
    owner = check_owner(args.owner)
    expires = now() + parse_ttl(args.ttl)
    _, venues = load_pool()
    if any(v["name"] == args.venue and v.get("list_adapter") and not v.get("stop_expired") for v in venues):
        raise UsageError(f'{args.venue} is only read here. "stop_expired": true on it in {pool_file()} lets `label` set an end there and `sweep` keep it')
    venue = (stop_venues(venues, args.venue) or adapter_venues(venues, args.venue))[0]
    if venue["adapter"] == "kaggle":
        raise UsageError("Kaggle runs end at --timeout; there is no rental to label")
    fn = _dispatch(LABEL_ADAPTERS, venue["adapter"] or venue["list_adapter"], "label")
    with label_lock():
        rc, session, err_msg = fn(venue, args, owner, expires)
    if rc != 0:
        print(err_msg, file=sys.stderr)
        return rc
    kept = f", session {session} kept" if session else ""
    print(f"labelled {venue['name']} {args.id}: owner {owner}, expires {iso(expires)}{kept}")
    return 0


CURRENT_ADAPTERS = {
    "vast": vast_current,
    "nebius": nebius_current,
    "azure": azure_current,
    "colab": colab_current,
    "modal": modal_current,
}

DESTROY_ADAPTERS = {
    "vast": vast_destroy,
    "nebius": nebius_destroy,
    "azure": azure_destroy,
    "colab": colab_destroy,
    "modal": modal_destroy,
}


def credit_pages(venues, only=None, send=False):
    """(credits at or under a "page_at" share, errors). Past such a credit the vendor charges the card, and only
    what goes through this tool stops by itself. Each share pages once: it is written down before the send, and
    taken back when the send fails, so a failed write cannot page at every sweep and a failed send is tried again.
    It goes by what was spent: what running jobs still hold comes back when they end early, and would use a share up."""
    low, errors = [], []
    kept = sets.root().parent / "credit-pages.json"
    for v in adapter_venues(venues, only):
        entry = next((c for c in live_credit(v) if c.get("since")), None)
        if any(c.get("page_at") and c is not entry for c in live_credit(v)):
            errors.append(f'{v["name"]}: only its first credit with a "since" is read live, so "page_at" on another one watches nothing')
        if v["adapter"] != "azure" or not entry or not entry.get("page_at"):
            continue
        failed = azure_live_credit(v)
        if failed:  # no reading in a day: nothing watches the credit, and the sweep says so
            errors += failed
            continue
        left, whole = entry["unspent"], entry["whole"]
        crossed = [x for x in entry["page_at"] if left <= whole * x]
        if not crossed:
            continue
        level, rate, held = min(crossed), entry.get("usd_per_hour"), left - entry["usd"]
        row = {"venue": v["name"], "usd": left, "whole": whole, "level": level, "paged": False,
               "text": f"${left:,.2f} of the ${whole:,.2f} credit at {v['name']} is left"
                       + (f", and what runs there now may still use ${held:,.2f} of it" if held >= 0.01 else "")
                       + (f". The machines use ${rate:,.2f} an hour" if rate else "")
                       + ". When it is gone, the card is charged. compute-pool stops before that. Machines started by hand and "
                         "paid model calls do not. The figure can be a day behind. `compute-pool ls --days 3` shows who uses it."}
        low.append(row)
        if not send:
            continue
        try:
            before = json.loads(kept.read_text(encoding="utf-8"))
            before = before if isinstance(before, dict) else {}
        except (OSError, ValueError):
            before = {}
        last = before.get(v["name"])
        mark = {"since": entry["since"], "whole": whole, "level": level}  # a new or a topped-up credit starts over
        if (isinstance(last, dict) and all(last.get(k) == mark[k] for k in ("since", "whole"))
                and _reading(last.get("level")) and last["level"] <= level):
            continue
        try:
            sets.write_json(kept, {**before, v["name"]: {**mark, "at": int(now())}})
        except OSError as exc:
            errors.append(f"{v['name']}: did not page that the credit is low, {kept} cannot be written: {exc}. {row['text']}")
            continue
        notify = os.environ.get("COMPUTE_POOL_NOTIFY") or str(Path(__file__).resolve().parent.parent / "scripts/discord-notify.sh")
        try:
            rc, _, err = run([notify, "--title", f"The credit at {v['name']} is running low", "--", row["text"]], timeout=60)
        except OSError as exc:  # it is there and cannot be started
            rc, err = 126, str(exc)
        row["paged"] = rc == 0
        if rc != 0:
            with contextlib.suppress(OSError):
                sets.write_json(kept, before)
            errors.append(f"{v['name']}: could not page that the credit is low: {last_line(err) or f'exit {rc}'}. {row['text']}")
    return low, errors


IDLE_SPELL = 600     # seconds a rental must have been idle before its chat hears of it: one sweep's look may fall between two batches
IDLE_AGAIN = 3600    # and how long until it hears again
LOOK_GAP = float(os.environ.get("COMPUTE_POOL_LOOK_GAP") or 20)  # seconds between the last looks before a message


def use_file(day):
    return sets.root().parent / "use" / f"{day[:7]}.jsonl"


def note_use(rows, t):
    """One line per running rental and sweep, for `ls --days`: once a machine is gone, nothing else says what it did."""
    log = use_file(iso(t))
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps({"t": t, "venue": r["venue"], "id": r["id"], "owner": r["owner"], "session": r["session"],
                                    "usd_h": r["usd_per_hour"], "threads": r["cpu_cores_effective"], "used": r["threads_in_use"], "what": r["what"],
                                    "gpu": r["gpu_util"], "idle": r["idle_now"]}) + "\n" for r in rows))


def tell_chat(session, subject, text):
    """(the message is stored, why nobody will read it or None). `hov send` exits 0 for mail that only waits, names in `reach` a chat
    that will not read it now, and says nothing at all about an id it does not know."""
    hov = os.environ.get("COMPUTE_POOL_HOV") or "hov"
    argv = [hov, "send", "--to", session, "--as", "compute-pool", "--json", "--subject", subject, "--", text]
    if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
        # hov may start the chat again, and a timer's unit takes everything it started with it when it ends
        argv = ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *argv]
    rc, out, err = run(argv, timeout=120)
    if rc != 0:
        return False, last_line(err) or f"exit {rc}"
    try:
        reach = [(e.get("action"), str(e.get("why"))) for e in json.loads(out)["reach"]]
    except (ValueError, KeyError, AttributeError, TypeError):
        return True, "hov did not say who reads it"
    if reach:
        waits = [why for action, why in reach if action != "restarted"]
        return True, f"the message waits until the chat's next turn ({waits[0]})" if waits else None
    # nothing to say means a running chat reads it, or an id hov does not know, or that it could not list the chats
    rc, out, err = run([hov, "ls", "--json"], timeout=60)
    try:
        runs = rc == 0 and any(r.get("kind") == "session" and r.get("status") and str(r.get("session_id")).startswith(session)
                               for r in json.loads(out))
    except (ValueError, AttributeError, TypeError):
        runs = False
    return True, None if runs else "hov lists no running chat with that id and started none"


def tell_idle(rows, venues, send=False):
    """(running vast rentals that do nothing at this look, errors). With `send`, the load of each one is written down, and the chat
    that rented an idle one gets a message, which also starts a chat that has ended. A message nobody will read is no error: the timer's
    alert would page a person for it, without saying why. Nothing is ended here: only the chat knows
    whether work is about to start. On 2026-12-28 and 29, 63 of 64 new rentals were made by hand, where no set stops an idle
    machine, and one waited 48 minutes for a chat that was busy writing code."""
    on_vast = {v["name"]: v for v in venues if v["adapter"] == "vast"}
    rows = [r for r in rows if r["venue"] in on_vast and r["state"] == "running"]
    count_threads(rows, venues)
    for r in rows:
        if r["idle_now"] and r["load_from"] != "machine":  # vast has read 0% for machines whose every thread was busy
            r["idle_now"] = None
    idle, errors = [r for r in rows if r["idle_now"]], []
    if not send:
        return idle, errors
    t, kept = int(now()), sets.root().parent / "idle.json"
    try:
        before = json.loads(kept.read_text(encoding="utf-8")).items()
    except (OSError, ValueError, AttributeError):
        before = ()
    # what no sweep has seen idle for an hour starts over; what this one could not read stays as it was
    spells = {k: s for k, s in before if isinstance(s, dict) and _reading(s.get("since")) and _reading(s.get("seen")) and t - s["seen"] <= 3600}
    for r in rows:
        key = r["spell"] = f"{r['venue']} {r['id']}"
        if r["idle_now"]:
            spells[key] = {"since": t, **spells.get(key, {}), "seen": t}
        elif r["idle_now"] is False:
            spells.pop(key, None)

    def keep():
        try:
            sets.write_json(kept, spells)
        except OSError as exc:
            errors.append(f"{kept} cannot be written, so nobody is told of an idle machine: {exc}")
            return False
        return True
    try:
        note_use(rows, t)
    except OSError as exc:
        errors.append(f"what the rentals use could not be written down: {exc}")
    if not keep():
        return idle, errors
    due = [r for r in idle if not r.get("set")  # a set stops its idle machines itself
           and t - spells[r["spell"]]["since"] >= IDLE_SPELL and t - (spells[r["spell"]].get("told") or 0) >= IDLE_AGAIN]
    for _ in range(2 if due else 0):
        time.sleep(LOOK_GAP)
        with ThreadPoolExecutor(max_workers=16) as workers:
            said = list(workers.map(lambda r: ask_threads(on_vast[r["venue"]], r["id"], r.get("ssh_urls") or ()), due))
        due = [r for r, a in zip(due, said) if a and nothing_done(a)]
    for r in due:
        since = iso(spells[r["spell"]]["since"])
        what = (f"{r['venue']} {r['id']} ({r['what']}, {r['cpu_cores_effective'] or 0:g} threads, ${r['usd_per_hour'] or 0:.2f}/h, "
                f"owner {r['owner'] or 'not labelled'})")
        stored, unread = True, "its label names no chat"
        if r["session"]:
            stored, unread = tell_chat(r["session"], f"Your rental {r['id']} is idle", (
                f"Your rental {what} has done nothing since about {since}: no thread at work and GPU 0% at each clean-up run that could "
                f"read it, and in two more looks {LOOK_GAP:g} seconds apart just now. If its next work starts within minutes, leave it. "
                f"If not, bring home what is only there and end it: vastai destroy instance {r['id']} -y. This message is automatic "
                "and needs no answer."))
        spell = spells[r["spell"]]
        if stored:
            spell["told"] = t
        spell["unsent"] = 0 if stored else (spell.get("unsent") or 0) + 1  # then the next sweep tries again
        errors += unsendable(what, spell["unsent"], unread)
        keep()
        r["told"], r["untold"] = unread is None, unread and f"idle since {since}, and nobody was told: {unread}"
    return idle, errors


SPENT = 20  # dollars of vast rentals in a day, from which a chat that rents more is asked about its program


def spent(owner, session):
    """Dollars of vast rentals in the last 24 hours, by this chat or, without one, under this owner. It reads what the timer's
    `--tell-idle` wrote down: a look stands for the time since the one before it, 20 minutes at most."""
    t, looks = int(now()), {}
    for month in sorted({iso(t - 86400)[:7], iso(t)[:7]}):
        with contextlib.suppress(OSError):
            for line in use_file(month).read_text(encoding="utf-8", errors="replace").splitlines():
                with contextlib.suppress(ValueError, KeyError, TypeError):  # a line cut short by a full disk
                    r = json.loads(line)
                    if t - 86400 - 1200 < r["t"] <= t:
                        mine = r["session"] == session if session else r["owner"] == owner
                        looks[r["t"]] = looks.get(r["t"], 0.0) + (float(r["usd_h"] or 0) if mine else 0.0)
    at = sorted(looks)
    return sum(looks[b] * min(b - a, 1200) / 3600 for a, b in zip([at[0] - 900] + at, at) if b > t - 86400) if at else 0.0


def ask_for_speed(owner, session):
    """One line on stderr for a chat that rents more after $20 of rentals in a day. On 2026-12-27 the machines of the three biggest
    campaigns were busy, so ending idle ones would have saved nothing, and about $60 went to a solver that was made 4.6 times faster
    hours later. In a blind trial with this line, 2 of 2 agents profiled the program before they rented, against 0 of 2 without it,
    and all 4 that had a tuned program and a deadline rented on. Whatever goes wrong here must not cost anyone a label or a machine,
    so it is written straight to the file: what print() cannot write makes Python exit with 120."""
    with contextlib.suppress(Exception):
        usd = spent(owner, session)
        if usd >= SPENT and sys.stderr is not None:
            os.write(2, (f"compute-pool: {'this chat' if session else owner} has rented for about ${usd:.0f} on vast.ai in the last 24 hours. "
                         "Before you rent more for the same program, find out what limits its speed: profile one piece. In December 2026 that "
                         "made two programs here 1.5 and 4.6 times faster within four hours, and the second had already spent about $80 on its "
                         "slow version.\n").encode())


def one_pipe():
    """Whether stdout and stderr go into the same pipe, as in L="$(compute-pool stamp ... 2>&1)": a remark would end up in the label."""
    try:
        out, err = os.fstat(1), os.fstat(2)
    except OSError:
        return True
    return stat.S_ISFIFO(out.st_mode) and (out.st_dev, out.st_ino) == (err.st_dev, err.st_ino)


def recorded_use(dates):
    """Per owner, from the sweep's looks: how many, how many found the machine idle, and the share of the money that went to work.
    A machine of many threads whose GPU rests counts by its threads, any other one as at work or idle."""
    owners = {}
    for month in sorted({d[:7] for d in dates}):
        try:
            lines = use_file(month).read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                r = json.loads(line)
                if not dates[0] <= iso(r["t"])[:10] <= dates[-1] or r["idle"] is None or not r["usd_h"]:
                    continue
                by_threads = not r["idle"] and r["gpu"] == 0 and (r["threads"] or 0) >= MANY_CORES and r["used"] is not None
                share = 0.0 if r["idle"] else min(1.0, r["used"] / r["threads"]) if by_threads else 1.0
                owner, paid = r["owner"], float(r["usd_h"])
            except (ValueError, KeyError, TypeError):  # a line cut short by a full disk
                continue
            o = owners.setdefault(owner, {"looks": 0, "idle_looks": 0, "paid": 0.0, "worked": 0.0})
            o["looks"] += 1
            o["idle_looks"] += bool(r["idle"])
            o["paid"] += paid
            o["worked"] += paid * share
    return [{"owner": owner, "looks": o["looks"], "idle_looks": o["idle_looks"], "worked_share": round(o["worked"] / o["paid"], 4)}
            for owner, o in sorted(owners.items(), key=lambda i: -i[1]["paid"])]


ODD = (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError, UsageError)  # UsageError: another run holds the lock


def stop_expired(did, venues, only, grace, apply):
    """Errors; `did` gets what was found and done, so that a fault halfway hides nothing. On the venues with "stop_expired", a running
    machine `grace` past its own end is stopped, never deleted: its disks stay. Until 2026-12-30 such a machine ran until someone
    looked, and one had an end eight days off."""
    errors, orders = [], 0
    for v in stop_venues(venues, only):
        try:
            rows, failed = aws_machines(v, "running")
        except ODD as exc:
            rows, failed = [], [str(exc) or type(exc).__name__]
        errors += [f"{v['name']}: {e}" for e in failed]
        for r in rows:
            if r["owner"] is None or r["expires"] is None:
                did["unlabelled"].append(r)
                continue
            if r["expires"] > now():
                did["ends_late"] += [r] if aws_ends_late(r["state"], r["expires"]) else []
                continue
            if r["expires"] + grace > now():
                did["in_grace"].append(r)
                continue
            did["past"].append(r)
            if not apply:
                continue
            if orders:
                time.sleep(0.5)  # as between two deletes: room for `label`
            orders += 1
            try:
                with label_lock():  # as for a delete: only what is still past its end when it is read again
                    current, failed = aws_machines(v, "running", r["id"], [r["where"]])
                    if failed:
                        raise RuntimeError(f"re-check failed, not stopped: {failed[0]}")
                    if not current:
                        did["kept"].append({**r, "result": "no longer running"})
                    elif (current[0]["owner"], current[0]["expires"]) != (r["owner"], r["expires"]):
                        did["kept"].append({**r, "result": "relabelled since the listing"})
                    else:
                        aws_stop(v, current[0])
                        did["stopped"].append(r)
            except CannotStop as exc:
                did["cannot"].append({**r, "result": str(exc)})
            except ODD as exc:
                did["failed"].append({**r, "result": str(exc) or type(exc).__name__})
    return errors


BIN_DAYS = 7  # a snapshot is deleted by itself only where AWS keeps it at least this long afterwards


def delete_copies(did, venues, only, grace, apply):
    """Errors; `did` gets what was found and done. On the venues with "delete_expired_snapshots", a snapshot `grace` past its own end is
    deleted, if the region's Recycle Bin keeps it for BIN_DAYS: a snapshot can carry the end of the machine it was made from, copied with
    its tags, and be the only copy of the work. On 2026-12-30 one that nobody needed waited for a person to delete it."""
    errors, orders, days = [], 0, {}
    for v in stop_venues(venues, only):
        if not v.get("delete_expired_snapshots"):
            continue
        try:
            rows, failed = aws_snapshots(v)
        except ODD as exc:
            rows, failed = [], [str(exc) or type(exc).__name__]
        errors += [f"{v['name']}: {e}" for e in failed]
        for r in rows:
            if r["owner"] is None or r["expires"] is None or r["expires"] > now():
                continue
            if r["expires"] + grace > now():
                did["in_grace"].append(r)
                continue
            did["past"].append(r)
            if not apply:
                continue
            if orders:
                time.sleep(0.5)  # as between two deletes: room for `label`
            orders += 1
            try:
                with label_lock():
                    current, failed = aws_snapshots(v, r["id"], [r["where"]])
                    if failed:
                        raise RuntimeError(f"re-check failed, not deleted: {failed[0]}")
                    if not current:
                        did["kept"].append({**r, "result": "gone before the delete"})
                        continue
                    if (current[0]["owner"], current[0]["expires"]) != (r["owner"], r["expires"]):
                        did["kept"].append({**r, "result": "relabelled since the listing"})
                        continue
                    if (v["name"], r["where"]) not in days:
                        days[v["name"], r["where"]] = aws_bin_days(v, r["where"])
                    r["bin_days"] = days[v["name"], r["where"]]
                    if r["bin_days"] < BIN_DAYS:
                        raise CannotStop(f"not deleted, because it could not be brought back: no Recycle Bin rule in {r['where']} keeps every deleted snapshot for "
                                           f"{BIN_DAYS} days. To add one: {v['tool']} rbin create-rule --region {r['where']} --resource-type EBS_SNAPSHOT "
                                           f"--retention-period RetentionPeriodValue={BIN_DAYS},RetentionPeriodUnit=DAYS")
                    rc, _, err = run(tool_argv(v) + ["ec2", "delete-snapshot", "--snapshot-id", r["id"], "--region", r["where"]])
            except CannotStop as exc:
                did["cannot"].append({**r, "result": str(exc)})
                continue
            except ODD as exc:
                did["failed"].append({**r, "result": str(exc) or type(exc).__name__})
                continue
            if rc != 0:
                key = "kept" if "(InvalidSnapshot.InUse)" in err else "cannot" if AWS_NEVER.search(err) else "failed"
                did[key].append({**r, "result": "a machine image of ours uses it" if key == "kept" else last_line(err) or f"exit {rc}"})
                continue
            r["restore"] = (f"{v['tool']} ec2 restore-snapshot-from-recycle-bin --region {r['where']} --snapshot-id {r['id']} && "  # with a new end, or the next sweep deletes it again
                            f"compute-pool label {r['venue']} {r['id']} --owner {r['owner'] if OWNER.fullmatch(r['owner']) else 'restored'} --ttl 7d")
            did["deleted"].append(r)
    return errors


def tell_copies(did, send):
    """Errors: a snapshot that can never be deleted here, once a day. With `send`, the chat of each deleted one gets the command that
    brings it back, and a message that could not be sent goes again at the next sweeps while AWS still keeps the snapshot."""
    kept, t, errors = sets.root().parent / "aws-copies.json", int(now()), []
    try:
        before = json.loads(kept.read_text(encoding="utf-8"))
        said = {k: at for k, at in before["said"].items() if t - at < 86400}
        mail = {k: m for k, m in before["mail"].items() if m["until"] > t}
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        said, mail = {}, {}
    was = json.dumps([said, mail])

    def keep():
        nonlocal was
        if json.dumps([said, mail]) != was:
            was = json.dumps([said, mail])
            try:
                sets.write_json(kept, {"said": said, "mail": mail})
            except OSError as exc:
                errors.append(f"{kept} cannot be written, so what was said about AWS snapshots is not remembered: {exc}")
    for r in did["cannot"]:
        key = f"{r['venue']} {r['id']}{'' if send else ' by hand'}"  # a sweep by hand must not use up the timer's alert
        if key not in said:
            said[key] = t
            errors.append(f"{r['venue']} {r['id']} ({r['what']}, owner {r['owner']}) is past its end and still bills: {r['result']}")
    if send:
        rows = {f"{r['venue']} {r['id']}": r for r in did["deleted"] if r["session"]}
        for key, r in rows.items():
            mail[key] = {"to": r["session"], "until": t + r["bin_days"] * 86400, "times": 0, "subject": f"Your AWS snapshot {r['id']} was past its end and is deleted",
                         "text": f"The clean-up deleted {key} ({r['what']}, {r['where']}, owner {r['owner']}), which was to end at {iso(r['expires'])}. AWS keeps it until "
                                 f"{iso(t + r['bin_days'] * 86400)}. If you still need it, bring it back with a new end: {r['restore']}. This message is automatic and needs no answer."}
        keep()  # before the first send, or a sweep that is cut off there loses the others
        for key, m in list(mail.items()):
            stored, unread = tell_chat(m["to"], m["subject"], m["text"])
            if key in rows:
                rows[key].update(told=unread is None, untold=unread and f"nobody was told: {unread}")
            if stored:
                del mail[key]
            else:
                m["times"] += 1
                errors += unsendable(key, m["times"], unread)
    keep()
    return errors


def unsendable(what, times, why):
    """An error at the second sweep in a row that could not send a message, and then once a day while it lasts."""
    return [f"no message could be sent about {what} at {times} sweeps in a row: {why}"] if times % 96 == 2 else []


def tell_ends(did, send):
    """Errors. A machine past its end that cannot be stopped bills until a person ends it: that is an error, which raises the timer's
    alert, once a day and not at every sweep. With `send`, its chat hears that often too, and the chat of a machine that ends more than
    a day from now hears once for each end it set: until then nothing would stop a forgotten one."""
    kept, t, errors = sets.root().parent / "aws-ends.json", int(now()), []
    try:
        before = json.loads(kept.read_text(encoding="utf-8")).items()
    except (OSError, ValueError, AttributeError):
        before = ()
    said = {k: m for k, m in before if isinstance(m, dict) and _reading(m.get("at")) and (t - m["at"] < 7 * 86400 or (m.get("end") or 0) > t)}

    def keep():
        try:
            sets.write_json(kept, said)
        except OSError as exc:
            errors.append(f"{kept} cannot be written, so no chat is told of an AWS machine's end: {exc}")
            return False
        return True
    for kind, r in [("cannot", r) for r in did["cannot"]] + [("late", r) for r in did["ends_late"]]:
        # a sweep by hand sends nothing, and must not use up the timer's alert and message
        key, tell = f"{kind}{'' if send else ' by hand'} {r['venue']} {r['id']}", send and r["session"]
        last = said.get(key) or {}
        due = last.get("end") != r["expires"] or kind == "cannot" and t - last["at"] >= 86400
        if kind == "late" and not tell or not due and not (tell and last.get("unsent")):
            continue
        said[key] = {"end": r["expires"], "at": t if due else last["at"]}
        written = keep()  # first, or a full disk would send it at every sweep
        name, owner = f"{r['venue']} {r['id']}", r["owner"] if OWNER.fullmatch(r["owner"]) else "NAME"
        if kind == "cannot" and due:
            errors.append(f"{name} ({r['what']}, owner {r['owner']}) is past its end and still bills, and nothing here can stop it: {r['result']}")
        if not (tell and written):
            continue
        what = f"Your machine {name} ({r['what']}, {r['where']}, owner {r['owner']})"
        move = f"compute-pool label {name} --owner {owner} --ttl 12h"
        if kind == "cannot":
            subject, text = f"Your machine {r['id']} is past its end and still bills", (
                f"{what} was to end at {iso(r['expires'])}. It still runs and bills, and the clean-up cannot stop it: {r['result']}. Bring home "
                f"what is only there and end it yourself, or set a new end: {move}. This message is automatic, comes once a day while it lasts, and needs no answer.")
        else:
            subject, text = f"Your machine {r['id']} ends only in {span(r['expires'] - t)}", (
                f"{what} is labelled to end at {iso(r['expires'])}, {span(r['expires'] - t)} from now. The clean-up stops a machine soon after "
                "its own end and not before, so if this one is forgotten it bills until then. It can never stop one-time Spot, a machine with stop "
                "protection or in an Auto Scaling group, or one with disks of its own (i4i, g5): end such a machine yourself. If its work ends sooner, set the end you expect, "
                f"and move it again when you need longer: {move}. If it needs all that time, leave it. This message is automatic, comes once "
                "for each end you set, and needs no answer.")
        stored, unread = tell_chat(r["session"], subject, text)
        r["told"], r["untold"] = unread is None, unread and f"nobody was told: {unread}"
        if not stored:  # the next sweep sends it again
            said[key]["unsent"] = (last.get("unsent") or 0) + 1
            errors += unsendable(name, said[key]["unsent"], unread)
            keep()
    return errors


def cmd_sweep(args):
    grace = parse_grace(args.grace)
    _, venues = load_pool()
    if args.apply:
        sets.revive()
    may_wait(venues, VAST_LIST_WAIT)
    rents = not (args.venue and stop_venues(venues, args.venue))  # that one has nothing to delete, no credit and no idle reading
    rows, errors = gather(venues, args.venue) if rents else ([], [])
    may_wait(venues, LOCK_WAIT / 2)  # the re-checks hold the lock that `label` gives up on after LOCK_WAIT
    inventory_complete = not errors
    by_name = {v["name"]: v for v in venues}
    t = now()
    # A job that overran its own expiry gets `grace` to finish or be renewed with `label`.
    in_grace = [r for r in rows if r["flag"] == "EXPIRED" and r["expires"] + grace > t]
    expired = [r for r in rows if r["flag"] == "EXPIRED" and r["expires"] + grace <= t]
    with_keeper = [r for r in expired if sets.guard_sweep(r, start=args.apply)]
    expired = [r for r in expired if r not in with_keeper]
    # machines, jobs and Azure groups before disks, snapshots and IPs: a disk or IP still
    # attached to its machine cannot go first
    expired.sort(key=lambda r: (r["kind"] in ("disk", "snapshot", "ip"), r["venue"], r["id"]))
    unlabelled = [r for r in rows if r["flag"] == "UNLABELLED"]
    report = {"expired": expired, "in_grace": in_grace, "with_keeper": with_keeper, "grace_seconds": grace, "unlabelled": unlabelled,
              "errors": errors, "destroyed": [], "skipped": [], "failed": []}
    if args.apply:
        for n, r in enumerate(expired):
            if n:
                time.sleep(0.5)  # `label` looks at the lock every 0.2 s: without a gap it would wait for the last row
            v = by_name[r["venue"]]
            cur_fn = _dispatch(CURRENT_ADAPTERS, v["adapter"], "sweep current")
            del_fn = _dispatch(DESTROY_ADAPTERS, v["adapter"], "sweep destroy")
            # The listing can be minutes old: delete only what is still labelled as listed
            # and still past its expiry and grace, read again under the lock `label` takes.
            with label_lock():
                try:
                    current = cur_fn(v, r)
                except KeepResource as exc:
                    report["skipped"].append({**r, "result": str(exc)})
                    continue
                except RuntimeError as exc:
                    report["failed"].append({**r, "result": f"re-check failed, not destroyed: {exc}"})
                    continue
                if current is None:
                    report["skipped"].append({**r, "result": "gone before the delete"})
                    continue
                if current != (r["owner"], r["expires"]) or current[1] + grace > now():
                    report["skipped"].append({**r, "result": "relabelled since the listing: owner "
                                              f"{current[0]}, expires {iso(current[1]) if current[1] else 'none'}"})
                    continue
                rc, out, err = del_fn(v, r)
            (report["destroyed"] if rc == 0 else report["failed"]).append(
                {**r, "result": "ok" if rc == 0 else (last_line(err) or last_line(out) or f"exit {rc}")})
    stops = report["stops"] = {k: [] for k in ("past", "in_grace", "stopped", "kept", "failed", "cannot", "unlabelled", "ends_late")}
    try:
        unread = stop_expired(stops, venues, args.venue, grace, args.apply)
        errors += unread
        inventory_complete = inventory_complete and not unread
        if args.apply:
            errors += tell_ends(stops, send=args.tell_idle)
    except ODD as exc:  # what was destroyed must still be reported
        errors.append(f"machines that are only stopped could not all be looked at: {type(exc).__name__}: {exc}")
        inventory_complete = False
    copies = report["copies"] = {k: [] for k in ("past", "in_grace", "deleted", "kept", "failed", "cannot")}
    try:
        unread = delete_copies(copies, venues, args.venue, grace, args.apply)
        errors += unread
        inventory_complete = inventory_complete and not unread
        if args.apply:
            errors += tell_copies(copies, send=args.tell_idle)
    except ODD as exc:
        errors.append(f"snapshots past their end could not all be looked at: {type(exc).__name__}: {exc}")
        inventory_complete = False
    # after the deletes: reading a bill can take minutes, and must not hold one up
    report["credit_low"] = []
    try:
        report["credit_low"], failed = credit_pages(venues, args.venue, send=args.apply) if rents else ([], [])
        errors += failed
    except (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError) as exc:  # what was destroyed must still be reported
        errors.append(f"the credit left could not be checked: {type(exc).__name__}: {exc}")
    report["idle"] = []
    if args.tell_idle and rents:
        gone = {(r["venue"], r["id"]) for r in report["destroyed"]}
        try:
            report["idle"], failed = tell_idle([r for r in rows if (r["venue"], r["id"]) not in gone],
                                               adapter_venues(venues, args.venue), send=args.apply)
            errors += failed
        except (OSError, ValueError, LookupError, TypeError, AttributeError, RuntimeError) as exc:
            errors.append(f"idle rentals could not be looked for: {type(exc).__name__}: {exc}")
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        if inventory_complete and not (expired or in_grace or with_keeper or stops["past"] or stops["in_grace"] or copies["past"] or copies["in_grace"]):
            print("No labelled resource is past its expiry.")
        for r in with_keeper:
            print(f"left to its set's keeper: {r['venue']} {r['kind']} {r['id']} ({r['what']}, set {r['set']}, expired {iso(r['expires'])})")
        for r in expired:
            verb = "would destroy" if not args.apply else "destroying"
            print(f"{verb}: {r['venue']} {r['kind']} {r['id']} ({r['what']}, owner {r['owner']}, "
                  f"expired {iso(r['expires'])})")
        for r in in_grace:
            print(f"inside the {args.grace} grace, left for now: {r['venue']} {r['kind']} {r['id']} ({r['what']}, "
                  f"owner {r['owner']}, expired {iso(r['expires'])}, destroyable from {iso(r['expires'] + grace)})")
        for r in report["destroyed"]:
            print(f"destroyed: {r['venue']} {r['kind']} {r['id']}")
        for r in report["skipped"]:
            print(f"kept: {r['venue']} {r['kind']} {r['id']}: {r['result']}")
        for r in report["failed"]:
            print(f"FAILED to destroy {r['venue']} {r['kind']} {r['id']}: {r['result']}", file=sys.stderr)
        for r in unlabelled:
            print(f"left alone, no owner/expiry label: {r['venue']} {r['kind']} {r['id']} ({r['what']}, {r['state']}); "
                  f"label it with `compute-pool label` or destroy it by hand")
        for r in stops["past"] if not args.apply else ():
            print(f"would stop, disks kept: {r['venue']} {r['kind']} {r['id']} ({r['what']}, {r['where']}, owner {r['owner']}, expired {iso(r['expires'])})")
        for r in stops["in_grace"]:
            print(f"inside the {args.grace} grace, left running for now: {r['venue']} {r['kind']} {r['id']} ({r['what']}, owner {r['owner']}, "
                  f"expired {iso(r['expires'])}, stopped from {iso(r['expires'] + grace)})")
        for r in stops["stopped"]:
            print(f"stopped, disks kept and still billed: {r['venue']} {r['kind']} {r['id']} ({r['what']}, {r['where']}, owner {r['owner']}, "
                  f"expired {iso(r['expires'])})")
        for r in stops["kept"]:
            print(f"left running: {r['venue']} {r['kind']} {r['id']}: {r['result']}")
        for r in stops["failed"]:
            print(f"FAILED to stop {r['venue']} {r['kind']} {r['id']}, which still bills: {r['result']}", file=sys.stderr)
        for r in stops["cannot"]:
            print(f"CANNOT be stopped from here, and still bills: {r['venue']} {r['kind']} {r['id']} ({r['what']}, {r['where']}, owner {r['owner']}, "
                  f"expired {iso(r['expires'])}): {r['result']}. End it by hand" + (f", told chat {r['session']}" if r.get("told") else f", {r['untold']}" if r.get("untold") else ""))
        for r in stops["unlabelled"]:
            print(f"left alone, no owner/expiry label: {r['venue']} {r['kind']} {r['id']} ({r['what']}, {r['where']}, running); "
                  "label it with `compute-pool label` or stop it by hand")
        for r in stops["ends_late"]:
            print(f"ends late: {r['venue']} {r['kind']} {r['id']} ({r['what']}, owner {r['owner']}) runs until {iso(r['expires'])}, "
                  f"{span(r['expires'] - now())} from now" + (f", told chat {r['session']}" if r.get("told") else f", {r['untold']}" if r.get("untold") else "" if r["session"] else ", and its tags name no chat"))
        for r in copies["past"] if not args.apply else ():
            print(f"would delete: {r['venue']} snapshot {r['id']} ({r['what']}, {r['where']}, owner {r['owner']}, expired {iso(r['expires'])})")
        for r in copies["in_grace"]:
            print(f"inside the {args.grace} grace, left for now: {r['venue']} snapshot {r['id']} ({r['what']}, owner {r['owner']}, "
                  f"expired {iso(r['expires'])}, deleted from {iso(r['expires'] + grace)})")
        for r in copies["deleted"]:
            print(f"deleted: {r['venue']} snapshot {r['id']} ({r['what']}, {r['where']}, owner {r['owner']}, expired {iso(r['expires'])}); for {r['bin_days']} days it "
                  f"still bills and comes back with: {r['restore']}" + (f"; told chat {r['session']}" if r.get("told") else f"; {r['untold']}" if r.get("untold") else ""))
        for r in copies["kept"]:
            print(f"kept: {r['venue']} snapshot {r['id']}: {r['result']}")
        for r in copies["cannot"]:
            print(f"CANNOT be deleted from here, and still bills: {r['venue']} snapshot {r['id']} ({r['what']}, {r['where']}, owner {r['owner']}, "
                  f"expired {iso(r['expires'])}): {r['result']}")
        for r in copies["failed"]:
            print(f"FAILED to delete {r['venue']} snapshot {r['id']}, which still bills: {r['result']}", file=sys.stderr)
        for r in report["credit_low"]:
            print(f"{'paged: ' if r['paged'] else ''}{r['text']}")
        for r in report["idle"]:
            print(f"idle at this look: {r['venue']} {r['id']} ({r['what']}, owner {r['owner']}, ${r['usd_per_hour'] or 0:.2f}/h)"
                  + (f", told chat {r['session']}" if r.get("told") else f", {r['untold']}" if r.get("untold") else ""))
        if (expired or stops["past"] or copies["past"]) and not args.apply:
            print("Dry run. Re-run with --apply to " + " and to ".join(["destroy the rows above"] * bool(expired) + ["stop the machines above"] * bool(stops["past"])
                                                                       + ["delete the snapshots above"] * bool(copies["past"])) + ".")
        for e in errors:
            print(f"READ FAILED  {e}", file=sys.stderr)
    return 1 if errors or report["failed"] or stops["failed"] or copies["failed"] else 0


def _job_venues(only=None):
    """The wired venues `run` works on, Colab first (its records are on this disk), or the one named."""
    _, venues = load_pool()
    takes = [v for v in venues if v.get("state", "wired") == "wired"
             and (v.get("adapter") in ("colab", "kaggle") or v.get("adapter") == "azure" and v.get("gpu_jobs"))]
    if only is None:
        if not takes:
            raise UsageError(f"no wired venue in {pool_file()} runs jobs")
        return sorted(takes, key=lambda v: v["adapter"] != "colab")
    if any(v["name"] == only for v in takes):
        return [next(v for v in takes if v["name"] == only)]
    v = next((v for v in venues if v["name"] == only), {})
    names = " or ".join(sorted(t["name"] for t in takes)) or "none here"
    if v.get("adapter") == "azure" or not v.get("tool") or v.get("state", "wired") != "wired":
        raise UsageError(f"venue {only!r} runs no jobs ({names} can)" + (
            f": it is not wired, or {pool_file()} gives it no \"gpu_jobs\"" if v.get("adapter") == "azure" else ""))
    raise UsageError(f"`compute-pool run` does not start work on {only} ({names} can). {only} has its own tool, {v['tool']}: "
                     f"skill data-source-clis says how, and `compute-pool stamp --owner NAME --ttl 3h` makes the label that ends it on time")


def _colab_venue(only=None):
    venue = _job_venues(only or "colab")[0]
    if venue["adapter"] != "colab":
        raise UsageError(f"venue {venue['name']!r} is not a colab venue")
    return venue


LOOKUP = float(os.environ.get("COMPUTE_POOL_LOOKUP") or 60)  # seconds one venue gets to say whether it has a job, before the others answer without it


def _job_home(args):
    """(the venue this job is on, None), or (None, a document that answers or says why no venue was picked). An agent
    that left out --venue used to hear that its paid Azure job did not exist, because only Colab was asked."""
    venues = _job_venues(args.venue)
    if len(venues) == 1:
        return venues[0], None
    here = next((v for v in venues if v["adapter"] == "colab" and colab_runner.has_job(args.key)), None)
    found, unread, read = [], [], {}
    for v in venues:
        if v["adapter"] == "kaggle" and kaggle.has_job(colab_runner, v, args.key):
            found.append((v, "notebook"))
        if v["adapter"] == "azure":
            try:
                doc = read[v["name"]] = azure_jobs.status(tool_argv(v), args.key, LOOKUP)
                found += [(v, doc["state"])] if doc["state"] != "unknown" else []
            except azure_jobs.JobRefused:  # no Azure job can have this name
                pass
            except azure_jobs.JobError as exc:
                unread.append(f"{v['name']} could not be read ({exc}), so the job may be there")
    if here:
        state = colab_runner.job_status(here, args.key).get("state")
        if not found or state != "refused":  # a job Colab refused never ran, so the name means the other one
            found.insert(0, (here, state))
    if len(found) > 1:
        raise UsageError(f"{len(found)} jobs are called {args.key}; say which:\n" + "\n".join(
            f"  compute-pool {args.verb} {args.key} --venue {v['name']}    ({state})" for v, state in found))
    if found and unread and (args.verb in ("job-cancel", "job-result") or found[0][1] == "refused"):
        # the unread venue may have a paid job of this name: a cancel that went to the one found would leave it running
        v, state = found[0]
        return None, {"id": args.key, "venue": "-", "state": "unknown", "next": f"compute-pool {args.verb} {args.key} --venue {v['name']}, if you mean that one",
                      "reason": "; ".join([f"nothing done: {v['name']} has a job of this name ({state})", *unread])}
    if found:
        for e in unread:
            print(f"compute-pool: READ FAILED  {e}", file=sys.stderr)
        v = found[0][0]
        if args.verb == "job-status" and v["name"] in read:
            return None, {**read[v["name"]], "venue": v["name"]}
        return v, None
    names = " or ".join(v["name"] for v in venues if not any(e.startswith(v["name"]) for e in unread))
    return None, {"id": args.key, "venue": "-", "state": "unknown",
                  "reason": "; ".join([f"no job called {args.key} on {names}", *unread])}


JOB_EXIT_CODES = {
    "succeeded": 0,
    "starting": 0,
    "running": 0,
    "refused": 4,
    "busy": 5,
    "failed": 6,
    "timeout": 7,
    "cancelled": 7,
    "incomplete": 7,
    "unknown": 7,
}


def _next_step(doc, verb):
    """The command to type next, ready to paste, or None when the job is over and home."""
    key, venue, state = doc.get("id"), doc.get("venue", "colab"), doc.get("state")
    at = f"{key} --venue {venue}"
    if state in ("starting", "running", "stopping"):
        return f"compute-pool job-status {at}"
    if state == "unknown":
        return "compute-pool jobs" if (doc.get("reason") or "").startswith("no job") else None
    if verb == "job-logs":  # its output is the log
        return None
    if venue == "azure":
        if state == "busy":
            return f"the same command again when one of them ends, or compute-pool prices --gpu {doc.get('accelerator')} for another venue"
        if state in ("succeeded", "failed", "timeout", "cancelled", "incomplete") and doc.get("group") and not doc.get("into"):
            return f"compute-pool job-result {at} --into {key}-out"
        return None
    if state == "succeeded" and doc.get("outputs") and not doc.get("directory") and not os.path.isdir(doc.get("collected_into") or ""):
        return f"compute-pool job-result {at} --into {key}-out"
    if state in ("failed", "timeout"):
        return f"compute-pool job-logs {at}"
    if state == "refused" and (doc.get("reason") or "").startswith(colab_runner.NO_MACHINE):
        want = (doc.get("requested_hardware") or {}).get("accelerator") or "A100"
        with contextlib.suppress(UsageError):
            other = next((v for v in _job_venues() if v["adapter"] == "azure"), None)
            if other and want in azure_jobs.GPUS:
                return (f"run the same command with --venue {other['name']} --accelerator {want}: it takes the same --input, "
                        "--output and --timeout, and is paid from the credit there")
        return (f"run the same command with --venue vast --accelerator {want}: it rents one for as long as the job takes"
                if want != "NONE" else "run the same command with --venue vast --cores 8")
    return None


def _emit_job(doc, as_json, verb="run"):
    step = None if "jobs" in doc else doc.get("next") or _next_step(doc, verb)
    if step:
        doc = {**doc, "next": step}
    if as_json:
        print(json.dumps(doc, indent=1))
    else:
        if "jobs" in doc:
            width = max([len(str(r.get("id"))) for r in doc["jobs"]], default=0)
            for r in doc["jobs"][:20]:
                print(f"{r.get('id'):<{width}}  {r.get('venue', 'colab'):<6} {r.get('state') or '?':<10} "
                      f"started {iso(r.get('created') or 0)}  {_one_line(r.get('reason'))}".rstrip())
            if len(doc["jobs"]) > 20:
                print(f"and {len(doc['jobs']) - 20} older: --json has them all")
            if not doc["jobs"] and doc.get("state") != "unknown":
                print(f"no jobs on {doc['looked_at']}")
            elif doc.get("state") == "unknown":
                print(f"compute-pool: READ FAILED  {doc.get('reason')}", file=sys.stderr)
        else:
            print("  ".join(filter(None, [doc.get("id"), doc.get("venue", "colab"), doc.get("state"),
                                          f"cleanup={doc['cleanup_status']}" if doc.get("cleanup_status") else None, doc.get("reason")])))
            if doc.get("placement"):
                print("  placement: " + doc["placement"])
            used = doc.get("usd_used")
            if used:
                print(f"  cost ${used['least']:.2f} to ${used['most']:.2f}: the command ran {used['command_seconds']} s, the whole job "
                      f"{used['whole_seconds']} s with its start; Azure's own figure comes a day later")
            elif doc.get("usd_at_most"):
                print(f"  ${doc['usd_per_hour']:.2f} an hour, at most ${doc['usd_at_most']:,.2f}: its --timeout, plus up to "
                      f"{azure_jobs.START_GRACE // 60} minutes to start and to save")
            home = doc.get("into") or doc.get("directory") or doc.get("collected_into")
            if home:
                print(f"  outputs: {home}")
            if doc.get("stdout"):
                sys.stdout.write(doc["stdout"] if doc["stdout"].endswith("\n") else doc["stdout"] + "\n")
            if doc.get("stderr"):
                sys.stderr.write(doc["stderr"])
            if step:
                print(f"  next: {step}")
    state = doc.get("state")
    if verb == "jobs":
        return 1 if state == "unknown" else 0
    if verb in ("job-status", "job-logs", "job-cancel") and state not in ("unknown", "refused"):
        return 0
    if verb == "job-result" and state in colab_runner.ACTIVE_STATES:
        return 7
    return JOB_EXIT_CODES.get(state, 0)


def _one_line(text, most=110):
    text = " ".join((text or "").split())
    return text if len(text) <= most else text[:most - 3] + "..."


def _azure_job(venue, call, key):
    """One azure_jobs call as a job document: a refusal and a failed read each keep the shape `run` prints."""
    try:
        doc = call()
    except azure_jobs.JobRefused as exc:
        doc = {"id": key or "", "state": "refused", "cleanup_status": "none", "reason": str(exc)}
    except azure_jobs.JobError as exc:
        doc = {"id": key or "", "state": "unknown", "reason": f"could not read {venue['name']}: {exc}"}
    return {**doc, "venue": venue["name"]}


# What `run` takes for colab alone, and what does the job on azure, where each would be read and then ignored
_CARDS = "name the card: " + " or ".join(f"--accelerator {n} ({gb} GB)" for n, gb in azure_jobs.GPU_GB.items())
COLAB_ONLY = {
    "--gpu-mem": ("gpu_mem", _CARDS), "--needs": ("needs", _CARDS), "--gpu": ("gpu", _CARDS),
    "--high-mem": ("high_mem", "use --mem, up to 220G beside an A100"), "--platform": ("platform", "every machine is linux-x64: leave it out"),
    "--dataset": ("dataset", "--input takes files and folders of any size"),
    "--checkpoint-id": ("checkpoint_id", "each --output is saved every few minutes: collect it with job-result and give it to the next job as --input"),
    "--checkpoint-gen": ("checkpoint_gen", "see --checkpoint-id"), "--transfer": ("transfer", "--input has no limit: leave it out")}


def azure_run(venue, args, cmd):
    def start():
        given = [(flag, instead) for flag, (name, instead) in COLAB_ONLY.items() if getattr(args, name)]
        if given:
            raise azure_jobs.JobRefused("; ".join(
                f"{', '.join(f for f, i in given if i == instead)}: colab only. Here {instead}" for instead in dict.fromkeys(i for _, i in given)))
        key = azure_jobs.check_key(args.key)
        accelerator, cores, mem = azure_jobs.plan(args.accelerator, args.cores, parse_size(args.mem) / 2**30 if args.mem else None)
        if not 60 <= args.timeout <= azure_jobs.MAX_TIMEOUT:
            raise azure_jobs.JobRefused(f"--timeout {args.timeout} seconds: from 60 seconds to {span(azure_jobs.MAX_TIMEOUT)}")
        longest = args.timeout + azure_jobs.START_GRACE
        ttl = parse_ttl(args.ttl) if args.ttl else longest + azure_jobs.KEEP
        if ttl < longest:
            raise azure_jobs.JobRefused(f"--ttl {args.ttl}: the sweep would delete the job before its --timeout; "
                                        f"at least {span(longest + 60)}, or leave it out")
        rates, errors = azure_job_rates(venue)
        price = azure_jobs.hourly(rates, accelerator, cores, mem)
        errors += azure_live_credit(venue)
        read = next((c for c in live_credit(venue) if c.get("since")), None)
        if not read:
            raise azure_jobs.JobRefused(f"no credit in {pool_file()} says when it began (\"since\"), so what is left of it cannot be "
                                        "read, and use past it is charged to the card")
        if price is None or now() - read.get("read_at", 0) > AZURE_COST_STALE:
            raise azure_jobs.JobRefused(f"no {'price' if price is None else 'reading of the credit left'}, so nothing was started: use past "
                                        "the credit is charged to the card. Try again in a minute. " + "; ".join(errors))
        most = _azure_max_cost(price, args.timeout)
        if errors:
            print(f"compute-pool: READ FAILED  {'; '.join(errors)}", file=sys.stderr)
        owner, expires = check_owner(args.owner) if args.owner else "azure-job", now() + ttl
        session = session_token()
        doc = azure_jobs.submit(tool_argv(venue), {
            "key": key, "argv": cmd, "accelerator": accelerator, "cores": cores, "mem_gb": mem, "image": args.image,
            "inputs": list(args.input or []), "outputs": list(args.output or []), "timeout": args.timeout,
            "save_every": args.save_every, "usd_at_most": most, "usd_per_hour": price, "credit_left": read["unspent"],
            "credit_reserve": round(read["whole"] * AZURE_RESERVE, 2), "lock": f"{lock_path()}.azure-start",
            "region": venue["gpu_jobs"]["region"], "env_group": venue["gpu_jobs"]["group"],
            "group": f"pool-{owner}-{expires}-{secrets.token_hex(3)}",
            "tags": dict(t.split("=", 1) for t in azure_tags(owner, expires, session))}, wait=not args.detach)
        return {**doc, "usd_per_hour": price, "usd_at_most": most}
    return _azure_job(venue, start, args.key)


def _read_gpu(args):
    """`--gpu A100`, as `prices` takes it, means `--accelerator A100` here; `--gpu cuda` says no more than a card does."""
    if not args.gpu:
        return
    if args.gpu.lower() not in ("cuda", "gpu", "tpu"):
        if args.accelerator:
            raise UsageError(f"--gpu {args.gpu} and --accelerator {args.accelerator} both name a card: keep --accelerator")
        args.accelerator, args.gpu = args.gpu.upper(), None
        print(f"compute-pool: reading --gpu {args.accelerator} as --accelerator {args.accelerator}", file=sys.stderr)
    elif args.accelerator and args.accelerator.upper() in azure_jobs.GPUS and args.gpu.lower() != "tpu":
        args.gpu = None


def included(spec, args):
    """Select only before launch. Reuse one quota read and the exact bytes checked for fit."""
    venues = [v for v in _job_venues() if v["adapter"] in ("kaggle", "colab")]
    key = spec["key"]
    route = colab_runner.state_root().parent / "included" / (key + ".json")

    def identity(v):
        return {"venue": v["name"], "adapter": v["adapter"], "account": v.get("account")}

    def bound():
        binding = json.loads(route.read_text())
        for v in venues:
            if identity(v) == binding:
                return v, "already assigned to " + v["name"], None
        raise ValueError("the assigned venue or account changed; no new job started")

    if route.exists():
        return bound()
    previous = [v for v in venues if (kaggle.has_job(colab_runner, v, key) if v["adapter"] == "kaggle"
                                      else colab_runner.has_job(key))]
    if len(previous) > 1:
        raise ValueError("ambiguous job key; name the venue")
    if previous:
        return previous[0], "already submitted", None
    reason = "Kaggle not configured"
    prepared = None
    for v in sorted(venues, key=lambda v: v["adapter"] != "kaggle"):
        if v["adapter"] == "kaggle":
            try:
                if args.transfer:
                    raise ValueError("--transfer is Colab only")
                payload = kaggle.prepare(spec)
                hours = kaggle.quota(v)
                reason = kaggle.fit(payload["card"], spec["timeout"], hours)
                if reason:
                    continue
                prepared = payload, hours
                reason = "fits the weekly quota; private offline script, retained on Kaggle"
            except (kaggle.Unavailable, ValueError) as exc:
                reason = str(exc)
                continue
        else:
            shape = colab_runner.resolve_shape(spec)
            if spec["gpu_mem_bytes"] > shape["vram_gb"] * 2**30 or spec["mem_bytes"] > shape["ram_gb"] * 2**30:
                raise ValueError(f"Colab {shape['shape_name']} has {shape['vram_gb']} GiB per GPU and {shape['ram_gb']} GiB RAM; no included shape fits")
            required = {"cuda": "GPU", "gpu": "GPU", "tpu": "TPU"}.get((spec["gpu"] or "").lower())
            if required and shape["variant"] != required:
                raise ValueError(f"--gpu {spec['gpu']} conflicts with the requested accelerator")
            colab_runner.stage_inputs_tar(spec["inputs"], spec["transfer"])
            reason = f"Kaggle: {reason}; using Colab subscription"
        if not args.plan:
            try:
                colab_runner._publish_exclusive_json(route, identity(v))
            except FileExistsError:
                return bound()
        return v, reason, prepared
    raise ValueError(reason + "; no other included venue")


def cmd_run(args):
    cmd = list(args.command or [])
    if cmd[:1] == ["--"]:
        cmd = cmd[1:]
    if not cmd:
        raise UsageError(f"run needs the command to run, after --. For example:\n  {EXAMPLES['run'][0]}")
    late = [w for w in cmd if w.split("=")[0] in args.own_flags] if (args.command or [])[:1] != ["--"] else []
    if late:  # `run ... train.py --timeout 2h --output r` once started a paid job with 10 minutes and nothing to save
        typed = list(Parser.typed)
        raise UsageError(f"{', '.join(late)} came after the command, so it would go to {cmd[0]} and not to compute-pool. "
                         f"Put compute-pool's flags first, then --, then the command:\n  {EXAMPLES['run'][0]}\n"
                         f"or, if {cmd[0]} is meant to get it:\n  compute-pool {shlex.join([*typed[:len(typed) - len(cmd)], '--', *cmd])}")
    if args.plan and args.venue != "included":
        raise UsageError("--plan is for --venue included; it never starts a job")
    if args.venue != "included" and sets.runs_on(args.venue):
        _read_gpu(args)
        return sets.run_one(args, cmd)
    venue = None if args.venue == "included" else _job_venues(args.venue)[0]
    _read_gpu(args)
    if venue and venue["adapter"] == "azure":
        return _emit_job(azure_run(venue, args, cmd), args.json, "run")
    if args.image or args.save_every:
        raise UsageError("--image and --save-every work on azure only (--venue azure)")
    spec = {
        "key": args.key,
        "argv": cmd,
        "accelerator": args.accelerator,
        "high_mem": args.high_mem,
        "gpu": args.gpu,
        "gpu_mem_bytes": parse_size(args.gpu_mem) if args.gpu_mem else 0,
        "mem_bytes": parse_size(args.mem) if args.mem else 0,
        "cores": args.cores or 1,
        "platform": args.platform,
        "needs": list(args.needs or []),
        "inputs": list(args.input or []),
        "outputs": list(args.output or []),
        "datasets": list(args.dataset or []),
        "checkpoint_id": args.checkpoint_id,
        "checkpoint_gen": args.checkpoint_gen,
        "timeout": args.timeout,
        "transfer": parse_size(args.transfer) if args.transfer else colab_runner.DEFAULT_TRANSFER_BYTES,
        "owner": check_owner(args.owner) if args.owner else "colab-job",
        "ttl_seconds": parse_ttl(args.ttl) if args.ttl else None,
        "session": session_token(),
        "detach": args.detach,
    }
    placement = None
    if venue is None or venue["adapter"] == "kaggle":
        spec["key"] = args.key or secrets.token_hex(12)
        try:
            if not colab_runner.JOB_ID_RE.fullmatch(spec["key"]) or not 1 <= spec["timeout"] <= 86400:
                raise ValueError("use a short alphanumeric job id (also . _ -) and timeout of 1s to 1d")
            if args.cores is not None and args.cores < 1:
                raise ValueError("--cores must be positive")
            checked = []
            for filename in spec["inputs"]:
                supplied = Path(filename)
                resolved = supplied.resolve()
                if supplied.is_symlink() or any(fnmatch.fnmatchcase(part.lower(), pattern)
                                               for part in (*supplied.parts, *resolved.parts) for pattern in sets.LEFT_HOME):
                    raise ValueError("this input must stay home; use a non-sensitive file")
                checked.append(str(resolved))
            spec["inputs"] = checked
            names = [Path(p).name for p in checked] + [colab_runner.safe_filename(n) for n in spec["outputs"]]
            if len({n.casefold() for n in names}) != len(names):
                raise ValueError("input and output names must be distinct, including case")
            if not 1024 <= spec["transfer"] <= colab_runner.MAX_CONTENTS_TRANSFER_BYTES:
                raise ValueError("--transfer must be between 1K and 64M")
            if args.dataset or args.checkpoint_id or args.checkpoint_gen:
                raise ValueError("staged datasets and checkpoints are Colab only: use --venue colab")
            prepared = None
            if args.transfer and venue:
                raise ValueError("--transfer is Colab only")
            if venue is None:
                venue, placement, prepared = included(spec, args)
                if args.plan:
                    return _emit_job({"id": spec["key"], "venue": venue["name"], "state": "planned",
                                      "reason": placement}, args.json)
            if venue["adapter"] == "kaggle":
                if prepared is None:
                    payload = kaggle.prepare(spec)
                    hours = {} if kaggle.has_job(colab_runner, venue, spec["key"]) else kaggle.quota(venue)
                    prepared = payload, hours
                doc = kaggle.submit(colab_runner, venue, spec, *prepared)
                return _emit_job({**doc, "placement": placement}, args.json)
        except (ValueError, OSError, kaggle.Unavailable) as exc:
            return _emit_job({"id": spec["key"], "venue": args.venue, "state": "refused", "reason": str(exc)}, args.json)
    storage = load_storage_config(required=False)
    try:
        doc = colab_runner.submit_job(venue, spec, storage=storage)
    except colab_runner.ColabRefused as exc:
        doc = {"id": args.key or "", "venue": venue["name"], "state": "refused", "reason": str(exc)}
    if placement:
        doc = {**doc, "placement": placement}
    return _emit_job(doc, args.json, "run")


def cmd_jobs(args):
    rows, failed = [], []
    if sets.known():
        rows = [{**d, "reason": d["reason"] or d["summary"]} for d in map(sets.document, sets.known()) if args.venue in (None, d["venue"])]
    venues = [] if sets.runs_on(args.venue) else _job_venues(args.venue)
    for v in venues:
        if v["adapter"] == "kaggle":
            for r in kaggle.records(colab_runner, v):
                doc = kaggle.status(colab_runner, v, r["id"]) if r["state"] == "starting" else r
                rows.append({k: doc.get(k) for k in ("id", "venue", "state", "created", "reason")})
                if doc["state"] == "unknown":
                    failed.append(doc["reason"])
            continue
        if v["adapter"] == "colab":
            for r in colab_runner.list_jobs():
                now_ = colab_runner.job_status(v, r["id"])
                rows.append({**r, "venue": v["name"], "state": now_.get("state"), "reason": now_.get("reason")})
            continue
        doc = _azure_job(v, lambda v=v: {"jobs": azure_jobs.jobs(tool_argv(v))}, None)
        rows += [{**r, "venue": v["name"]} for r in doc.get("jobs") or []]
        failed += [doc["reason"]] if doc.get("state") else []
    doc = {"jobs": sorted(rows, key=lambda r: r.get("created") or 0, reverse=True), "looked_at": ", ".join(v["name"] for v in venues) or args.venue}
    return _emit_job({**doc, "state": "unknown", "reason": "; ".join(failed)} if failed else doc, args.json, "jobs")


JOB_VERBS = {
    "job-status": (lambda v, a: colab_runner.job_status(v, a.key), lambda tool, a: azure_jobs.status(tool, a.key)),
    "job-logs": (lambda v, a: colab_runner.job_logs(v, a.key), lambda tool, a: azure_jobs.logs(tool, a.key)),
    "job-result": (lambda v, a: colab_runner.job_result(v, a.key, a.into), lambda tool, a: azure_jobs.result(tool, a.key, a.into)),
    "job-cancel": (lambda v, a: colab_runner.job_cancel(v, a.key, storage=load_storage_config(required=False)), lambda tool, a: azure_jobs.cancel(tool, a.key)),
}


def _also_a_job(key):
    """"a job on VENUE" when a Colab or Azure job has this name too, or may have it; else None."""
    try:
        venues = _job_venues(None)
    except UsageError:  # none here runs jobs
        return None
    for v in venues:
        if v["adapter"] == "kaggle":
            if kaggle.has_job(colab_runner, v, key):
                return f"a job on {v['name']}"
            continue
        if v["adapter"] == "colab":
            if colab_runner.has_job(key):
                return f"a job on {v['name']}"
            continue
        try:
            if azure_jobs.status(tool_argv(v), key, LOOKUP)["state"] != "unknown":
                return f"a job on {v['name']}"
        except azure_jobs.JobRefused:  # no Azure job can have this name
            continue
        except azure_jobs.JobError as exc:
            return f"perhaps ({exc}) a job on {v['name']}"
    return None


def cmd_job(args):
    if args.key in sets.known() and args.venue in (None, sets.document(args.key)["venue"]):
        other = _also_a_job(args.key) if args.verb == "job-cancel" and args.venue is None else None
        if other:  # deleting the wrong one cannot be undone
            raise UsageError(f"a set and {other} are called {args.key}; say which:\n  compute-pool down {args.key}    (the set)\n"
                             f"  compute-pool job-cancel {args.key} --venue {other.rsplit(' ', 1)[1]}")
        return sets.cmd_job(args)
    if sets.runs_on(args.venue):
        raise UsageError(f"no set or job called {args.key} on {args.venue}: `compute-pool jobs` lists them")
    on_colab, on_azure = JOB_VERBS[args.verb]
    venue, doc = _job_home(args)
    if doc:
        pass
    elif venue["adapter"] == "kaggle":
        try:
            doc = kaggle.job(colab_runner, venue, args)
        except (ValueError, OSError, kaggle.Unavailable) as exc:
            doc = {"id": args.key, "venue": venue["name"], "state": "unknown", "reason": str(exc)}
    elif venue["adapter"] == "azure":
        doc = _azure_job(venue, lambda: on_azure(tool_argv(venue), args), args.key)
    else:
        try:
            doc = {**on_colab(venue, args), "venue": venue["name"]}
        except (FileExistsError, ValueError) as exc:
            doc = {"id": args.key, "venue": venue["name"], "state": "refused", "reason": str(exc)}
    return _emit_job(doc, args.json, args.verb)


def cmd_dataset_put(args):
    storage = load_storage_config(required=True)
    try:
        res = colab_storage.dataset_put(
            storage,
            args.name,
            args.path,
            gzip_compress=args.gzip,
            replace=args.replace,
            note=args.note,
        )
    except colab_storage.StorageRefused as exc:
        raise UsageError(str(exc)) from exc
    except colab_storage.StorageError as exc:
        print(f"compute-pool: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=1))
    else:
        tag = " (deduplicated)" if res.get("deduplicated") else ""
        print(f"{res['name']}  sha256={res['digest'][:16]}  bytes={res['size_bytes']}  files={res['file_count']}{tag}")
    return 0


def cmd_dataset_ls(args):
    storage = load_storage_config(required=True)
    try:
        items = colab_storage.dataset_ls(storage)
    except colab_storage.StorageError as exc:
        print(f"compute-pool: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"bucket": storage["bucket"], "datasets": items}, indent=1))
    else:
        if not items:
            print(f"no staged datasets in gs://{storage['bucket']}")
        for ds in items:
            print(f"{ds.get('name')}  sha256={str(ds.get('digest') or '')[:16]}  "
                  f"bytes={ds.get('size_bytes')}  files={ds.get('file_count')}  {ds.get('created_at') or ''}")
    return 0


def cmd_dataset_show(args):
    storage = load_storage_config(required=True)
    try:
        res = colab_storage.dataset_show(storage, args.name)
    except colab_storage.StorageRefused as exc:
        raise UsageError(str(exc)) from exc
    except colab_storage.StorageError as exc:
        print(f"compute-pool: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=1))
    else:
        print(f"{res['name']}  sha256={res['digest']}  bytes={res['size_bytes']}  files={res['file_count']}  {res.get('gcs_uri', '')}")
    return 0


def cmd_checkpoint_ls(args):
    storage = load_storage_config(required=True)
    try:
        items = colab_storage.checkpoint_ls(storage)
    except colab_storage.StorageError as exc:
        print(f"compute-pool: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({"bucket": storage["bucket"], "checkpoints": items}, indent=1))
    else:
        if not items:
            print(f"no checkpoints in gs://{storage['bucket']}")
        for ck in items:
            gens = ck.get("generations") or []
            print(f"{ck.get('checkpoint_id')}  latest={ck.get('latest_generation')}  "
                  f"generations={len(gens)}  updated={ck.get('updated_at') or ''}")
    return 0


def cmd_checkpoint_show(args):
    storage = load_storage_config(required=True)
    try:
        res = colab_storage.checkpoint_show(storage, args.checkpoint_id)
    except colab_storage.StorageRefused as exc:
        raise UsageError(str(exc)) from exc
    except colab_storage.StorageError as exc:
        print(f"compute-pool: {exc}", file=sys.stderr)
        return 1
    if res is None:
        raise UsageError(f"checkpoint {args.checkpoint_id!r} not found in gs://{storage['bucket']}")
    if args.json:
        print(json.dumps(res, indent=1))
    else:
        print(f"{res['checkpoint_id']}  latest={res.get('latest_generation')}")
        for g in res.get("generations") or []:
            print(f"  {g['generation']}  sha256={g['sha256'][:16]}  bytes={g['size_bytes']}  "
                  f"files={g['file_count']}  job={g.get('job_id')}  {g.get('committed_at', '')}")
    return 0


def cmd_checkpoint_pull(args):
    storage = load_storage_config(required=True)
    try:
        res = colab_storage.checkpoint_pull(storage, args.checkpoint_id, args.into, generation=args.gen)
    except (colab_storage.StorageRefused, FileExistsError) as exc:
        raise UsageError(str(exc)) from exc
    except colab_storage.StorageError as exc:
        print(f"compute-pool: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(res, indent=1))
    else:
        print(f"{res['checkpoint_id']}@{res['generation']} -> {res['directory']} "
              f"(sha256={res['sha256'][:16]}, files={res['file_count']})")
    return 0


def _colab_rpc():
    req = json.loads(sys.stdin.read() or "{}")
    try:
        venue = _colab_venue(req.get("venue_name"))
        storage = load_storage_config(required=False)
        res = colab_runner.rpc_dispatch(venue, req["op"], req.get("payload") or {}, storage=storage)
    except (UsageError, colab_runner.ColabRefused, FileExistsError, ValueError) as exc:
        print(json.dumps({"state": "refused", "reason": str(exc)}))
        return 0
    except colab_runner.ColabError as exc:
        print(json.dumps({"state": "unknown", "reason": str(exc)}))
        return 0
    print(json.dumps(res))
    return 0


# The first line of each is what a usage error shows: a whole command that works once the names are changed
EXAMPLES = {
    "up": ["compute-pool up liver --gpu RTX_PRO_6000 --at-least 2 --disk 350 --setup ./prepare.sh",
           "compute-pool up arena --cores 256 --idle 10m"],
    "each": ["compute-pool each seeds seeds.txt --gpu-mem 24 --count 24 --kit ./kit --out runs --timeout 20m -- ./search --seed {}",
             "compute-pool each solve cases.txt --cores 256 --per 4cores --kit ./solver --setup 'make -j' --out solved -- ./solve {}"],
    "split": [split.EXAMPLE],
    "wait": ["compute-pool wait seeds"],
    "down": ["compute-pool down liver"],
    "prices": ["compute-pool prices --gpu A100", "compute-pool prices --cores 64 --mem 128"],
    "stamp": ["compute-pool stamp --owner my-job --ttl 3h --venue vast"],
    "label": ["compute-pool label vast 12345678 --owner my-job --ttl 3h"],
    "run": ["compute-pool run --venue azure --key train-1 --accelerator A100 --timeout 2h --input train.py --output results -- python3 train.py",
            "compute-pool run --venue included --accelerator T4 --timeout 20m --input train.py --output score -- python3 train.py",
            "compute-pool run --venue colab --key train-1 --accelerator T4 --timeout 30m --input train.py --output model.pt -- python3 train.py"],
    "job-status": ["compute-pool job-status train-1"],
    "job-logs": ["compute-pool job-logs train-1"],
    "job-result": ["compute-pool job-result train-1 --into train-1-out"],
    "job-cancel": ["compute-pool job-cancel train-1"],
}
# Verbs agents try that are spelled otherwise here
MEANT = {"logs": "job-logs", "log": "job-logs", "result": "job-result", "results": "job-result", "collect": "job-result",
         "fetch": "job-result", "cancel": "job-cancel", "stop": "job-cancel", "kill": "job-cancel", "rent": "up", "create": "up", "map": "each", "destroy": "down", "job": "job-status",
         "list": "ls", "ps": "jobs", "venues": "status", "credit": "status", "submit": "run", "start": "run", "price": "prices",
         "search": "prices"}


class Parser(argparse.ArgumentParser):
    """argparse, with errors that end in the command to type. Its own print every flag and no example."""

    typed = ()
    trying = False

    @staticmethod
    def works(words):
        """Whether these words are a command this takes."""
        Parser.trying = True
        try:
            return not build_parser().parse_known_args(words)[1]
        except SystemExit:
            return False
        finally:
            Parser.trying = False

    def error(self, message, meant=None):
        """`meant` is what was typed with the slip corrected; without one that works, a whole example is shown."""
        if Parser.trying:
            raise SystemExit(2)
        verb, typed = self.prog.split()[-1] if " " in self.prog else None, list(Parser.typed)
        says = f"{self.prog}: {message}"
        wrong = re.match(r"argument verb: invalid choice: '([^']*)'", message)
        if wrong:
            verbs = list(self._subparsers._group_actions[0].choices)
            verb = MEANT.get(wrong[1]) or next(iter(difflib.get_close_matches(wrong[1], verbs, 1, 0.6)), None)
            says = f"compute-pool: there is no {wrong[1]!r}" + ("" if verb else f". It has: {', '.join(verbs)}")
            real = next((w for w in typed if w in verbs), None)
            if typed[0].startswith("-") and real:  # `--venue azure jobs`: the flag's value was read as the verb
                at, verb, says = typed.index(real), real, "compute-pool: flags go after the verb"
                meant = [real, *typed[:at], *typed[at + 1:]]
            elif verb and typed.count(wrong[1]) == 1:
                meant = [verb if w == wrong[1] else w for w in typed]
            if verb == "job-cancel":
                says += "; a job ends with job-cancel and its name, a machine you rented with its venue's own tool"
        elif message.startswith("the following arguments are required: verb"):
            says = f"compute-pool needs one of: {', '.join(self._subparsers._group_actions[0].choices)}"
        elif message.startswith("the following arguments are required: key"):
            says = f"{self.prog} needs the job's name (its --key); `compute-pool jobs` lists them"
        elif "one of the arguments --cores --gpu is required" in message:
            says = f"{self.prog} needs --gpu NAME, --cores N for CPU work, or both for one machine that does both jobs"
            if len(typed) == 2 and not typed[1].startswith("-"):
                meant = ["prices", "--cores" if typed[1].isdigit() else "--gpu", typed[1]]
        meant = meant if meant and meant != typed and Parser.works(meant) else None
        lines = [says] + ([f"  did you mean: compute-pool {shlex.join(meant)}"] if meant else [
            f"  for example: {e}" for e in EXAMPLES.get(verb, [])[:2 if verb == "prices" else 1]])
        lines.append(f"  every flag: compute-pool {verb + ' ' if verb else ''}--help")
        print("\n".join(lines), file=sys.stderr)
        raise SystemExit(2)

    one_of = ()

    def parse_known_args(self, args=None, namespace=None):
        parsed, rest = super().parse_known_args(args, namespace)
        if self.one_of and all(getattr(parsed, name) is None for name in self.one_of):  # argparse can only ask for exactly one
            self.error("one of the arguments " + " ".join(f"--{name}" for name in self.one_of) + " is required")
        return parsed, rest

    def parse_args(self, args=None, namespace=None):
        Parser.typed = args = list(sys.argv[1:] if args is None else args)
        command = None
        if args[:1] in (["each"], ["split"]) and "--" in args:  # argparse would give everything after the file to the command
            command = args[args.index("--") + 1:]
            args = args[:args.index("--")]
        found, extra = self.parse_known_args(args, namespace)
        if command:
            found.command = command
        if extra:
            verb = self._subparsers._group_actions[0].choices[found.verb]
            flags = [f for f in verb._option_string_actions if f.startswith("--")]
            # never the opposite of what was typed, and never the flag that destroys: that one is typed in full or not at all
            near = {w: None if re.match("--(no|not|dont|without)-", w) else next((
                f for f in difflib.get_close_matches(w.split("=")[0], flags, 1, 0.7) if f != "--apply"), None) for w in extra if w.startswith("-")}
            fixed = list(args)
            for w, flag in near.items():
                fixed[fixed.index(w)] = (flag or "") + w[len(w.split("=")[0]):]  # the first one: a later one is the command's own
            at = args.index(found.verb)
            fixed = [found.verb, *fixed[:at], *fixed[at + 1:]]  # flags go after the verb
            verb.error(f"does not take {' '.join(extra)}" + (" before the verb" if set(extra) <= set(args[:at]) else ""),
                       fixed if near and all(near.values()) else None)
        return found


def _seconds(text):
    """A time as `--ttl` takes it (45m, 2h, 1h30m, 2d), or plain seconds."""
    if text.isdigit():
        return int(text)
    try:
        return duration(text, "time")
    except UsageError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a time: use 45m, 2h, 1h30m, 2d, or seconds") from None


def _positive_seconds(text):
    seconds = _seconds(text)
    if seconds < 1:
        raise argparse.ArgumentTypeError("must be more than zero")
    return seconds


def _job_parser(sub, verb, help_, **more):
    s = sub.add_parser(verb, help=help_, description=help_[0].upper() + help_[1:] + ".", **more)
    s.add_argument("key", help="the job's name: the --key it was started with (`compute-pool jobs` lists them)")
    s.add_argument("--venue", help="colab, kaggle, azure or vast; without it, whichever has the job")
    s.add_argument("--json", action="store_true", help="the whole record, as JSON")
    s.set_defaults(fn=cmd_job)
    return s


def _set_parsers(sub):
    """The verbs of a compute set. `up` and `each` say what it is made of in the same words."""
    def more(verb, help_, fn, text):
        s = sub.add_parser(verb, help=help_, formatter_class=argparse.RawDescriptionHelpFormatter, description=text,
                           epilog="for example:\n  " + "\n  ".join(EXAMPLES[verb]))
        s.add_argument("name", help="the set's name: lowercase letters, digits and '-'")
        s.add_argument("--json", action="store_true")
        s.set_defaults(fn=fn)
        return s

    def made_of(s):
        g = s.add_argument_group("the machines", "asked for once; a second `up` or `each` may leave them out or change them")
        g.add_argument("--gpu", metavar="CARD", help="only these cards, such as RTX_5090,RTX_4090; without it, --gpu-mem chooses among all. The one that should be cheapest for the work is bought, "
                       "and the pieces it times correct the choice")
        g.add_argument("--count", type=_positive_int, metavar="N", help="with --gpu: cards in all (default 1)")
        g.add_argument("--cores", type=_positive_int, metavar="N", help="CPU threads in all; with --gpu, minimum usable CPU threads per new machine")
        g.add_argument("--at-least", dest="at_least", type=_positive_int, metavar="N", help="cards or threads each machine must have (default 1 card, or 16 threads)")
        g.add_argument("--mem", type=_positive_float, metavar="GB", help="memory each machine must have")
        g.add_argument("--gpu-mem", dest="gpu_mem", type=_positive_float, metavar="GB", help="memory each card must have. Alone it is the best way to ask: any current card with that much, by price for the work")
        g.add_argument("--disk", type=_positive_int, metavar="GB", help="disk on each machine (default 40)")
        g.add_argument("--image", help="vast: the container image (default PyTorch with CUDA for cards, else Ubuntu 24.04)")
        g.add_argument("--venue", help="vast (default), or azure for CPU machines on the credit")
        g.add_argument("--max-price", dest="max_price", type=_positive_float, metavar="USD", help="most to pay an hour for one card or thread (default: 1.5 times the first, more for a faster card, 2 on azure)")
        g.add_argument("--datacenter", action="store_true", help="vast: only hosts in a certified datacenter, for data that is not ours to show")
        g.add_argument("--unverified", action="store_true", help="vast: also hosts vast has not checked")
        g = s.add_argument_group("what is on them, and for how long")
        g.add_argument("--kit", metavar="FOLDER", help="copied to ~/kit on each machine; commands start there")
        g.add_argument("--setup", metavar="CMD|FILE", help="run once on each machine, in ~/kit, before anything else: installs go here, since units start together and share the machine's folders")
        g.add_argument("--idle", metavar="TIME", help="stop a machine that did nothing for this long, and keep its disk 24 h (default 15m, or 5m on a set that has run a list; `off` never)")
        g.add_argument("--for", dest="for_", metavar="TIME", help="end the set after this long, whatever it is doing (default 3d)")
        g.add_argument("--owner", metavar="NAME", help="who it is for, on the labels (default: the set's name)")
        s.add_argument("--detach", action="store_true", help="return at once; `wait` picks it up again. The set goes on without this shell either way")

    s = more("up", "rent machines and keep them for as long as they are used", sets.cmd_up,
             "Rent a set of machines and keep it at its size. Returns when the first is ready, with the ssh config to reach them;\n"
             "the rest follow once that one works. Typed again it starts what was stopped, or changes the set.")
    made_of(s)
    s = more("each", "run a list of commands on rented machines and bring every result home", sets.cmd_each,
             "Run one command for each line of a file, spread over a set of machines. The same line with the same kit is never run\n"
             "twice, so the same command typed again picks up where it stopped. A set made by `each` is ended when the list is done;\n"
             "one made by `up` is kept. Start it in the background: it returns when there is something to act on.\n\n"
             "A unit starts in ~/kit and writes to $OUT, which comes home as --out/<line>/ with its log and exit status (rc).\n"
             "What it keeps in $OUT/save comes home every 2 minutes while it runs, and is there again if it has to start elsewhere.")
    s.add_argument("units", nargs="?", help="a file with one unit a line, or -. The line replaces {} in the command given after --, or follows it; "
                   "without a command each line is one, and without a file the command runs once")
    s.add_argument("--out", metavar="FOLDER", help="where results go (default NAME-out)")
    s.add_argument("--per", metavar="SHARE", help="what one unit takes: 1gpu, 0.5gpu, 4cores (default 1gpu, or 1core)")
    s.add_argument("--split", type=_positive_int, metavar="N", help="try N cases at once within --per; each line names a batch file in --kit (see split --help)")
    s.add_argument('--trial-threads', type=int, metavar='N', help='with --split: try N total threads per unit (default: auto on visible Linux SMT; 0 disables)')
    s.add_argument("--check", metavar="FILE", help="with --split: executable in the kit that measures useful work per case")
    s.add_argument('--challenger', metavar='FILE', help='with --split: try this alternate executable in the kit if neither pilot makes progress')
    s.add_argument('--cold', action='store_true', help='with --split: ignore past trials and do not update them')
    s.add_argument("--timeout", type=_positive_seconds, metavar="TIME", help="the most one unit may run (default 6h)")
    s.add_argument("--tries", type=_positive_int, metavar="N", help="runs of a unit that exits with an error (default 2)")
    made_of(s)
    s.set_defaults(command=[])  # after --; Parser.parse_args takes it off first
    more("wait", "return when a set is ready, done, stopped or failed", sets.cmd_wait, "Print what happens to a set, and return when it is ready, done, stopped or failed.")
    more("down", "end a set: its machines and their disks", sets.cmd_down, "Delete a set's machines with their disks. Results already home stay.")


def build_parser():
    p = Parser(prog="compute-pool", description=__doc__.split("\n\n")[0],
               formatter_class=argparse.RawDescriptionHelpFormatter,
               epilog=f"""a job, start to finish (Colab's subscription, or a GPU on the Azure credit):
  compute-pool prices --gpu A100                  what is paid for already, then cash
  {EXAMPLES['run'][0].replace(' --input', chr(92) + chr(10) + '      --input').replace('--timeout 2h', '--timeout 2h --detach ')}
  compute-pool job-status train-1                 each answer ends with the next command
  compute-pool job-result train-1 --into train-1-out

exit status: 0 done, or still going; 1 a venue could not be read (the rest is printed); 2 the command was wrong;
  a job: 4 refused, 5 every GPU is taken, 6 its command failed, 7 cut off, cancelled, unknown, or not finished when asked for its result
guide: harness/data-source-clis.md, section compute-pool""")
    sub = p.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("status", help="every venue: usable today?, tool, credit and expiry, allowed use, missing steps")
    s.add_argument("--json", action="store_true")
    s.add_argument("--offline", action="store_true", help="skip live balance reads")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("ls", help="live exposure by campaign; --days N adds posted charges and saved outcomes")
    s.add_argument("--days", type=int, choices=range(1, 8), metavar="N",
                   help="also read posted Vast and Azure usage over 1–7 UTC days including today")
    s.add_argument("--venue")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_ls)
    s = sub.add_parser("prices", help="cheapest live offers for one GPU, or for a number of CPU threads, beside the credit held")
    s.one_of = ("cores", "gpu")
    s.add_argument("--cores", type=_positive_int, metavar="N",
                   help="CPU work: machines with N threads or more, by price per thread-hour; with --gpu, one machine for a GPU job and a CPU job")
    s.add_argument("--mem", type=_positive_float, default=0, metavar="GB", help="with --cores: at least this much memory")
    s.add_argument("--gpu", help="H100, H200, B200, A100, L40S, RTX4090, RTX5090, G4, L4, T4, or one vast gpu_name "
                   "(Azure also reads T4, A10, V100, MI300X)")
    s.add_argument("--venue")
    s.add_argument("--limit", type=_positive_int, default=3, help="offers per venue and tier (default 3)")
    s.add_argument("--duration", type=_positive_seconds, metavar="TIME", help="compare the same run time instead of unit prices, e.g. 2h")
    s.add_argument("--download-gb", type=_download_gb, default=0, help="with --duration: input downloaded once per Vast machine")
    s.add_argument("--bid-yield", type=float, help="with --gpu and --duration: saved work per paid hour on Vast bids / on-demand, including restarts")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_prices)
    s = sub.add_parser('outcome', help='price checked progress on a Vast rental, including one rented by hand',
                       description='Save a complete, locally checked snapshot for one instance. Replaces its previous snapshot. '
                       'Use only work attributable to this rental, never a shared score. No network or provider writes.')
    s.add_argument('instance', help='numeric Vast instance ID, not the offer or physical host')
    s.add_argument('scores', help='local JSON object of case name to gain over the fixed target (or - for stdin)')
    s.add_argument('--since', required=True, help='first rental day, UTC YYYY-MM-DD')
    s.add_argument('--target', required=True, help='version identifying the starts, checker and units')
    s.add_argument('--build', required=True, help='solver version or digest')
    s.add_argument('--json', action='store_true')
    s.set_defaults(fn=cmd_outcome)
    s = sub.add_parser('pull', help='bring a Vast directory home with its origin, before merging answers')
    pull.arguments(s)
    s.set_defaults(fn=cmd_pull)
    s = sub.add_parser("stamp", help="the owner/expiry labels to pass when creating a machine")
    s.add_argument("--owner", required=True)
    s.add_argument("--ttl", required=True, help="45m, 3h, 1h30m, 2d")
    form = s.add_mutually_exclusive_group()
    form.add_argument("--venue", choices=("vast", "nebius", "modal", "aws"), help="print only that venue's label (Modal: the app name; AWS: for --tag-specifications), for --label \"$(...)\"")
    form.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_stamp)
    s = sub.add_parser("label", help="write owner/expiry onto an existing machine")
    s.add_argument("venue")
    s.add_argument("id")
    s.add_argument("--owner", required=True)
    s.add_argument("--ttl", required=True)
    s.add_argument("--kind", choices=("instance", "disk"), default="instance",
                   help="Nebius only; an Azure id (group or resource) names its own kind")
    s.set_defaults(fn=cmd_label)
    s = sub.add_parser("sweep", help="resources past their own expiry label; --apply destroys them, or on AWS stops machines and deletes snapshots")
    s.add_argument("--venue")
    s.add_argument("--apply", action="store_true")
    s.add_argument("--grace", default="0", help="leave a resource alone until this long past its expiry "
                   "(30m, 1h; default 0), so an overrunning job can finish or be renewed with `label`")
    s.add_argument("--tell-idle", action="store_true", help="with --apply: tell the chat that rented a vast machine when the machine does "
                   "nothing at two sweeps in a row, and keep a record of use for `ls --days`; ends nothing")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_sweep)
    _set_parsers(sub)
    split.arguments(sub.add_parser("split", help="try sharing CPUs on checked cases and finish with the cheaper setting (no rental)"))
    s = sub.add_parser("run", help="run a command on a GPU for a limited time: Kaggle, Colab, the Azure credit, or a rented machine",
                       formatter_class=argparse.RawDescriptionHelpFormatter,
                       description="Run a command on a rented GPU for a limited time, bring back its files, and release the machine. "
                                   "Nothing outside can call the job: a model server and the script that calls it go in one job.",
                       epilog="for example:\n  " + "\n  ".join(EXAMPLES["run"]))
    s.add_argument("--venue", default="colab", help="colab (default), kaggle, azure or vast. included: private offline Kaggle first, then Colab subscription before launch only. Kaggle retains code, inputs and results")
    s.add_argument("--plan", action="store_true", help="show how --venue included would route this command without uploading or starting it")
    s.add_argument("--key", metavar="NAME", help="names the job for job-status, job-logs and job-result; the same name never starts it twice")
    s.add_argument("--accelerator", metavar="CARD", help="kaggle: T4 (two), TPUV5E8. colab: H100, G4, A100, L4, T4, V5E1, V6E1 (TPUs), CPU. azure: A100 (80 GB), T4 (16 GB). vast: any card `prices` knows")
    s.add_argument("--timeout", type=_seconds, default=600, metavar="TIME",
                   help="the most the command may run: 45m, 2h, 1d, or seconds (default 10m; colab up to 1d, azure up to 6d)")
    s.add_argument("--input", action="append", default=[], metavar="PATH",
                   help="a file the command finds in its working folder; repeatable. azure also takes folders; colab at most 64 MiB, kaggle 512 KiB in all")
    s.add_argument("--output", action="append", default=[], metavar="PATH", help="a file the command writes, to bring back; repeatable. azure also takes folders")
    s.add_argument("--detach", action="store_true", help="return once it is started; it goes on without this shell either way")
    s.add_argument("--cores", type=int, metavar="N", help=f"CPU threads (azure: {azure_jobs.CORES} unless you say)")
    s.add_argument("--mem", metavar="SIZE", help="memory, such as 64G")
    s.add_argument("--owner", metavar="NAME", help="who it is for, on the machine's label")
    s.add_argument("--ttl", metavar="TIME", help="when the sweep may delete it; the default leaves room after --timeout")
    s.add_argument("--json", action="store_true", help="the whole record, as JSON")
    g = s.add_argument_group("azure only")
    g.add_argument("--image", help="a public container image with python3 (default: PyTorch with CUDA)")
    g.add_argument("--save-every", dest="save_every", type=_positive_seconds, metavar="TIME",
                   help=f"how often the --output paths are saved while the job runs (default {azure_jobs.SAVE_EVERY // 60}m)")
    g = s.add_argument_group("colab only")
    g.add_argument("--gpu", help="cuda or tpu: the smallest that fits, instead of --accelerator")
    g.add_argument("--gpu-mem", dest="gpu_mem", metavar="SIZE", help="at least this much GPU memory, such as 40G")
    g.add_argument("--high-mem", action="store_true", help="the card's larger machine")
    g.add_argument("--platform", help="linux-x64 is the only one")
    g.add_argument("--needs", action="append", default=[], help="a GPU architecture the program needs, such as sm_90a; repeatable")
    g.add_argument("--dataset", action="append", default=[],
                   help="staged immutable dataset NAME or NAME@SHA_PREFIX streamed via curl into $HOV_DATASETS_DIR/<NAME>")
    g.add_argument("--checkpoint-id", dest="checkpoint_id",
                   help="checkpoint family id; restores latest generation into $HOV_CHECKPOINT_IN and commits $HOV_CHECKPOINT_OUT when the command ends. "
                        "In a run over half an hour, touch $HOV_CHECKPOINT_OUT/.complete once its files are good to resume from, and from then on replace each "
                        "file whole (write a new one, then rename it): they are "
                        "uploaded every 15 minutes, and the last upload is kept if Colab takes the machine away")
    g.add_argument("--checkpoint-gen", dest="checkpoint_gen",
                   help="pin a specific prior generation to restore (requires --checkpoint-id)")
    g.add_argument("--transfer", metavar="SIZE", help="refuse more --input than this (default and most: 64M)")
    s.add_argument("command", nargs=argparse.REMAINDER, help="after --: the command and its arguments")
    s.set_defaults(fn=cmd_run, own_flags=tuple(f for f in s._option_string_actions if f.startswith("--") and f != "--help"))
    s = sub.add_parser("jobs", help="every job of `run`, on every venue, newest first")
    s.add_argument("--venue", help="one venue; without it, all")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_jobs)
    _job_parser(sub, "job-status", "where one job stands, and the command to type next")
    _job_parser(sub, "job-logs", "what one job has printed so far")
    _job_parser(sub, "job-result", "bring one job's --output files home, checked by SHA-256").add_argument(
        "--into", metavar="FOLDER", help="a new folder for them; without it nothing is collected")
    _job_parser(sub, "job-cancel", "stop a job (Kaggle: manual stop link); azure saves its outputs first")
    s = sub.add_parser("dataset-put", help="package and upload an immutable content-addressed dataset to staging storage")
    s.add_argument("name")
    s.add_argument("path")
    s.add_argument("--gzip", action="store_true", help="compress archive with gzip (default uncompressed tar for fast streaming)")
    s.add_argument("--replace", action="store_true", help="update manifest when name exists with a different digest (old blob stays intact)")
    s.add_argument("--note", help="provenance note stored in the dataset manifest")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_dataset_put)
    s = sub.add_parser("dataset-ls", help="list immutable staged datasets")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_dataset_ls)
    s = sub.add_parser("dataset-show", help="show manifest for one staged dataset")
    s.add_argument("name")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_dataset_show)
    s = sub.add_parser("checkpoint-ls", help="list generation-manifest checkpoint families")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_checkpoint_ls)
    s = sub.add_parser("checkpoint-show", help="show all committed generations for one checkpoint family")
    s.add_argument("checkpoint_id")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_checkpoint_show)
    s = sub.add_parser("checkpoint-pull", help="download and SHA-256-verify a committed checkpoint generation into a new directory")
    s.add_argument("checkpoint_id")
    s.add_argument("--into", required=True)
    s.add_argument("--gen", help="specific generation id (default: latest committed generation)")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_checkpoint_pull)
    return p


def main(argv=None):
    os.environ["VASTAI_NO_HINT"] = "1"  # the wrapper's advice to come here first
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["_nebius-dump"]:
        return nebius_dump(argv[1])
    if argv[:1] == ["_keep"]:
        return sets.keep(argv[1])
    if argv[:1] == ["_advise"]:
        return 0 if advise(argv[1]) else 1
    if argv[:1] == ["_azure-sets"]:
        return sets.azure_sets_dump()
    if argv[:1] == ["_azure-dump"]:
        return azure_dump()
    if argv[:1] in (["_azure-cost"], ["_azure-breakdown"]):
        return azure_cost(argv[1], breakdown=argv[0] == "_azure-breakdown")
    if argv[:1] == ["_modal-dump"]:
        return modal_dump(argv[1:])
    if argv[:1] == ["_colab-rpc"]:
        return _colab_rpc()
    try:
        try:
            args = build_parser().parse_args(argv)
            return args.fn(args)
        finally:
            sys.stdout.flush()
    except UsageError as exc:
        print(f"compute-pool: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:  # the reader, such as `head`, has all it wanted
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
