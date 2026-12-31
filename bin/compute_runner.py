#!/usr/bin/env python3
"""The half of a compute set that lives on the rented machine. `compute_sets.py` copies it there.

Standard library, Python 3.6 or later. Everything it knows is a file under ~/.pool, so it can be
killed at any point and started again:

  queue/<order>.<id>  a unit waiting: {"cmd", "timeout"}
  work/<id>/          a unit running: its output folder, with pid, slot and log
  done/<id>/          a unit finished, its exit status in rc; removed once it is home
  drop/<id>           a unit nobody wants any more, to be stopped and removed
  setup.sh, setup.rc  what makes the machine ready, and how that went
  heartbeat, busy     touched when the keeper last called, and when the machine last did anything

  sync    one exchange with the keeper: units and settings in, what happened here out
  serve   run the units; stop this machine when nobody has called for a long time
"""
import errno
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time

POOL = os.path.expanduser("~/.pool")
CGROUP = os.environ.get("POOL_CGROUP", "/sys/fs/cgroup")
NETWORK = os.environ.get("POOL_NETWORK", "/proc/net/dev")
PROC = os.environ.get("POOL_PROC", "/proc")
SAMPLE = float(os.environ.get("POOL_SAMPLE", "20"))
QUIET_IDLE = 3600        # nobody called for this long and nothing runs: stop
QUIET_BUSY = 6 * 3600    # nobody called for this long, whatever runs: stop
RESTARTS = 3             # times a unit is started again after dying with its machine
BUSY_CORES = 0.5
CARD_EMPTY = 64          # MiB in use on a card; a program that computes on one holds hundreds
BUSY_BYTES = 50000       # a second, over the network


def at(*parts):
    return os.path.join(POOL, *parts)


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read()
    except (OSError, UnicodeDecodeError):
        return default


