"""Compute sets: a named group of rented machines that is bought, watched and ended for you.

`compute-pool up NAME` keeps a set at its size and prints how to reach it. `compute-pool each NAME`
runs a list of commands on it and brings every result home. One process per set, the keeper, does
the work: it reads what is wanted (spec.json), what the vendor says exists, and what each machine
says it did, and takes the next step. It can be killed at any point and started again.

What is true, and where it is written:
  which machines exist        the vendor's own list, by the set's name in each machine's label
  who owns one, and its end   the same label: a lease the keeper renews while it has a use for it
  which units are finished    a folder in --out with rc in it; it appears only once it is whole
  what was asked for          <state>/sets/NAME/spec.json, written by the commands
  everything else             <state>/sets/NAME/state.json, written by the keeper, and rebuildable

Rules that came from rentals that went wrong:
  - one machine first; the rest are bought when its setup and first unit have worked
  - a create is asked once. Its answer can be lost, and a refused one can still leave a machine, so
    the attempt is written down first and the vendor's list decides
  - a failed or empty read ends nothing; when every machine is silent at once, the fault is here
  - a machine someone keeps is stopped, never deleted, until they say `down`: its disk may be the only copy
  - a rented host is a stranger: what it answers is checked, and it names no path here
"""
import contextlib
import copy
import fcntl
import hashlib
import json
import math
import os
import random
import re
import secrets
import shlex
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
from pathlib import Path
from types import SimpleNamespace

pool = None  # compute_pool, which sets this when it loads us: vendor calls, labels and prices live there

RUNNER = Path(__file__).resolve().parent / "compute_runner.py"
SSH = os.environ.get("COMPUTE_SETS_SSH", "ssh")
RUSH = float(os.environ.get("COMPUTE_SETS_RUSH", "1"))  # tests divide every wait by it
KEY = "~/.ssh/vastai_ed25519"  # the agents' key: on the vast.ai account, and put on each Azure machine

LEASE = 2 * 3600          # what a machine in use is labelled with; the sweep ends it when nobody renews
CARD_IMAGE = "vastai/pytorch:cuda-12.8.1-auto"  # what a 50-series card needs, and older ones run
DISK_KEPT = 24 * 3600     # how long a stopped machine keeps its disk
IDLE_AFTER_LIST = 300     # the next list starts what it needs by itself. On a day of real demand 5 minutes cost 16% less than 15
STUCK = 3600              # a stopped machine whose cards went to someone else is asked for again after this long
BOOT_LIMIT = 15 * 60      # from bought, or started again, to answering
SILENT_LIMIT = 25 * 60    # a machine with units that has not answered for this long is replaced
ALL_SILENT = 3600         # when none of several answers it may be this side: after this long they are stopped, not deleted
LEFT_ALONE = 6 * 3600     # a machine without units that has not answered for this long is stopped; the machine itself does the same
WORTH = 3600              # a result home shows that a machine was worth its price; so does answering for this long when there is no list
SETTLE = 240              # a create without an answer may appear in the list this much later
LIST_AGE = 40             # every keeper on this host shares one read of each vendor
CUT_WAIT = 10 * 60        # a machine its host stopped may come back
PROVE_WAIT = 5 * 60       # a first unit that runs this long has shown enough
AT_ONCE = 8               # creates in one round
WORTH_A_WORD = 1          # dollars of running work worth a message to its chat
TRIES = 2                 # runs of a unit that exits with an error
HOME_LIMIT = 10 * 60      # results that cannot be written here: after this, machines with nothing to run are stopped
DOUBT = 15 * 60           # a list in which everything of ours is missing at once is believed after this long
LOSSES = 4                # machines a unit may lose before it is taken for the cause
BROKE = 0.5               # vast stops everything at about zero
CREDIT_AGE = 600          # Azure's cost report moves a few times a day, and what is kept back covers the rest
FINAL = ("succeeded", "failed", "timeout", "cancelled", "ended")
LIVE = ("buying", "booting", "ready", "cut")

COMING = ("-a", "--no-links", "--no-D", "--chmod=Du+rwx,Fu+rw,go-w", "-r", "--files-from=-")  # how results are copied home

# Not put on a rented machine: its host can read everything there
LEFT_HOME = (".git", "__pycache__", ".venv", "node_modules", ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ecdsa*",
             "id_ed25519*", ".secrets", "credentials.json", ".aws", ".ssh", ".gnupg", ".kube", ".docker", ".netrc", ".npmrc", ".pypirc", ".git-credentials")
# Rough speed of one thread, to choose the first machine; after that the job's own units decide.
# Offers of one CPU differ more in price than these differ in speed.
SPEEDS = ((r"\bPhi\b", .15), (r"EPYC 9\d\d5", 1.3), (r"EPYC 9", 1.1), (r"EPYC 7\w\w3", .9), (r"EPYC 7\w\w2", .75), (r"EPYC", .6),
          (r"Ryzen \w+ (?:PRO )?[79]\d{3}|Threadripper.* [79]\d{3}", 1.3), (r"Ryzen|Threadripper", .9), (r"i[579]-1[2-9]", 1.1),
          (r"E5-.*v2", .5), (r"E5-.*v3", .55), (r"E5-", .6), (r"Gold|Platinum|Silver", .65))


def thread_speed(cpu):
    return next((v for p, v in SPEEDS if re.search(p, cpu, re.I)), .6)


def root():
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base) if base else Path.home() / ".local/state") / "compute-pool" / "sets"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(f"{path.name}.{os.getpid()}.new")
    with open(fresh, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    fresh.replace(path)


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def clear(path):
    """Delete a folder of ours, folders without write permission in it included."""
    if path.is_symlink() or path.is_file():
        return path.unlink()
    for folder, _, _ in os.walk(path):
        with contextlib.suppress(OSError):
            os.chmod(folder, 0o700)
    if path.exists():
        shutil.rmtree(path)


def exit_status(folder):
    """What a unit's folder says it ended with; None when it is not there or not whole."""
    try:
        return int((folder / "rc").read_text().strip() or 1)
    except (OSError, ValueError):
        return None


@contextlib.contextmanager
def held(path, wait=True):
    """An exclusive lock on a file, given as that file; False when it is taken and `wait` is false."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        yield f


class Home:
    """The files of one set on this machine."""

    def __init__(self, name):
        self.name, self.dir = name, root() / name
        self.ssh_config = self.dir / "ssh"

    def spec(self):
        return read_json(self.dir / "spec.json")

    def state(self):
        """What the keeper last wrote. One that cannot be read counts as none: the keeper rebuilds it."""
        try:
            return read_json(self.dir / "state.json") or {}
        except ValueError:
            return {}

    def units(self, spec):
        """{uid: (folder name, command, exit status or None, whether the last command named it)} of everything
        asked for, in that order. What is above line `from` of the file counts only if it succeeded: its kit was
        changed since, or nothing in its list worked."""
        found, listing = {}, spec.get("list")
        with contextlib.suppress(FileNotFoundError), open(self.dir / "units.jsonl", encoding="utf-8") as f:
            for i, line in enumerate(f) if listing else []:
                with contextlib.suppress(ValueError):  # a line cut short by a crash was never confirmed to anyone
                    uid, folder, cmd = json.loads(line)
                    rc = exit_status(Path(listing["out"]) / folder)
                    if rc == 0 or i >= listing["from"]:
                        found[uid] = (folder, cmd, rc, i >= listing["at"])
        return found

    def typed(self, spec):
        """The result folders of the last list that was typed, dropped or not."""
        found, listing = {}, spec.get("list")
        with contextlib.suppress(FileNotFoundError), open(self.dir / "units.jsonl", encoding="utf-8") as f:
            for i, line in enumerate(f) if listing else []:
                if i >= listing["typed"]:
                    with contextlib.suppress(ValueError):
                        found[json.loads(line)[1]] = True
        return [Path(listing["out"]) / folder for folder in found]

    def lines(self):
        try:
            with open(self.dir / "units.jsonl", encoding="utf-8") as f:
                return sum(1 for _ in f)
        except FileNotFoundError:
            return 0

    def kept(self):
        """Whether a keeper is running."""
        with held(self.dir / "keeper.lock", wait=False) as free:
            return not free

    def log(self, text):
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / "log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%m-%d %H:%M:%S', time.gmtime())}Z  {text}\n")


def tag(spec, nonce):
    return f"{spec['name']}.{spec['uid']}.{nonce}"


def read_tag(text):
    """(set name, set id, attempt), or None for a machine of no set."""
    parts = (text or "").split(".")
    return tuple(parts) if len(parts) == 3 and all(parts) else None


# What a keeper needs of one: offers, create, listed, start, stop, destroy, renew, broke, room.
# create answers "yes", "no" or "unknown"; listed raises RuntimeError when it could not be read.

def between_keepers():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "compute-pool"


def shared(name, age, read):
    """One read for every keeper on this host, at most `age` seconds old."""
    base = between_keepers()
    path = base / f"{name}.json"
    with held(base / f"{name}.lock"):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            kept = json.loads(path.read_text(encoding="utf-8"))
            if 0 <= time.time() - kept["at"] < age / RUSH:
                return kept["value"], kept["at"]
        at = time.time()
        value = read()
        write_json(path, {"at": at, "value": value})
        return value, at


class Asked:
    """What the keepers on this host asked a vendor for that its last reading cannot show yet."""
    remembers = 900

    def unseen(self, asked, again):
        t = time.time()
        return sum(a["usd_h"] for key, a in asked.items() if key != again and (a["made"] > self.read_at if a["made"] else t - a["at"] < 120 / RUSH))

    def settle(self, answers):
        """`answers`: for each thing noted, whether it may have been made or started."""
        with self._asked() as asked:
            for k, made in answers.items():
                if k in asked and made:  # one asked to start is listed as stopped until its host has it up
                    asked[k]["made"] = time.time() + (120 / RUSH if k.startswith("start-") else 0)
                else:
                    asked.pop(k, None)

    @contextlib.contextmanager
    def _asked(self):
        path = between_keepers() / f"{self.venue['name']}-asked.json"
        with held(path.with_suffix(".lock")):
            try:
                asked = {k: a for k, a in json.loads(path.read_text(encoding="utf-8")).items() if time.time() - a["at"] < self.remembers}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                asked = {}
            yield asked
            write_json(path, asked)


def cpu_shape(offer):
    """A Vast listing id changes between searches; never generalize a quota to a whole CPU model."""
    machine = offer.get('machine_id')
    name = offer.get('cpu_name')
    threads = pool._float(offer.get('cpu_cores_effective'))
    if machine and str(machine).isascii() and str(machine).isdecimal() and threads and isinstance(name, str) and name.strip():
        return json.dumps([str(machine), threads, offer.get('num_gpus'), ' '.join(name.split())])


def cpu_limits():
    """Short-lived observations, not a replacement for measuring the next container."""
    now = time.time()
    try:
        rows = read_json(root().parent / 'vast-cpu.json', {})
        return {key: row for key, row in rows.items() if isinstance(row, dict)
                and type(row.get('at')) in (float, int) and 0 <= now - row['at'] < 86400
                and type(row.get('cores')) in (float, int) and 0 < row['cores'] < math.inf}
    except (OSError, ValueError, AttributeError, OverflowError):
        return {}


def remember_cpu(key, advertised, cores):
    if not key:
        return
    with contextlib.suppress(OSError), held(root().parent / 'vast-cpu.lock'):
        rows = cpu_limits()
        if 0 < cores < advertised:
            rows[key] = {'cores': cores, 'at': time.time()}
        elif not rows.pop(key, None):
            return
        write_json(root().parent / 'vast-cpu.json', rows)


def minimum_cores(spec, amount):
    if spec.get('gpu'):
        return spec.get('min_cores', 0)  # amount counts cards, never CPU threads
    minimum = amount / 2
    if (spec.get('list') or {}).get('split'):
        minimum = max(minimum, spec['per']['cores'])
    return minimum


class Vast(Asked):
    guard, user, cards, total, burning, limit, read_at = "vast", "root", True, 0, 0.0, None, 0

    def __init__(self, venue):
        self.venue, self.tool = venue, pool.tool_argv(venue)

    def offers(self, spec):
        gpu = spec.get("gpu")
        size = "num_gpus" if gpu else "cpu_cores_effective"
        query = [pool.card_query(gpu)] if gpu else []
        query += [f"{size}>={spec['at_least']}", f"disk_space>={spec['disk']}", "rentable=true", "inet_down>=100", "direct_port_count>=1",
                  "reliability>0.98", f"verified={'any' if spec.get('unverified') else 'true'}"]
        if spec.get('min_cores'):
            query.append(f"cpu_cores_effective>={spec['min_cores']}")
        query += [f"cpu_ram>={spec['mem']:g}"] if spec.get("mem") else []
        query += [f"gpu_ram>={spec['gpu_mem']:g}"] if spec.get("gpu_mem") else []
        # The image brings the driver library 570.211.01 and loads it before an older one of the host, which consumer cards refuse:
        # "Error 804: forward compatibility was attempted on non supported HW", on a 4090 with 570.153.02 (2026-12-31)
        query += ["cuda_max_good>=12.8", "driver_version>=570.211.01"] if spec["image"] == CARD_IMAGE else []
        query += ["hosting_type=1"] if spec.get("datacenter") else []
        tiers, errors = pool.vast_search(self.venue, " ".join(query), SimpleNamespace(duration=None, download_gb=0, bid_yield=None),
                                         size=size, tiers=("on-demand",), more=("--storage", str(spec["disk"])))
        found = []
        limits = cpu_limits() if not gpu or spec.get('min_cores') else {}
        excluded = 0
        rows = [r for r in (tiers[0][1] if tiers else []) if not (gpu == ["any"] and pool.cut_down(r[1]))]
        rated = pool.card_speeds([o for _, o, _ in rows]) if gpu else {}
        for price, o, _ in rows:
            amount = pool._float(o.get(size))
            ends = o.get("end_date") or math.inf
            if (amount or 0) >= spec["at_least"] and ends > time.time() + 6 * 3600:
                model = o.get("gpu_name") if gpu else " ".join((o.get("cpu_name") or "CPU").split())
                advertised = pool._float(o.get('cpu_cores_effective')) or 0
                needed = minimum_cores(spec, int(amount))
                if advertised < needed:
                    continue
                shape = cpu_shape(o) if needed else None
                cores = limits.get(shape, {}).get('cores', advertised)
                if cores < needed:
                    excluded += 1
                    continue
                found.append({"offer": str(o["id"]), "host": f"vast-{pool._vast_machine(o)}", "model": model, "amount": int(amount),
                              "cpu_shape": shape, "advertised_cores": advertised, "usable": int(amount) if gpu else min(cores, int(amount)),
                              "usd_h": round(price, 4), "where": o.get("geolocation") or "", "speed": rated.get(o["id"]),
                              # hosts ask $0 to $0.05 a GB, and a card's image is 12 GB: spread over a few hours of use
                              "extra": (pool._rate(o.get("inet_down_cost")) or 0) * (12 if gpu else 1) / 3})
        if excluded and not found:
            errors.append(f"{excluded} offers gave too few CPU threads in the last day; see prices --cores for measured limits")
        return found, errors

    def create(self, spec, offer, nonce, expires):
        label = pool.vast_label(spec["owner"], expires, spec.get("session"), tag(spec, nonce))
        rc, out, err = pool.run([*self.tool, "--retry", "1", "create", "instance", offer["offer"], "--image", spec["image"], "--disk", str(spec["disk"]),
                                 "--ssh", "--direct", "--label", label, "--raw"], timeout=90)
        try:
            answer = pool.parse_json(out)
        except ValueError:
            answer = {}
        made = answer.get("new_contract")
        if answer.get("success") is True and made:
            return "yes", str(made)
        if answer.get("success") is False and made:
            # seen 2026-12-27: the offer had gone, the answer was success false, and a stopped machine was left holding a disk
            self.destroy({"id": str(made)})
        said = str(answer.get("msg") or answer.get("error") or "")[:200] or pool.last_line(err) or ("" if answer else pool.last_line(out))
        if answer.get("success") is False or re.search(r"no_such_ask|not available|error 4\d\d|\b400\b|insufficient|credit", said, re.I):
            return "no", said or "the offer had gone"
        return "unknown", said or f"exit {rc}"

    def listed(self, age=LIST_AGE):
        def read():
            rows = pool._vast_inventory(self.venue, "instances")
            rows = rows.get("instances", []) if isinstance(rows, dict) else rows
            if not isinstance(rows, list):
                raise RuntimeError("the list of machines is not a list")
            return [{k: r.get(k) for k in ("id", "label", "actual_status", "intended_status", "cur_state", "status_msg", "ssh_host", "ssh_port",
                                           "public_ipaddr", "ports", "dph_total")} for r in rows]
        rows, at = shared("vast-instances", age, read)
        self.total = len(rows)
        self.burning, self.read_at = sum(pool._rate(r.get("dph_total")) or 0 for r in rows if pool.vast_on(r)), at
        found = []
        for r in rows:
            mine = read_tag(pool.parse_vast_set(r.get("label")))
            if not mine:
                continue
            direct = [[r["public_ipaddr"].strip(), int(p["HostPort"])] for p in ((r.get("ports") or {}).get("22/tcp") or [])[:1] if r.get("public_ipaddr")]
            proxy = [[r["ssh_host"], int(r["ssh_port"])]] if r.get("ssh_host") and r.get("ssh_port") else []
            stopped = "stopped" in (r.get("intended_status"), r.get("cur_state"))
            found.append({"id": str(r["id"]), "tag": mine, "routes": direct + proxy, "usd_h": pool._rate(r.get("dph_total")),
                          "state": "stopped" if stopped else "running" if r.get("actual_status") == "running" else "starting",
                          "expires": pool.parse_vast_label(r.get("label"))[1], "error": (r.get("status_msg") or "").lower().startswith("error")})
        return found, at

    def _do(self, *argv):
        rc, out, err = pool.run([*self.tool, *argv])
        return None if rc == 0 else pool.last_line(err) or pool.last_line(out) or f"exit {rc}"

    def start(self, m):
        return self._do("--retry", "1", "start", "instance", m["id"])

    def stop(self, m):
        return self._do("stop", "instance", m["id"])

    def destroy(self, m):
        return self._do("destroy", "instance", m["id"], "-y")

    def renew(self, spec, m, expires):
        return self._do("label", "instance", m["id"], pool.vast_label(spec["owner"], expires, spec.get("session"), tag(spec, m["nonce"])))

    def _account(self, age):
        def read():
            credit, carries, err = pool.vast_account(self.venue)
            if err:
                raise RuntimeError(err)
            return [credit, carries]
        return shared("vast-account", age, read)[0]

    @contextlib.contextmanager
    def room(self, again=None):
        """What can still be rented, in $/h, before the account's refills no longer keep up (None when nothing says), and a
        dict to note in what is about to be asked for. One keeper at a time, and each counts what the others noted until the
        vendor's list shows it. `again`: the note of an earlier ask that this one repeats."""
        try:
            self.limit = pool.vast_limit(*self._account(900))
        except RuntimeError:
            self.limit = None
        with self._asked() as asked:
            t = time.time()
            new = {}
            yield None if self.limit is None else self.limit - self.burning - self.unseen(asked, again), new
            asked.update({k: {"usd_h": usd, "at": t, "made": None} for k, usd in new.items()})

    def broke(self, age):
        """The balance, when it is too low for anything to run; else None. A failed read is no reason to wait."""
        try:
            credit, _ = self._account(age)
        except RuntimeError:
            return None
        return credit if credit < BROKE else None

    def dry(self, known):
        return None  # nothing runs past the balance here


class Azure(Asked):
    """CPU machines on the credit. Each is alone in a resource group named before it is made, so a lost
    answer is settled by name and deleting the group leaves nothing behind."""
    guard, user, cards, total, limit = None, "pool", False, 0, None
    above, cheapest, read_at = None, 0.0, 0  # dollars of the credit over what is kept back; the cheapest offer, in $/h
    remembers = 3 * 3600  # the reading of the credit may be over an hour old
    SERIES = (("F", "als_v7", 2, 1.3), ("D", "als_v7", 2, 1.3), ("D", "as_v7", 4, 1.3), ("D", "als_v6", 2, 1.1), ("D", "as_v6", 4, 1.1))

    def __init__(self, venue):
        self.venue, self.tool = venue, pool.tool_argv(venue)

    def offers(self, spec):
        sizes = {}
        for family, series, gb, speed in self.SERIES:
            fits = [n for n in (2, 4, 8, 16, 32, 48, 64) if n >= spec["at_least"] and n * gb >= spec.get("mem", 0)]
            if gb > 2 and any(k.endswith("als_v7") for k in sizes):
                continue  # memory nobody asked for costs a fifth more
            for n in {*fits[:1], *[n for n in fits if n <= spec["count"]][-1:]}:  # a longer list of sizes is refused, or answered in pages
                sizes[f"Standard_{family}{n}{series}"] = (n, speed, series)
        regions = self.venue.get("cpu_regions") or self.venue.get("regions") or []

        def read():  # list prices, which the public API gives out a few times a minute for everyone here
            for wait in (3, 8, 0):  # it refuses about one call in three, with allowance left
                items, errors = pool.azure_retail_items(self.venue, sorted(sizes), regions)
                if not errors:
                    return items
                time.sleep(wait / RUSH)
            raise RuntimeError(errors[0])
        key = hashlib.sha256(json.dumps([sorted(sizes), regions]).encode()).hexdigest()[:10]
        try:
            items, _ = shared(f"azure-prices-{key}", 86400 * RUSH, read)
        except RuntimeError as exc:
            return [], [str(exc)]
        found = {}
        for item in items:
            size, region, price = item.get("armSkuName"), item.get("armRegionName"), pool._rate(item.get("retailPrice"))
            if (size not in sizes or not price or "Windows" in (item.get("productName") or "") or region not in regions
                    or (item.get("skuName") or "").endswith((" Spot", "Low Priority"))):
                continue
            n, speed, series = sizes[size]
            found[size, region] = {"offer": f"{size}@{region}", "host": f"{series}@{region}", "model": f"Azure {series}", "amount": n,
                                   "usd_h": price, "where": region, "speed": speed}
        self.cheapest = min([o["usd_h"] for o in found.values()], default=0)
        return list(found.values()), []

    def _group(self, spec, nonce):
        return f"pool-{tag(spec, nonce).replace('.', '-')}"

    def _tags(self, spec, nonce, expires):
        return [*pool.azure_tags(spec["owner"], expires, spec.get("session")), f"{pool.AZURE_SET}={tag(spec, nonce)}"]

    def create(self, spec, offer, nonce, expires):
        size, _, region = offer["offer"].partition("@")  # -l both times: a host's helper may set a default that beats the group's
        group, public = self._group(spec, nonce), os.path.expanduser(KEY + ".pub")
        script = ('az group create -n "$1" -l "$2" --tags "${@:6}" -o none --only-show-errors && '
                  'az vm create -g "$1" -l "$2" -n vm --image Ubuntu2404 --size "$3" --admin-username pool --ssh-key-values "$4" --os-disk-size-gb "$5" '
                  '--public-ip-sku Standard --nsg-rule SSH -o json --only-show-errors || '
                  '{ rc=$?; az group delete -n "$1" --yes --no-wait --only-show-errors; exit "$rc"; }')
        rc, out, err = pool.run([*self.tool, "--exec", "bash", "-c", script, "make", group, region, size, public, str(max(spec["disk"], 32)),
                                 *self._tags(spec, nonce, expires)], timeout=600)
        if rc == 0:
            return "yes", group
        said = " ".join((err or out).split())
        if rc == 124:
            return "unknown", "no answer in 10 minutes"
        if "Total Regional Cores" in said:
            return "no", f"all cores {region} allows us are in use"
        why = re.search(r"(SkuNotAvailable|QuotaExceeded|AllocationFailed|ZonalAllocationFailed|OperationNotAllowed|OverconstrainedAllocationRequest)", said)
        return "no", why.group(1) if why else said[:200]

    def listed(self, age=LIST_AGE):
        def read():
            rc, out, err = pool.run([*self.tool, "--exec", sys.executable, str(Path(pool.__file__).resolve()), "_azure-sets"])
            if rc != 0:
                raise RuntimeError(pool.last_line(err) or f"exit {rc}")
            return pool.parse_json(out)
        rows, at = shared("azure-sets", age * 2, read)
        self.total = len(rows)
        return [{"id": r["group"], "tag": read_tag(r["tags"].get(pool.AZURE_SET)), "routes": [[r["ip"], 22]] if r.get("ip") else [], "usd_h": None,
                 "state": {"PowerState/running": "running", "PowerState/deallocated": "stopped", "PowerState/stopped": "stopped",
                           "PowerState/deallocating": "stopped"}.get(r.get("power"), "starting"),
                 "expires": pool.parse_nebius_labels(r["tags"])[1], "error": False}
                for r in rows if read_tag(r["tags"].get(pool.AZURE_SET)) and not r.get("deleting")], at

    def _do(self, *argv):
        rc, out, err = pool.run([*self.tool, *argv, "--only-show-errors"])
        return None if rc == 0 or "ResourceGroupNotFound" in err else pool.last_line(err) or f"exit {rc}"

    def start(self, m):
        return self._do("vm", "start", "-g", m["id"], "-n", "vm", "--no-wait")

    def stop(self, m):  # deallocate: a VM that is only shut down is still charged
        return self._do("vm", "deallocate", "-g", m["id"], "-n", "vm", "--no-wait")

    def destroy(self, m):
        return self._do("group", "delete", "-n", m["id"], "--yes", "--no-wait")

    def renew(self, spec, m, expires):
        return self._do("group", "update", "-n", m["id"], "--tags", *self._tags(spec, m["nonce"], expires), "-o", "none")

    @contextlib.contextmanager
    def room(self, again=None):
        """What the credit above its reserve can carry for one lease, in $/h, less what was asked for since it was read."""
        with self._asked() as asked:
            t, new = time.time(), {}
            yield None if self.above is None else self.above * 3600 / LEASE - self.unseen(asked, again), new
            asked.update({k: {"usd_h": usd, "at": t, "made": None} for k, usd in new.items()})

    def broke(self, age):
        return None

    def dry(self, known):
        """In words, that the credit is spent; else None. Nothing stops there by itself: from then on the card pays.
        `known`: the $/h of the cheapest machine this set has, for as long as no offers were read."""
        held, name = [c for c in self.venue.get("credit") or [] if c.get("since")], self.venue["name"]
        if not held:
            return None  # the host has not said what there is

        def read():  # one that fails is kept as well: Azure answers a few of these a minute, for everyone here
            venue = copy.deepcopy(self.venue)  # what is used is taken off the amount in place
            errors = pool.azure_live_credit(venue)
            return {"entry": next((c for c in pool.live_credit(venue) if c.get("since")), None), "errors": errors}
        got, _ = shared(f"{name}-credit-{hashlib.sha256(json.dumps(held).encode()).hexdigest()[:10]}", CREDIT_AGE, read)
        entry, card = got["entry"], "use past it is charged to the card"
        if not entry:
            return f"the {name} credit has expired, and {card}"
        if time.time() - entry.get("read_at", 0) > pool.AZURE_COST_STALE:
            return f"what is left of the {name} credit could not be read just now ({'; '.join(got['errors'])}), and {card}"
        kept = entry["whole"] * pool.AZURE_RESERVE
        self.above, self.read_at = entry["usd"] - kept, entry["read_at"]
        if self.above <= (self.cheapest or known) * LEASE / 3600:  # not one more machine
            return (f"the {name} credit is spent but for ${entry['usd']:,.2f}, counting what runs there now, and {card}; "
                    f"${kept:,.2f} is kept back because its report runs a day late")
        return None


def azure_sets_dump():
    """Runs inside `<tool> --exec`: the groups of sets, with each machine's power state and address."""
    base = f"https://management.azure.com/subscriptions/{os.environ['FLEET_AZURE_SUBSCRIPTION']}"

    def get(url):
        found = []
        while url:
            rc, out, err = pool.run(["az", "rest", "--method", "get", "--url", url, "-o", "json", "--only-show-errors"], timeout=60)
            if rc != 0:
                raise RuntimeError(pool.last_line(err) or f"exit {rc}")
            page = pool.parse_json(out)
            found += page.get("value") or []
            url = page.get("nextLink")
        return found

    def group_of(item):
        return item["id"].split("/")[4].lower()
    try:
        groups = [g for g in get(f"{base}/resourcegroups?api-version=2021-04-01") if (g.get("tags") or {}).get(pool.AZURE_SET)]
        power, ips = {}, {}
        if groups:
            for vm in get(f"{base}/providers/Microsoft.Compute/virtualMachines?api-version=2024-07-01&statusOnly=true"):
                states = ((vm.get("properties") or {}).get("instanceView") or {}).get("statuses") or []
                power[group_of(vm)] = next((s["code"] for s in states if s.get("code", "").startswith("PowerState/")), None)
            for ip in get(f"{base}/providers/Microsoft.Network/publicIPAddresses?api-version=2024-05-01"):
                ips[group_of(ip)] = (ip.get("properties") or {}).get("ipAddress")
    except (RuntimeError, ValueError, KeyError) as exc:
        print(str(exc) or type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps([{"group": g["name"], "tags": g["tags"], "power": power.get(g["name"].lower()), "ip": ips.get(g["name"].lower()),
                       "deleting": (g.get("properties") or {}).get("provisioningState") == "Deleting"} for g in groups]))
    return 0


VENDORS = {"vast": Vast, "azure": Azure}


def vendor(name):
    _, venues = pool.load_pool()
    venue = pool.adapter_venues(venues, name)[0]
    if venue["adapter"] not in VENDORS:
        raise pool.UsageError(f"sets are kept on {' or '.join(VENDORS)}, not {name}")
    return VENDORS[venue["adapter"]](venue)


class Unreachable(Exception):
    """The machine did not answer, or answered nonsense."""


class NotKept(Exception):
    """Results could not be written on this side."""


def rsync_said(p):
    """The reason: its last line only says that there was one."""
    return next((ln for ln in p.stderr.splitlines() if ln.startswith("rsync:")), "")[:300] or f"rsync exit {p.returncode}"


class Partly(Exception):
    """Something of what was asked for could not be copied."""


def plain(r):
    """A machine's answer with every value of the kind it must be, so that nothing odd gets into the state."""
    setup = r["setup"]
    cores = float(r["cores"])
    if not 0 < cores < math.inf:
        raise ValueError('no usable CPU quota in worker reply')
    return {"slots": min(4096, max(0, int(r["slots"]))), "cores": cores, "gpus": int(r["gpus"]), "free_gb": float(r["free_gb"]), "idle": float(r["idle"]),
            "queued": [str(u) for u in r["queued"]], "running": [(str(u), float(sec)) for u, sec in r["running"]], "saves": [str(u) for u in r["saves"]],
            "limits": {str(u): float(sec) for u, sec in (r.get("limits") or {}).items()},  # none from a machine set up before 2027
            "done": [(str(u), int(rc), None if sec is None else float(sec)) for u, rc, sec in r["done"]],
            "setup": setup and {"rc": None if setup["rc"] is None else int(setup["rc"]), "tail": str(setup["tail"])[-1500:]}}


class Keeper:
    def __init__(self, name):
        self.home = Home(name)
        self.spec = self.home.spec()
        self.vendor = vendor(self.spec["venue"])
        self.st = {"state": "starting", "reason": None, "next": 1, "machines": {}, "on": {}, "tries": {}, "losses": {}, "banned": {},
                   "seconds": {}, "spent": 0.0, "at": time.time(), **self.home.state()}
        away = time.time() - self.st["at"]
        for m in self.machines.values():
            if m["phase"] == "buying":  # the last keeper died before it heard the answer
                m["lost"] = True
            if away > 300 / RUSH:  # nobody was watching, which is no fault of the machine: its clocks stood still
                m.pop("silent", None)
                m.update({f: m[f] + away for f in ("asked", "cut", "asked_start", "setup_since", "gone_at") if m.get(f)})
        self.busy = ThreadPoolExecutor(max_workers=24)
        self.visits, self.said, self.warned = {}, 0.0, {}
        self.load_units()

    @property
    def machines(self):
        return self.st["machines"]

    def having(self, *phases):
        return [(k, m) for k, m in self.machines.items() if m["phase"] in phases]

    def log(self, text):
        self.home.log(text)

    def once(self, key, text, every=3600):
        if time.time() - self.warned.get(key, 0) > every:
            self.warned[key] = time.time()
            self.log(text)

    def save(self):
        write_json(self.home.dir / "state.json", self.st)

    def alias(self, k):
        return f"{self.spec['name']}-{k}"

    def load_units(self):
        """What is finished is what is in --out, whoever put it there."""
        listing = self.spec.get("list") or {}
        self.out, self.seen, self.halted = Path(listing["out"]) if listing else None, listing.get("added"), False
        self.tries = listing.get("tries") or TRIES
        self.units, self.good, self.bad, self.pending = self.home.units(self.spec), set(), set(), []
        if self.st.get("added") != self.seen:  # asked for just now: an old verdict is void, and what failed is tried again if it was named
            self.st.update(added=self.seen, finishing=None)
            for counts in (self.st["tries"], self.st["losses"]):
                for uid in [u for u in counts if u not in self.units or self.units[u][3]]:
                    del counts[uid]
        self.st["on"] = {u: k for u, k in self.st["on"].items() if u in self.units and self.units[u][2] != 0 and k in self.machines}
        for uid, (_, _, rc, _) in self.units.items():
            if rc == 0:
                self.good.add(uid)
            elif rc is not None and self.st["tries"].get(uid, 0) >= self.tries or self.st["losses"].get(uid, 0) >= LOSSES:
                self.bad.add(uid)
                self.st["on"].pop(uid, None)
            elif uid not in self.st["on"]:
                self.pending.append(uid)

    @property
    def left(self):
        return 0 if self.halted else len(self.units) - len(self.good) - len(self.bad)

    @property
    def nothing_works(self):
        return bool(self.units) and not self.good and len(self.bad) >= min(3, len(self.units))

    def why_nothing_works(self):
        return (f"the first {len(self.bad)} units all failed{f', {self.tries} times each' if self.tries > 1 else ''}; see {self.out}/"
                f"{self.units[next(iter(self.bad))][0]}/log. Exit status 0 means done: where another one is an "
                "answer too, as with a SAT solver, end the command with `|| true` and write the status to $OUT")

    def on(self, k):
        return [u for u, where in self.st["on"].items() if where == k]

    def median(self, model=None):
        known = self.st["seconds"].get(model, []) if model else [s for v in self.st["seconds"].values() for s in v]
        return statistics.median(known) if known else None

    def lose(self, k):
        """Units on a machine that is gone go back in line. Which one it was running is not known, so each counts a loss."""
        for uid in self.on(k):
            del self.st["on"][uid]
            self.st["losses"][uid] = self.st["losses"].get(uid, 0) + (uid in self.machines[k].get("running", []))
            if self.st["losses"][uid] >= LOSSES:
                self.bad.add(uid)
                self.log(f"unit {self.units[uid][0]} was running on {LOSSES} machines that died: given up")
            else:
                self.pending.insert(0, uid)

    def end(self, k, why):
        """Delete a machine. It stays in the state until the vendor's list no longer has it."""
        m = self.machines[k]
        if m["phase"] != "ending":
            self.log(f"{self.alias(k)} deleted: {why}")
            self.lose(k)
        err = self.vendor.destroy(m) if m.get("id") else None
        m.update(phase="ending", asked=time.time())
        if err:
            self.once(f"end-{k}", f"{self.alias(k)} could not be deleted yet: {err}", every=600)

    def rests_after(self):
        """Idle seconds after which a machine is stopped."""
        return min(IDLE_AFTER_LIST, self.spec["idle"]) if self.units and not self.spec.get("idle_given") else self.spec["idle"]

    def enough(self):
        """What the set was still using when a machine was last let go for being idle; None when none was, or `up` was typed since."""
        at, amount = self.st.get("enough") or (0, 0)
        return amount if at > self.spec.get("up", 0) else None

    def let_go(self, m):
        """`m` is not needed, so nothing is bought in its place when it leaves. On 2026-12-30 a chat deleted the idle machines of a
        finished list by hand, and the keeper bought eight new ones for $12.90 an hour. One lost at its work is still replaced."""
        m["let_go"] = True
        self.st["enough"] = [time.time(), sum(o["amount"] for _, o in self.having(*LIVE) if o is not m)]

    def taken_up(self):
        """Machines that came back for a list are in use again, and are replaced when they are lost."""
        if self.enough() is not None:
            self.st["enough"][1] = max(self.enough(), sum(m["amount"] for _, m in self.having("ready")))

    def left_idle(self, m):
        """A machine that ran is gone from the vendor's list: note when it was idle. After a list a minute is enough, since the next
        list buys what it needs."""
        limit = 60 if self.units and not self.spec.get("idle_given") else self.spec.get("idle")
        if m["phase"] == "ready" and limit and not self.pending and min(m.get("idle", 0), (time.time() - self.spec["wake"]) * RUSH) > limit:
            self.let_go(m)

    def put_down(self, k, why):
        """Stop a machine and keep its disk for a day. True once it is told to."""
        m, until = self.machines[k], int(time.time()) + DISK_KEPT
        with pool.label_lock():  # first: the sweep would delete a stopped machine at the end of its short lease
            err = self.vendor.renew(self.spec, m, until)
        m["expires"] = m.get("expires") if err else until
        err = err or (None if m.get("listed") == "stopped" else self.vendor.stop(m))
        if err:
            return self.once(f"stop-{k}", f"{self.alias(k)} could not be stopped yet: {err}", every=600)
        self.lose(k)
        m.update(phase="stopped", stopped=time.time(), let_go=False)
        self.log(f"{self.alias(k)} stopped: {why}. Its disk is kept 24 h; `compute-pool up {self.spec['name']}` starts it again")
        return True

    def dud(self, k, why, weight=1):
        """Delete a machine that never became usable. Several in a row are no accident, and buying ends."""
        self.st["banned"][self.machines[k]["host"]] = time.time() + 86400
        self.st.update(duds=self.st.get("duds", 0) + weight, dud_why=why)
        self.end(k, why)

    @property
    def hopeless(self):
        """Two machines whose setup failed, or four that never answered or died before they gave anything; twice that once one has
        worked, or as many as are still at work. The next result home starts the count again."""
        return self.st.get("duds", 0) >= (max(8, len(self.having("ready"))) if self.st.get("proved") else 4)

    def worth(self, m):
        m["worth"] = True
        self.st["duds"] = 0

    def wasted(self, m, why):
        """A machine is lost. Machines that start well and then die would otherwise be replaced for ever."""
        if not m.get("worth"):
            self.st.update(duds=self.st.get("duds", 0) + 1, dud_why=why)

    def match(self):
        """Bring what we think we have in line with what the vendor lists."""
        try:
            rows, at = self.vendor.listed(10 if [m for m in self.machines.values() if m["phase"] == "ending" or m.get("lost")] else LIST_AGE)
        except RuntimeError as exc:
            self.once("list", f"{self.spec['venue']} did not list its machines ({exc}); nothing is ended on that", every=1800)
            return False
        if at == getattr(self, "listed_at", None):
            return True
        self.listed_at = at
        mine = {r["id"]: r for r in rows if r["tag"][1] == self.spec["uid"]}
        by_try = {m["nonce"]: k for k, m in self.machines.items()}
        for rid, r in mine.items():
            k = by_try.get(r["tag"][2])
            if k and self.machines[k].get("id") in (None, rid):
                m = self.machines[k]
                if m["phase"] == "buying":
                    m.update(phase="booting")
                    self.log(f"{self.alias(k)} is there after all")
                m.update(id=rid, routes=r["routes"] or m.get("routes") or [], listed=r["state"], error=r["error"], missing=0, gone_at=None,
                         expires=r["expires"] or m.get("expires"), usd_h=r["usd_h"] or m["usd_h"])
            elif k or r["tag"][2] in self.st.get("dropped", []):  # the vendor made two for one ask, or one we had given up on
                self.log(f"machine {rid} is one too many for this set: deleted")
                self.vendor.destroy({"id": rid})
            else:  # our state file was lost: take it back
                self.take(r)
        ours = [m["id"] for m in self.machines.values() if m.get("id") and m["phase"] != "ending"]
        doubt = bool(ours) and not set(ours) & set(mine) and (len(ours) > 1 or not self.vendor.total)
        for k, m in sorted(self.machines.items(), key=lambda one: -one[1].get("idle", 0)):  # idle ones first, while those at work still count
            if m.get("id") in mine:
                continue
            m["missing"] = m.get("missing", 0) + 1
            m["gone_at"] = m.get("gone_at") or at
            asked = at - m["asked"]
            if m["phase"] == "ending":
                if asked > 0 or not m.get("id"):
                    del self.machines[k]
            elif m["phase"] == "buying":
                if m.get("lost") and m["missing"] >= 3 and asked > SETTLE / RUSH:
                    self.drop(k, "the vendor never made it")
            elif m.get("heard", 0) > m["gone_at"]:
                m.update(missing=0, gone_at=None)  # it answers, so the list is wrong
            elif m["missing"] >= 3 and asked > 120 / RUSH and at - m["gone_at"] >= (DOUBT / RUSH if doubt else 0):
                self.log(f"{self.alias(k)} is gone: {self.spec['venue']} no longer lists it")
                self.lose(k)
                self.left_idle(m)
                self.wasted(m, f"{self.spec['venue']} took it away")
                del self.machines[k]
        return True

    def take(self, r):
        k = str(self.st["next"])
        self.st["next"] += 1
        self.machines[k] = {"phase": "booting", "id": r["id"], "nonce": r["tag"][2], "asked": time.time(), "routes": r["routes"], "listed": r["state"],
                            "model": "?", "amount": self.spec["at_least"], "usd_h": r["usd_h"] or 0, "host": r["id"], "where": "", "expires": r["expires"],
                            "was_ready": not self.spec.get("once")}  # someone's files may be on it
        self.log(f"{self.alias(k)} taken back from the vendor's list")

    def drop(self, k, why):
        m = self.machines.pop(k)
        self.st["dropped"] = [*self.st.get("dropped", []), m["nonce"]][-200:]
        self.st["banned"][m["where"] if why.startswith("all cores") else m["host"]] = time.time() + 1800
        self.log(f"{self.alias(k)} not bought: {why}")

    def write_ssh(self):
        control = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
        lines = [f"# {self.spec['name']}: ssh -F {self.home.ssh_config} {self.spec['name']}-1"]
        for k, m in self.machines.items():
            if m.get("routes"):
                host, port = m["routes"][m.get("route", 0) % len(m["routes"])]
                lines += [f"Host {self.alias(k)}", f"  HostName {host}", f"  Port {port}", f"  HostKeyAlias {self.spec['venue']}-{m['id']}"]
        lines += ["Host *", f"  User {self.vendor.user}", f"  IdentityFile {KEY}", "  IdentitiesOnly yes", "  BatchMode yes", "  ForwardAgent no",
                  "  StrictHostKeyChecking accept-new", f"  UserKnownHostsFile {self.home.dir}/known_hosts", "  ConnectTimeout 15",
                  "  ServerAliveInterval 15", "  ServerAliveCountMax 4", "  LogLevel ERROR", "  ControlMaster auto",
                  f"  ControlPath {control}/cpool-%C", "  ControlPersist 120"]
        text = "\n".join(lines) + "\n"
        if not self.home.ssh_config.exists() or self.home.ssh_config.read_text() != text:
            fresh = self.home.ssh_config.with_suffix(".new")
            fresh.write_text(text)
            fresh.replace(self.home.ssh_config)

    def ssh(self, k, command, stdin="", timeout=60):
        try:
            p = subprocess.run([SSH, "-F", str(self.home.ssh_config), self.alias(k), command], input=stdin, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Unreachable(f"no answer in {timeout} s") from None
        if p.returncode:
            raise Unreachable(pool.last_line(p.stderr) or f"ssh exit {p.returncode}")
        return p.stdout

    def rsync(self, *args, timeout=3600, only=None):
        """Copy to a machine; or, given names in `only`, from one. Then no link or device comes along, and nothing nobody asked for."""
        try:
            p = subprocess.run(["rsync", *(COMING if only is not None else ["-a"]), "--timeout=120", "-e", f"{shlex.quote(SSH)} -F {shlex.quote(str(self.home.ssh_config))}", *map(str, args)],
                               input="".join(f"{n}\n" for n in only or []), capture_output=True, text=True, errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Unreachable("a copy took over an hour") from None
        if only is not None and p.returncode in (3, 11, 23):  # not a silent machine: a full disk here, or a file that cannot be copied
            raise (Partly if p.returncode == 23 else NotKept)(rsync_said(p))
        if p.returncode not in (0, 24):  # 24: a file went away while it was read
            raise Unreachable(pool.last_line(p.stderr) or f"rsync exit {p.returncode}")

    def collect(self, host, into, uids):
        """Finished units, into a folder of ours. Gives back those of which something could not be copied: that is the unit's
        failure, and holds up no other."""
        try:
            self.rsync(f"{host}:.pool/done/", f"{into}/", only=uids)
            return []
        except Partly as exc:
            self.can_keep(into)
            if len(uids) > 1:
                half = len(uids) // 2
                return self.collect(host, into, uids[:half]) + self.collect(host, into, uids[half:])
            there = into / uids[0]
            if there.is_dir():
                (there / "rc").write_text("23\n")
                with contextlib.suppress(OSError), open(there / "log", "a", encoding="utf-8") as f:
                    f.write(f"\ncompute-pool: not everything it wrote could be copied home: {exc}\n")
            return uids

    def can_keep(self, into):
        """Raises NotKept when it is this side after all: a full disk, or a mount that refuses times or permissions."""
        with tempfile.TemporaryDirectory() as made:
            (Path(made) / "d").mkdir()
            (Path(made) / "d/a").write_bytes(bytes(1 << 16))
            os.utime(Path(made) / "d", (1, 1))  # results are folders, and some mounts refuse only a folder's time
            p = subprocess.run(["rsync", *COMING, f"{made}/", f"{into}/.probe/"], input="d\n", capture_output=True, text=True, errors="replace")
        clear(into / ".probe")
        if p.returncode:
            raise NotKept(rsync_said(p))

    def visit(self, k, ask, digest, units, kit):
        """Runs in a thread, and touches no state: the kit there if it is not, one exchange, and what is finished brought home."""
        host = self.alias(k)
        if ask.pop("deploy"):
            self.ssh(k, "mkdir -p .pool/held kit && { command -v rsync python3 >/dev/null 2>&1 || { s=; [ \"$(id -u)\" = 0 ] || s=sudo; "
                        "$s apt-get update -qq && $s apt-get install -y -qq rsync python3; } >/dev/null 2>&1; }", timeout=300)
            self.rsync(RUNNER, f"{host}:.pool/runner.py")
            if kit:
                self.rsync("--partial", f"{kit}/", f"{host}:kit/")
        for uid in ask.pop("saved"):
            self.rsync("--mkpath", f"{self.out}/.saves/{uid}/", f"{host}:.pool/held/{uid}/")
        as_of = time.time()  # what is copied home below can take many minutes
        reply = plain(json.loads(self.ssh(k, "python3 .pool/runner.py sync", json.dumps(ask))))
        try:  # only names we gave out: the machine's own would be paths here
            done = [u for u, _, _ in reply["done"] if u in units]
            if done:
                into = self.incoming / k
                into.mkdir(parents=True, exist_ok=True)
                partly = self.collect(host, into, done)
                reply["done"] = [[u, 23 if u in partly else rc, s] for u, rc, s in reply["done"]]
                for uid in done:
                    if not (into / uid).is_dir():
                        raise Unreachable(f"unit {units[uid][0]} finished and did not arrive")
            for uid in [u for u in reply["saves"] if u in units] if ask.get("fetch_saves") else []:
                (self.out / ".saves" / uid).mkdir(parents=True, exist_ok=True)
                with contextlib.suppress(Partly):  # it is being written, or was just replaced: the next visit has it
                    self.rsync("--force", f"{host}:.pool/work/{uid}/", f"{self.out}/.saves/{uid}/", only=["save/"])  # a folder, a link to one, or a file
        except (NotKept, OSError) as exc:
            reply["not_kept"] = str(exc)[:300]
        return {**reply, "digest": digest, "as_of": as_of}

    def call(self):
        """Take in the visits that ended, and send out the next ones."""
        t = time.time()
        for k, job in list(self.visits.items()):
            if not job.done():
                continue
            del self.visits[k]
            if k not in self.machines or self.machines[k]["phase"] not in ("booting", "ready"):
                continue
            m = self.machines[k]
            try:
                self.hear(k, m, job.result())
                m.pop("silent", None)
            except (Unreachable, ValueError, OSError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
                m.setdefault("silent", t)
                m.update(called=t, trouble=str(exc)[:200], route=m.get("route", 0) + 1)  # the other way in, next time
        pace = 10 if self.units and self.left else 30
        for k, m in self.having("booting", "ready"):
            if (k in self.visits or not m.get("routes") or t - m.get("called", 0) < pace / RUSH
                    or m.get("listed") != "running" and (m["phase"] == "booting" or m.get("listed") == "stopped")):
                continue
            if m["phase"] == "ready" and m.get("digest") != self.spec["digest"]:  # a new kit or setup
                m.update(phase="booting", asked=t, setup_since=0)
            if m["phase"] == "ready":
                self.feed(k, m)
            known = set(m.get("queued", [])) | set(m.get("running", []))
            feed = [u for u in self.on(k) if u not in known]
            if (self.spec.get("list") or {}).get("split") and (
                    m["phase"] != "ready" or not self.fits_split(m) or m.get("uncollected") or self.st.get("not_kept")):
                feed = []  # never replay a saved assignment before capacity and collection are settled
            fetch = t - m.get("saved", 0) > 120 / RUSH
            m["saved"] = t if fetch else m.get("saved", 0)
            ask = {"deploy": m.get("digest") != self.spec["digest"], "conf": {"per": self.spec.get("per"), "guard": self.vendor.guard, "timeout": (self.spec.get("list") or {}).get("timeout")},
                   "forget": m.get("forget", []), "drop": [u for u in known if self.st["on"].get(u) != k], "fetch_saves": fetch, "saved": [u for u in feed if self.out and (self.out / ".saves" / u).is_dir()],
                   "feed": [{"id": u, "cmd": self.units[u][1], "timeout": self.spec["list"]["timeout"]} for u in feed]}
            if feed and self.spec['list'].get('split'):
                hints, listing = {}, self.spec['list']
                hourly = ''
                if m.get('usd_h') is not None and m.get('slots'):
                    hourly = f"POOL_SLOT_HOURLY={m['usd_h'] / m['slots']} "
                for task in ask['feed']:
                    prefix = hourly + f"POOL_UNIT_TIMEOUT={task['timeout']} "
                    build = listing.get('profiles', {}).get(task['id'])
                    if build:
                        prefix += f'POOL_BUILD={build} '
                        if task['id'] not in listing.get('cold', {}) and m['model'] != '?':
                            if build not in hints:
                                hints[build] = pool.split.prior(pool.split.history(build, m['model']))
                            prefix += f'POOL_PRIOR={hints[build] or ""} '
                    task['cmd'] = prefix + task['cmd']
            if self.spec.get("setup"):
                ask["setup"] = {"id": self.spec["digest"], "script": self.spec["setup"]}
                if self.spec.get('min_cores') and not m.get('was_ready') and m['model'] != '?':
                    ask['setup']['min_cores'] = self.spec['min_cores']
            self.visits[k] = self.busy.submit(self.visit, k, ask, self.spec["digest"], self.units, self.spec.get("kit"))

    def hear(self, k, m, reply):
        t = time.time()
        since = m.get("since", {}) if m["phase"] == "ready" else {}
        m.update(called=t, digest=reply["digest"], slots=reply["slots"], cores=reply["cores"], gpus=reply["gpus"], free_gb=reply["free_gb"],
                 idle=reply["idle"] * RUSH, heard=t, as_of=reply["as_of"], queued=reply["queued"], running=[u for u, _ in reply["running"]])
        m["since"] = {u: since.get(u, m["as_of"]) for u in m["queued"]}  # when each was first seen in line
        m["longest"] = max([s for _, s in reply["running"]], default=0)
        limits = reply.get("limits") or {}
        self.warn_of_limit(m, [(u, s, limits[u]) for u, s in reply["running"] if u in limits and s > 0.8 * limits[u] and u in self.units and u not in reply["saves"]])
        m["forget"] = []
        if m["phase"] == "ready" and not (self.units and self.left) and t - m.get("ready_at", t) > WORTH / RUSH:
            self.worth(m)
        for uid in (*m["queued"], *m["running"]):  # it was stopped with these, or our state file was lost: they are its own again
            if uid not in self.st["on"] and uid in self.pending:
                self.pending.remove(uid)
                self.st["on"][uid] = k
        trouble = reply.get("not_kept")
        for uid, rc, seconds in reply["done"] if not trouble else []:
            if uid in self.units and uid not in self.good and (self.st["on"].get(uid) == k or rc == 0):
                try:
                    self.bring(k, m, uid, rc, seconds)
                except OSError as exc:
                    trouble = str(exc)
                    break
            m["forget"].append(uid)  # only now: the machine deletes what it is told to forget
        if (self.spec.get("list") or {}).get("split"):
            m["uncollected"] = bool(trouble)  # a successful visit to another host can clear the set-wide flag
        if trouble:
            self.st["not_kept"] = {"since": (self.st.get("not_kept") or {}).get("since", t), "why": trouble}
        else:
            m["holds"] = None
            self.st["not_kept"] = None if reply["done"] else self.st.get("not_kept")
        setup = reply["setup"]
        if m["phase"] == "ready":
            return
        # model "?" was taken back after a lost state file: its amount is a guess, and a unit may be running on it
        if not m.get('was_ready') and m['model'] != '?':
            advertised = m.get('advertised_cores', m['amount'])
            if m.get('cpu_shape') and not m.get('setup_since'):
                remember_cpu(m['cpu_shape'], advertised, m['cores'])
            if reply['cores'] < minimum_cores(self.spec, m['amount']):
                return self.dud(k, f"it gives {reply['cores']:g} of the {advertised:g} threads it is sold with")
        if setup and setup["rc"] is None:
            m["setup_since"] = m.get("setup_since") or t
        elif setup and setup["rc"] != 0 and m.get("was_ready") and not self.spec.get("once"):
            m.update(phase="ready", ready_at=t, hushed=None)  # someone's machine, with a new setup that does not work: theirs to mend
            self.log(f"{self.alias(k)}: the new setup exited {setup['rc']}: {pool.last_line(setup['tail'])}")
        elif setup and setup["rc"] != 0:
            self.st["setup_tail"] = setup["tail"]
            self.dud(k, f"its setup exited {setup['rc']}: {pool.last_line(setup['tail'])}", weight=2)
        elif self.spec.get("gpu") and not reply["gpus"] and not m.get("was_ready"):
            self.dud(k, "nvidia-smi finds no card on it")
        elif self.spec.get("list") and not reply["slots"] and not m.get("was_ready"):
            self.dud(k, f"it shows {reply['gpus']} cards, too few for one unit")
        else:
            m.update(phase="ready", was_ready=True, ready_at=t, hushed=None)
            self.log(f"{self.alias(k)} ready after {pool.span(t - m['asked'])}: {m['amount']}x {m['model']}, ${m['usd_h']:.3f}/h, {reply['slots']} at once")

    def bring(self, k, m, uid, rc, seconds):
        """A finished unit moves into --out in one step, so a folder with rc in it is whole."""
        folder = self.units[uid][0]
        there, final = self.incoming / k / uid, self.out / folder
        for name in ("pid", "unit.json"):
            (there / name).unlink(missing_ok=True)
        clear(final)
        there.rename(final)
        self.worth(m)
        self.st["on"].pop(uid, None)
        if uid in self.pending:
            self.pending.remove(uid)
        if rc == 0:
            self.good.add(uid)
            self.bad.discard(uid)  # its other copy failed, on a machine it was moved to
            if seconds is not None:
                self.st["seconds"][m["model"]] = [*self.st["seconds"].get(m["model"], []), seconds][-50:]
            shutil.rmtree(self.out / ".saves" / uid, ignore_errors=True)
            listing = self.spec.get('list') or {}
            build = listing.get('profiles', {}).get(uid)
            if build:
                try:
                    report, scores = pool.outcomes.worker_report(final)
                    if report.get('build') != build:
                        raise ValueError('wrong split build')
                except (OSError, ValueError, TypeError, LookupError, AttributeError, ArithmeticError, RecursionError) as exc:
                    self.log(f'{folder}: outcome unavailable ({exc}); files kept')
                    report, scores = None, None
                if self.spec['venue'] == 'vast':
                    try:
                        pool.outcomes.collect(pool.sets, m['id'], pool.iso(self.spec['created'])[:10], self.spec['digest'], build, scores)
                    except (OSError, ValueError, TypeError, LookupError, ArithmeticError) as exc:
                        self.log(f'{folder}: could not save rental outcome ({exc}); files kept')
                if report and uid not in listing.get('cold', {}) and m['model'] != '?':
                    try:
                        pool.split.remember(pool.split.history(build, m['model']), report)
                    except (OSError, TypeError) as exc:
                        self.log(f'{folder}: trial history unavailable ({exc})')
            return
        self.st["tries"][uid] = self.st["tries"].get(uid, 0) + 1
        m["last_bad"] = uid
        if self.st["tries"][uid] >= self.tries:
            self.bad.add(uid)
            self.log(f"unit {folder} failed{f' {self.tries} times' if self.tries > 1 else ''}, exit {rc}: {final}/log")
        elif self.good:
            self.pending.append(uid)
        else:  # nothing has worked yet: find out now whether anything will
            self.pending.insert(0, uid)

    def warn_of_limit(self, m, late):
        """A piece that is stopped at its limit and saved nothing was paid for and is gone. Said once a list, while there is time left.
        `late`: (unit, seconds it ran, its limit)"""
        listing = self.spec.get("list") or {}
        paid = (m.get("usd_h") or 0) / max(1, m.get("slots") or 1) * sum(s for _, s, _ in late) / 3600
        if paid < WORTH_A_WORD or self.st.get("told_limit") == listing["added"]:
            return
        self.st["told_limit"] = listing["added"]
        what = (f"{len(late)} running piece(s) of {self.spec['name']} will be stopped in about {max(0, min(most - s for _, s, most in late)) / 60:.0f} minutes, at the --timeout "
                f"of {min(most for _, _, most in late) / 60:.0f} minutes, with nothing in $OUT/save: about ${paid:.2f} of work. "
                "To let them run on, type the same command again with a longer --timeout")
        self.log(what)
        if self.spec.get("session"):
            self.busy.submit(self.tell, f"{self.spec['name']} is about to lose running work to its time limit",
                             f"{what}. First of them: {self.units[late[0][0]][0]}. This message is automatic and needs no answer.")

    def tell(self, subject, text):
        for wait in (60, 60, 0):
            try:
                stored, unread = pool.tell_chat(self.spec["session"], subject, text)
            except (OSError, ValueError) as exc:
                stored, unread = False, str(exc)
            if stored:
                break
            time.sleep(wait / RUSH)
        if unread:
            self.log(f"the chat that owns this set {'may not read that' if stored else 'could not be told'}: {unread}")

    def fits_split(self, m):
        return not (self.spec.get("list") or {}).get("split") or m.get("cores", 0) >= self.spec["per"]["cores"]

    def feed(self, k, m):
        """Enough for the slots, plus what they get through between two visits, and never more than this machine's share.
        Long units wait here, where any machine can take them."""
        if self.st.get("not_kept") or m.get("uncollected") or self.st.get("finishing") or self.st.get("dry"):
            return
        if not self.fits_split(m):
            need = self.spec["per"]["cores"]
            known = set(m.get("queued", [])) | set(m.get("running", []))
            for uid in self.on(k):
                if uid not in known:
                    self.st["on"].pop(uid)
                    self.pending.append(uid)
            if self.pending and not self.st["on"] and all(
                    host["phase"] == "ready" and not host.get("uncollected") and not self.fits_split(host)
                    for host in self.machines.values()):
                self.log(f"no host has the {need:g} threads a split batch needs; {len(self.pending)} batches not started")
                self.bad.update(self.pending)
                self.pending.clear()
            return
        usual, slots, ready = self.median(), m.get("slots") or 0, len(self.having("ready"))
        ahead = min(5000, math.ceil(slots * 25 / RUSH / max(usual, 0.05))) if usual is not None and usual < 600 else 0
        room = min(slots + ahead - len(self.on(k)), max(slots - len(self.on(k)), math.ceil(len(self.pending) / ready)))
        others = [o for i, o in self.having("ready") if i != k and not o.get("silent") and self.fits_split(o)
                  and not o.get("uncollected") and len(self.on(i)) < (o.get("slots") or 0)]
        for uid in list(self.pending[:max(0, room) + 5]):
            if room <= 0:
                break
            if uid == m.get("last_bad") and any(o.get("last_bad") != uid for o in others):  # its second run is on another machine
                continue
            self.pending.remove(uid)
            self.st["on"][uid] = k
            room -= 1
        moved = self.waiting(k, to_move=True)[:max(0, slots - len(self.on(k)))]
        for uid in moved:
            self.st["on"][uid] = k  # the machine it waits on is told to drop it at its next visit
        if moved:
            self.log(f"{self.alias(k)} takes {len(moved)} unit{'s' * (len(moved) > 1)} that waited on another machine")

    def waiting(self, k, to_move=False):
        """Units in line on other machines, for a machine that has run out. A list whose median is short and whose longest
        units are not leaves one machine with a long line (2026-12-29: 117 units behind 92, beside 180 free threads).
        `to_move`: only those that will not have begun by now, for one that has is stopped there and starts anew here."""
        me = self.machines[k]
        if self.pending or me.get("silent") or not me.get("slots") or self.st.get("not_kept") or self.st.get("finishing") or self.st.get("dry"):
            return []
        lines = []
        for i, o in self.having("ready"):
            line = [u for u in o.get("queued", []) if self.st["on"].get(u) == i]
            starts = max(0, (o.get("slots") or 0) - len(o.get("running", [])))  # these had only just arrived and start by themselves
            line = [u for u in line[starts:][::-1] if u != me.get("last_bad")]
            if to_move:
                seen, since = o.get("as_of", 0), o.get("since", {})  # 5 s: the machine starts units at its own pace, in tests too
                line = [u for u in line if seen - since.get(u, seen) >= 5] if time.time() - seen <= 60 / RUSH else []
            if i != k and not o.get("silent"):
                lines.append(line)
        return [u for line in sorted(lines, key=len, reverse=True) for u in line]

    def watch(self):
        """Machines that never came up, went silent, were cut off, or have nothing to do."""
        t = time.time()
        cut = [k for k, m in self.having("booting", "ready", "cut") if m.get("listed") == "stopped"]
        broke = self.vendor.broke(5 if cut else 60)  # an old reading would have us buy just after it ran out
        if broke is not None:
            self.once("broke", f"the {self.spec['venue']} balance is ${broke:.2f}: everything there is stopped until it is topped up", every=3600)
        self.st["broke"] = broke
        dry = self.st["dry"] = self.vendor.dry(min([m["usd_h"] for m in self.machines.values() if m.get("usd_h")], default=0))
        if dry:
            self.once("dry", f"{dry}. Nothing more is started there", every=3600)
        ready = self.having("ready")
        none_answers = all(m.get("silent") for _, m in ready)
        if ready and none_answers:
            self.st["deaf"] = max(m["silent"] for _, m in ready)
        elif self.st.get("deaf"):  # one is heard again: the time in which nobody was heard counts against no machine
            away = t - self.st.pop("deaf")
            for _, m in ready:
                m.update(silent=min(t, m["silent"] + away)) if m.get("silent") else None
        alone = len(ready) + len([k for k, m in self.having("stopped") if m.get("hushed")]) == 1
        longest = min([m["silent"] for _, m in ready if m.get("silent")], default=t)  # they go together: one after the other, the last would look alone
        over = sum(m["amount"] for _, m in self.having(*LIVE)) - self.spec["count"]
        unkept = self.st.get("not_kept")
        for k, m in list(self.machines.items()):
            waited = t - m["asked"]
            if m["phase"] == "ending" and waited > 120 / RUSH:
                self.end(k, "again")
            elif m["phase"] in ("booting", "ready") and m.get("listed") == "stopped":
                self.lose(k) if self.spec.get("once") and broke is None else None
                m.update(phase="cut", cut=t, asked_start=0)
                self.log(f"{self.alias(k)} was stopped by {self.spec['venue']}" + (": no balance" if broke is not None else ""))
            elif m["phase"] == "cut":
                if m.get("listed") != "stopped":
                    # A provider can stop a machine before its first capacity check.
                    m.update(phase="booting", asked=t, called=0, stuck=None, worth=False)
                elif broke is not None:
                    m["cut"] = t
                elif dry and not m.get("holds") and not m.get("hushed"):
                    self.put_down(k, "it is not started again, because the credit is spent")
                elif t - m["cut"] > CUT_WAIT / RUSH:
                    self.give_up(k, "it does not start: its cards or cores are rented to someone else for now")
                elif t - m["asked_start"] > 120 / RUSH and self.start(k, m) is None:
                    m["cut"] = t  # it waits for the account, not for its host
            elif m["phase"] == "booting":
                since = max(m["asked"], m.get("setup_since", 0))
                if m.get("hushed"):  # its time begins when this side hears someone
                    since = max(since, min([o["ready_at"] for _, o in ready if not o.get("silent") and o.get("ready_at")], default=0))
                limit = self.spec["setup_limit"] if m.get("setup_since") else BOOT_LIMIT
                if m.get("error"):
                    self.give_up(k, f"it could not start the image {self.spec['image']}")
                elif t - since > limit / RUSH:
                    self.give_up(k, f"not ready after {pool.span(limit)}" + (f" ({m['trouble']})" if m.get("trouble") else ""))
            elif m["phase"] == "ready" and m.get("silent") and t - m["silent"] > SILENT_LIMIT / RUSH:
                why = f"no answer for {pool.span((t - m['silent']) * RUSH)} ({m.get('trouble')})"
                works = self.units and self.left
                if works and not none_answers:
                    self.wasted(m, why)
                    self.end(k, why)
                elif works and (alone or t - longest > ALL_SILENT / RUSH):
                    # These or this side? One new machine will tell. The disks are kept, for the saves on them
                    if self.put_down(k, why):
                        m["hushed"], self.st["proved"] = m["silent"], False
                        if m.get("probe"):  # bought to tell, and silent as well: this must come to an end
                            self.wasted(m, why)
                elif not works and t - m["silent"] > LEFT_ALONE / RUSH:
                    self.put_down(k, why)
                else:
                    self.once(f"silent-{k}", f"{self.alias(k)}: {why}; it is left alone for now")
            elif m["phase"] == "stopped":
                if m.get("listed") == "running" and t - max(m["stopped"], m.get("again", 0)) > 300 / RUSH:
                    m["again"] = t  # it was told to stop, and is still charged for
                    self.vendor.stop(m)
                elif over < 0 and self.wants_back(m):
                    err = None if t - m.get("waits", 0) < 30 / RUSH else self.start(k, m)
                    if err is not None:
                        over += m["amount"]
                        m.update(phase="cut", cut=t)
                        self.log(f"{self.alias(k)} asked to start again" + (f": {err}" if err else ""))
                elif t > max(m.get("hushed") or m["stopped"], m.get("waits", 0)) + DISK_KEPT:
                    self.end(k, "no answer for 24 h" if m.get("hushed") else "stopped for 24 h")
            elif unkept and m["phase"] == "ready" and t - unkept["since"] > HOME_LIMIT / RUSH and not m.get("running") and not m.get("queued"):
                m["holds"] = self.put_down(k, f"results cannot be written here ({unkept['why']}), and are still on it")
            elif (m["phase"] == "ready" and not m.get("silent") and not self.on(k) and (not self.pending or dry and not (m.get("holds") or unkept))
                  and not self.waiting(k)):
                rested = min(m.get("idle", 0), (t - self.spec["wake"]) * RUSH)
                if self.spec.get("once") and self.units:
                    self.end(k, "nothing left for it to do")
                elif m["amount"] <= over and rested > 60:
                    over -= m["amount"]
                    if self.put_down(k, f"the set is to have {self.spec['count']}"):
                        self.let_go(m)
                elif self.spec.get("idle") and rested > self.rests_after() and t - m["heard"] < 120:
                    if self.put_down(k, f"idle for {pool.span(m['idle'])}"):
                        self.let_go(m)

    def start(self, k, m):
        """Ask for a stopped machine again. The vendor's complaint, "" for none; None when the account has no room for it now."""
        t, key = time.time(), f"start-{m['id']}"
        with self.vendor.room(again=key) as (room, new):
            fits = room is None or (m["usd_h"] or 0) <= room or bool(self.st.get("dry"))  # then it is for the results on it
            if fits:
                new[key] = m["usd_h"] or 0
        if not fits:
            m.update(waits=t, asked_start=t - 90 / RUSH)  # looks again in half a minute
            self.st["reason"] = self.no_room(f"to start {self.alias(k)} again", m["usd_h"])
            return self.once("room", self.st["reason"], every=1800)
        m["asked_start"] = t + random.uniform(0, 30 / RUSH)  # everyone's machines come back at once
        self.st["reason"] = None
        err = self.vendor.start(m)
        self.vendor.settle({key: not err})
        return err or ""

    def waits(self, m):
        """Whether a stopped machine is wanted back and only the account has no room for it."""
        return m["phase"] == "stopped" and time.time() - m.get("waits", 0) < 60 / RUSH

    def no_room(self, what, usd_h):
        """Why nothing is bought or started, and what would change it."""
        v = self.vendor
        why = f"waiting {what} at ${usd_h:.2f}/h: "
        if v.limit is None:
            return why + f"the credit left there does not cover {LEASE // 3600} hours of it"
        if usd_h > v.limit:
            return why + f"this account's credit and automatic refills carry ${v.limit:.2f}/h in all. It takes a larger refill or one that works, or `down` and a cheaper machine"
        return why + (f"rentals on this account cost ${v.burning:.2f}/h of the ${v.limit:.2f}/h that its credit and automatic refills carry. When the "
                      "credit runs out, every machine on it stops. It goes on when others end, or when the refill is raised")

    def wants_back(self, m):
        """Whether to start a stopped machine: when units wait that need it, or when someone typed `up`."""
        t, stuck, hushed = time.time(), m.get("stuck"), m.get("hushed")
        if self.st.get("dry"):  # only for what is on it, and when someone asks
            return bool(m.get("holds") or hushed) and self.spec["wake"] > m["stopped"]
        if hushed and self.spec["wake"] < m["stopped"]:  # at once when another machine answers; else after as long as it has been silent
            heard = [o for _, o in self.having("ready") if not o.get("silent") and o.get("ready_at", 0) > m["stopped"]]
            if t > hushed + DISK_KEPT or not heard and t < m["stopped"] + max(STUCK / RUSH, m["stopped"] - hushed):
                return False
        if self.st.get("finishing") or stuck and self.spec["wake"] < stuck and t < stuck + STUCK / RUSH:
            return False
        return self.short(known=bool(hushed)) > 0 if self.pending else self.spec.get("up", 0) > m["stopped"] or bool(m.get("let_go")) and self.short() > 0

    def give_up(self, k, why):
        m = self.machines[k]
        booted = m["phase"] == "booting"
        if m.get("holds"):
            if self.put_down(k, why):
                m["stuck"] = time.time()
        elif m.get("hushed") and (not booted or all(o.get("silent") for _, o in self.having("ready"))):
            if self.put_down(k, why) and not booted:  # it never ran again, or nobody answers: nothing says that it is dead
                m["stuck"] = time.time()
        elif m.get("was_ready") and not self.spec.get("once"):
            if self.put_down(k, why):
                m.update(stuck=time.time(), hushed=None)
                self.wasted(m, why) if booted else None
        elif m.get("was_ready"):
            self.wasted(m, why)
            self.st["banned"][m["host"]] = time.time() + 86400
            self.end(k, why)
        else:
            self.dud(k, why)

    def renew(self):
        t = int(time.time())
        for k, m in self.having("booting", "ready", "cut", "stopped"):
            lease = LEASE if m["phase"] != "stopped" else DISK_KEPT if self.waits(m) else 0
            if (m.get("expires") or 0) - t < lease / 2 and t - m.get("renewed", 0) > 60:
                with pool.label_lock():
                    err = self.vendor.renew(self.spec, m, t + lease)
                m["renewed"] = t
                if err:
                    self.once(f"renew-{k}", f"the lease of {self.alias(k)} could not be renewed yet: {err}", every=900)
                else:
                    m["expires"] = t + lease

    def speed(self, offer):
        """Units a second one slot should do: from what a card or a thread is rated at, set right by the pieces that were timed here."""
        mine, rated = offer.get("speed") or (1.0 if self.spec.get("gpu") else thread_speed(offer["model"])), self.st.get("rated", {})

        def was(model):  # the rating of a machine that did the timed pieces
            return rated.get(model) or (mine if offer.get("speed") or self.spec.get("gpu") else thread_speed(model))
        timed = self.st["seconds"]
        if timed.get(offer["model"]):
            timed = {offer["model"]: timed[offer["model"]]}
        seen = [mine / was(m) / max(statistics.median(s), 1e-3) for m, s in timed.items() if s]
        return sum(seen) / len(seen) if seen else mine

    def dearer(self, offer):
        """How many times the usual ceiling a card may cost: one that does twice the work of the first, twice as much. Three times at most,
        about what lies between the cards on offer, since one short piece can make a card look sixty times as fast."""
        first = self.st.get("first")
        if not self.spec.get("gpu") or self.spec.get("max_price") or not (first and offer.get("speed")):
            return 1
        return min(3, max(1, self.speed(offer) / self.speed(first)))

    def short(self, known=False):
        """How many more cards or threads the set should have now. `known`: to be filled with machines that worked before."""
        live = self.having(*LIVE)
        if self.st.get("finishing") or self.st.get("broke") is not None or self.st.get("dry") or self.st.get("not_kept") or self.hopeless and not known:
            return 0
        if self.pending:
            slots = sum(m.get("slots") or 0 for _, m in live)
            usual = self.median()
            took = [m["took"] for _, m in live if m.get("took")]
            if slots >= self.left or (usual and slots and took and self.left * usual / slots < 2 * min(took)):
                return 0  # what is here is done before a new machine has started
        elif self.spec.get("once") or self.spec.get("up", 0) < max([m["stopped"] for _, m in self.having("stopped") if not (m.get("stuck") or m.get("let_go"))], default=0):
            return 0  # what is left of the list is on machines already; or one was put down, and nobody has asked for it back
        if live and not self.st.get("proved") and not known:
            return 0
        wanted = self.spec["count"] if self.pending or self.enough() is None else min(self.spec["count"], self.enough())
        return wanted - sum(m["amount"] for _, m in live)

    def buy(self):
        t = time.time()
        for _, m in self.having("ready"):
            m.setdefault("took", t - m["asked"])
        if not self.st.get("proved") and self.having("ready") and (
                not self.units or self.good or any(m.get("longest", 0) > PROVE_WAIT / RUSH for _, m in self.having("ready"))):
            self.st["proved"] = True
            if self.short() > 0:
                self.log("the first machine works: buying the rest")
        need = self.short()
        if need <= 0 or t < self.st.get("next_buy", 0) or any(self.waits(m) for m in self.machines.values()):
            return  # a new machine would take the place, and the room, of one that has someone's files
        try:
            offers, errors = self.vendor.offers(self.spec)
        except (ValueError, KeyError, TypeError) as exc:  # an answer nobody has seen before must not end the keeper
            offers, errors = [], [f"{type(exc).__name__}: {exc}"]
        # Azure's list prices do not move, but its regions differ by up to twice: past the cheap one, the next is still credit well spent
        most = self.spec.get("max_price") or self.st.get("first_price", math.inf) * (2 if self.spec.get("venue") == "azure" else 1.5)
        open_ = [o for o in offers if max(self.st["banned"].get(o["host"], 0), self.st["banned"].get(o["where"], 0)) < t
                 and o["usd_h"] / o.get("usable", o["amount"]) <= most * self.dearer(o)]

        def unit_price(o):
            usable = o.get("usable", o["amount"])
            per = (self.spec.get("per") or {}).get("cores")
            if per and self.pending:
                # As in runner.slots: a fraction short of a second share still runs just one unit.
                slots = max(1, int(usable / per + 1e-9))
                usable = min(usable, per * min(slots, len(self.pending)))
            return (o["usd_h"] + o.get("extra", 0)) / usable / self.speed(o)

        open_.sort(key=unit_price)
        if self.spec.get("gpu") and open_:  # setting up and standing idle cost by the hour: within a tenth, the lower price is the better bet
            near = 1.1 * unit_price(open_[0])
            open_.sort(key=lambda o: (unit_price(o) > near, unit_price(o) if unit_price(o) > near else o["usd_h"] / o["amount"]))
        picked, hosts, fits_ = [], set(), need * 1.25
        whole = sorted(open_, key=lambda o: o["usd_h"])  # only bigger ones left: the cheapest machine, not the cheapest card on it
        with self.vendor.room() as (room, new):
            left = math.inf if room is None else room
            for from_, fits in ((open_, lambda o: o["amount"] <= need * 1.25), (whole, lambda o: True)):
                for o in from_:
                    if need <= 0 or len(picked) >= (AT_ONCE if self.st.get("proved") else 1):
                        break
                    if o["host"] not in hosts and fits(o) and o["usd_h"] <= left:
                        o["nonce"] = secrets.token_hex(3)
                        new[o["nonce"]] = o["usd_h"]
                        picked.append(o)
                        hosts.add(o["host"])
                        need -= o["amount"]
                        left -= o["usd_h"]
        if whole and not picked:
            self.st["next_buy"] = t + 300 / RUSH
            self.st["reason"] = self.no_room("to buy the cheapest machine", whole[0]["usd_h"])
            return self.once("room", self.st["reason"], every=1800)
        if not picked:
            wait = self.st["buy_wait"] = min(600, 2 * self.st.get("buy_wait", 30))
            self.st["next_buy"] = t + wait / RUSH
            why = errors[0] if errors else (f"none of the {len(offers)} offers is at or under ${most:.3f} and untried" if offers else "no offer matches")
            self.st["reason"] = f"looking for machines: {why}"
            return self.once("offers", self.st["reason"], every=1800)
        self.st["next_buy"] = t + 5 / RUSH
        if self.spec.get("gpu"):
            self.say_why(picked[0], [o for o in open_ if o["amount"] <= max(fits_, picked[0]["amount"])], unit_price)
        probe, asks = any(m.get("hushed") for m in self.machines.values()), []
        for o in picked:  # written down before it is asked for
            k = str(self.st["next"])
            self.st["next"] += 1
            self.machines[k] = {"phase": "buying", "nonce": o["nonce"], "asked": time.time(), "expires": int(t) + LEASE, "probe": probe,
                                "cpu_shape": o.get("cpu_shape"), "advertised_cores": o.get("advertised_cores", o["amount"]),
                                **{f: o[f] for f in ("model", "amount", "usd_h", "host", "where")}}
            asks.append((k, o))
        self.save()
        answers = self.busy.map(lambda a: self.vendor.create(self.spec, a[1], self.machines[a[0]]["nonce"], self.machines[a[0]]["expires"]), asks)
        answers = list(answers)
        self.vendor.settle({o["nonce"]: said != "no" for (_, o), (said, _) in zip(asks, answers)})
        for (k, o), (said, detail) in zip(asks, answers):
            m = self.machines[k]
            if said == "yes":
                m.update(phase="booting", id=detail, asked=time.time())
                if "first_price" not in self.st:
                    if self.spec["venue"] == "vast" and self.spec.get("gpu"):
                        threading.Thread(target=self.advise, args=(detail,), daemon=True).start()  # never what a keeper waits for
                    self.st["first_price"] = o["usd_h"] / o["amount"]
                    if o.get("speed"):
                        self.st["first"] = {"model": o["model"], "speed": o["speed"]}
                if o.get("speed"):
                    self.st.setdefault("rated", {})[o["model"]] = o["speed"]
                self.st.update(reason=None, buy_wait=30)
                self.log(f"{self.alias(k)} bought: {o['amount']}x {o['model']}, ${o['usd_h']:.3f}/h, {o['where']}")
            elif said == "no":
                self.drop(k, detail)
            else:
                m["lost"] = True
                self.log(f"{self.alias(k)}: no clear answer ({detail}); the vendor's list will say whether it was made")

    def advise(self, rental):
        said = pool.advise(rental)
        if said:
            self.log(said)

    def say_why(self, o, offers, unit_price):
        """A card that is dearer by the hour and cheaper by the piece looks like a mistake until the log says so."""
        hour = lambda x: x["usd_h"] / x["amount"]
        other = min((x for x in offers if x["model"] != o["model"]), key=hour, default=None)
        less = round(100 * (1 - unit_price(o) / unit_price(other))) if other else 0
        if less > 0 and hour(other) < hour(o):
            known = all(self.st["seconds"].get(x["model"]) for x in (o, other))
            self.once(f"why-{o['model']}", f"{o['model']} over {other['model']}: ${hour(o):.3f} an hour against ${hour(other):.3f}, and about {less}% less per piece, "
                      + ("by the pieces timed here" if known else "by vast's figures for both cards"), every=86400)

    @property
    def spent(self):
        """The credit is, and nothing that a machine still holds would be lost with it."""
        return self.st.get("dry") and not self.st["on"] and not (self.st.get("not_kept") and self.machines) and not any(m.get("hushed") or m.get("holds") for m in self.machines.values())

    def verdict(self):
        """What the set comes to, once it has come to something. Asked before anything is bought."""
        t, sp = time.time(), self.spec
        if (self.st.get("finishing") or [None])[0] == "timeout" and (sp["until"] > t or sp.get("end")):
            self.st["finishing"] = None  # asked for again, or now asked to go
        if not self.st.get("finishing"):
            works = [m for m in self.machines.values() if m.get("was_ready") and m["phase"] != "ending"]
            if sp.get("end"):
                self.st["finishing"] = ["cancelled", "ended with `down` before its list was done"] if self.left else ["ended", None]
            elif self.hopeless and not works:
                self.st["finishing"] = ["failed", f"no machine was of use, and buying has stopped. The last one: {self.st.get('dud_why')}"]
            elif self.nothing_works and sp.get("once"):
                self.st["finishing"] = ["failed", self.why_nothing_works()]
            elif self.spent and (sp.get("once") and self.left or not self.machines):
                rest = f"{self.left} units are left: type the command again with --venue vast to run only those" if self.left else "Nothing was rented: say --venue vast"
                self.st["finishing"] = ["failed", f"{self.st['dry']}. {rest}"]
            elif self.units and not self.left and sp.get("once"):
                self.st["finishing"] = ["failed", f"{len(self.bad)} of {len(self.units)} units failed"] if self.bad else ["succeeded", None]
            elif t > sp["until"]:
                self.st["finishing"] = ["timeout", "its --for time is over"]
        return self.st.get("finishing")

    def finish(self):
        """End what is left of a set that has its verdict. True once nothing is."""
        if not self.verdict():
            return False
        why = self.st["finishing"][0]
        keep = why == "timeout" and not self.spec.get("once")  # time running out is not someone saying `down`
        for k, m in list(self.machines.items()):
            if m["phase"] in ("buying", "ending") or keep and m["phase"] == "stopped":
                continue  # a create is settled by the list first, or its machine would be left behind
            if keep and m.get("was_ready"):
                self.put_down(k, "the set's --for time is over")
            else:
                self.end(k, "asked for" if why in ("cancelled", "ended") else "the set is finished")
        if [m for m in self.machines.values() if m["phase"] != "stopped"]:
            return False
        self.st["state"], self.st["reason"] = self.st["finishing"]
        self.log(f"{self.st['state']}" + (f": {self.st['reason']}" if self.st["reason"] else "") + f". ${self.st['spent']:.2f} in all")
        if not self.machines and self.out:
            with contextlib.suppress(OSError):
                clear(self.incoming)
        return True

    @property
    def incoming(self):
        return self.out / f".incoming-{self.spec['uid']}"  # two sets may write to one --out

    def bill(self):
        t = time.time()
        hours, self.st["at"] = max(0, t - self.st["at"]) / 3600, t
        self.st["spent"] += hours * sum(m["usd_h"] or 0 for _, m in self.having("booting", "ready", "ending"))

    def round(self):
        """One step. False when there is nothing more to watch over."""
        self.spec = self.home.spec()
        if self.st.get("asked") != self.spec["asked"]:  # someone looked at it and asked again
            self.st.update(asked=self.spec["asked"], duds=0, not_kept=None, state="starting", reason=None)  # what it was is no answer to this
            if not self.spec.get("end"):
                self.st["finishing"] = None
        if (self.spec.get("list") or {}).get("added") != self.seen:
            self.load_units()
        if self.nothing_works and not self.spec.get("once") and not self.halted:
            self.halted, self.pending = True, []  # the machines are someone's: the list ends, and they stay
            self.log(self.why_nothing_works())
        self.bill()
        if self.match():
            self.write_ssh()
            self.call()
            self.taken_up()
            self.watch()
            self.renew()
            if not self.verdict():
                self.buy()
        if self.finish():
            self.save()
            return False
        ready, moving = self.having("ready"), self.having("buying", "booting", "cut", "ending")
        unkept, self.st["halted"] = self.st.get("not_kept"), self.halted
        self.st["note"] = (f"results cannot be written here: {unkept['why']}. Mend that and type the command again" if unkept else
                           f"no more machines are bought: several in a row never became ready, or died before they gave anything. The last one: {self.st.get('dud_why')}" if self.hopeless else
                           self.why_nothing_works() if self.halted else
                           f"{self.st['dry']}. Nothing more is started" + (f", and {self.left} units wait" if self.left else "") if self.st.get("dry") else None)
        down = [m for _, m in self.having("stopped")]
        gone = not self.machines and not self.pending and self.enough() == 0 and self.short() <= 0
        if gone and not self.st["note"]:
            self.st["note"] = f"its idle machines are gone, and nobody has asked for others: a new list, or `compute-pool up {self.spec['name']}`, buys them"
        waits = self.units and self.left and not (self.hopeless and not any(m.get("hushed") for m in down))
        resting = (down and not ready and not moving and (unkept or not waits or self.st.get("dry") and not any(self.wants_back(m) for m in down)) and self.short() <= 0
                   and all(m.get("listed") == "stopped" for m in down))  # seen, not hoped: it is charged for until then
        resting = resting or gone
        self.st["state"] = ("stopped" if resting else "running" if self.units and self.left and (ready or self.good) and not (ready and self.spent) else "ready" if ready else "starting")
        if self.units and time.time() - self.said > 600 / RUSH and self.good:
            self.said = time.time()
            self.log(progress(self.spec, self.st, len(self.units), len(self.good), len(self.bad)))
        self.save()
        return not resting

    def run(self):
        self.log("keeper started")
        while self.round():
            time.sleep((2 if self.units and self.left else 5) / RUSH)
        self.busy.shutdown(wait=False, cancel_futures=True) if sys.version_info >= (3, 9) else self.busy.shutdown(wait=False)


def keep(name):
    """The keeper's process. A second one for the same set leaves at once."""
    home = Home(name)
    while True:
        with held(home.dir / "keeper.lock", wait=False) as mine:
            if not mine:
                return 0
            try:
                Keeper(name).run()
            except Exception as exc:
                home.log(f"keeper fell over, and is started again: {type(exc).__name__}: {exc}")
                if (home.spec() or {}).get("end") and tear_down(home):
                    return 0
                if os.environ.get("COMPUTE_SETS_UNIT"):
                    raise  # systemd starts it again
                time.sleep(20 / RUSH)
                continue
            with held(home.dir / "spec.lock"):  # a command given while this one was leaving would wake nobody
                st = home.state()
                if home.spec()["asked"] == st.get("asked"):
                    if st.get("state") in FINAL and not st.get("machines"):
                        for kit in (*home.dir.glob("kit-*"), home.dir / "given"):  # under this lock, no new command needs them
                            with contextlib.suppress(OSError):
                                clear(kit)
                    fcntl.flock(mine, fcntl.LOCK_UN)
                    return 0


def tear_down(home):
    """`down` for a set whose keeper cannot run: everything the vendor lists under its id goes. True once nothing is left."""
    spec = home.spec()
    try:
        seller = vendor(spec["venue"])
        rows = [r for r in seller.listed(5)[0] if r["tag"][1] == spec["uid"]]
        for r in rows:
            seller.destroy(r)
    except (RuntimeError, ValueError, KeyError, TypeError) as exc:
        home.log(f"its machines could not be listed: {exc}")
        return False
    if not rows:
        write_json(home.dir / "state.json", {**home.state(), "state": "ended", "reason": None, "machines": {}, "asked": spec["asked"]})
        home.log("ended")
    return not rows


def wake_keeper(name):
    """Start the keeper unless it runs. It outlives this shell, and the agent that called."""
    home = Home(name)
    if home.kept():
        return
    argv = [str(Path(__file__).resolve().parent / "compute-pool"), "_keep", name]
    unit = f"compute-set-{name}"
    if os.environ.get("COMPUTE_SETS_SPAWN") != "plain" and shutil.which("systemd-run"):
        passed = [f"--setenv={k}={os.environ[k]}" for k in ("PATH", "COMPUTE_POOL_FILE", "HOV_STACK_OVERLAY", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                                                            "XDG_CACHE_HOME") if k in os.environ]
        for _ in range(4):  # the unit of a keeper that has just left takes a moment to go
            subprocess.run(["systemctl", "--user", "reset-failed", unit], capture_output=True)
            p = subprocess.run(["systemd-run", "--user", "--quiet", "--collect", f"--unit={unit}", "-p", "Restart=on-failure", "-p", "RestartSec=20",
                                "-p", "StartLimitIntervalSec=0", "--setenv=COMPUTE_SETS_UNIT=1", *passed, *argv], capture_output=True, text=True)
            if p.returncode == 0:
                return
            time.sleep(0.5)
    with open(home.dir / "keeper.out", "ab") as out:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)


def revive():
    """Start the keeper of every set that should have one: nothing else does after this workstation restarts."""
    for name in known():
        with contextlib.suppress(OSError, ValueError, KeyError):  # one bad file must not stop the sweep
            if Home(name).state().get("state") not in (*FINAL, "stopped"):
                wake_keeper(name)


def guard_sweep(row, start=True):
    """For the sweep: True when an expired machine belongs to a set kept on this host, whose keeper then
    renews or ends it. After a night with this workstation off every lease is over at once, and deleting
    them would take results that are still on the machines. Six hours past the lease the sweep decides."""
    mine = read_tag(row.get("set"))
    if not mine:
        return False
    home = Home(mine[0])
    try:
        spec, state = home.spec(), home.state()
    except ValueError:
        return False
    if not spec or spec["uid"] != mine[1] or state.get("state") in (*FINAL, "stopped") or time.time() - row["expires"] > 6 * 3600:
        return False
    if start:
        wake_keeper(mine[0])
    return True


def progress(spec, st, total, good, bad):
    live = [m for m in st["machines"].values() if m["phase"] in ("booting", "ready")]
    rate = sum(m["usd_h"] or 0 for m in live)
    said = []
    if total:
        said.append(f"{good:,} of {total:,} units home" + (f", {bad} failed" if bad else ""))
    said.append(f"{len(live)} machine{'' if len(live) == 1 else 's'}, ${rate:.2f}/h, ${st.get('spent', 0):.2f} so far")
    if good:
        said.append(f"${st.get('spent', 0) / good:.4f} a unit")
    known = [s for v in st.get("seconds", {}).values() for s in v]
    slots = sum(m.get("slots") or 0 for m in live if m["phase"] == "ready")
    if known and slots and total > good + bad:
        said.append(f"about {pool.span((total - good - bad) * statistics.median(known) / slots)} left")
    return "; ".join(said)


def document(name):
    """One set as the job commands print it."""
    home = Home(name)
    spec, st = home.spec(), home.state()
    if not spec:
        return None
    units = home.units(spec)
    total, good = len(units), sum(rc == 0 for _, _, rc, _ in units.values())
    tries, losses, most = st.get("tries", {}), st.get("losses", {}), (spec.get("list") or {}).get("tries") or TRIES
    bad = sum(rc != 0 and (tries.get(u, 0) >= most or losses.get(u, 0) >= LOSSES) for u, (_, _, rc, _) in units.items())
    state = st.get("state", "starting")
    if st.get("asked") != spec["asked"]:  # its keeper has not read the last command yet
        state = "starting"
    machines = [{"name": f"{name}-{k}", "id": m.get("id"), "state": m["phase"], "what": f"{m['amount']}x {m['model']}", "usd_per_hour": m["usd_h"],
                 "slots": m.get("slots"), "idle_seconds": m.get("idle"), "trouble": m.get("trouble") if m.get("silent") else None}
                for k, m in st.get("machines", {}).items()]
    return {"id": name, "venue": spec["venue"], "state": state, "reason": st.get("reason") if state in FINAL else st.get("note") or (st.get("reason") if state == "starting" else None),
            "kind": "set", "created": spec["created"], "units": total, "done": good, "failed": bad, "machines": machines, "usd": round(st.get("spent", 0), 2),
            "summary": progress(spec, {"machines": {}, **st}, total, good, bad), "ssh_config": str(home.ssh_config),
            "directory": spec["list"]["out"] if spec.get("list") else None, "log": str(home.dir / "log"), "kept": home.kept()}


def known():
    return sorted(p.parent.name for p in root().glob("*/spec.json")) if root().is_dir() else []


def show(doc, as_json=False):
    if as_json:
        print(json.dumps(doc, indent=1))
        return
    name = doc["id"]
    print(f"{name}  {doc['venue']}  {doc['state']}" + (f"  {doc['reason']}" if doc["reason"] else ""))
    print(f"  {doc['summary']}")
    for m in doc["machines"]:
        if m["state"] != "ending":
            print(f"  {m['name']:<{len(name) + 4}} {m['state']:<8} {m['what']}  ${m['usd_per_hour'] or 0:.3f}/h"
                  + (f"  {m['slots']} at once" if doc["units"] and m["slots"] else "") + (f"  {m['trouble']}" if m["trouble"] else ""))
    if doc["directory"]:
        print(f"  results: {doc['directory']}/<unit>/ (rc, log, and what it wrote to $OUT)")
    if doc["state"] == "ready" and doc["machines"]:
        print(f"  reach it: ssh -F {doc['ssh_config']} {name}-1      rsync -e 'ssh -F {doc['ssh_config']}' ...")
        print(f"  end it:   compute-pool down {name}")
    elif doc["state"] == "stopped":
        print(f"  start it again: compute-pool up {name}      delete it: compute-pool down {name}")
    elif doc["state"] in ("starting", "running"):
        print(f"  next: compute-pool wait {name}")


def digest_of(kit, setup):
    h = hashlib.sha256((setup or "").encode())
    if kit:
        for folder, dirs, files in os.walk(kit):
            dirs.sort()
            for name in sorted(dirs + files):
                path = os.path.join(folder, name)
                link = os.readlink(path) if os.path.islink(path) else ""
                if not link and not os.path.isfile(path):
                    continue
                h.update(f"{os.path.relpath(path, kit)}\0{link}\0{0 if link else os.path.getsize(path)}\0{not link and os.access(path, os.X_OK)}\0".encode())
                if link:
                    continue
                with open(path, "rb") as f:
                    for block in iter(lambda: f.read(1 << 20), b""):
                        h.update(block)
    return h.hexdigest()[:16]


def snapshot(home, kit, setup, split=False):
    """(digest, path) of a copy of the kit as it is now: a machine bought in an hour must run what the first one ran,
    whatever has been edited since."""
    if not kit:
        return digest_of(None, setup), None
    fresh = home.dir / "kit.new"
    clear(fresh)
    fresh.mkdir(parents=True)
    p = subprocess.run(["rsync", "-a", "--safe-links", *[f"--exclude={x}" for x in LEFT_HOME], f"{kit}/", f"{fresh}/"], capture_output=True, text=True, errors="replace")
    if p.returncode:
        raise pool.UsageError(f"--kit {kit} could not be copied: {pool.last_line(p.stderr)}")
    links = []
    for folder, dirs, files in os.walk(kit):
        dirs[:], files = ([n for n in some if not any(fnmatch(n, x) for x in LEFT_HOME)] for some in (dirs, files))
        links += [r for r in (os.path.relpath(os.path.join(folder, n), kit) for n in dirs + files) if os.path.islink(os.path.join(kit, r)) and not os.path.lexists(fresh / r)]
    if links:  # what they point at may be private, and nobody named it
        print(f"compute-pool: left out of the kit, because they point outside it: {', '.join(links[:5])}{f' and {len(links) - 5} more' if len(links) > 5 else ''}. "
              "Copy in what the work needs", file=sys.stderr)
    if split:
        worker = fresh / ".pool-split.py"
        if os.path.lexists(worker):
            raise pool.UsageError('--split reserves .pool-split.py; remove it from the source kit or use another kit')
        shutil.copyfile(RUNNER.with_name('compute_split.py'), worker)
    digest = digest_of(fresh, setup)
    final = home.dir / f"kit-{digest}"
    if final.exists():
        clear(fresh)
    else:
        fresh.rename(final)
    return digest, str(final)


def left_home(kit):
    return sorted(n for n in os.listdir(kit) if any(fnmatch(n, p) for p in LEFT_HOME[4:])) if kit else []


def parse_per(text, gpu):
    m = re.fullmatch(r"(\d*\.?\d+)\s*-?(gpus?|cores?|threads?)", text or ("1gpu" if gpu else "1core"))
    if not m or not float(m[1]):
        raise pool.UsageError(f"--per {text}: how much of a machine one unit takes, such as 1gpu, 0.5gpu or 4cores")
    kind = "gpu" if m[2].startswith("gpu") else "cores"
    if kind == "gpu" and not gpu:
        raise pool.UsageError(f"--per {text} on a set without cards")
    return {kind: float(m[1])}


def wanted(args, old, name, over):
    """The set's spec after this command: what was asked now over what was asked before."""
    spec = dict(old or {})
    if old and old.get("end") and not over:
        wake_keeper(name)
        raise pool.UsageError(f"{name} is still being ended: `compute-pool wait {name}`, then this again")
    fresh = not old or over
    if fresh and args.gpu_mem and not args.gpu:
        args.gpu = "any"
    if fresh and not (args.gpu or args.cores):
        raise pool.UsageError(f"no set called {name} is running, so say what it is made of: --gpu-mem 24 for any card with that much memory, --gpu RTX_5090 --count 8, or --cores 256")
    if fresh:
        spec = {"name": name, "uid": secrets.token_hex(3), "created": int(time.time()), "setup": None, "kit": None}
    # A GPU set counts cards, so --cores alongside --gpu is a floor per new host.
    # Never promise a new floor on a running set or evict a host to enforce one.
    if args.cores and (args.gpu or spec.get('gpu')):
        if not args.gpu or (not fresh and args.cores != spec.get('min_cores')):
            raise pool.UsageError('use another set name to change the CPU requirement on a GPU set')
        spec['min_cores'] = args.cores
    if args.gpu:
        names = []
        for one in args.gpu.split(","):
            names += pool.gpu_family(one)[1]
        if "any" in names:
            if len(names) > 1 or not (args.gpu_mem or spec.get("gpu_mem")):
                raise pool.UsageError("--gpu any stands alone, with the memory a card must have: --gpu any --gpu-mem 24")
        same = not fresh and bool(old["gpu"])  # typed again, with nothing said of the size: it stays
        count = args.count or (old["count"] if same else 1)
        spec.update(gpu=names, count=count, at_least=args.at_least or (min(count, old["at_least"]) if same else 1))
    elif args.cores:
        spec.update(gpu=None, count=args.cores, at_least=args.at_least or (min(args.cores, old["at_least"]) if not fresh and not old["gpu"] else min(args.cores, 16)))
    elif args.count:
        spec["count"] = args.count
    if spec["at_least"] > spec["count"]:
        spec["count"] = spec["at_least"]
    venue = args.venue or spec.get("venue") or "vast"
    if not fresh and venue != spec["venue"]:
        raise pool.UsageError(f"{name} is on {spec['venue']}; use another name for {venue}")
    given = {"mem": args.mem, "gpu_mem": args.gpu_mem, "disk": args.disk, "image": args.image, "max_price": args.max_price,
             "unverified": args.unverified or None, "datacenter": args.datacenter or None}
    if spec["gpu"] and not vendor(venue).cards:
        raise pool.UsageError(f"{venue} gives this subscription no GPU machines; a GPU job there is `compute-pool run --venue {venue}`")
    spec.update({k: v for k, v in given.items() if v is not None})
    spec.setdefault("disk", 40)
    spec.setdefault("image", CARD_IMAGE if spec["gpu"] else "ubuntu:24.04")
    spec.update(venue=venue, owner=pool.check_owner(args.owner) if args.owner else spec.get("owner") or name)
    spec.setdefault("session", pool.session_token())  # who made it (None: a person at a shell), not who last ran a list on it
    if args.kit:
        if not os.path.isdir(args.kit):
            raise pool.UsageError(f"--kit {args.kit}: not a folder")
    if args.setup:
        spec["setup"] = Path(args.setup).read_text(encoding="utf-8") if os.path.isfile(args.setup) else args.setup
    if fresh or args.kit or args.setup:
        spec["digest"], spec["kit"] = snapshot(Home(name), args.kit or spec["kit"], spec["setup"], getattr(args, 'split', None))
    if args.idle or "idle" not in spec:
        spec.update(idle=None if args.idle == "off" else pool.duration(args.idle or "15m", "--idle"), idle_given=bool(args.idle))
    if args.for_ or fresh or spec["until"] < time.time():
        spec["until"] = int(time.time()) + pool.duration(args.for_ or "3d", "--for")
    spec.setdefault("setup_limit", 3600)
    spec.pop("end", None)
    spec["wake"] = spec["asked"] = time.time()
    return spec, fresh


@contextlib.contextmanager
def changing(home):
    """The departing keeper needs spec.lock to release keeper.lock. Never wait holding either."""
    for _ in range(20):
        with held(home.dir / 'spec.lock'):
            old, st = home.spec(), home.state()
            if not old or st.get('state') not in FINAL or st.get('machines') or st.get('asked') != old['asked']:
                yield old, False  # active, newer work pending, or a disk still belongs to this set
                return
            with held(home.dir / 'keeper.lock', wait=False) as free:
                if free:
                    yield old, True  # keep the name reserved until the new spec is published
                    return
        time.sleep(0.5)
    raise pool.UsageError(f"{home.name} is still being ended: `compute-pool wait {home.name}`, then this again")


def begin(name, change):
    """Apply change(old spec, previous set finished) once under lock, then wake the keeper."""
    home = Home(name)
    with changing(home) as (old, over):
        spec, fresh, units = change(old, over)
        if fresh and old:
            for f in ("state.json", "units.jsonl"):
                (home.dir / f).unlink(missing_ok=True)
            for kit in home.dir.glob("kit-*"):
                if str(kit) != spec.get("kit"):
                    clear(kit)
        if units:
            with open(home.dir / "units.jsonl", "a", encoding="utf-8") as f:
                f.write("\n" + "".join(json.dumps(u) + "\n" for u in units))  # a new line first: the last one may be torn
        write_json(home.dir / "spec.json", spec)
    wake_keeper(name)
    return spec


def check_name(name):
    if not pool.OWNER.fullmatch(name or "") or len(name) > 24:  # fleet reads 120 characters of a label, and this is what is left
        raise pool.UsageError(f"{name!r} is no name for a set: lowercase letters, digits and '-', at most 24")
    return name


def logged(name):
    try:
        return (Home(name).dir / "log").stat().st_size
    except OSError:
        return 0


def follow(name, until, at, as_json=False, mine=None):
    """Print what the keeper writes down, from byte `at` of its log, until the set is in one of these states.
    The exit status is 1 when a unit in `mine` (folders of results) did not succeed, whoever changed the list meanwhile."""
    home, missing = Home(name), 0
    while True:
        st, spec = home.state(), home.spec()
        if not as_json:
            with contextlib.suppress(OSError), open(home.dir / "log", encoding="utf-8") as f:
                f.seek(at)
                sys.stdout.write(f.read())
                at = f.tell()
                sys.stdout.flush()
        if st.get("asked") == spec["asked"] and st.get("state") in until:
            break
        missing = 0 if home.kept() else missing + 1
        if missing > 15:  # systemd starts a fallen keeper again after 20 s; nothing does after this machine restarts
            wake_keeper(name)
            missing = 0
        time.sleep(2 / RUSH)
    doc = document(name)
    show(doc, as_json)
    lost = [f for f in mine or [] if exit_status(f) != 0]
    if lost and doc["state"] not in ("failed", "timeout", "cancelled"):
        print(f"compute-pool: {len(lost)} of the {len(mine)} units of this command did not succeed, or were dropped by a later one: {lost[0].name}"
              + (" ..." if len(lost) > 1 else ""), file=sys.stderr)
    return pool.JOB_EXIT_CODES.get(doc["state"], 0) or int(bool(lost))


def spare(name, spec):
    """Machines of other sets here that would do and have nothing to do: rented already, so cheaper than any offer."""
    found = []
    for other in known():
        with contextlib.suppress(OSError, ValueError, KeyError):
            theirs, st = Home(other).spec(), Home(other).state()
            if other == name or st.get("state") != "ready" or bool(theirs.get("gpu")) != bool(spec["gpu"]) or time.time() - st["at"] > 120:
                continue
            free = [m for m in st["machines"].values() if m["phase"] == "ready" and m.get("idle", 0) > 60 and m["amount"] >= spec["at_least"]
                    and m.get('cores', 0) >= spec.get('min_cores', 0)
                    and (not spec["gpu"] or m["model"] in [g.replace("_", " ") for g in spec["gpu"]]
                         or spec["gpu"] == ["any"] and (theirs.get("gpu_mem") or 0) >= spec["gpu_mem"])]
            if free:
                found.append(f"compute-pool: {other} (owner {theirs['owner']}) has {len(free)} idle: {free[0]['amount']}x {free[0]['model']}. If it is "
                             f"yours to share, `compute-pool each {other} ...` uses it without renting another")
    return found


def started(name, args, until, at, mine=None):
    for n in left_home(args.kit):
        print(f"compute-pool: {n} stays here: a rented machine's host can read what is on it", file=sys.stderr)
    if args.detach:
        show(document(name), args.json)
        return 0
    return follow(name, until, at, args.json, mine)


def cmd_up(args):
    name = check_name(args.name)
    at = logged(name)

    def change(old, over):
        spec, fresh = wanted(args, old, name, over)
        if not fresh and (old.get("list") or {}).get("split") and (
                spec["digest"] != old["digest"] or spec["gpu"] or spec["at_least"] < old["per"]["cores"]):
            raise pool.UsageError("use another set name to change the active split kit or CPU allocation")
        spec.update(up=spec["asked"], once=False)  # start all of them, and keep them when a list is done
        if not fresh and spec.get("list") and spec["digest"] != old["digest"]:
            drop_rest(Home(name), old, spec)
        for line in spare(name, spec) if fresh else []:
            print(line, file=sys.stderr)
        if fresh and not args.json:
            pool.ask_for_speed(spec["owner"], spec.get("session"))
        return spec, fresh, []
    spec = begin(name, change)
    ours = pool.own_machines(f"--cores {spec['count']}" if not spec["gpu"] else "--gpu cuda --gpu-mem SIZE")
    if ours and not args.json:
        print(ours, file=sys.stderr)
    return started(name, args, ("ready", "running", "stopped", *FINAL), at)


def read_units(args):
    """[(the line, the command it makes)]"""
    words = args.command[1:] if args.command[:1] == ["--"] else args.command
    template = " ".join(words) if len(words) == 1 else shlex.join(words).replace("'{}'", "{}")
    if not args.units:
        if not template:
            raise pool.UsageError("each needs a file with one unit a line, or a command after --")
        return [("", template)]
    try:
        text = sys.stdin.read() if args.units == "-" else Path(args.units).read_text(encoding="utf-8")
    except OSError as exc:
        raise pool.UsageError(f"{args.units}: {exc.strerror}") from None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")]
    if not lines:
        raise pool.UsageError(f"{args.units} has no lines")
    if getattr(args, "split", None):
        return [(ln, None) for ln in lines]
    return [(ln, ln if not template else template.replace("{}", ln) if "{}" in template else f"{template} {ln}") for ln in lines]


def drop_rest(home, old, spec, named=()):
    """The units so far count only if they succeeded: with another kit they would write other results into the same folders."""
    ends = home.lines()
    spec["list"] = {**spec["list"], "at": ends, "from": ends, "added": secrets.token_hex(4)}
    gone = [u for u, (_, _, rc, _) in home.units(old).items() if rc != 0 and u not in named]
    if gone:
        print(f"compute-pool: {len(gone)} unfinished units of the earlier command are dropped, because "
              + ("the kit or setup changed" if old["digest"] != spec["digest"] else "none of them worked"), file=sys.stderr)


def split_commands(args, commands, spec, per):
    """A line names a batch in the kit. Only that batch's process may redistribute its own CPU share."""
    cores = per.get('cores', 0)
    if spec['gpu'] or not 2 <= args.split <= cores or not cores.is_integer():
        raise pool.UsageError('--split needs a CPU set and at least that many whole threads in --per')
    kit = Path(spec['kit']).resolve()

    def member(name):
        path = kit / name
        if Path(name).is_absolute() or '..' in Path(name).parts or not path.resolve().is_relative_to(kit) or not path.is_file():
            raise pool.UsageError(f'--split: {name!r} must name a file inside the kit')
        return path

    if not os.access(member(args.check), os.X_OK):
        raise pool.UsageError(f'--check {args.check}: not executable')
    options = ['--cold'] if args.cold else []
    if args.trial_threads is not None:
        try:
            # Validate before renting. Automatic topology detection belongs on the worker.
            pool.split.calibration_threads(SimpleNamespace(cores=int(cores), split=args.split, trial_threads=args.trial_threads))
        except ValueError as exc:
            raise pool.UsageError(str(exc)) from None
        options.extend(['--trial-threads', str(args.trial_threads)])
    if args.challenger is not None:
        if not os.access(member(args.challenger), os.X_OK):
            raise pool.UsageError(f'--challenger {args.challenger}: not executable')
        options.extend(['--challenger', f'./{args.challenger}'])
    result = []
    for line, _ in commands:
        path = member(line)
        try:
            pool.split.read_cases(path)
        except (OSError, ValueError) as exc:
            raise pool.UsageError(str(exc)) from None
        words = [f'./{line}', '--cores', str(int(cores)), '--split', str(args.split), '--check', f'./{args.check}', *options, '--', *args.command]
        result.append((line, 'python3 -I .pool-split.py --managed --out "$OUT/split" ' + shlex.join(words)))
    return result


def cmd_each(args):
    name = check_name(args.name)
    splitting = bool(getattr(args, 'split', None))
    if (splitting or getattr(args, 'trial_threads', None) is not None or getattr(args, 'check', None) is not None
            or getattr(args, 'challenger', None) is not None or getattr(args, 'cold', False)) and not (
            splitting and args.check and args.kit and args.units and args.command and args.command[0] != '{}'):
        raise pool.UsageError('each --split needs --check, --kit, a list of batch files and a command after --')
    commands, at, mine = read_units(args), logged(name), []

    def change(old, over):
        spec, fresh = wanted(args, old, name, over)
        listing = {} if fresh else spec.get("list") or {}
        out = os.path.abspath(args.out or listing.get("out") or f"{name}-out")
        if listing and out != listing["out"]:
            raise pool.UsageError(f"{name} already writes to {listing['out']}")
        os.makedirs(out, exist_ok=True)
        per = parse_per(args.per, spec["gpu"]) if args.per or not spec.get("per") else spec["per"]
        was_split = bool(listing.get("split"))
        if listing and (splitting != was_split or splitting and (old["digest"] != spec["digest"] or old["per"] != per)):
            raise pool.UsageError("use another set name to change the active split kit or CPU allocation")
        units = split_commands(args, commands, spec, per) if splitting else commands
        machines = {} if fresh else Home(name).state().get("machines", {})
        need = math.ceil(max(per.values()))
        there = [min(m["amount"], m.get("cores", m["amount"])) if splitting else m["amount"] for m in machines.values()]
        if there and min(there) < need:
            raise pool.UsageError(f"--per {args.per}: a machine of {name} has only {min(there)}; use another name, so that machines of that size are rented")
        spec.update(per=per, once=bool(fresh or spec.get("once")), at_least=max(spec["at_least"], need), count=max(spec["count"], need),
                    list={"out": out, "timeout": args.timeout or listing.get("timeout") or 6 * 3600, "added": secrets.token_hex(4),
                          "tries": args.tries or listing.get("tries")})
        for line in spare(name, spec) if fresh else []:
            print(line, file=sys.stderr)
        if fresh and not args.json:
            pool.ask_for_speed(spec["owner"], spec.get("session"))
        home, new = Home(name), {}
        if splitting:
            spec['list']['split'] = True
            profiles = spec['list']['profiles'] = listing.get('profiles', {})
            cold = spec['list']['cold'] = listing.get('cold', {})
            build = pool.outcomes.digest(spec['digest'], args.command, args.check, args.challenger, int(per['cores']), args.split, args.trial_threads)
        for line, cmd in units:  # the same command with the same kit is the same unit, and is not run twice
            uid = hashlib.sha256(json.dumps([cmd, spec["digest"]]).encode()).hexdigest()[:16]
            if splitting:
                profiles[uid] = build
                if args.cold:
                    cold[uid] = True
            new[uid] = [uid, f"{re.sub(r'[^A-Za-z0-9._=-]+', '_', line or name).strip('_.')[:60] or 'unit'}-{uid[:8]}", cmd]
        if listing and (old["digest"] != spec["digest"] or home.state().get("halted")):
            drop_rest(home, old, spec, new)
        else:
            spec["list"].update({"at": 0 if fresh else home.lines(), "from": listing.get("from", 0)})
        spec["list"]["typed"] = 0 if fresh else home.lines()
        mine.extend(Path(out) / folder for _, folder, _ in new.values())
        return spec, fresh, list(new.values())

    spec = begin(name, change)
    return started(name, args, ("stopped", *FINAL) if spec["once"] else ("ready", "stopped", *FINAL), at, mine)


def cmd_wait(args):
    doc = document(check_name(args.name))
    if not doc:
        raise pool.UsageError(f"no set called {args.name}" + (f"; there is {', '.join(known())}" if known() else ""))
    if doc["state"] not in FINAL and doc["state"] != "stopped":
        wake_keeper(args.name)
    spec, at = Home(args.name).spec(), logged(args.name)
    return follow(args.name, ("ready", "stopped", *FINAL), at, args.json, Home(args.name).typed(spec))


def cmd_down(args):
    name = check_name(args.name)
    if not Home(name).spec():
        raise pool.UsageError(f"no set called {name}" + (f"; there is {', '.join(known())}" if known() else ""))
    st = Home(name).state()
    if st.get("state") in FINAL and not st.get("machines"):
        show(document(name), args.json)
        return 0
    at = logged(name)
    begin(name, lambda old, _over: ({**old, "end": True, "asked": time.time()}, False, []))
    follow(name, FINAL, at, args.json)
    return 0


def runs_on(venue):
    """Whether `run` and the job commands mean a set when they are given this venue."""
    if venue is None:
        return False
    _, venues = pool.load_pool()
    return any(v["name"] == venue and v.get("adapter") == "vast" and v.get("state", "wired") == "wired" for v in venues)


def run_one(args, cmd):
    """`run --venue vast`: a set of one machine for one command, ended after it."""
    given = [flag for flag, name in (("--high-mem", "high_mem"), ("--platform", "platform"), ("--needs", "needs"), ("--dataset", "dataset"),
                                     ("--checkpoint-id", "checkpoint_id"), ("--transfer", "transfer"), ("--save-every", "save_every"), ("--ttl", "ttl"))
             if getattr(args, name)]
    if given:
        raise pool.UsageError(f"{', '.join(given)}: not for --venue vast. --input has no limit there, and what the command keeps in $OUT/save is saved while it runs")
    name = check_name(args.key or f"run-{secrets.token_hex(3)}")
    card = None if (args.accelerator or "").upper() in ("", "CPU", "NONE") else args.accelerator
    if not args.accelerator and args.gpu_mem:
        card = "any"
    if card is None and not args.cores:
        raise pool.UsageError("run --venue vast needs --gpu-mem 24G for any card with that much memory, --accelerator CARD, or --cores N")
    old = document(name)
    if old:  # the same name never starts it twice
        show(old, args.json)
        return pool.JOB_EXIT_CODES.get(old["state"], 0)
    kit = root() / name / "given"
    clear(kit)
    kit.mkdir(parents=True)
    for path in args.input:
        if not os.path.exists(path):
            raise pool.UsageError(f"--input {path}: not there")
        to = kit / os.path.basename(os.path.normpath(path))
        shutil.copytree(path, to, symlinks=True) if os.path.isdir(path) else shutil.copy2(path, to)
    bring = "".join(f'; cp -r --parents {shlex.quote(p)} "$OUT"/ || {{ echo "pool: --output {shlex.quote(p)} is not there to bring home"; [ $rc != 0 ] || rc=1; }}'
                    for p in args.output)
    return cmd_each(SimpleNamespace(
        name=name, units=None, command=[f"( {shlex.join(cmd)} ); rc=$?{bring}; exit $rc"], out=str(root() / name / "out"), per=None if card else f"{args.cores}cores",
        timeout=args.timeout, gpu=card, count=1, cores=args.cores, at_least=None if card else args.cores,
        mem=pool.parse_size(args.mem) / 2**30 if args.mem else None, gpu_mem=pool.parse_size(args.gpu_mem) / 2**30 if args.gpu_mem else None, disk=None,
        image=args.image, venue=args.venue, max_price=None, datacenter=False, unverified=False, kit=str(kit), setup=None, idle=None,
        for_=None, owner=args.owner, detach=args.detach, json=args.json, tries=1))


def print_logs(name):
    home = Home(name)
    st = home.state()
    with contextlib.suppress(OSError):
        print("\n".join((home.dir / "log").read_text(encoding="utf-8").splitlines()[-15:]))
    if st.get("setup_tail") and st.get("duds"):
        print(f"--- setup\n{st.get('setup_tail')}")
    spec = home.spec()
    out = Path((spec.get("list") or {}).get("out") or "/nonexistent")
    folders = {uid: unit[0] for uid, unit in home.units(spec).items()}
    for k, m in st.get("machines", {}).items():
        for uid in [u for u in m.get("running", []) if u in folders][:2]:
            p = subprocess.run([SSH, "-F", str(home.ssh_config), f"{name}-{k}", f"tail -n 40 .pool/work/{uid}/log"], capture_output=True, text=True)
            print(f"--- {folders[uid]}, running on {name}-{k}\n{p.stdout or p.stderr}")
    ended = sorted(((out / f / "rc").stat().st_mtime, f) for f in folders.values() if (out / f / "rc").is_file())
    bad = [(t, f) for t, f in ended if (out / f / "rc").read_text().strip() != "0"]
    for _, folder in (bad or ended)[-2:]:
        print(f"--- {folder}, exit {(out / folder / 'rc').read_text().strip()}\n" + "\n".join((out / folder / "log").read_text(errors="replace").splitlines()[-40:]))


def cmd_job(args):
    """job-status, -logs, -result and -cancel, for a set."""
    if args.verb == "job-cancel":
        return cmd_down(SimpleNamespace(name=args.key, json=args.json))
    doc = document(args.key)
    if args.verb == "job-logs":
        print_logs(args.key)
        return 0
    if args.verb == "job-result":
        if not doc["directory"]:
            raise pool.UsageError(f"{args.key} runs no list, so its files are yours to copy: rsync -e 'ssh -F {doc['ssh_config']}' {args.key}-1:PATH .")
        if doc["state"] not in FINAL and doc["units"] > doc["done"] + doc["failed"]:
            show(doc, args.json)
            return 7
        if args.into:
            if os.path.exists(args.into):
                raise pool.UsageError(f"--into {args.into} is already there")
            only = [unit[0] for unit in Home(args.key).units(Home(args.key).spec()).values()]
            shutil.copytree(os.path.join(doc["directory"], only[0]) if len(only) == 1 else doc["directory"], args.into)
            doc["directory"] = os.path.abspath(args.into)
    show(doc, args.json)
    return pool.JOB_EXIT_CODES.get(doc["state"], 0) if args.verb == "job-result" else 0