def write(path, text):
    fresh = "%s.%d.new" % (path, os.getpid())
    with open(fresh, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.rename(fresh, path)


def load(path, default):
    try:
        return json.loads(read(path) or "")
    except ValueError:
        return default


def touch(name):
    with open(at(name), "a"):
        os.utime(at(name), None)


def age(name):
    try:
        return max(0.0, time.time() - os.stat(at(name)).st_mtime)
    except OSError:
        return 0.0


def clear(folder):
    """Remove a folder, folders a unit made read-only in it included."""
    for inner, _, _ in os.walk(folder):
        try:
            os.chmod(inner, 0o700)
        except OSError:
            pass
    shutil.rmtree(folder, ignore_errors=True)


def open_up(folder):
    """What a unit left goes home over a login that may not be its user's: it can have used sudo, or taken permissions away."""
    def shut():
        left = False
        for inner, dirs, files in os.walk(folder):
            for name in dirs + files:
                path, need = os.path.join(inner, name), os.R_OK | (os.W_OK | os.X_OK if name in dirs else 0)
                if not os.path.islink(path) and not os.access(path, need):
                    try:
                        os.chmod(path, 0o700 if name in dirs else 0o600)
                    except OSError:
                        left = True
        return left
    if shut() and os.getuid():
        try:
            subprocess.call(["sudo", "-n", "chown", "-R", str(os.getuid()), folder], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
        shut()


def names(folder):
    try:
        return sorted(n for n in os.listdir(at(folder)) if not n.endswith(".new"))
    except OSError:
        return []


def cores():
    """What this machine may use: a container on a shared host sees every core and may use a few."""
    here = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    quota = (read(os.path.join(CGROUP, "cpu.max")) or "").split()
    if len(quota) != 2:
        quota = [read(os.path.join(CGROUP, "cpu", "cpu.cfs_%s_us" % n), "").strip() for n in ("quota", "period")]
    try:
        return min(here, float(quota[0]) / float(quota[1])) if float(quota[0]) > 0 else here
    except (ValueError, ZeroDivisionError):
        return here


def cpu_seconds():
    for line in (read(os.path.join(CGROUP, "cpu.stat")) or "").splitlines():
        if line.startswith("usage_usec"):
            return int(line.split()[1]) / 1e6
    used = (read(os.path.join(CGROUP, "cpuacct", "cpuacct.usage")) or "").strip()
    if used.isdigit():
        return int(used) / 1e9
    first = (read("/proc/stat") or "cpu 0").split("\n")[0].split()[1:]
    ticks = [int(x) for x in first]
    return (sum(ticks) - sum(ticks[3:5])) / float(os.sysconf("SC_CLK_TCK"))


def net_bytes():
    total = 0
    for line in (read(NETWORK) or "").splitlines()[2:]:
        name, _, rest = line.partition(":")
        if name.strip() != "lo" and rest.split():
            total += int(rest.split()[0]) + int(rest.split()[8])
    return total


def gpus():
    """The load of each card, in percent; [] without a card. A card that holds next to nothing does nothing: on 2026-12-30
    three of a machine's four read 100% for as long as we looked, with 2 MiB in use and no program running."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if out.returncode:
        return []
    loads = []
    for line in out.stdout.decode().split("\n"):
        if line.strip():
            load, _, held = (x.strip() for x in line.partition(","))
            loads.append(int(load) if load.isdigit() and not (held.isdigit() and int(held) < CARD_EMPTY) else 0)
    return loads


def cards_open():
    """Whether a program here has a graphics card open. On 2026-12-30 one of a machine's three cards kept 470 MiB after its program
    was killed and read 14 or 29% now and then, with no program running. Each time the machine counted as at work, and it stood idle
    for 25 minutes at $3.38 an hour without being stopped. A program that cannot be looked into counts when it uses the processor."""
    try:
        pids = [n for n in os.listdir(PROC) if n.isdigit()]
    except OSError:
        return True
    for pid in pids:
        if (read(os.path.join(PROC, pid, "comm")) or "").startswith("nvidia-persiste"):
            continue  # the driver's own service: it has every card open all the time
        try:
            if holds_card(pid):
                return True
        except PermissionError:
            if works(pid):
                return True
        except OSError:  # it has ended
            continue
    return False


def holds_card(pid):
    folders = [os.path.join(PROC, pid, "fd")]
    if not os.listdir(folders[0]):  # its first thread has ended, and the others hold the files
        folders = [os.path.join(PROC, pid, "task", t, "fd") for t in os.listdir(os.path.join(PROC, pid, "task"))]
    for folder in folders:
        for name in os.listdir(folder):
            try:
                if os.readlink(os.path.join(folder, name)).startswith("/dev/nvidia"):
                    return True
            except PermissionError:  # another user's: its files can be listed and not read
                raise
            except OSError:  # closed while we looked; the next one may be the card
                continue
    return False


def works(pid):
    """Whether a program has used more than a hundredth of a processor since it began."""
    try:
        with open(os.path.join(PROC, pid, "stat")) as f:
            fields = f.read().rpartition(")")[2].split()
        with open(os.path.join(PROC, "uptime")) as f:
            up = float(f.read().split()[0])
        tick = os.sysconf("SC_CLK_TCK")
        return (int(fields[11]) + int(fields[12])) / tick > 0.01 * (up - int(fields[19]) / tick)
    except (OSError, ValueError, IndexError):
        return False


def image_env():
    """The variables the machine's image sets. A container's ssh sessions do not get them, so a command
    that works in the image would not find its own python. Nothing that names a secret is passed on."""
    env = dict(os.environ)
    raw = b""
    try:
        with open("/proc/1/environ", "rb") as f:
            raw = f.read()
    except OSError:
        pass
    first = {}
    for part in raw.decode("utf-8", "replace").split("\0"):
        name, eq, value = part.partition("=")
        if eq and not any(w in name.upper() for w in ("KEY", "TOKEN", "SECRET", "PASSWORD")):
            first[name] = value
    path = (["/venv/main/bin"] if os.path.isdir("/venv/main/bin") else []) + first.get("PATH", "").split(":") + env.get("PATH", "").split(":")
    return dict(first, **dict(env, PATH=":".join(dict.fromkeys(p for p in path if p))))


def slots(conf, n_gpus, n_cores):
    per = conf.get("per") or {}
    if per.get("gpu"):
        return int(n_gpus / per["gpu"] + 1e-9)
    return max(1, int(n_cores / (per.get("cores") or 1) + 1e-9))


def started(pid):
    """When a process began, so a reused pid is not taken for ours. None when it is gone or a zombie."""
    text = read("/proc/%s/stat" % pid)
    if not text:
        return None
    rest = text[text.rindex(")") + 2:].split()
    return None if rest[0] == "Z" else rest[19]


def launch(script, folder, env):
    """Start a command that writes its own exit status, so no parent has to be there when it ends."""
    shell = shutil.which("bash") or "/bin/sh"
    write(os.path.join(folder, "cmd"), script)
    wrapper = '"$0" "$1/cmd" >>"$1/log" 2>&1; echo $? >"$1/rc.new"; mv "$1/rc.new" "$1/rc"'
    kit = os.path.expanduser("~/kit")
    p = subprocess.Popen(["/bin/sh", "-c", wrapper, shell, folder], cwd=kit if os.path.isdir(kit) else os.path.expanduser("~"),
                         env=env, stdin=subprocess.DEVNULL, start_new_session=True)
    write(os.path.join(folder, "pid"), "%d %s" % (p.pid, started(p.pid)))


def alive(folder):
    pid, _, began = (read(os.path.join(folder, "pid")) or "").partition(" ")
    return pid.isdigit() and began not in ("", "None") and started(pid) == began


def kill(folder):
    pid, _, began = (read(os.path.join(folder, 'pid')) or '').partition(' ')
    if not pid.isdigit() or int(pid) <= 1 or int(pid) == os.getsid(0) or started(pid) not in (None, began):
        return
    # launch() gives each unit a private session. Stop its main group first
    # so it cannot start another pilot, then any separate groups in that session.
    session = int(pid)
    try:
        os.killpg(session, signal.SIGKILL)
    except OSError:
        pass
    for name in os.listdir('/proc'):
        if name.isdigit():
            try:
                group = os.getpgid(int(name))
                if group != session and os.getsid(int(name)) == session:
                    os.killpg(group, signal.SIGKILL)
            except OSError:
                pass  # already exited


def serve():
    lock = open(at("serve.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return
    touch("busy")
    touch("extends")  # an older program that is still running here does not read conf["timeout"]
    n_gpus, n_cores = len(gpus()), cores()
    last = (time.time(), cpu_seconds(), net_bytes())
    while True:
        while True:  # children that ended leave a zombie until they are waited for
            try:
                if os.waitpid(-1, os.WNOHANG)[0] == 0:
                    break
            except OSError as exc:
                if exc.errno == errno.ECHILD:
                    break
        conf = load(at("conf.json"), {})
        working = step(conf, n_gpus, n_cores)
        if working:
            touch("busy")
        if time.time() - last[0] >= SAMPLE:
            now = (time.time(), cpu_seconds(), net_bytes())
            over = max(now[0] - last[0], 1e-3)
            if (now[1] - last[1]) / over > BUSY_CORES or (now[2] - last[2]) / over > BUSY_BYTES or any(gpus()) and cards_open():
                touch("busy")
            last = now
        dead_man(conf)
        time.sleep(0.2 if working else 1)


def limit(unit, conf):
    """The most a unit may run: what it came with, or what its list allows since, when that is more."""
    return unit.get("timeout") and max(unit["timeout"], conf.get("timeout") or 0)


def step(conf, n_gpus, n_cores):
    """Finish what ended, start what fits. True while anything is running."""
    if os.path.exists(at("setup.sh")) and not os.path.exists(at("setup.rc")):
        folder = at("setup")
        if os.path.exists(os.path.join(folder, "rc")):
            write(at("setup.rc"), read(os.path.join(folder, "rc"), "1"))
        elif not alive(folder):  # not started yet, or it died with the machine
            shutil.rmtree(folder, ignore_errors=True)
            os.makedirs(folder)
            launch(read(at("setup.sh"), "exit 1"), folder, image_env())
        return True
    for uid in names("drop"):  # here and not in sync(), or a unit could go while it is being started
        kill(at("work", uid))
        for folder in ("work", "held"):
            clear(at(folder, uid))
        for name in names("queue"):
            if name.split(".", 1)[1] == uid:
                os.remove(at("queue", name))
        os.remove(at("drop", uid))
    taken = {}
    for uid in names("work"):
        folder = at("work", uid)
        unit = load(os.path.join(folder, "unit.json"), {})
        ran, most = time.time() - (unit.get("began") or time.time()), limit(unit, conf)
        if not os.path.exists(os.path.join(folder, "rc")):
            if alive(folder):
                if not most or ran < most:
                    taken[unit.get("slot")] = uid
                    continue
                kill(folder)
                with open(os.path.join(folder, "log"), "a") as f:
                    f.write("\npool: stopped at its time limit, %d seconds\n" % most)
                write(os.path.join(folder, "rc"), "124\n")
            elif not os.path.exists(os.path.join(folder, "rc")):  # it may have finished since the first look
                unit["restarts"] = unit.get("restarts", 0) + 1
                if unit["restarts"] <= RESTARTS:
                    unit.pop("began", None)
                    write(at("queue", "0.%s" % uid), json.dumps(unit))
                    for name in ("pid", "unit.json"):  # its own files stay, so it can pick up where it was
                        if os.path.exists(os.path.join(folder, name)):
                            os.remove(os.path.join(folder, name))
                    os.rename(folder, at("held", uid))
                    continue
                write(os.path.join(folder, "rc"), "137\n")
        unit["seconds"] = round(max(0, os.stat(os.path.join(folder, "rc")).st_mtime - (unit.get("began") or time.time())), 1)
        write(os.path.join(folder, "unit.json"), json.dumps(unit))
        open_up(folder)
        clear(at("done", uid))
        os.rename(folder, at("done", uid))
    if (read(at("setup.rc")) or "0").strip() == "0":
        free = [i for i in range(slots(conf, n_gpus, n_cores)) if i not in taken]
        for name in names("queue"):
            uid = name.split(".", 1)[1]
            if os.path.isdir(at("work", uid)) or os.path.isdir(at("done", uid)):  # killed between two steps of start()
                os.remove(at("queue", name))
            elif free:
                slot = free.pop(0)
                taken[slot] = uid
                start(name, uid, slot, conf)
            else:
                break
    return bool(taken)


def start(name, uid, slot, conf):
    unit, folder = load(at("queue", name), {}), at("work", uid)
    if os.path.isdir(at("held", uid)):
        os.rename(at("held", uid), folder)
    else:
        os.makedirs(folder)
    unit.update(slot=slot, began=time.time())
    write(os.path.join(folder, "unit.json"), json.dumps(unit))
    os.remove(at("queue", name))
    per = conf.get("per") or {}
    env = dict(image_env(), OUT=folder, UNIT=uid, SLOT=str(slot))
    if per.get("gpu"):
        first = int(slot * per["gpu"] + 1e-9)
        env["CUDA_VISIBLE_DEVICES"] = ",".join(str(first + i) for i in range(max(1, int(per["gpu"]))))
    else:
        env.setdefault("OMP_NUM_THREADS", str(max(1, int(per.get("cores") or 1))))
    launch(unit.get("cmd") or "exit 1", folder, env)


def dead_man(conf):
    """End the charge when the workstation is off or has forgotten this machine: only it would have done so."""
    quiet, idle = age("heartbeat"), age("busy")
    if conf.get("guard") != "vast" or not (quiet > QUIET_BUSY or quiet > QUIET_IDLE and idle > QUIET_IDLE / 6):
        return
    try:
        with open("/proc/1/environ", "rb") as f:
            env = dict(p.split(b"=", 1) for p in f.read().split(b"\0") if b"=" in p)
        import urllib.request
        req = urllib.request.Request(  # a stop, never a delete: the disk may hold the only copy
            "https://console.vast.ai/api/v0/instances/%s/" % env[b"CONTAINER_ID"].decode(), method="PUT",
            data=b'{"state":"stopped"}', headers={"Authorization": "Bearer " + env[b"CONTAINER_API_KEY"].decode(),
                                                  "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as exc:  # nothing may end this loop
        write(at("dead-man.txt"), "%s\n" % type(exc).__name__)
    time.sleep(60)


def sync():
    ask = json.loads(sys.stdin.read() or "{}")
    for folder in ("queue", "work", "done", "held", "drop"):
        os.makedirs(at(folder), exist_ok=True)
    if "conf" in ask:
        write(at("conf.json"), json.dumps(ask["conf"]))
    n_cores = cores()
    if "setup" in ask and n_cores >= ask["setup"].get("min_cores", 0) and read(at("setup.id")) != ask["setup"]["id"]:
        kill(at("setup"))
        shutil.rmtree(at("setup"), ignore_errors=True)
        write(at("setup.sh"), ask["setup"]["script"])
        if os.path.exists(at("setup.rc")):  # last: while it is there, serve() starts no setup
            os.remove(at("setup.rc"))
        write(at("setup.id"), ask["setup"]["id"])
    for uid in ask.get("forget") or []:
        clear(at("done", uid))
    for uid in ask.get("drop") or []:
        write(at("drop", uid), "")
    have = {n.split(".", 1)[1] for n in names("queue")} | set(names("work")) | set(names("done"))
    for i, unit in enumerate(ask.get("feed") or []):
        if unit["id"] not in have:
            write(at("queue", "%020d.%s" % (time.time() * 1e6 + i, unit["id"])), json.dumps({k: unit[k] for k in ("cmd", "timeout")}))
    touch("heartbeat")
    with open(at("serve.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
            idle = True
        except OSError:
            idle = False
    if idle:
        with open(at("serve.log"), "a") as log:
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "serve"], stdin=subprocess.DEVNULL, stdout=log,
                             stderr=log, start_new_session=True, cwd=POOL)
    now, n_gpus = time.time(), len(gpus())
    rc = (read(at("setup.rc")) or "").strip()
    done = []
    for uid in names("done"):
        unit = load(at("done", uid, "unit.json"), {})
        done.append([uid, int((read(at("done", uid, "rc")) or "1").strip() or 1), unit.get("seconds")])
    conf, work = load(at("conf.json"), {}), {uid: load(at("work", uid, "unit.json"), {}) for uid in names("work")}
    running = [[uid, round(now - (unit.get("began") or now), 1)] for uid, unit in work.items()]
    disk = os.statvfs(POOL)
    print(json.dumps({
        "cores": n_cores, "gpus": n_gpus, "slots": slots(conf, n_gpus, n_cores),
        "queued": [n.split(".", 1)[1] for n in names("queue")], "running": running, "done": done,
        "saves": [uid for uid, _ in running if os.path.exists(at("work", uid, "save"))],
        "limits": {uid: limit(unit, conf) for uid, unit in work.items() if limit(unit, conf)} if os.path.exists(at("extends")) else {},
        "idle": 0 if idle else round(age("busy")), "free_gb": round(disk.f_bavail * disk.f_frsize / 1e9, 1),
        "setup": None if not os.path.exists(at("setup.sh")) else {
            "rc": int(rc) if rc.isdigit() else None, "tail": (read(at("setup", "log")) or "")[-1500:]},
    }))


if __name__ == "__main__":
    os.makedirs(POOL, exist_ok=True)
    {"sync": sync, "serve": serve}[sys.argv[1]]()
