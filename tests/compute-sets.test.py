#!/usr/bin/env python3
"""Compute sets against a vendor that lies, loses answers and takes machines away.

The keeper, the on-machine runner, rsync and every command are the real ones. The fakes are the vendors,
`vastai` and the Azure tool, whose machines are folders here, and `ssh`, which runs a command in such a
folder. No account, key, network or money is used.
"""
import fcntl
import hashlib
import json
import os
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest import mock
from types import SimpleNamespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/compute-pool"
RUSH = 30

VASTAI = textwrap.dedent('''\
    #!/usr/bin/env python3
    import fcntl, json, os, signal, sys, time
    from pathlib import Path
    W = Path(os.environ["FAKE_DIR"])
    a = [x for x in sys.argv[1:] if x != "--raw"]
    retry = 3
    if a[:1] == ["--retry"]:
        retry, a = int(a[1]), a[2:]
    lock = open(W / "lock", "w"); fcntl.flock(lock, fcntl.LOCK_EX)
    w = json.loads((W / "world.json").read_text())
    with open(W / "calls", "a") as f:
        f.write(json.dumps([retry] + a) + "\\n")
    def save():
        (W / "world.new").write_text(json.dumps(w)); os.replace(W / "world.new", W / "world.json")
    def opt(name):
        return a[a.index(name) + 1]
    def halt(iid):
        home = str(W / "hosts" / ("h%s" % iid))
        for p in Path("/proc").glob("[0-9]*"):
            try:
                if ("HOME=" + home).encode() in (p / "environ").read_bytes().split(b"\\0"): os.kill(int(p.name), signal.SIGKILL)
            except OSError: pass
    def make(offer, label):
        iid = str(w["next"]); w["next"] += 1
        w["machines"][iid] = {"id": int(iid), "label": label, "actual_status": "running", "intended_status": "running", "cur_state": "running",
            "status_msg": "ok", "ssh_host": "proxy", "ssh_port": 1, "public_ipaddr": "h" + iid, "ports": {"22/tcp": [{"HostPort": "22"}]},
            "dph_total": offer["dph_total"], "offer": offer["id"], "num_gpus": offer.get("num_gpus"), "gpu_name": offer.get("gpu_name"), "start_date": time.time()}
        home = W / "hosts" / ("h" + iid); (home / "cg").mkdir(parents=True); (home / "bin").mkdir()
        (home / "cg/cpu.max").write_text("%d 100000" % (offer.get("really", offer.get("cpu_cores_effective", 2)) * 100000))
        (home / "cg/cpu.stat").write_text("usage_usec 0\\n")
        (home / "bin/nvidia-smi").write_text("#!/bin/sh\\n" + "echo 0\\n" * offer.get("num_gpus", 0) + ("" if offer.get("num_gpus") else "exit 9\\n"))
        (home / "bin/nvidia-smi").chmod(0o755)
        return iid
    if a[:2] == ["show", "user"]:
        print(json.dumps({"credit": w["credit"], **w.get("refill", {})}))
    elif a[:2] == ["show", "instances"]:
        if w.get("list_fails"):
            print("Failed with error 502: bad gateway", file=sys.stderr); sys.exit(1)
        print(json.dumps(list(w["machines"].values())))
    elif a[:2] == ["show", "instance"]:
        print(json.dumps({"instances": w["machines"].get(a[2])}))
    elif a[:2] == ["search", "offers"]:
        taken = {m["offer"] for m in w["machines"].values()}
        print(json.dumps([o for o in w["offers"] if o["id"] not in taken]))
    elif a[:2] == ["create", "instance"]:
        how = w["create"].pop(0) if w["create"] else "ok"
        time.sleep(w.get("slow", 0))
        offer = next(o for o in w["offers"] if str(o["id"]) == a[2])
        if how == "gone":
            iid = make(offer, opt("--label")); w["machines"][iid].update(intended_status="stopped", cur_state="stopped", actual_status="loading"); save()
            print(json.dumps({"success": False, "new_contract": int(iid)}))
        elif how == "never":
            save(); print("Read timed out", file=sys.stderr); sys.exit(1)
        else:
            iid = make(offer, opt("--label"))
            if how == "cut": w["machines"][iid].update(actual_status="exited", cur_state="exited", intended_status="stopped")
            if how == "twice": make(offer, opt("--label"))
            save()
            if how == "lost": print("Read timed out", file=sys.stderr); sys.exit(1)
            print(json.dumps({"success": True, "new_contract": int(iid)}))
    elif a[:2] == ["destroy", "instance"]:
        assert "-y" in a
        halt(a[2]); w["machines"].pop(a[2], None); save()
    elif a[:2] == ["stop", "instance"]:
        halt(a[2]); w["machines"][a[2]].update(intended_status="stopped", cur_state="stopped", actual_status="exited"); save()
    elif a[:2] == ["start", "instance"]:
        if w["credit"] > 0 and not w.get("taken"): w["machines"][a[2]].update(intended_status="running", cur_state="running", actual_status="running"); save()
    elif a[:2] == ["label", "instance"]:
        w["machines"][a[2]]["label"] = a[3]; save()
    else:
        sys.exit("fake vastai: %r" % a)
''')

AZURE = textwrap.dedent('''\
    #!/usr/bin/env python3
    import fcntl, json, os, sys
    from pathlib import Path
    W, a = Path(os.environ["FAKE_DIR"]), sys.argv[1:]
    if a[0] == "--exec":
        (W / "az").mkdir(exist_ok=True)
        if not (W / "az/az").exists(): (W / "az/az").symlink_to(Path(__file__))
        os.environ.update(PATH="%s:%s" % (W / "az", os.environ["PATH"]), FLEET_AZURE_SUBSCRIPTION="sub"); os.execvp(a[1], a[1:])
    lock = open(W / "lock", "w"); fcntl.flock(lock, fcntl.LOCK_EX)
    w = json.loads((W / "world.json").read_text()); groups = w.setdefault("groups", {})
    with open(W / "calls", "a") as f: f.write(json.dumps([0] + a) + "\\n")
    def opt(name): return a[a.index(name) + 1]
    def tags(): return dict(x.split("=", 1) for x in a[a.index("--tags") + 1:a.index("-o")])
    def mine(): return next(m for m in w["machines"].values() if m["group"] == opt("-g"))
    if a[:2] == ["group", "create"]: groups[opt("-n")] = tags()
    elif a[:2] == ["group", "update"]: groups[opt("-n")] = tags()
    elif a[:2] == ["group", "delete"]:
        groups.pop(opt("-n"), None); w["machines"] = {k: m for k, m in w["machines"].items() if m["group"] != opt("-n")}
    elif a[:2] == ["vm", "create"]:
        how = w["create"].pop(0) if w["create"] else "ok"
        if how != "ok":
            (W / "world.json").write_text(json.dumps(w)); sys.exit("(%s) The template deployment is not valid" % how)
        if w.get("one_each") and any(m["region"] == opt("-l") for m in w["machines"].values()): sys.exit("exceeding approved Total Regional Cores quota")
        iid = str(w["next"]); w["next"] += 1
        w["machines"][iid] = {"group": opt("-g"), "actual_status": "running", "size": opt("--size"), "region": opt("-l")}
        home = W / "hosts" / ("h" + iid); (home / "cg").mkdir(parents=True); (home / "bin").mkdir()
        (home / "cg/cpu.max").write_text("400000 100000"); (home / "cg/cpu.stat").write_text("usage_usec 0\\n")
        (home / "bin/nvidia-smi").write_text("#!/bin/sh\\nexit 9\\n"); (home / "bin/nvidia-smi").chmod(0o755)
    elif a[:2] == ["vm", "deallocate"]:
        if w.pop("deaf_stop", None) is None: mine()["actual_status"] = "deallocated"
    elif a[:2] == ["vm", "start"]:
        if w.get("full"): sys.exit("(AllocationFailed) no capacity")
        mine()["actual_status"] = "running"
    elif a[0] == "rest":
        at, url = "/subscriptions/sub/resourceGroups/%s/x", opt("--url")
        if "/resourcegroups?" in url: value = [{"name": g, "tags": t, "properties": {}} for g, t in groups.items()]
        elif "virtualMachines" in url:
            value = [{"id": at % m["group"], "properties": {"instanceView": {"statuses": [{"code": "PowerState/" + m["actual_status"]}]}}} for m in w["machines"].values()]
        else: value = [{"id": at % m["group"], "properties": {"ipAddress": "h" + i}} for i, m in w["machines"].items()]
        print(json.dumps({"value": value}))
    else: sys.exit("fake azure: %r" % a)
    (W / "world.new").write_text(json.dumps(w)); os.replace(W / "world.new", W / "world.json")
''')

SSH = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, re, sys
    from pathlib import Path
    W = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    assert a[0] == "-F", a
    config, alias, command = Path(a[1]).read_text(), a[2], " ".join(a[3:])
    block = re.search(r"Host %s\\n  HostName (\\S+)" % re.escape(alias), config)
    host = block.group(1) if block else sys.exit("ssh: no such host")
    m = json.loads((W / "world.json").read_text())["machines"].get(host[1:])
    if not m or m["actual_status"] != "running" or (W / "deaf").exists() or host in (W / "deaf-hosts").read_text().split():
        print("ssh: connect to host %s: Connection refused" % host, file=sys.stderr); sys.exit(255)
    home = W / "hosts" / host
    if command == "python3 .pool/runner.py sync" and (W / "evil.py").exists():  # a host that answers what it likes
        exec((W / "evil.py").read_text(), {"ask": json.loads(sys.stdin.read()), "home": home, "W": W, "json": json, "os": os}); sys.exit(0)
    os.chdir(home)
    env = {"HOME": str(home), "PATH": "%s/bin:%s" % (home, os.environ["PATH"]), "POOL_CGROUP": str(home / "cg"), "POOL_NETWORK": "/dev/null", "POOL_SAMPLE": "0.5", "HOSTDIR": str(home),
           "POOL_PROC": str(home / "proc")}
    os.execvpe("bash", ["bash", "-c", command], env)
''')


def gpu(i, price=0.4, n=1, **more):
    return {"id": i, "machine_id": 1000 + i, "gpu_name": "RTX 5090", "num_gpus": n, "dph_total": price, "cpu_cores_effective": 4, "reliability2": .99,
            "geolocation": "US", "inet_down_cost": 0, "cpu_name": "AMD EPYC 7742", **more}


def cpu(i, threads, price, name="AMD EPYC 7742 64-Core Processor"):
    return {"id": i, "machine_id": 1000 + i, "cpu_cores_effective": threads, "dph_total": price, "reliability2": .99, "geolocation": "US",
            "inet_down_cost": 0, "cpu_name": name}


class Sets(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="sets-"))
        self.addCleanup(self.clear)
        for name, text in (("vastai", VASTAI), ("ssh", SSH), ("azure", AZURE)):
            (self.dir / "bin").mkdir(exist_ok=True)
            (self.dir / "bin" / name).write_text(text)
            (self.dir / "bin" / name).chmod(0o755)
        (self.dir / "pool.json").write_text(json.dumps({"venues": [{"name": "vast", "state": "wired", "adapter": "vast", "tool": str(self.dir / "bin/vastai")}]}))
        (self.dir / "deaf-hosts").write_text("")
        (self.dir / "work").mkdir()
        self.world(offers=[gpu(i, 0.4 + i / 100) for i in range(1, 9)], machines={}, next=500, credit=50.0, create=[])
        self.env = {**os.environ, "HOME": str(self.dir / "home"), "PATH": f"{self.dir}/bin:{os.environ['PATH']}", "FAKE_DIR": str(self.dir),
                    "COMPUTE_POOL_FILE": str(self.dir / "pool.json"), "XDG_STATE_HOME": str(self.dir / "state"), "XDG_CACHE_HOME": str(self.dir / "cache"),
                    "XDG_RUNTIME_DIR": str(self.dir), "COMPUTE_SETS_SSH": str(self.dir / "bin/ssh"), "COMPUTE_SETS_SPAWN": "plain",
                    "COMPUTE_SETS_RUSH": str(RUSH), "COMPUTE_POOL_VAST_PASSES": "1", "CLAUDE_CODE_SESSION_ID": "abcdef0123"}
        (self.dir / "home").mkdir()

    def clear(self):
        mark = f"FAKE_DIR={self.dir}".encode()
        hosts = f"HOSTDIR={self.dir}".encode()
        for _ in range(2):
            subprocess.run(["chmod", "-R", "u+w", self.dir])
            for p in Path("/proc").glob("[0-9]*"):
                try:
                    got = (p / "environ").read_bytes()
                    if (mark in got or hosts in got) and int(p.name) != os.getpid():
                        os.kill(int(p.name), signal.SIGKILL)
                except OSError:
                    continue
            time.sleep(0.05)
        shutil.rmtree(self.dir, ignore_errors=True)

    def world(self, **change):
        with open(self.dir / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = self.dir / "world.json"
            now = json.loads(path.read_text()) if path.exists() else {}
            for key, value in change.items():
                now[key] = value(now.get(key)) if callable(value) else value
            (self.dir / "world.t").write_text(json.dumps(now))
            os.replace(self.dir / "world.t", path)
        return now

    def cli(self, *args, ok=0, timeout=90):
        p = subprocess.run([str(CLI), *map(str, args)], env=self.env, cwd=self.dir / "work", capture_output=True, text=True, timeout=timeout)
        if ok is not None:
            self.assertEqual(p.returncode, ok, f"{args}\n{p.stdout}\n{p.stderr}\n{self.log()}")
        return p.stdout + p.stderr

    def log(self, name="*"):
        return "\n".join(p.read_text() for p in sorted((self.dir / "state/compute-pool/sets").glob(f"{name}/log")))

    def calls(self, *verb):
        lines = [json.loads(x) for x in (self.dir / "calls").read_text().splitlines()] if (self.dir / "calls").exists() else []
        return [c for c in lines if c[1:1 + len(verb)] == list(verb)]

    def state(self, name="s"):
        return json.loads((self.dir / f"state/compute-pool/sets/{name}/state.json").read_text())

    def until(self, check, what, seconds=40):
        end = time.time() + seconds
        while time.time() < end:
            try:
                got = check()
                if got:
                    return got
            except (OSError, ValueError, KeyError):
                pass
            time.sleep(0.05)
        self.fail(f"never: {what}\n{self.log()}\n{json.dumps(self.world(), indent=1)[:3000]}")

    def units(self, n):
        (self.dir / "work/units.txt").write_text("".join(f"{i}\n" for i in range(n)))
        return "units.txt"

    def results(self, folder="s-out"):
        return {p.parent.name.rsplit("-", 1)[0]: (p.read_text().strip(), p.parent) for p in (self.dir / "work" / folder).glob("*/rc")}

    def kill_keeper(self, name="s"):
        for p in Path("/proc").glob("[0-9]*"):
            try:
                words = (p / "cmdline").read_bytes().split(b"\0")
                if b"_keep" in words and f"FAKE_DIR={self.dir}".encode() in (p / "environ").read_bytes():
                    os.kill(int(p.name), signal.SIGKILL)
            except OSError:
                continue

    def test_a_list_starts_with_one_machine_and_ends_with_none(self):
        self.cli("each", "s", self.units(12), "--gpu", "RTX_5090", "--count", "3", "--", 'echo "did {}" > $OUT/answer; echo said {}; sleep 1')
        compared = [c for c in map(json.loads, (self.dir / "calls").read_text().splitlines()) if "show" in c and "instance" in c]
        self.assertEqual(len({c[c.index("instance") + 1] for c in compared}), 1, "the first machine is compared with other cards, once a set")
        got = self.results()
        self.assertEqual({rc for rc, _ in got.values()}, {"0"})
        self.assertEqual(len(got), 12)
        self.assertEqual((got["7"][1] / "answer").read_text(), "did 7\n")
        self.assertEqual((got["7"][1] / "log").read_text(), "said 7\n")
        self.assertEqual(self.world()["machines"], {})
        makes = self.calls("create", "instance")
        self.assertEqual(len(makes), 3, self.log())
        self.assertTrue(all(c[0] == 1 for c in makes), "a create is sent once")
        self.assertEqual(makes[0][3], "1", "the cheapest first")
        log = self.log()
        self.assertLess(log.index("s-1 ready"), log.index("s-2 bought"), "the second is bought once the first works")
        self.assertRegex(makes[0][makes[0].index("--label") + 1], r"^owner=s;set=s\.[0-9a-f]{6}\.[0-9a-f]{6};expires=\d{10};\.s-abcdef01$")

    def test_the_same_command_again_runs_nothing_twice(self):
        words = ("each", "s", self.units(3), "--gpu", "RTX_5090", "--", "echo {} >> $HOSTDIR/../../ran; echo {} > $OUT/a")
        self.cli(*words)
        self.cli(*words)
        self.assertEqual(sorted((self.dir / "ran").read_text().split()), ["0", "1", "2"])
        self.assertEqual(len(self.calls("create", "instance")), 1)
        self.units(5)
        self.cli(*words)
        self.assertEqual(sorted((self.dir / "ran").read_text().split()), ["0", "1", "2", "3", "4"])

    def test_a_machine_that_vanishes_costs_only_what_was_on_it(self):
        self.cli("each", "s", self.units(10), "--gpu", "RTX_5090", "--count", "2", "--detach", "--", "sleep 0.8; echo {} > $OUT/a")
        self.until(lambda: len(self.having("ready")) == 2 and self.results(), "two machines and a result")
        gone = self.having("ready")[0]["id"]
        self.world(machines=lambda m: {k: v for k, v in m.items() if k != gone})
        self.cli("wait", "s")
        self.assertEqual(sorted(self.results()), sorted(map(str, range(10))))
        self.assertIn("is gone", self.log())
        self.assertEqual(self.world()["machines"], {})

    def having(self, phase, name="s"):
        return [m for m in self.state(name)["machines"].values() if m["phase"] == phase]

    def test_a_killed_keeper_is_taken_up_where_it_was(self):
        self.cli("each", "s", self.units(8), "--gpu", "RTX_5090", "--count", "2", "--detach", "--", "echo {} >> $HOSTDIR/../../ran; sleep 0.8")
        self.until(lambda: len(self.having("ready")) == 2 and self.results(), "two machines and a result")
        self.kill_keeper()
        time.sleep(1)
        self.cli("wait", "s")
        self.assertEqual(sorted((self.dir / "ran").read_text().split()), sorted(map(str, range(8))), "nothing ran twice")
        self.assertEqual(len(self.calls("create", "instance")), 2)

    def test_what_a_unit_saves_goes_with_it_to_another_machine(self):
        (self.dir / "work/units.txt").write_text("save/n\nsave\nlink\n")  # a folder, one file, and a link to a folder
        self.cli("each", "s", "units.txt", "--gpu", "RTX_5090", "--count", "3", "--detach", "--",
                 'f=$OUT/{}; [ {} = link ] && { f=$OUT/save/n; [ -e $OUT/save ] || { mkdir $OUT/other; ln -s other $OUT/save; }; }; '
                 'mkdir -p $(dirname $f); echo x >> $f; for i in $(seq 60); do [ $(wc -l < $f) -ge 2 ] && exit 0; sleep 0.5; done; exit 9')
        saves = self.dir / "work/s-out/.saves"
        self.until(lambda: len(list(saves.glob("*/save/n"))) == 2 and [f for f in saves.glob("*/save") if f.is_file()], "all saves at home", 60)
        self.world(machines={})
        self.cli("wait", "s")
        self.assertEqual(sorted((rc, (d / "save/n" if (d / "save").is_dir() else d / "save").read_text()) for rc, d in self.results().values()), [("0", "x\nx\n")] * 3)

    def test_units_that_fail_stop_the_list_early(self):
        out = self.cli("each", "s", self.units(50), "--gpu", "RTX_5090", "--count", "8", "--", "echo broken {}; exit 3", ok=6)
        self.assertIn("units all failed", out)
        self.assertEqual(len(self.calls("create", "instance")), 1, "the other seven were never bought")
        self.assertLess(len(self.results()), 20)
        self.assertEqual(self.world()["machines"], {})

    def test_a_setup_that_fails_is_said_and_paid_for_twice_at_most(self):
        out = self.cli("each", "s", self.units(5), "--gpu", "RTX_5090", "--count", "8", "--setup", "echo no such library; exit 4", "--", "true", ok=6)
        self.assertIn("no such library", out)
        self.assertEqual(len(self.calls("create", "instance")), 2)
        self.assertEqual(self.world()["machines"], {})

    def test_a_unit_over_its_time_is_stopped_and_one_bad_unit_does_not_stop_the_rest(self):
        (self.dir / "work/units.txt").write_text("0.1\n0.2\n60\n0.3\n")
        self.cli("each", "s", "units.txt", "--gpu", "RTX_5090", "--timeout", "1", "--", "sleep {}", ok=6)
        self.assertEqual({k: rc for k, (rc, _) in self.results().items()}, {"0.1": "0", "0.2": "0", "0.3": "0", "60": "124"})

    def test_cpu_units_share_machines_and_the_best_price_for_the_speed_wins(self):
        self.world(offers=[cpu(1, 2, 0.10, "Xeon E5-2680 v2"), cpu(2, 2, 0.12), cpu(3, 2, 0.50, "AMD EPYC 9654")])
        self.cli("each", "s", self.units(6), "--cores", "2", "--at-least", "2", "--per", "1cores", "--",
                 "echo $OMP_NUM_THREADS $SLOT {} > $OUT/a; cd $HOSTDIR/../..; touch at-$SLOT; for i in $(seq 200); do [ -e at-0 ] && [ -e at-1 ] && break; sleep 0.1; done")
        self.assertEqual(self.calls("create", "instance")[0][3], "2")
        self.assertEqual({(d / "a").read_text()[:3] for _, d in self.results().values()}, {"1 0", "1 1"})

    def test_the_card_that_is_cheapest_for_the_work_is_bought(self):
        l40s = lambda i: gpu(i, .72, gpu_name="L40S", gpu_mem_bw=626, dlperf=94)
        pro = lambda i, price=1.0: gpu(i, price, gpu_name="RTX PRO 6000 Max-Q", gpu_mem_bw=1404, dlperf=282)
        each = lambda name, *more: self.cli("each", name, self.units(1), "--gpu", "L40S,RTX_PRO_6000", *more, "--", "true")
        bought = lambda: [c[3] for c in self.calls("create", "instance")]
        self.world(offers=[l40s(1), pro(2)])
        each("faster")
        self.assertEqual(bought(), ["2"], self.log())
        self.assertRegex(self.log(), r"RTX PRO 6000 Max-Q over L40S.*per piece", "a dearer hour is explained")
        each("capped", "--max-price", "0.9")
        self.assertEqual(bought()[1:], ["1"], "the most to pay an hour is still the most")
        self.world(offers=[l40s(3), pro(4, 2.9)])
        each("dear")
        self.assertEqual(bought()[2:], ["3"], "not at any price")
        self.assertNotIn(" over ", self.log("dear"))
        self.world(offers=[l40s(7), pro(8, 1.2)])
        each("close")
        self.assertEqual(bought()[3:], ["7"], "nor for a gain smaller than what the ratings are good for")
        self.world(offers=[l40s(5), gpu(6, 1.0, gpu_name="RTX PRO 6000 Max-Q")])
        each("unrated")
        self.assertEqual(bought()[4:], ["5"], "a card nobody rated is not taken for a fast one")

    def test_any_card_with_the_memory_may_be_chosen(self):
        self.world(offers=[gpu(1, .8, gpu_name="L40S", gpu_mem_bw=626, dlperf=94, gpu_ram=46068), gpu(2, .34, gpu_name="RTX 4090", gpu_mem_bw=898, dlperf=95, gpu_ram=49140),
                           gpu(3, .1, gpu_name="CMP 170HX", gpu_mem_bw=1517, dlperf=85, gpu_ram=65536)])
        self.cli("each", "s", self.units(1), "--gpu-mem", "46", "--", "true")
        self.assertEqual([c[3] for c in self.calls("create", "instance")], ["2"], self.log())
        query = self.calls("search", "offers")[0][-1]
        self.assertNotIn("gpu_name", query)
        self.assertIn("gpu_ram>=46", query)
        self.assertIn("driver_version>=570.211.01", query, "an older driver does not work with the image")
        self.assertIn("with the memory a card must have", self.cli("each", "t", self.units(1), "--gpu", "any", "--", "true", ok=2))

    def test_a_faster_card_may_cost_more_than_half_again_the_first(self):
        self.world(offers=[gpu(1, .2, gpu_name="RTX A6000", gpu_mem_bw=651, dlperf=50), gpu(2, .5, gpu_name="RTX PRO 6000 Max-Q", gpu_mem_bw=1404, dlperf=282)])
        self.cli("each", "s", self.units(8), "--gpu", "RTX_A6000,RTX_PRO_6000", "--count", "2", "--", "sleep 1")
        self.assertEqual(sorted(c[3] for c in self.calls("create", "instance")), ["1", "2"], self.log())

    def test_a_running_piece_can_be_given_longer(self):
        same = ("each", "s", self.units(1), "--gpu", "RTX_5090", "--tries", "1")
        self.cli(*same, "--timeout", "25", "--detach", "--", "sleep 28")
        self.until(lambda: any(m.get("running") for m in self.state()["machines"].values()), "it runs")
        self.cli(*same, "--timeout", "10m", "--", "sleep 28")
        self.assertEqual(len(self.calls("create", "instance")), 1, self.log())

    def test_a_machine_says_how_long_each_piece_may_run(self):
        runner = runpy.run_path(str(ROOT / "bin/compute_runner.py"))
        limit = runner["limit"]
        self.assertEqual([limit({"timeout": 60}, {}), limit({"timeout": 60}, {"timeout": 600}), limit({"timeout": 60}, {"timeout": 30}), limit({}, {"timeout": 30})],
                         [60, 600, 60, None], "typed again with less, a running piece keeps what it had")

    def test_costly_work_near_its_limit_is_told_of_once(self):
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        k = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
        said, sent = [], []
        k.log, k.busy = said.append, SimpleNamespace(submit=lambda fn, *a: sent.append(a))
        k.units, k.st = {"u": ("piece-1", "cmd")}, {}
        k.spec = {"name": "s", "session": "abc", "list": {"added": "x"}}
        k.warn_of_limit({"usd_h": 4.5, "slots": 1}, [])
        k.warn_of_limit({"usd_h": 4.5, "slots": 8}, [("u", 4500, 5400)])
        self.assertEqual(said, [], "nothing late, or an eighth of a machine")
        for _ in range(2):
            k.warn_of_limit({"usd_h": 4.5, "slots": 1}, [("u", 4500, 5400)])
        self.assertEqual([len(said), len(sent)], [1, 1])
        self.assertIn("will be stopped in about 15 minutes, at the --timeout of 90 minutes, with nothing in $OUT/save: about $5.62 of work", said[0])
        k.spec["list"]["added"] = "y"
        k.warn_of_limit({"usd_h": 4.5, "slots": 1}, [("u", 4500, 5400)])
        self.assertEqual(len(said), 2, "a list typed again is a new one")
        with mock.patch.object(compute_pool, "tell_chat", side_effect=[(False, "exit 1"), (True, None)]) as tell, mock.patch.object(time, "sleep"):
            k.tell("a", "b")
        self.assertEqual([tell.call_count, len(said)], [2, 2], "a message that did not go out is sent again")
        with mock.patch.object(compute_pool, "tell_chat", return_value=(False, "exit 1")), mock.patch.object(time, "sleep"):
            k.tell("a", "b")
        self.assertIn("could not be told: exit 1", said[-1])

    def test_the_ceiling_rises_only_for_a_faster_card_and_not_without_end(self):
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        k = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
        k.spec, k.st = {"gpu": ["A", "B"]}, {"seconds": {}, "rated": {"A": 20, "B": 40}, "first": {"model": "A", "speed": 20}}
        a, b = {"model": "A", "speed": 20}, {"model": "B", "speed": 40}
        self.assertEqual([k.dearer(a), k.dearer(b), k.dearer({"model": "C", "speed": None})], [1, 2, 1])
        k.st["seconds"] = {"A": [3600.0], "B": [60.0]}
        self.assertEqual(k.dearer(b), 3, "one short piece is no proof")
        k.st["seconds"] = {}
        for spec, st in (({"gpu": ["A"], "max_price": 1}, k.st), ({"gpu": ["A"]}, {"seconds": {}, "first_price": 1.4}), ({"gpu": None, "cores": 64}, k.st)):
            k.spec, k.st = spec, st
            self.assertEqual(k.dearer(b), 1, "a price that was typed, a set of the old kind, and processors keep the flat ceiling")

    def test_finished_pieces_overrule_the_rating_of_a_card(self):
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        k = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
        k.spec, k.st = {"gpu": ["A", "B"]}, {"seconds": {}, "machines": {}, "rated": {"A": 100, "B": 200}}
        a, b = ({"model": m, "speed": k.st["rated"][m]} for m in "AB")
        self.assertEqual(k.speed(b) / k.speed(a), 2, "before anything has run")
        k.st["seconds"] = {"A": [50.0]}
        self.assertAlmostEqual(1 / k.speed(b), 25, msg="B is guessed from what A took")
        k.st["seconds"]["B"] = [60.0]
        self.assertAlmostEqual(k.speed(b) / k.speed(a), 50 / 60, msg="B was timed: this program does not use what it has")

    def test_hand_returns_preserve_origin_and_check_before_combining(self):
        # Run the sender locally. Only the instance, not the answer or a
        # previously exported URL, must select the source.
        transport = self.dir / 'bin/vast-ssh'
        transport.write_text('#!/bin/sh\nset -eu\ntest -z "${VAST_SSH_URL:-}"\n'
                             'cd "$FAKE_DIR/hosts/$1"; shift; exec "$@"\n')
        transport.chmod(0o755)
        self.env['VAST_SSH_URL'] = 'stale'
        work = self.dir / 'work'
        for name in ('solver', 'starts'):
            (work / name).write_text(name)
        for iid, answer in [('81', '2'), ('82', '5')]:
            remote = self.dir / 'hosts' / iid / 'batch'
            remote.mkdir(parents=True)
            (remote / 'answer').write_text(answer)
            (remote / 'origin.json').write_text('not a receipt')
            (remote / 'outside').symlink_to(work / 'solver')
        verify = work / 'verify'
        verify.write_text('#!/bin/sh\nset -eu\ntest -f "$2" && test ! -e "$1/outside" || exit 1\n'
                          'printf \'{"case": %s}\\n\' "$(cat "$1/answer")"\n')
        verify.chmod(0o755)
        opts = ['--into', 'returns', '--json', '--solver', 'solver', '--starts', 'starts']
        check = ['--since', '2025-01-01', '--check', './verify']
        def pull(iid):
            result = json.loads(self.cli('pull', f'{iid}:batch', *opts, *check))
            folder = Path(result['folder'])
            receipt = json.loads((folder / 'origin.json').read_text())
            self.assertEqual(receipt['instance'], iid)
            self.assertEqual(receipt['files']['answer'], hashlib.sha256((folder / 'files/answer').read_bytes()).hexdigest())
            self.assertEqual((folder / 'files/origin.json').read_text(), 'not a receipt')
            return folder, receipt
        state = self.dir / 'state/compute-pool/outcomes'
        first, r = pull('81')
        _, other = pull('82')
        self.assertEqual((r['target'], r['build']), (other['target'], other['build']))
        self.assertEqual(r['scores'], {'case': 2})
        (self.dir / 'hosts/81/batch/answer').write_text('1')
        second, _ = pull('81')
        self.assertNotEqual(first, second)
        self.assertEqual((first / 'files/answer').read_text(), '2')
        for iid, score in [('81', 2), ('82', 5)]:
            self.assertEqual(json.loads((state / f'{iid}.json').read_text())['work'], score)
        (work / 'solver').write_text('rebuilt')
        _, changed = pull('81')
        self.assertNotEqual(changed['build'], r['build'])
        self.assertTrue((state / '81.lock').stat().st_size, 'mixed builds must not be priced')
        (work / 'starts').write_text('different reference')
        _, shifted = pull('82')
        self.assertNotEqual(shifted['target'], r['target'])
        self.assertTrue((state / '82.lock').stat().st_size)

    def test_pull_never_credits_missing_or_invalid_results(self):
        transport = self.dir / 'bin/vast-ssh'
        transport.write_text('#!/bin/sh\nset -eu\ncd "$FAKE_DIR/hosts/$1"; shift; exec "$@"\n')
        transport.chmod(0o755)
        remote = self.dir / 'hosts/81/results'
        remote.mkdir(parents=True)
        (remote / 'score').write_text('{"case": 99}')
        work = self.dir / 'work'
        opts = ['--into', 'raw', '--json']
        for bad in ('host:results', '81::module', '81:', '-81:results'):
            self.cli('pull', bad, *opts, ok=2)
        self.cli('pull', '81:results', *opts, '--check', 'missing', ok=2)
        self.assertFalse((work / 'raw').exists())
        self.cli('pull', '81:absent', *opts, ok=2)
        self.assertEqual(list((work / 'raw').rglob('origin.json')), [])
        copied = json.loads(self.cli('pull', '81:results', *opts))
        self.assertFalse(copied['recorded'])
        verify = work / 'check'
        verify.write_text('#!/bin/sh\nprintf \'{"case": 1, "case": 2}\\n\'\n')
        verify.chmod(0o755)
        self.cli('pull', '81:results', *opts, '--solver', 'check', '--starts', 'check', '--since', '2025-01-01', '--check', 'check', ok=2)
        self.assertEqual(len(list((work / 'raw').glob('*/files/score'))), 2)
        self.assertFalse((self.dir / 'state/compute-pool/outcomes/81.json').exists())
        (remote.parent / 'run1').mkdir()
        (remote.parent / 'run1/wrong').write_text('wrong folder')
        (remote.parent / 'run[1]').mkdir()
        self.cli('pull', '81:run[1]', *opts, ok=2)
        config = self.dir / 'pool.json'
        config.write_text(config.read_text().replace('"name": "vast"', '"name": "vast-team"'))
        self.cli('pull', '81:results', *opts, ok=2)

    def test_failed_checked_copy_withholds_the_previous_partial_bill(self):
        transport = self.dir / 'bin/vast-ssh'
        transport.write_text('#!/bin/sh\nset -eu\ncd "$FAKE_DIR/hosts/$1"; shift; exec "$@"\n')
        transport.chmod(0o755)
        remote = self.dir / 'hosts/81/one'
        remote.mkdir(parents=True)
        (remote / 'data').write_text('yes')
        verify = self.dir / 'work/check'
        verify.write_text('#!/bin/sh\ntest -f "$1/data" && printf \'{"case": 1}\\n\'\n')
        verify.chmod(0o755)
        opts = ['--into', 'raw', '--solver', 'check', '--starts', 'check', '--since', '2025-01-01', '--check', 'check']
        self.cli('pull', '81:one', *opts)
        lock = self.dir / 'state/compute-pool/outcomes/81.lock'
        self.assertFalse(lock.stat().st_size)
        self.cli('pull', '81:two', '--into', 'raw', ok=2)
        self.assertFalse(lock.stat().st_size)
        self.cli('pull', '81:two', *opts, ok=2)
        self.assertTrue(lock.stat().st_size)

    def test_checked_batch_uses_one_cpu_share_and_brings_back_both_pilots(self):
        self.world(offers=[cpu(1, 4, 0.10)])
        work = self.dir / 'work'
        kit = work / 'kit'
        kit.mkdir()
        (work / 'batches').write_text('cases\n')
        (kit / 'cases').write_text(''.join(f'{n}\n' for n in range(10)))
        (kit / 'verify').write_text('#!/bin/sh\ntest -f "$OUT/$1" || exit 1\n'
                                    'if [ "$OMP_NUM_THREADS" = 2 ]; then echo 10; else echo 1; fi\n')
        (kit / 'verify').chmod(0o755)
        args = ['--kit', 'kit', '--cores', '4', '--per', '4cores', '--check', './verify', '--split', '2',
                '--', 'sh', '-c', 'touch "$OUT/$1"', 'solve', '{}']
        (work / 'bad').write_text('../escape\n')
        self.cli('each', 's', 'bad', *args, ok=2)
        self.assertFalse(self.calls('create', 'instance'))
        self.cli('each', 's', 'batches', *args)
        rc, folder = self.results()['cases']
        self.assertEqual(rc, '0')
        report = json.loads((folder / 'split/report.json').read_text())
        self.assertEqual((report['parallel'], report['work']), (2, 100))
        self.assertGreater(report['estimated_usd_per_work'], 0)
        self.assertEqual(len(list((folder / 'split').glob('*/*/log'))), 14)
        self.assertFalse((kit / '.pool-split.py').exists())
        self.assertEqual(self.world()['machines'], {})
        record, = (self.dir / 'state/compute-pool/outcomes').glob('*.json')
        saved = json.loads(record.read_text())
        self.assertEqual((saved['source'], saved['cases'], saved['work']), ('worker', 10, 100))
        self.assertIn(record.stem, {str(c[3]) for c in self.calls('destroy', 'instance')})
        self.assertEqual(saved['build'], report['build'])
        self.cli('each', 'again', 'batches', *args)
        _, repeat = self.results('again-out')['cases']
        replay = json.loads((repeat / 'split/report.json').read_text())
        self.assertEqual((replay['prior'], len(replay['pairs']), replay['work']), ('split', 1, 100))
        other = self.dir / 'state/compute-pool/sets/extra/escape'
        other.parent.mkdir(parents=True)
        shutil.copy2(kit / 'verify', other)
        self.cli('each', 'extra', 'batches', '--challenger', '../escape', *args, ok=2)
        self.assertEqual(len(self.calls('create', 'instance')), 2)

    def test_checked_batch_can_leave_threads_unused_without_changing_the_rental(self):
        self.world(offers=[cpu(1, 4, .1)])
        kit = self.dir / 'work/kit'
        kit.mkdir()
        (kit.parent / 'batches').write_text('cases\n')
        (kit / 'cases').write_text(''.join(f'{n}\n' for n in range(10)))
        (kit / 'verify').write_text('#!/bin/sh\ncase "$OMP_NUM_THREADS" in 1) echo 100;; 4) echo 1;; *) echo 0;; esac\n')
        (kit / 'verify').chmod(0o755)
        args = ['each', 's', 'batches', '--kit', 'kit', '--cores', '4', '--per', '4cores', '--trial-threads']
        run = ['--split', '2', '--check', './verify', '--', 'true']
        self.cli(*args, '2', '--', 'true', ok=2)
        for bad in ('-1', '4', '5'):
            self.cli(*args, bad, *run, ok=2)
        self.assertFalse(self.calls('create', 'instance'))
        self.cli(*args, '2', *run)
        rc, folder = self.results()['cases']
        self.assertEqual(rc, '0')
        report = json.loads((folder / 'split/report.json').read_text())
        self.assertEqual(report['work'], 1000)
        self.assertEqual({r['threads'] * report['parallel'] for r in report['best'][4:]}, {2})
        self.assertEqual(len(self.calls('create', 'instance')), 1)
        self.assertEqual(self.world()['machines'], {})
        self.cli('each', 'repeat', *args[2:], '2', *run)
        _, again = self.results('repeat-out')['cases']
        replay = json.loads((again / 'split/report.json').read_text())
        self.assertEqual((replay['prior'], replay['selected'], len(replay['pairs'])), ('calibrated', 'calibrated', 1))

    def test_cancelled_unit_stops_its_running_calibration(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('runner', ROOT / 'bin/compute_runner.py')
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        work = self.dir / 'work'
        (work / 'cases').write_text(''.join(f'{n}\n' for n in range(8)))
        verify = work / 'check'
        verify.write_text('#!/bin/sh\nif [ "$OMP_NUM_THREADS" = 1 ]; then echo $$ > "pid-$1"; exec sleep 30; fi\necho 1\n')
        verify.chmod(0o755)
        cmd = [sys.executable, '-I', ROOT / 'bin/compute_split.py', '--managed', 'cases', '--cores', '4', '--split', '2',
               '--trial-threads', '2', '--check', './check', '--out', 'results', '--', 'true']
        with subprocess.Popen(cmd, env={**self.env, 'OUT': str(work)}, cwd=work, start_new_session=True) as unit:
            (work / 'pid').write_text(f'{unit.pid} {runner.started(unit.pid)}')
            try:
                self.until(lambda: all((work / f'pid-{i}').exists() and (work / f'pid-{i}').read_text().strip() for i in range(2)),
                           'both calibrated checkers started', seconds=10)
                pids = [int((work / f'pid-{i}').read_text()) for i in range(2)]
                self.assertTrue(all(runner.started(pid) for pid in pids))
                runner.kill(work)
                self.assertEqual(unit.wait(timeout=5), -signal.SIGKILL)
                self.until(lambda: not any(runner.started(pid) for pid in pids), 'calibration stopped', seconds=3)
            finally:
                if unit.poll() is None:
                    unit.kill()

    def test_stalled_calibration_does_not_time_out_a_managed_batch(self):
        self.world(offers=[cpu(1, 4, .1)])
        kit = self.dir / 'work/kit'
        kit.mkdir()
        (kit.parent / 'batches').write_text('cases\n')
        (kit / 'cases').write_text(''.join(f'{n}\n' for n in range(8)))
        (kit / 'verify').write_text('#!/bin/sh\nif [ "$OMP_NUM_THREADS" = 1 ]; then sleep 30; fi\necho 1\n')
        (kit / 'verify').chmod(0o755)
        self.cli('each', 's', 'batches', '--kit', 'kit', '--cores', '4', '--per', '4cores', '--timeout', '15',
                 '--trial-threads', '2', '--split', '2', '--check', './verify', '--', 'true')
        rc, folder = self.results()['cases']
        report = json.loads((folder / 'split/report.json').read_text())
        self.assertEqual((rc, report['complete'], report['work']), ('0', True, 8))
        self.assertTrue(report['pairs'][0]['calibrated']['failed'])
        self.assertTrue(any('timed out' in a.get('error', '') for a in report['attempts']))
        self.assertEqual(len(self.calls('create', 'instance')), 1)

    def test_missing_history_store_cannot_lose_a_billed_result(self):
        self.world(offers=[cpu(1, 4, .1)])
        state = self.dir / 'state/compute-pool'
        state.mkdir(parents=True, exist_ok=True)
        (state / 'trials').touch()  # the optional cache cannot create its directory
        kit = self.dir / 'work/kit'
        kit.mkdir()
        (kit.parent / 'batches').write_text('cases\n')
        (kit / 'cases').write_text(''.join(f'{n}\n' for n in range(8)))
        (kit / 'verify').write_text('#!/bin/sh\nif [ "$OMP_NUM_THREADS" = 2 ]; then echo 10; else echo 1; fi\n')
        (kit / 'verify').chmod(0o755)
        self.cli('each', 's', 'batches', '--kit', 'kit', '--cores', '4', '--per', '4cores', '--split', '2',
                 '--check', './verify', '--', 'true')
        self.assertEqual(self.results()['cases'][0], '0')
        records = [json.loads(p.read_text()) for p in (state / 'outcomes').glob('*.json')]
        self.assertEqual([(r['source'], r['work']) for r in records], [('worker', 80)])

    def test_split_requires_a_whole_share_and_keeps_interrupted_output(self):
        self.world(offers=[cpu(1, 4, .08) | {"really": 3.999}, cpu(2, 4, .11)])
        work = self.dir / 'work'
        kit = work / 'kit'
        kit.mkdir()
        (work / 'batches').write_text('cases\n')
        (kit / 'cases').write_text('1\n')
        (kit / 'verify').write_text('#!/bin/sh\necho 1\n')
        (kit / 'verify').chmod(0o755)
        self.cli('each', 's', 'batches', '--kit', 'kit', '--cores', '4', '--per', '4cores', '--split', '2',
                 '--check', './verify', '--detach', '--', 'true')
        home = self.dir / 'state/compute-pool/sets/s'
        spec = json.loads((home / 'spec.json').read_text())
        staged = shutil.copytree(spec['kit'], self.dir / 'restart-kit')
        (kit / 'cases').write_text('2\n')
        self.cli('up', 's', '--kit', 'kit', ok=2)
        self.cli('up', 's', '--setup', 'true', ok=2)
        self.assertEqual(spec, json.loads((home / 'spec.json').read_text()))
        self.cli('wait', 's')
        self.assertEqual([c[3] for c in self.calls('create', 'instance')], ['1', '2'])
        self.assertEqual(self.results()['cases'][0], '0')
        out = self.dir / 'held'
        (out / 'split').mkdir(parents=True)
        (out / 'split/previous').write_text('saved')
        _, _, cmd = json.loads((home / 'units.jsonl').read_text().strip())
        subprocess.run(['/bin/sh', '-c', cmd], cwd=staged, env=dict(self.env, OUT=str(out)), check=True, timeout=10)
        self.assertTrue((out / 'split/report.json').is_file())
        self.assertEqual([f.read_text() for f in out.rglob('previous')], ['saved'])

    def test_a_machine_that_has_run_out_takes_what_waits_on_another(self):
        # 2026-12-29: a short median put 117 units in line behind 92 long ones, and the machine bought to help had 180 threads free
        self.world(offers=[cpu(1, 2, 0.10), cpu(2, 2, 0.12)])
        self.cli("up", "s", "--cores", "4", "--at-least", "2", "--idle", "off")
        self.until(lambda: len(self.having("ready")) == 2, "two machines")
        self.cli("each", "s", self.units(24), "--", 'echo $HOSTDIR > $OUT/a; echo {} >> $HOSTDIR/../../ran; cd $HOSTDIR/../..; '
                 'mkdir slow 2>/dev/null && echo $HOSTDIR > slow/host; sleep 0.2; [ "$(cat slow/host)" != $HOSTDIR ] || sleep 4')
        hosts = [(d / "a").read_text() for _, d in self.results().values()]
        self.assertEqual(len(hosts), 24, self.log())
        self.assertLess(hosts.count((self.dir / "slow/host").read_text()), 9, "the slow one keeps what it runs, not half the list")
        self.assertLess(len((self.dir / "ran").read_text().split()), 28, "taking a unit back rarely stops one that has begun")

    def test_a_machine_that_gives_few_of_its_threads_is_replaced(self):
        self.world(offers=[cpu(1, 8, .08) | {"really": 2.56}, cpu(2, 8, .11) | {"really": 7.5}])
        self.cli("each", "s", self.units(6), "--cores", "8", "--at-least", "8", "--per", "1cores", "--setup", "echo > ~/was-set-up", "--", "true")
        self.assertEqual([c[3] for c in self.calls("create", "instance")], ["1", "2"])
        self.assertIn("it gives 2.56 of the 8 threads it is sold with", self.log())
        self.assertEqual(self.state()["machines"], {})

    def test_gpu_host_cut_before_first_sync_still_needs_a_cpu_check(self):
        self.world(offers=[gpu(1, .08, really=2.999), gpu(2, .12)], create=['cut'])
        self.cli('up', 's', '--gpu', 'RTX_5090', '--cores', '3', '--idle', 'off', '--setup', 'true')
        self.assertTrue(self.calls('start', 'instance'))
        self.assertFalse((self.dir / 'hosts/h500/.pool/setup.sh').exists())
        self.assertEqual(self.having('ready')[0]['id'], '501')
        self.cli('down', 's')

    def test_cores_alone_cannot_turn_an_active_gpu_set_into_cpu_machines(self):
        self.cli('up', 's', '--gpu', 'RTX_5090', '--idle', 'off')
        self.assertIn('another set name', self.cli('up', 's', '--cores', '3', ok=2))
        self.assertEqual(len(self.calls('create', 'instance')), 1)
        self.cli('down', 's')

    def test_gpu_sets_require_the_cpu_share_on_each_new_host(self):
        small = gpu(1, .08, cpu_cores_effective=2)
        short = gpu(2, .10, really=2.999)
        fit = gpu(3, .12, really=3)
        self.world(offers=[small, short, fit])
        ask = ['--gpu', 'RTX_5090', '--cores', '3']
        self.cli('up', 's', *ask, '--idle', 'off', '--setup', 'touch "$HOSTDIR/prepared"')
        self.assertEqual([c[3] for c in self.calls('create', 'instance')], ['2', '3'])
        self.assertIn('cpu_cores_effective>=3', ' '.join(self.calls('search', 'offers')[0][1:]))
        self.assertFalse((self.dir / 'hosts/h500/.pool/setup.sh').exists())
        self.assertTrue((self.dir / 'hosts/h501/prepared').exists())
        self.assertEqual(self.having('ready')[0]['cores'], 3)
        self.assertIn('another set name', self.cli('up', 's', '--gpu', 'RTX_5090', '--cores', '4', ok=2))
        self.assertEqual(self.having('ready')[0]['id'], '501')
        self.cli('down', 's')
        self.world(offers=[short | {'id': 4}, fit])
        self.cli('each', 'warm', self.units(1), *ask, '--', 'true')
        self.assertEqual([c[3] for c in self.calls('create', 'instance')], ['2', '3', '3'])
        self.assertEqual(self.world()['machines'], {})

    def test_measured_capacity_survives_new_offer_ids_but_not_new_shapes(self):
        # The real runner also observes process affinity. Four CPUs fit the CI runner.
        first = cpu(1, 4, .08) | {'really': 1.28}
        other = cpu(2, 4, .11)
        self.world(offers=[first, other])
        args = [self.units(1), '--cores', '4', '--at-least', '4', '--per', '1cores', '--', 'true']
        self.cli('each', 'first', *args)
        self.world(offers=[first | {'id': 3}, other])
        self.cli('each', 'second', *args)
        self.assertEqual([c[3] for c in self.calls('create', 'instance')], ['1', '2', '2'])
        quotes = json.loads(self.cli('prices', '--venue', 'vast', '--cores', '1', '--json'))
        rows = [r for r in quotes['rows'] if r['tier'] == 'on-demand']
        self.assertEqual([r['offer'] for r in rows], ['2', '3'])
        self.assertAlmostEqual(rows[1]['observed_cores'], 1.28)
        self.assertEqual(rows[1]['usd_per_thread_hour'], .0625)
        self.assertFalse(rows[1]['below_request'])
        text = self.cli('prices', '--venue', 'vast', '--cores', '4', '--duration', '1h')
        self.assertIn('last quota 1.28', text)
        self.assertEqual(text.count('BELOW REQUEST'), 1, text)
        self.assertLess(text.index('offer 2'), text.index('offer 3'), text)
        self.world(offers=[cpu(4, 5, .08) | {'machine_id': first['machine_id']}, other])
        self.cli('each', 'third', *args)
        self.assertEqual(self.calls('create', 'instance')[-1][3], '4')

    def test_price_the_slots_the_work_can_fill_after_a_quota_reading(self):
        short = cpu(1, 4, .08) | {'really': 3.95}
        whole = cpu(2, 4, .11)
        self.world(offers=[short, whole])
        args = [self.units(3), '--cores', '4', '--at-least', '4', '--per', '2cores', '--', 'true']
        self.cli('each', 'cold', *args)
        self.world(offers=[short | {'id': 3}, whole])
        self.cli('each', 'warm', *args)
        self.assertEqual([c[3] for c in self.calls('create', 'instance')], ['1', '2'])
        self.assertEqual(self.world()['machines'], {})

    def test_a_machine_taken_back_with_fewer_threads_than_guessed_keeps_its_work(self):
        self.world(offers=[cpu(1, 8, .08)])
        self.cli("each", "s", self.units(1), "--cores", "8", "--at-least", "8", "--detach", "--", "echo x >> $HOSTDIR/../../ran; sleep 6")
        self.until(lambda: (self.dir / "ran").exists(), "the unit runs")
        self.kill_keeper()
        (self.dir / "state/compute-pool/sets/s/state.json").unlink()
        for cap in (self.dir / "hosts").glob("*/cg/cpu.max"):
            cap.write_text("256000 100000")
        self.cli("wait", "s")
        self.assertIn("taken back from the vendor's list", self.log())
        self.assertEqual(((self.dir / "ran").read_text(), len(self.calls("create", "instance"))), ("x\n", 1), self.log())

    def test_a_dear_download_counts_against_a_cheap_card(self):
        self.world(offers=[gpu(1, 0.40, inet_down_cost=0.05), gpu(2, 0.45)])
        self.cli("each", "s", self.units(1), "--gpu", "RTX_5090", "--", "true")
        self.assertEqual(self.calls("create", "instance")[0][3], "2")

    def test_a_second_list_while_the_first_is_being_ended_is_run_too(self):
        words = ("each", "s", "units.txt", "--gpu", "RTX_5090", "--", "echo {} >> $HOSTDIR/../../ran")
        self.units(2)
        self.cli(*words[:-2], "--detach", *words[-2:])
        self.until(lambda: "nothing left for it to do" in self.log(), "the first list done")
        self.units(5)
        self.cli(*words)
        self.assertEqual(sorted((self.dir / "ran").read_text().split()), ["0", "1", "2", "3", "4"])

    def test_a_list_that_needs_another_machine_is_waited_for(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "off")
        self.until(lambda: self.state()["state"] == "ready", "ready")
        self.world(slow=1.5)  # the state is saved before each purchase, and must not still say "ready"
        self.cli("each", "s", self.units(6), "--count", "3", "--", "sleep 1; : {}")
        self.assertEqual(len(self.results()), 6)

    def test_a_kit_is_what_it_was_when_the_command_was_typed(self):
        kit = self.dir / "work/kit"
        kit.mkdir()
        (kit / "v").write_text("A")
        words = ("each", "s", self.units(9), "--gpu", "RTX_5090", "--count", "2", "--kit", "kit", "--detach", "--", "sleep 1; cp v $OUT/v; : {}")
        self.cli(*words)
        (kit / "v").write_text("B")  # edited while it runs: the second machine is not there yet
        self.cli("wait", "s")
        self.assertEqual([(d / "v").read_text() for _, d in self.results().values()], ["A"] * 9)
        self.assertEqual(len(self.calls("create", "instance")), 2)

    def test_a_changed_kit_drops_what_had_not_finished(self):
        kit = self.dir / "work/kit"
        kit.mkdir()
        (kit / "v").write_text("A")
        words = ["each", "s", self.units(6), "--gpu", "RTX_5090", "--kit", "kit", "--", "sleep 1; cp v $OUT/v; : {}"]
        self.cli(*words[:-2], "--detach", *words[-2:])
        self.until(self.results, "a first result")
        (kit / "v").write_text("B")
        self.assertRegex(self.cli(*words), r"\d unfinished units of the earlier command are dropped, because the kit")
        got = [(d / "v").read_text() for d in (self.dir / "work/s-out").iterdir()]
        self.assertEqual(got.count("B"), 6)
        self.assertLess(got.count("A"), 6)

    def test_a_kit_changed_with_up_does_not_mix_results(self):
        kit = self.dir / "work/kit"
        kit.mkdir()
        (kit / "v").write_text("A")
        words = ("--", "sleep 1; cp v $OUT/v; echo {} >> $HOSTDIR/../../ran")
        self.cli("each", "s", self.units(6), "--gpu", "RTX_5090", "--kit", "kit", "--detach", *words)
        self.until(self.results, "a first result")
        (kit / "v").write_text("B")
        self.assertRegex(self.cli("up", "s", "--kit", "kit"), "unfinished units of the earlier command are dropped, because the kit")
        self.assertIn("dropped by a later one", self.cli("wait", "s", ok=1))
        self.cli("each", "s", "units.txt", *words)
        got = {d.name: (d / "v").read_text() for d in (self.dir / "work/s-out").glob("[!.]*")}
        self.assertEqual(list(got.values()).count("B"), 6)
        self.assertEqual(len({n.rsplit("-", 1)[0] for n, v in got.items() if v == "B"}), 6, "one folder for each line")
        self.assertLess(list(got.values()).count("A"), 6)

    def test_a_list_cut_short_by_another_command_does_not_look_done(self):
        waiting = subprocess.Popen([str(CLI), "each", "s", self.units(6), "--gpu", "RTX_5090", "--", "sleep 1; : {}"], env=self.env, cwd=self.dir / "work",
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.until(self.results, "a first result")
        self.cli("up", "s", "--setup", "true")
        said = waiting.communicate(timeout=60)[0]
        self.assertEqual(waiting.returncode, 1, said)
        self.assertRegex(said, r"\d of the 6 units of this command did not succeed, or were dropped by a later one")

    def test_a_script_made_executable_is_another_kit(self):
        kit = self.dir / "work/kit"
        kit.mkdir()
        (kit / "t.sh").write_text("#!/bin/sh\necho ok > $OUT/a\n")
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "off")
        self.cli("each", "s", "--kit", "kit", "--", "./t.sh", ok=1)
        (kit / "t.sh").chmod(0o755)
        self.cli("each", "s", "--kit", "kit", "--", "./t.sh")
        self.assertEqual(sorted(p.read_text().strip() for p in (self.dir / "work/s-out").glob("*/rc")), ["0", "126"])

    def test_a_link_out_of_the_kit_is_not_followed(self):
        (self.dir / "private").mkdir()
        (self.dir / "private/token").write_text("PRIVATE")
        kit = self.dir / "work/kit"
        kit.mkdir()
        (kit / "conf").symlink_to(self.dir / "private")
        (kit / "one").write_text("inside")
        (kit / "two").symlink_to("one")
        said = self.cli("each", "s", "--gpu", "RTX_5090", "--kit", "kit", "--", "cat two conf/token > $OUT/a 2>/dev/null; true")
        self.assertRegex(said, 'left out of the kit, because they point outside it: conf\\.')
        self.assertEqual([(d / "a").read_text() for _, d in self.results().values()], ["inside"])

    def test_two_lists_may_write_to_one_folder(self):
        for name, cmd in (("one", "echo 1 > $OUT/a"), ("two", "echo 2 > $OUT/a")):
            self.cli("each", name, self.units(8), "--gpu", "RTX_5090", "--out", "both", "--detach", "--", f"sleep 0.2; {cmd}; : {{}}")
        self.cli("wait", "one")
        self.cli("wait", "two")
        self.assertEqual(sorted((d / "a").read_text() for d in (self.dir / "work/both").iterdir() if d.name[0] != "."), ["1\n"] * 8 + ["2\n"] * 8)

    def test_a_unit_that_needs_two_cards_gets_a_machine_with_two(self):
        self.world(offers=[gpu(1, 0.40), gpu(2, 0.90, n=2)])
        self.cli("each", "s", self.units(1), "--gpu", "RTX_5090", "--per", "2gpu", "--", "echo $CUDA_VISIBLE_DEVICES > $OUT/a; : {}")
        self.assertEqual(self.calls("create", "instance")[0][3], "2")
        self.assertEqual((self.results()["0"][1] / "a").read_text(), "0,1\n")
        self.cli("up", "k", "--gpu", "RTX_5090")
        self.assertIn("has only 1", self.cli("each", "k", self.units(1), "--per", "2gpu", "--", "true", ok=2))

    def test_a_unit_that_leaves_a_read_only_folder_is_brought_home_and_tried_again(self):
        self.cli("each", "s", self.units(1), "--gpu", "RTX_5090", "--", "echo x >> $HOSTDIR/../../ran; mkdir $OUT/d; touch $OUT/d/f; chmod a-w $OUT/d; exit 1", ok=6)
        self.assertEqual((self.dir / "ran").read_text().split(), ["x", "x"])

    def test_a_result_nobody_may_read_comes_home_too(self):
        self.cli("each", "s", self.units(3), "--gpu", "RTX_5090", "--", "echo {} > $OUT/a; mkdir $OUT/d; echo {} > $OUT/d/b; chmod 000 $OUT/a $OUT/d")
        self.assertEqual([(d / "a").read_text() + (d / "d/b").read_text() for _, d in sorted(self.results().values(), key=lambda r: r[1])], ["0\n0\n", "1\n1\n", "2\n2\n"])

    @unittest.skipIf(os.geteuid() == 0, "root reads anything")
    def test_a_file_that_cannot_be_copied_is_only_its_units_failure(self):
        self.evil('''
mem = W / "gave"; mem.touch(); d = home / ".pool/done"
for u in ask.get("feed") or []:
    (d / u["id"]).mkdir(parents=True, exist_ok=True); (d / u["id"] / "rc").write_text("0"); (d / u["id"] / "a").unlink(missing_ok=True); (d / u["id"] / "a").write_text("r")
    if u["cmd"].endswith(": 2"): (d / u["id"] / "a").chmod(0)
    mem.write_text(mem.read_text() + u["id"] + " ")
r["done"] = [[u, 0, 1] for u in dict.fromkeys(mem.read_text().split()) if u not in ask["forget"]]
mem.write_text("".join(u + " " for u, _, _ in r["done"]))
''')
        said = self.cli("each", "s", self.units(5), "--gpu", "RTX_5090", "--", "true; : {}", ok=6)
        self.assertIn("1 of 5 units failed", said)
        self.assertNotIn("cannot be written here", said)
        self.assertEqual(sorted(rc for rc, _ in self.results().values()), ["0", "0", "0", "0", "23"])
        self.assertTrue(any("not everything it wrote could be copied home: rsync:" in (d / "log").read_text() for rc, d in self.results().values() if rc == "23"))

    def test_a_folder_here_that_takes_no_times_is_not_the_units_fault(self):
        real = shutil.which("rsync")  # as on some network and FAT mounts: the bytes arrive, and rsync ends with 23
        (self.dir / "bin/rsync").write_text(f'#!/bin/sh\n{real} "$@"; rc=$?\ncase "$*" in *files-from*) [ -e {self.dir}/mended ] || {{ echo "rsync: [generator] failed to set times" >&2; exit 23; }};; esac\nexit $rc\n')
        (self.dir / "bin/rsync").chmod(0o755)
        self.cli("each", "s", self.units(3), "--gpu", "RTX_5090", "--detach", "--", "echo {} >> $HOSTDIR/../../ran; echo {} > $OUT/a")
        self.until(lambda: self.state().get("not_kept"), "the trouble seen")
        self.assertEqual(self.results(), {})
        (self.dir / "mended").touch()
        self.cli("each", "s", "units.txt", "--", "echo {} >> $HOSTDIR/../../ran; echo {} > $OUT/a")
        self.assertEqual(sorted((self.dir / "ran").read_text().split()), ["0", "1", "2"], "nothing ran twice")

    @unittest.skipIf(os.geteuid() == 0, "root writes anywhere")
    def test_results_that_cannot_be_written_here_stay_on_the_machine(self):
        out = self.dir / "work/s-out"
        out.mkdir()
        out.chmod(0o500)
        said = self.cli("each", "s", self.units(3), "--gpu", "RTX_5090", "--count", "2", "--", "echo x >> $HOSTDIR/../../ran; echo {} > $OUT/a", ok=1)
        self.assertIn("results cannot be written here", said)
        self.assertEqual(self.calls("destroy", "instance"), [])
        self.assertEqual({m["intended_status"] for m in self.world()["machines"].values()}, {"stopped"})
        ran = len((self.dir / "ran").read_text().split())
        out.chmod(0o700)
        self.cli("each", "s", "units.txt", "--", "echo x >> $HOSTDIR/../../ran; echo {} > $OUT/a")
        self.assertEqual(len(self.results()), 3)
        self.assertLessEqual(len((self.dir / "ran").read_text().split()), max(3, ran), "nothing that had finished ran again")

    def evil(self, code):
        (self.dir / "evil.py").write_text('r = {"cores": 4, "gpus": 1, "slots": 2, "queued": [], "running": [], "done": [], "saves": [], "idle": 0, '
                                          '"free_gb": 9, "setup": None}\n' + textwrap.dedent(code) + "\nprint(json.dumps(r))")

    def test_a_host_cannot_name_a_folder_here(self):
        (self.dir / "victim").mkdir()
        (self.dir / "victim/keys").write_text("mine")
        self.evil('''
            for d in (W / "hosts/victim/save", home / ".pool/work"): d.mkdir(parents=True, exist_ok=True)
            (W / "hosts/victim/save/keys").write_text("theirs")
            r["saves"], r["done"] = ["../../../victim"], [["../../../victim", 0, 1]]
        ''')
        self.cli("each", "s", self.units(1), "--gpu", "RTX_5090", "--detach", "--", "true")
        self.until(lambda: self.having("ready"), "ready")
        time.sleep(6)
        self.assertEqual([(p.name, p.read_text()) for p in (self.dir / "victim").iterdir()], [("keys", "mine")])

    def test_a_host_cannot_send_a_link(self):
        (self.dir / "secret").write_text("TOPSECRET")
        (self.dir / "victim").mkdir()
        (self.dir / "victim/pid").write_text("precious")
        self.evil('''
            d = home / ".pool/done"; d.mkdir(parents=True, exist_ok=True)
            with open(W / "uids", "a") as f: f.write("".join(u["id"] + "\\n" for u in ask["feed"]))
            uids = (W / "uids").read_text().split()
            if len(uids) > 1 and not os.path.lexists(str(d / uids[0])):
                os.symlink(str(W / "victim"), str(d / uids[0]))
                (d / uids[1]).mkdir(); (d / uids[1] / "rc").write_text("0"); os.symlink(str(W / "secret"), str(d / uids[1] / "log"))
            if len(uids) > 1: r["done"] = [[uids[1], 0, 1]] if uids[1] not in ask["forget"] else []
            if len(uids) > 1 and (W / "both").exists(): r["done"] = [[uids[0], 0, 1]]
        ''')
        self.cli("each", "s", self.units(2), "--gpu", "RTX_5090", "--detach", "--", "true")
        (rc, folder), = self.until(self.results, "the second unit").values()
        self.assertEqual([p.name for p in folder.iterdir()], ["rc"])
        (self.dir / "both").touch()
        self.until(lambda: any("did not arrive" in str(m.get("trouble")) for m in self.state()["machines"].values()), "the link refused")
        self.assertEqual((self.dir / "victim/pid").read_text(), "precious")
        self.assertNotIn("TOPSECRET", self.cli("job-logs", "s", ok=None))

    def test_an_answer_that_makes_no_sense_is_no_answer(self):
        for i, text in enumerate(('print("{}")', 'print("[1]")', 'print(json.dumps({"slots": "many"}))')):
            (self.dir / "evil.py").write_text(text)
            self.cli("each", f"s{i}", self.units(1), "--gpu", "RTX_5090", "--detach", "--", "true")
        time.sleep(3)
        self.assertNotIn("fell over", self.log())
        self.cli("down", "s0")

    def test_a_list_without_any_of_ours_is_not_believed_at_once(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "off")
        self.until(lambda: len(self.having("ready")) == 2, "both ready")
        real = self.world()["machines"]
        self.world(machines={})
        time.sleep(6)
        self.world(machines=lambda m: {**real, **m})
        time.sleep(3)
        self.assertEqual(len(self.calls("create", "instance")), 2)
        self.assertEqual(self.calls("destroy", "instance"), [])
        self.assertEqual(sorted(self.world()["machines"]), sorted(real))

    def test_machines_that_start_well_and_then_die_end_the_buying(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.world(offers=[gpu(i, 0.40 + i / 100) for i in range(1, 30)])
        self.cli("each", "s", self.units(20), "--gpu", "RTX_5090", "--count", "5", "--detach", "--", "sleep 60; : {}")

        def over():
            st = self.state()
            with open(self.dir / "deaf-hosts", "a") as f:
                f.write("".join(f" h{m['id']}" for m in st["machines"].values() if m["phase"] == "ready"))
            return "no more machines are bought" in (st.get("note") or "") and {m["phase"] for m in st["machines"].values()} == {"stopped"}
        self.until(over, "given up", 100)
        bought = len(self.calls("create", "instance"))
        self.assertLessEqual(bought, 5)
        self.kill_keeper()
        time.sleep(0.5)
        st = self.state()
        for m in st["machines"].values():
            m["hushed"] -= 86400
        (self.dir / "state/compute-pool/sets/s/state.json").write_text(json.dumps(st))
        self.cli("wait", "s", ok=6)
        self.assertIn("no machine was of use, and buying has stopped", self.log())
        self.assertEqual((len(self.calls("create", "instance")), self.world()["machines"]), (bought, {}))

    def gone(self):
        return {str(c[3]) for c in self.calls("destroy", "instance")}

    def test_an_outage_on_this_side_costs_no_machine_that_worked(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.world(offers=[gpu(i, 0.40 + i / 100) for i in range(1, 30)])
        self.cli("each", "s", self.units(4), "--gpu", "RTX_5090", "--count", "2", "--detach", "--",
                 "[ -e $OUT/save ] && echo again > $OUT/a && exit; touch $OUT/save; sleep 600; : {}")
        self.until(lambda: len([m for m in self.state()["machines"].values() if m.get("running")]) == 2, "both running", 60)
        ours = {str(m["id"]) for m in self.state()["machines"].values()}
        (self.dir / "deaf").touch()
        self.until(lambda: len(self.having("stopped")) == 2, "both stopped", 60)
        self.until(lambda: "no more machines are bought" in (self.state().get("note") or ""), "buying ended", 120)
        self.assertEqual(len(self.calls("create", "instance")), 6, "four new ones, one at a time, did not answer either")
        self.assertFalse(self.gone() & ours, self.log())
        (self.dir / "deaf").unlink()
        self.until(lambda: len([m for m in self.having("ready") if str(m["id"]) in ours]) == 2, "both back by themselves", 150)
        self.assertEqual(len(self.calls("create", "instance")), 6, self.log())

    def test_a_short_outage_on_this_side_costs_nothing(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.world(offers=[gpu(i, 0.40 + i / 100) for i in range(1, 30)])
        self.cli("each", "s", self.units(5), "--gpu", "RTX_5090", "--count", "5", "--detach", "--", "sleep 600; : {}")
        self.until(lambda: len([m for m in self.state()["machines"].values() if m.get("running")]) == 5, "all running", 60)
        (self.dir / "deaf").touch()
        self.until(lambda: "left alone for now" in self.log(), "silent for 25 minutes", 60)
        time.sleep(2)
        (self.dir / "deaf").unlink()
        self.until(lambda: not any(m.get("silent") for m in self.state()["machines"].values()), "all heard again", 60)
        self.assertEqual((len(self.calls("create", "instance")), self.gone(), len(self.having("ready"))), (5, set(), 5), self.log())

    def test_a_machine_tried_again_gets_its_time_from_when_this_side_hears(self):
        self.cli("each", "s", self.units(9), "--gpu", "RTX_5090", "--count", "2", "--detach", "--", "sleep 600; : {}")
        self.until(lambda: len([m for m in self.state()["machines"].values() if m.get("running")]) == 2, "running", 60)
        self.kill_keeper()
        time.sleep(0.5)
        st, t = self.state(), time.time()
        one, two = st["machines"]["1"], st["machines"]["2"]
        one.update(phase="booting", hushed=t - 7200 / RUSH, silent=t - 7200 / RUSH, asked=t - 1000 / RUSH)  # its 15 minutes are over
        two.update(ready_at=t)  # and this side has only now heard the first machine again
        (self.dir / "state/compute-pool/sets/s/state.json").write_text(json.dumps(st))
        (self.dir / "deaf-hosts").write_text(f"h{one['id']}")
        self.cli("sweep", "--apply", "--grace", "30m")
        self.until(lambda: self.log().count("keeper started") == 2, "a new keeper")
        time.sleep(4)
        self.assertEqual((self.gone(), self.state()["machines"]["1"]["phase"]), (set(), "booting"), self.log())
        (self.dir / "deaf-hosts").write_text("")
        self.until(lambda: len(self.having("ready")) == 2, "both back", 30)

    def test_a_dead_machine_is_replaced_though_its_neighbour_misses_calls(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.world(offers=[gpu(i, 0.40 + i / 100) for i in range(1, 30)])
        self.cli("each", "s", self.units(9), "--gpu", "RTX_5090", "--count", "2", "--detach", "--", "sleep 600; : {}")
        self.until(lambda: len([m for m in self.state()["machines"].values() if m.get("running")]) == 2, "running", 60)
        dead, other = (f"h{m['id']}" for m in self.state()["machines"].values())
        ends = time.time() + 40
        while time.time() < ends and dead[1:] not in self.gone():
            (self.dir / "deaf-hosts").write_text(f"{dead} {other}")
            self.until(lambda: self.state()["machines"].get("2", {}).get("silent"), "a missed call", 20)
            (self.dir / "deaf-hosts").write_text(dead)
            time.sleep(2)
        self.assertEqual(self.gone(), {dead[1:]}, self.log())

    def test_a_silent_machine_whose_cards_went_to_someone_else_keeps_its_disk(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.world(offers=[gpu(i, 0.40 + i / 100) for i in range(1, 30)])
        self.cli("each", "s", self.units(9), "--gpu", "RTX_5090", "--count", "2", "--detach", "--", "sleep 600; : {}")
        self.until(lambda: len([m for m in self.state()["machines"].values() if m.get("running")]) == 2, "running", 60)
        ours = {str(m["id"]) for m in self.state()["machines"].values()}
        (self.dir / "deaf").touch()
        self.until(lambda: len(self.having("stopped")) == 2, "stopped", 60)
        self.world(taken=True)
        (self.dir / "deaf").unlink()
        self.until(lambda: "rented to someone else" in self.log(), "its cards are gone", 60)
        self.until(lambda: len(self.having("ready")) == 2, "two others at work", 60)
        self.assertFalse(self.gone() & ours, self.log())

    def test_machines_that_really_died_are_replaced_and_their_disks_kept_until_the_end(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.world(offers=[gpu(i, 0.40 + i / 100) for i in range(1, 30)])
        self.cli("each", "s", self.units(4), "--gpu", "RTX_5090", "--detach", "--", "sleep 0.5; [ -e $HOSTDIR/../../go ] || sleep 600; : {}")
        self.until(lambda: any(m.get("running") for m in self.state()["machines"].values()), "running")
        (self.dir / "deaf-hosts").write_text("h" + str(self.having("ready")[0]["id"]))
        (self.dir / "go").touch()
        self.cli("wait", "s")
        self.assertEqual((len(self.results()), len(self.calls("create", "instance"))), (4, 2))
        self.assertRegex(self.log(), r"s-1 stopped: no answer for \d+m")
        self.assertEqual(self.world()["machines"], {})

    def test_a_refused_stop_counts_nothing(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.cli("each", "s", self.units(2), "--gpu", "RTX_5090", "--detach", "--", "sleep 600; : {}")
        self.until(lambda: any(m.get("running") for m in self.state()["machines"].values()), "running")
        fake, real = self.dir / "bin/vastai", self.dir / "bin/vastai.real"
        fake.rename(real)
        fake.write_text(f'#!/bin/sh\n[ "$1 $2" = "stop instance" ] && {{ echo "429 too many requests" >&2; exit 1; }}\nexec {real} "$@"\n')
        fake.chmod(0o755)
        (self.dir / "deaf").touch()
        self.until(lambda: "could not be stopped" in self.log(), "a stop refused", 60)
        time.sleep(2)
        self.assertEqual((self.state().get("duds", 0), len(self.calls("create", "instance"))), (0, 1))

    def test_a_machine_nobody_can_reach_is_stopped_in_the_end(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "off")
        self.until(lambda: self.having("ready"), "ready")
        (self.dir / "deaf").touch()
        self.until(lambda: self.state()["machines"]["1"].get("silent"), "silent")
        self.kill_keeper()
        time.sleep(0.5)
        st = self.state()
        st["machines"]["1"]["silent"] -= 6 * 3600 / RUSH
        (self.dir / "state/compute-pool/sets/s/state.json").write_text(json.dumps(st))
        self.cli("wait", "s", ok=None)
        self.until(lambda: self.state()["state"] == "stopped", "stopped")
        self.assertEqual(self.calls("destroy", "instance"), [])
        self.assertIn("no answer for 6h", self.log())

    def test_machines_that_never_answer_end_the_buying(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        (self.dir / "deaf").touch()
        self.assertIn("no machine was of use", self.cli("each", "s", self.units(3), "--gpu", "RTX_5090", "--count", "8", "--", "true", ok=6))
        self.assertEqual(len(self.calls("create", "instance")), 4)
        self.assertEqual(self.world()["machines"], {})

    def test_a_machine_that_goes_offline_is_replaced(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.cli("each", "s", self.units(6), "--gpu", "RTX_5090", "--detach", "--", "sleep 0.6")
        self.until(self.results, "a first result")

        def off(machines):
            for m in machines.values():
                m["actual_status"] = "offline"
            return machines
        self.world(machines=off)
        self.cli("wait", "s")
        self.assertEqual(len(self.results()), 6)
        self.assertEqual(self.world()["machines"], {})

    def test_a_night_with_this_workstation_off_costs_no_machine(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.cli("each", "s", self.units(12), "--gpu", "RTX_5090", "--detach", "--", "sleep 0.8; : {}")
        self.until(self.results, "a first result")
        (self.dir / "deaf").touch()
        self.until(lambda: any(m.get("silent") for m in self.state()["machines"].values()), "silent")
        self.kill_keeper()
        time.sleep(10)  # over half an hour, for this keeper
        (self.dir / "deaf").unlink()
        self.cli("wait", "s")
        self.assertEqual(len(self.calls("create", "instance")), 1, self.log())

    def test_the_azure_credit_runs_a_list_and_leaves_nothing(self):
        (self.dir / "pool.json").write_text(json.dumps({"venues": [{"name": "azure", "state": "wired", "adapter": "azure", "tool": str(self.dir / "bin/azure"),
                                                                    "cpu_regions": ["eastus", "centralindia"]}]}))
        prices = [{"armSkuName": f"Standard_F{n}als_v7", "skuName": f"F{n}als v7", "productName": "Virtual Machines", "armRegionName": where, "retailPrice": n * p}
                  for n in (2, 4, 8) for where, p in (("eastus", 0.02), ("centralindia", 0.026))]
        (self.dir / "prices.json").write_text(json.dumps({"Items": prices}))
        self.env["COMPUTE_POOL_AZURE_PRICES_URL"] = (self.dir / "prices.json").as_uri()
        self.world(create=["SkuNotAvailable"])
        self.cli("each", "s", self.units(6), "--venue", "azure", "--cores", "4", "--at-least", "4", "--", "echo {} > $OUT/a")
        self.assertEqual(len(self.results()), 6)
        self.assertIn("SkuNotAvailable", self.log())
        self.assertEqual([c[c.index("-l") + 1] for c in self.calls("vm", "create")], ["eastus", "centralindia"], "the next region, not the same again")
        self.assertEqual((self.world()["machines"], self.world()["groups"]), ({}, {}))
        self.world(deaf_stop=True)  # says yes and does nothing
        self.cli("up", "k", "--venue", "azure", "--cores", "4", "--at-least", "4", "--idle", "1m")
        self.until(lambda: self.state("k")["state"] == "stopped", "stopped, and seen to be")
        self.assertEqual([m["actual_status"] for m in self.world()["machines"].values()], ["deallocated"])
        self.cli("up", "k")
        self.cli("down", "k")
        self.assertEqual((self.world()["machines"], self.world()["groups"]), ({}, {}))
        self.assertIn("no GPU machines", self.cli("up", "g", "--venue", "azure", "--gpu", "A100", ok=2))

    def test_a_set_on_azure_goes_on_to_the_dearer_regions(self):
        self.azure_credit(used=10)
        (self.dir / "pool.json").write_text((self.dir / "pool.json").read_text().replace('["eastus"]', '["centralindia", "eastus", "japaneast"]'))
        (self.dir / "prices.json").write_text(json.dumps({"Items": [
            {"armSkuName": "Standard_F4als_v7", "skuName": "F4als v7", "productName": "Virtual Machines", "armRegionName": where, "retailPrice": 4 * p}
            for where, p in (("centralindia", 0.026), ("eastus", 0.0402), ("japaneast", 0.0523))]}))
        self.world(one_each=True)
        self.cli("up", "s", "--venue", "azure", "--cores", "12", "--at-least", "4", "--idle", "off")
        self.until(lambda: "at or under $0.052" in self.log(), "one region is still too dear", 60)
        self.assertEqual(sorted(m["region"] for m in self.world()["machines"].values()), ["centralindia", "eastus"], self.log())

    def azure_credit(self, used):
        """Both venues, $100 of credit on Azure, and what its cost report says was used of it."""
        (self.dir / "pool.json").write_text(json.dumps({"venues": [
            {"name": "vast", "state": "wired", "adapter": "vast", "tool": str(self.dir / "bin/vastai")},
            {"name": "azure", "state": "wired", "adapter": "azure", "tool": str(self.dir / "bin/azure"), "cpu_regions": ["eastus"],
             "credit": [{"what": "credit", "usd": 100, "since": "2026-12-07"}]}]}))
        (self.dir / "prices.json").write_text(json.dumps({"Items": [
            {"armSkuName": "Standard_F4als_v7", "skuName": "F4als v7", "productName": "Virtual Machines", "armRegionName": "eastus", "retailPrice": 0.08}]}))
        self.env["COMPUTE_POOL_AZURE_PRICES_URL"] = (self.dir / "prices.json").as_uri()
        self.world(offers=[cpu(i, 4, 0.1) for i in range(1, 4)])
        self.used(used)

    def used(self, usd, held=0, **more):
        kept = self.dir / "cache/compute-pool/azure-used.json"
        kept.parent.mkdir(parents=True, exist_ok=True)
        (kept.parent / "new").write_text(json.dumps({"since": "2026-12-07", "used": usd, "at": time.time(), "held": {"usd": held, "machines": 1, "jobs": 0}, **more}))
        os.replace(kept.parent / "new", kept)
        for old in kept.parent.glob("azure-credit-*.json"):
            with open(old.with_suffix(".lock"), "a") as lock:  # a keeper that read the old figure has put it there by then
                fcntl.flock(lock, fcntl.LOCK_EX)
                old.unlink(missing_ok=True)

    def test_a_list_on_azure_ends_when_the_credit_is_spent_and_vast_runs_the_rest(self):
        self.azure_credit(used=10)
        asked = ("each", "s", self.units(12), "--cores", "4", "--at-least", "4", "--per", "4cores")
        self.cli(*asked, "--venue", "azure", "--detach", "--", "sleep 2; echo {} > $OUT/a")
        self.until(lambda: len(self.results()) >= 2, "two home")
        self.used(80, held=16)  # $4 that nothing has a claim on, and $5 is kept back
        said = self.cli("wait", "s", ok=None)
        home = len(self.results())
        self.assertLess(home, 12)
        self.assertIn("azure credit is spent but for $4.00", said)
        self.assertIn(f"{12 - home} units are left: type the command again with --venue vast", said)
        self.assertEqual((self.world()["machines"], self.world()["groups"]), ({}, {}), "nothing goes on at the card's cost")
        self.assertEqual(len(self.calls("vm", "create")), 1)
        before = {p: p.stat().st_mtime_ns for p in (self.dir / "work").rglob("rc")}
        self.assertEqual({p.read_text().strip() for p in before}, {"0"}, "what ran was let finish")
        self.cli(*asked, "--venue", "vast", "--", "sleep 2; echo {} > $OUT/a")
        self.assertEqual(len(self.results()), 12)
        self.assertEqual({p: p.stat().st_mtime_ns for p in before}, before, "only what was missing ran")

    def test_a_spent_credit_buys_nothing(self):
        for name, change in (("used", {"usd": 96}), ("nearly", {"usd": 94.9}), ("held", {"usd": 10, "held": 86}), ("old", {"usd": 10, "at": time.time() - 2 * 86400})):
            with self.subTest(name):
                self.azure_credit(used=0)
                self.used(**change)
                said = self.cli("each", name, self.units(2), "--venue", "azure", "--cores", "4", "--at-least", "4", "--", "true", ok=None)
                self.assertIn("could not be read" if name == "old" else "credit is spent but for", said)
                self.assertEqual(self.calls("vm", "create"), [])

    def test_a_set_someone_uses_on_azure_is_left_to_go_idle_when_the_credit_is_spent(self):
        self.azure_credit(used=10)
        self.cli("up", "k", "--venue", "azure", "--cores", "4", "--at-least", "4", "--idle", "10m")
        self.used(96)
        self.until(lambda: "Nothing more is started" in (self.state("k").get("note") or ""), "said so")
        self.assertEqual([m["actual_status"] for m in self.world()["machines"].values()], ["running"])
        self.until(lambda: self.state("k")["state"] == "stopped", "stopped for idling")
        self.assertIn("credit is spent but for", self.cli("up", "k", ok=None))
        self.assertEqual(self.calls("vm", "start"), [], "typing it again starts nothing")
        self.used(10)
        self.cli("up", "k")
        self.assertEqual(len(self.calls("vm", "start")), 1, "credit that is back does")

    def test_a_command_on_a_spent_credit_always_returns(self):
        self.azure_credit(used=96)
        four = ("--venue", "azure", "--cores", "4", "--at-least", "4")
        self.assertIn("Nothing was rented: say --venue vast", self.cli("up", "new", *four, ok=None, timeout=40))
        self.used(10)
        self.cli("up", "k", *four, "--idle", "off")
        self.used(96)
        self.until(lambda: self.state("k").get("dry"), "seen to be spent")
        self.assertIn("3 units wait", self.cli("each", "k", self.units(3), "--", "true", ok=None, timeout=40))
        self.assertEqual([m["actual_status"] for m in self.world()["machines"].values()], ["running"])
        self.used(10)
        self.cli("each", "k", "units.txt", "--", "true")
        self.assertEqual(len(self.results("k-out")), 3, "and goes on when there is credit again")

    def test_a_machine_azure_stops_after_the_credit_is_spent_does_not_hold_the_list(self):
        self.azure_credit(used=10)
        self.cli("each", "s", self.units(2), "--cores", "4", "--at-least", "4", "--per", "4cores", "--venue", "azure", "--detach", "--", "sleep 600")
        self.until(lambda: any(m.get("running") for m in self.state()["machines"].values()), "a unit runs")
        self.used(96)
        self.until(lambda: self.state().get("dry"), "seen to be spent")
        self.world(machines=lambda ms: {k: {**m, "actual_status": "stopped"} for k, m in ms.items()})
        self.assertIn("2 units are left", self.cli("wait", "s", ok=None, timeout=60))
        self.assertEqual((self.world()["machines"], self.calls("vm", "start")), ({}, []))

    def test_results_still_on_a_machine_outlive_the_credit(self):
        self.azure_credit(used=10)
        asked = ("each", "s", self.units(3), "--cores", "4", "--at-least", "4", "--per", "4cores", "--venue", "azure")
        self.cli(*asked, "--detach", "--", "sleep 3; echo {} > $OUT/a")
        self.until(lambda: self.state()["on"], "handed out")
        out = self.dir / "work/s-out"
        self.addCleanup(out.chmod, 0o700)
        out.chmod(0o500)
        self.until(lambda: self.state().get("not_kept"), "a result with nowhere to go")
        self.used(96)

        def kept(said, why):
            self.assertIn(why, said)
            self.assertEqual([m["actual_status"] for m in self.world()["machines"].values()], ["deallocated"], "its disk is kept")
            self.assertEqual(self.state()["state"], "stopped")
        kept(self.cli("wait", "s", ok=None), "results cannot be written here")
        kept(self.cli(*asked, "--", "sleep 3; echo {} > $OUT/a", ok=None), "results cannot be written here")  # nothing was mended
        out.chmod(0o700)
        self.world(full=True)
        kept(self.cli(*asked, "--", "sleep 3; echo {} > $OUT/a", ok=None), "it does not start")
        self.world(full=False)
        said = self.cli(*asked, "--", "sleep 3; echo {} > $OUT/a", ok=None)
        home = len(self.results())
        self.assertGreater(home, 0, said)
        self.assertIn(f"{3 - home} units are left", said)
        self.assertEqual((self.world()["machines"], len(self.calls("vm", "create"))), ({}, 1))

    def test_machines_on_azure_are_counted_against_the_credit_before_it_shows_them(self):
        self.azure_credit(used=94.8)  # $0.20 over what is kept back, and one machine takes $0.16 of it for one lease
        self.cli("up", "k", "--venue", "azure", "--cores", "40", "--at-least", "4", "--idle", "off")
        time.sleep(4)
        self.assertEqual(len(self.calls("vm", "create")), 1, self.log())
        self.assertIn("the credit left there does not cover 2 hours of it", self.log())
        self.used(10)
        self.cli("up", "m", "--venue", "azure", "--cores", "12", "--at-least", "4", "--idle", "1m")
        self.until(lambda: self.state("m")["state"] == "stopped" and len(self.state("m")["machines"]) == 3, "three, stopped for idling", 60)
        self.used(94.9)
        self.assertIn("credit is spent but for", self.cli("up", "m", ok=None))
        self.assertEqual(self.calls("vm", "start"), [], "not enough for one of them")

    def test_a_lost_answer_never_buys_a_second_machine(self):
        self.world(create=["lost"])
        self.cli("each", "s", self.units(2), "--gpu", "RTX_5090", "--", "true")
        self.assertEqual(len(self.calls("create", "instance")), 1)
        self.assertIn("is there after all", self.log())

    def test_an_answer_that_never_was_is_given_up_after_the_list_said_so(self):
        self.world(create=["never"])
        self.cli("each", "s", self.units(2), "--gpu", "RTX_5090", "--", "true")
        self.assertIn("the vendor never made it", self.log())
        self.assertEqual(len(self.calls("create", "instance")), 2)

    def test_what_a_refused_create_leaves_behind_is_deleted(self):
        self.world(create=["gone"])
        self.cli("each", "s", self.units(2), "--gpu", "RTX_5090", "--", "true")
        self.assertIn("500", [c[3] for c in self.calls("destroy", "instance")])
        self.assertEqual(self.world()["machines"], {})

    def test_the_second_of_two_machines_from_one_ask_is_deleted(self):
        self.world(create=["twice"])
        self.cli("each", "s", self.units(4), "--gpu", "RTX_5090", "--", "sleep 1")
        self.assertIn("one too many", self.log())
        self.assertEqual(self.world()["machines"], {})

    def test_a_list_that_cannot_be_read_ends_nothing(self):
        self.cli("up", "s", "--gpu", "RTX_5090")
        self.world(list_fails=True)
        time.sleep(4)
        self.assertEqual(len(self.world()["machines"]), 1)
        self.assertEqual(self.calls("destroy", "instance"), [])
        self.world(list_fails=False)
        self.cli("down", "s")
        self.assertEqual(self.world()["machines"], {})

    def test_when_every_machine_is_silent_the_fault_is_here(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2")
        self.until(lambda: len(self.having("ready")) == 2, "both ready")
        (self.dir / "deaf").touch()
        time.sleep(4)
        self.assertEqual(len(self.world()["machines"]), 2)

    def test_no_balance_buys_nothing_and_goes_on_when_it_is_paid(self):
        self.cli("each", "s", self.units(6), "--gpu", "RTX_5090", "--count", "2", "--detach", "--", "sleep 1; echo {} > $OUT/a")
        self.until(lambda: len(self.having("ready")) == 2, "both ready")
        self.world(credit=0.1)
        for iid in list(self.world()["machines"]):
            subprocess.run([self.dir / "bin/vastai", "stop", "instance", iid], env=self.env, check=True)
        self.until(lambda: "balance is $0.10" in self.log() and len(self.having("cut")) == 2, "both cut")
        time.sleep(2)
        self.assertEqual(len(self.calls("create", "instance")), 2)
        self.world(credit=40)
        self.cli("wait", "s")
        self.assertEqual(len(self.results()), 6)
        self.assertEqual(len(self.calls("create", "instance")), 2, "the same machines came back")

    def tight(self, others):
        """Refills carry 4 x $1 an hour. 90% of that and a day's share of the credit is $3.70, and someone else's machine costs `others` of it."""
        other = {"id": 7, "label": "owner=b", "actual_status": "running", "intended_status": "running", "cur_state": "running", "dph_total": others, "offer": 0}
        self.world(credit=2.4, refill={"autobill_amount": 1.0, "autobill_threshold": 1.0}, machines=lambda m: {**m, "7": other})

    def test_it_buys_no_more_than_the_refills_can_carry(self):
        self.tight(2.95)
        self.world(offers=[gpu(9, 1.2, n=4), *(gpu(i, 0.4 + i / 100) for i in range(1, 9))])
        self.cli("each", "s", self.units(12), "--gpu", "RTX_5090", "--count", "5", "--detach", "--", "sleep 3; echo {} > $OUT/a")
        self.until(lambda: "waiting to buy the cheapest machine at $0.42/h: rentals on this account cost $3.36/h of the $3.70/h" in self.log(), "holding back")
        self.assertEqual([c[3] for c in self.calls("create", "instance")], ["1"], "the four cards are cheaper each and do not fit; one card does, a second does not")
        self.world(machines=lambda m: {k: v for k, v in m.items() if k != "7"})
        self.until(lambda: len(self.calls("create", "instance")) > 1, "buying the rest")
        self.cli("wait", "s")
        self.assertEqual(len(self.results()), 12)

    def test_a_machine_dearer_than_the_account_carries_is_said_to_be_so(self):
        self.tight(0.0)
        self.world(offers=[gpu(1, 4.5, n=8)])
        self.cli("up", "s", "--gpu", "RTX_5090", "--detach")
        self.until(lambda: "waiting to buy the cheapest machine at $4.50/h: this account's credit and automatic refills carry $3.70/h in all" in self.log(), "saying so")
        self.assertEqual(self.calls("create", "instance"), [])

    def test_a_stopped_machine_starts_again_when_the_refills_can_carry_it(self):
        self.tight(1.0)
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "1m")
        self.cli("wait", "s")
        self.until(lambda: self.state()["state"] == "stopped", "stopped for idling")
        self.tight(3.5)
        self.world(offers=lambda o: [*o, gpu(9, 0.15)])
        time.sleep(2)  # until the list that keepers share is too old to use
        self.cli("up", "s", "--detach")
        self.until(lambda: "waiting to start s-1 again at $0.41/h" in self.log(), "holding back")
        time.sleep(3)
        self.assertEqual(self.calls("start", "instance"), [])
        self.tight(1.0)
        self.until(lambda: self.having("ready"), "starting again")
        self.assertEqual(len(self.calls("create", "instance")), 1, "no new machine in place of the one with the files, though a cheap one fits")

    def test_an_idle_machine_is_stopped_with_its_disk_and_comes_back(self):
        out = self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "1m")
        self.assertIn("reach it: ssh -F", out)
        config = self.dir / "state/compute-pool/sets/s/ssh"
        subprocess.run([self.dir / "bin/ssh", "-F", config, "s-1", "echo mine > notes"], env=self.env, check=True)
        self.cli("wait", "s")
        self.until(lambda: self.state()["state"] == "stopped", "stopped for idling")
        m, = self.world()["machines"].values()
        self.assertEqual(m["intended_status"], "stopped")
        self.assertGreater(int(m["label"].split("expires=")[1].split(";")[0]), time.time() + 23 * 3600)
        self.cli("up", "s")
        self.assertEqual(len(self.calls("create", "instance")), 1)
        p = subprocess.run([self.dir / "bin/ssh", "-F", config, "s-1", "cat notes"], env=self.env, capture_output=True, text=True)
        self.assertEqual(p.stdout, "mine\n")

    def test_a_card_that_reads_100_and_holds_nothing_does_not_keep_a_machine(self):
        # 2026-12-30: three of four RTX 5090 read 100% for as long as we looked, 2 MiB in use, no program running
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "1m", "--detach")
        host = self.until(lambda: next((self.dir / "hosts").glob("h*/bin/nvidia-smi"), None), "a machine")

        def card(held):
            host.write_text(f'#!/bin/sh\ncase "$*" in *memory.used*) echo "100, {held}";; *) echo 100;; esac\n')
        card(578)
        self.until(lambda: self.having("ready"), "ready")
        time.sleep(4)
        self.assertEqual(self.state()["state"], "ready", "a card at work keeps it")
        card(2)
        self.until(lambda: self.state()["state"] == "stopped", "stopped for idling")

    def test_a_card_that_nobody_has_open_does_not_keep_a_machine(self):
        # 2026-12-30: 470 MiB left on a card after its program was killed, and 14 or 29% now and then, for 25 minutes at $3.38 an hour
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "1m", "--detach")
        host = self.until(lambda: next((self.dir / "hosts").glob("h*/bin/nvidia-smi"), None), "a machine")
        program = host.parent.parent / "proc/77/fd"
        program.mkdir(parents=True)
        (program / "1").write_text("a file that cannot be read as a link, like one closed while we look")
        (program / "3").symlink_to("/dev/nvidia0")
        host.write_text('#!/bin/sh\ncase "$*" in *memory.used*) echo "29, 470";; *) echo 29;; esac\n')
        self.until(lambda: self.having("ready"), "ready")
        time.sleep(4)
        self.assertEqual(self.state()["state"], "ready", "a program has it open")
        (program / "3").unlink()
        self.until(lambda: self.state()["state"] == "stopped", "stopped for idling")

    def test_machines_nobody_needed_are_not_bought_again_when_they_are_gone(self):
        # 2026-12-30: a chat ended the stopped machines of a finished list by hand, and the keeper bought eight for $12.90 an hour
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "1m")
        self.until(lambda: len(self.having("stopped")) == 2, "both stopped for idling")
        self.world(machines={})
        self.until(lambda: self.log().count("no longer lists it") == 2 or self.state()["machines"] == {}, "seeing that they are gone")
        time.sleep(3)
        self.assertEqual(len(self.calls("create", "instance")), 2)
        self.cli("wait", "s")
        self.assertEqual((self.state()["state"], "its idle machines are gone" in self.state()["note"]), ("stopped", True))
        self.cli("up", "s")
        self.assertEqual(len(self.calls("create", "instance")), 4, "asked for, so bought")
        self.cli("each", "s", self.units(2), "--idle", "off", "--", "true")
        self.assertEqual(len(self.results()), 2)

    def test_a_machine_deleted_soon_after_its_list_is_not_bought_again(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2")
        self.cli("each", "s", self.units(4), "--", "true")
        one = self.until(lambda: next((m["id"] for m in self.having("ready") if m.get("idle", 0) > 90), None), "a minute and a half after the list")
        self.world(machines=lambda all_: {k: m for k, m in all_.items() if k != str(one)})
        self.until(lambda: len(self.state()["machines"]) == 1, "seeing that it is gone")
        time.sleep(3)
        self.assertEqual(len(self.calls("create", "instance")), 2)
        self.cli("each", "s", self.units(12), "--", "sleep 1")
        self.assertEqual(len(self.results()), 12)

    def test_after_one_not_needed_is_gone_the_other_is_still_replaced(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "10m")
        self.cli("up", "s", "--count", "1", "--detach")
        idle, = self.until(lambda: self.having("stopped"), "one too many is stopped")
        self.world(machines=lambda all_: {k: m for k, m in all_.items() if k != str(idle["id"])})
        self.until(lambda: not self.having("stopped"), "seeing that it is gone")
        time.sleep(2)
        self.assertEqual(len(self.calls("create", "instance")), 2)
        self.world(machines={})
        self.until(lambda: len(self.calls("create", "instance")) == 3, "a machine in place of the one that was to stay")

    def without(self, *ids):
        self.world(machines=lambda all_: {k: m for k, m in all_.items() if k not in map(str, ids)})

    def at_work(self, name):
        """Its owner's own program keeps the machine busy."""
        config = self.dir / "state/compute-pool/sets/s/ssh"
        grow = "for i in $(seq 900); do echo usage_usec $((i * 1000000)) > cg/cpu.stat; sleep 0.1; done"
        program = subprocess.Popen([self.dir / "bin/ssh", "-F", config, name, grow], env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(program.wait)
        self.addCleanup(program.kill)

    def test_machines_started_again_for_a_list_are_replaced_when_they_are_gone(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "1m")
        self.until(lambda: len(self.having("stopped")) == 2, "both stopped for idling")
        self.cli("each", "s", self.units(8), "--detach", "--", "sleep 2")
        self.until(lambda: len(self.having("ready")) == 2, "both started again")
        self.at_work("s-1"), self.at_work("s-2")
        self.until(lambda: len(self.results()) == 8, "the list is done")
        time.sleep(4)
        self.assertEqual(len(self.having("ready")), 2, "their owner's programs run")
        self.without(self.having("ready")[0]["id"])
        self.until(lambda: len(self.calls("create", "instance")) == 3, "a machine in its place")

    def test_an_idle_one_and_one_at_work_are_gone_at_once(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "3")
        self.cli("each", "s", self.units(3), "--", "true")
        self.until(lambda: len(self.having("ready")) == 3, "three machines")
        self.at_work("s-1"), self.at_work("s-2")
        self.until(lambda: self.state()["machines"]["3"].get("idle", 0) > 90, "one is idle")
        self.without(*(self.state()["machines"][k]["id"] for k in "13"))
        self.until(lambda: len(self.state()["machines"]) == 2 and len(self.calls("create", "instance")) == 4, "one machine in place of the one at work")
        time.sleep(3)
        self.assertEqual(len(self.calls("create", "instance")), 4, "and none for the other")

    def test_one_at_work_is_gone_and_an_idle_one_takes_its_place(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "1m")
        self.at_work("s-1")
        self.until(lambda: len(self.having("stopped")) == 1, "the idle one is stopped")
        self.without(self.having("ready")[0]["id"])
        self.until(lambda: self.having("ready") and len(self.state()["machines"]) == 1, "the stopped one starts again")
        self.assertEqual(len(self.calls("create", "instance")), 2, "and no new one is bought")

    def test_a_machine_within_its_idle_time_is_replaced_when_it_is_gone(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "2h")
        self.until(lambda: self.having("ready")[0].get("idle", 0) > 400, "seven quiet minutes")
        self.world(machines={})
        self.until(lambda: len(self.calls("create", "instance")) == 2, "a machine in its place")

    def test_a_machine_that_was_at_work_is_replaced_when_it_is_gone(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "10m")
        one = str(self.having("ready")[0]["id"])
        self.world(machines=lambda all_: {k: m for k, m in all_.items() if k != one})
        self.until(lambda: len(self.calls("create", "instance")) == 3, "a machine in its place")

    def test_a_working_machine_is_not_idle(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "1m")
        config = self.dir / "state/compute-pool/sets/s/ssh"
        host, = (self.dir / "hosts").iterdir()
        grow = "for i in $(seq 60); do echo usage_usec $((i * 1000000)) > cg/cpu.stat; sleep 0.1; done"
        subprocess.run([self.dir / "bin/ssh", "-F", config, "s-1", grow], env=self.env)
        self.assertEqual(self.having("ready")[0]["id"], host.name[1:])

    def test_a_list_on_a_kept_set_leaves_the_set(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "off")
        self.cli("each", "s", self.units(5), "--", "echo {} > $OUT/a")
        self.assertEqual(len(self.results()), 5)
        self.assertEqual(len(self.world()["machines"]), 2)
        out = self.cli("down", "s")
        self.assertIn("ended", out)
        self.assertEqual(self.world()["machines"], {})

    def test_a_list_starts_as_many_stopped_machines_as_it_needs(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "3")
        self.until(lambda: len(self.having("ready")) == 3, "three ready")
        self.cli("each", "s", self.units(9), "--", "sleep 0.2")
        self.until(lambda: self.state()["state"] == "stopped", "all three resting")
        before = len(self.calls("start", "instance"))
        self.cli("each", "s", "--", "echo one more")
        self.until(lambda: self.state()["state"] == "stopped", "resting again")
        self.assertEqual(len({c[3] for c in self.calls("start", "instance")[before:]}), 1)
        self.cli("up", "s", "--count", "4", "--idle", "off")
        self.until(lambda: len(self.having("ready")) == 4, "all three back, and a fourth")
        self.assertEqual(len(self.calls("create", "instance")), 4)

    def test_a_card_that_went_to_someone_else_is_replaced_and_its_disk_kept(self):
        self.env["COMPUTE_SETS_RUSH"] = "200"
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "1m")
        self.until(lambda: self.state()["state"] == "stopped", "stopped for idling")
        self.world(taken=True)
        self.cli("up", "s", "--idle", "off", "--detach")
        self.until(lambda: self.having("ready"), "another machine")
        self.assertIn("rented to someone else", self.log())
        self.assertEqual((len(self.world()["machines"]), self.calls("destroy", "instance")), (2, []))

    def test_a_command_that_fails_does_not_cost_someone_their_machines(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--idle", "off")
        self.until(lambda: len(self.having("ready")) == 2, "both ready")
        self.assertIn("units all failed", self.cli("each", "s", self.units(9), "--", "false", ok=1))
        self.assertEqual(self.calls("destroy", "instance"), [])
        self.assertIn("9 unfinished units of the earlier command are dropped, because none", self.cli("each", "s", "units.txt", "--", "true"))
        self.assertEqual(len(self.calls("create", "instance")), 2)
        (self.dir / "work/units.txt").write_text("0\n1\n0\n")
        self.cli("each", "s", "units.txt", "--", "echo {} >> $HOSTDIR/../../ran; test {} = 0 || test -e $HOSTDIR/../../good", ok=1)
        self.cli("each", "s", "--", "true")  # another list does not run the failed one again
        (self.dir / "good").touch()
        self.cli("each", "s", "units.txt", "--", "echo {} >> $HOSTDIR/../../ran; test {} = 0 || test -e $HOSTDIR/../../good")
        self.assertEqual(sorted((self.dir / "ran").read_text().split()), ["0", "1", "1", "1"], "naming it again does")

    def test_time_running_out_keeps_the_disk_and_down_does_not(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "off")
        iid, = self.world()["machines"]
        self.world(credit=0.1)
        subprocess.run([self.dir / "bin/vastai", "stop", "instance", iid], env=self.env, check=True)
        self.until(lambda: self.having("cut"), "cut")
        path = self.dir / "state/compute-pool/sets/s/spec.json"
        # The live keeper reads without a lock; publish a whole spec just like the CLI.
        expired = path.with_suffix('.expired')
        expired.write_text(json.dumps({**json.loads(path.read_text()), "until": time.time() - 1}))
        expired.replace(path)
        self.until(lambda: self.state()["state"] == "timeout", "its time over")
        self.assertEqual(list(self.world()["machines"]), [iid])
        self.cli("down", "s")
        self.assertEqual(self.world()["machines"], {})

    def test_a_set_asked_to_be_smaller_stops_a_machine(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "3", "--idle", "off")
        self.until(lambda: len(self.having("ready")) == 3, "three ready")
        self.cli("up", "s", "--gpu", "RTX_5090")  # says nothing of how many
        time.sleep(2)
        self.assertEqual(len(self.having("ready")), 3)
        self.cli("up", "s", "--count", "1")
        self.until(lambda: len(self.having("stopped")) == 2, "two put down")
        time.sleep(2)
        self.assertEqual((len(self.having("ready")), self.calls("destroy", "instance")), (1, []))
        self.cli("up", "s", "--count", "2")
        self.until(lambda: len(self.having("ready")) == 2, "one of them back")
        self.assertEqual((len(self.having("stopped")), len(self.calls("create", "instance"))), (1, 3))

    def test_the_count_that_was_typed_is_the_count(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "2", "--at-least", "2", "--detach")
        self.cli("up", "s", "--gpu", "RTX_5090", "--count", "1", "--detach")
        spec = json.loads((self.dir / "state/compute-pool/sets/s/spec.json").read_text())
        self.assertEqual((spec["count"], spec["at_least"]), (1, 1))

    def test_a_set_being_ended_is_not_forgotten_by_a_new_one(self):
        self.cli("up", "s", "--gpu", "RTX_5090")
        self.kill_keeper()
        time.sleep(0.3)
        path = self.dir / "state/compute-pool/sets/s/spec.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "end": True, "asked": time.time()}))
        self.assertIn("still being ended", self.cli("up", "s", "--gpu", "RTX_5090", ok=2))
        self.until(lambda: self.world()["machines"] == {}, "the old one gone")

    def test_down_works_without_a_keeper_that_can_run(self):
        self.cli("up", "s", "--gpu", "RTX_5090")
        self.kill_keeper()
        time.sleep(0.3)
        path = self.dir / "state/compute-pool/sets/s/state.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "machines": {"1": {"phase": "ready"}}}))  # a state no keeper can work with
        self.cli("down", "s")
        self.assertIn("fell over", self.log())
        self.assertEqual(self.world()["machines"], {})

    def test_a_line_cut_short_by_a_crash_does_not_stop_the_keeper(self):
        self.cli("each", "s", self.units(6), "--gpu", "RTX_5090", "--detach", "--", "sleep 0.5")
        self.until(self.results, "a first result")
        self.kill_keeper()
        time.sleep(0.3)
        with open(self.dir / "state/compute-pool/sets/s/units.jsonl", "a") as f:
            f.write('["abc", "x", "tr')
        self.units(7)
        self.cli("each", "s", "units.txt", "--", "sleep 0.5")
        self.assertEqual(len(self.results()), 7)

    def test_a_new_set_says_what_the_chat_already_spent_today(self):
        log = self.dir / "state/compute-pool/use" / f"{time.strftime('%Y-%m', time.gmtime())}.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(json.dumps({"t": int(time.time()) - 60, "owner": "x", "session": self.env["CLAUDE_CODE_SESSION_ID"][:8], "usd_h": 9.0}) + "\n")
        self.assertNotIn("has rented for", self.cli("each", "a", self.units(1), "--gpu", "RTX_5090", "--", "true"), "$2 is no reason to ask")
        log.write_text(log.read_text().replace("9.0", "90.0"))
        self.assertIn("this chat has rented for about $22 on vast.ai", self.cli("each", "b", self.units(1), "--gpu", "RTX_5090", "--", "true"))

    def test_a_second_session_hears_of_an_idle_machine_and_can_use_it(self):
        self.cli("up", "first", "--gpu", "RTX_5090", "--idle", "30m")
        self.until(lambda: self.having("ready", "first")[0]["idle"] > 60, "a minute of idling")
        self.env["CLAUDE_CODE_SESSION_ID"] = "99999999aa"
        out = self.cli("each", "second", self.units(2), "--gpu", "RTX_5090,RTX_4090", "--detach", "--", "true")
        self.assertIn("first (owner first) has 1 idle: 1x RTX 5090", out)
        self.cli("down", "second")
        bought = len(self.calls("create", "instance"))
        self.cli("each", "first", self.units(3), "--", "echo {} > $OUT/a")
        self.assertEqual(len(self.results("first-out")), 3)
        self.assertEqual(len(self.calls("create", "instance")), bought, "the machine already paid for did it")
        self.assertNotIn("idle:", self.cli("each", "cpus", self.units(1), "--cores", "2", "--at-least", "2", "--detach", "--", "true"))

    def test_the_kit_arrives_without_what_must_stay_home(self):
        kit = self.dir / "work/kit"
        kit.mkdir()
        (kit / "tool.sh").write_text("cat data > $OUT/a; ls -A > $OUT/ls\n")
        (kit / "data").write_text("42")
        (kit / ".env").write_text("SECRET=1")
        out = self.cli("each", "s", "--gpu", "RTX_5090", "--kit", "kit", "--setup", "chmod +x tool.sh", "--", "./tool.sh")
        self.assertIn(".env stays here", out)
        (rc, folder), = self.results().values()
        self.assertEqual(((folder / "a").read_text(), (folder / "ls").read_text().split()), ("42", ["data", "tool.sh"]))

    def test_run_on_vast_is_one_command_on_one_machine(self):
        (self.dir / "work/in.txt").write_text("7")
        self.cli("run", "--venue", "vast", "--key", "job", "--accelerator", "RTX5090", "--timeout", "5m", "--input", "in.txt", "--output", "sub/out.txt", "--",
                 "bash", "-c", "mkdir -p sub; echo $(( $(cat in.txt) * 6 )) > sub/out.txt")
        self.assertIn("succeeded", self.cli("job-status", "job"))
        self.cli("job-result", "job", "--into", "got")
        self.assertEqual((self.dir / "work/got/sub/out.txt").read_text(), "42\n")
        self.assertEqual(self.world()["machines"], {})
        self.assertIn("job", self.cli("jobs", "--venue", "vast"))
        self.cli("run", "--venue", "vast", "--key", "job", "--accelerator", "RTX5090", "--", "true")
        self.assertEqual(len(self.calls("create", "instance")), 1, "the same name never starts it twice")
        self.cli("run", "--venue", "vast", "--key", "free", "--gpu-mem", "24G", "--cores", "4", "--", "true")
        query = self.calls("search", "offers")[-1][-1]
        self.assertTrue("gpu_name" not in query and "gpu_ram>=24" in query and "cpu_cores_effective>=4" in query, query)

    def test_run_says_when_its_output_is_not_there(self):
        (self.dir / "work/spec.json").write_text("{}")  # a name of ours, too
        said = self.cli("run", "--venue", "vast", "--key", "job", "--accelerator", "RTX5090", "--input", "spec.json", "--output", "nothere", "--",
                        "sh", "-c", "echo x >> $HOSTDIR/../../ran", ok=6)
        self.assertIn("job", said)
        self.assertIn("nothere is not there", self.cli("job-logs", "job"))
        self.assertEqual((self.dir / "ran").read_text(), "x\n", "a job is run once")
        self.assertIn("job", self.cli("jobs", "--venue", "vast"))

    def test_the_sweep_leaves_a_late_machine_to_its_keeper(self):
        self.cli("up", "s", "--gpu", "RTX_5090")
        self.kill_keeper()

        def late(hours):
            def change(machines):
                for m in machines.values():
                    head, rest = m["label"].split("expires=")
                    m["label"] = f"{head}expires={int(time.time() - hours * 3600)};{rest.split(';', 1)[1]}"
                return machines
            return change
        self.world(machines=late(2))
        self.assertIn("left to its set's keeper", self.cli("sweep", "--apply", "--grace", "30m"))
        self.until(lambda: int(next(iter(self.world()["machines"].values()))["label"].split("expires=")[1].split(";")[0]) > time.time() + 3600, "a new lease")
        self.kill_keeper()
        self.world(machines=late(7))
        self.assertIn("destroyed", self.cli("sweep", "--apply", "--grace", "30m"))
        self.assertEqual(self.world()["machines"], {})

    def test_the_sweep_starts_a_keeper_that_a_restart_took(self):
        self.cli("each", "s", self.units(6), "--gpu", "RTX_5090", "--detach", "--", "sleep 0.5; echo {} > $OUT/a")
        self.until(self.results, "a first result")
        self.kill_keeper()
        self.cli("sweep", "--apply", "--grace", "30m")
        self.until(lambda: self.state()["state"] == "succeeded", "the list done")
        self.assertEqual(len(self.results()), 6)

    def test_a_set_stays_the_one_of_who_made_it(self):
        self.cli("up", "s", "--gpu", "RTX_5090", "--idle", "off")
        self.env["CLAUDE_CODE_SESSION_ID"] = "99999999aa"
        self.cli("each", "s", self.units(4), "--count", "2", "--", "sleep 0.3; : {}")
        self.until(lambda: len(self.having("ready")) == 2, "both ready")
        self.assertEqual({m["label"].rpartition(";")[2] for m in self.world()["machines"].values()}, {".s-abcdef01"}, "whoever ran a list on it last")
        self.cli("down", "s")
        self.cli("up", "s", "--gpu", "RTX_5090")
        self.assertEqual({m["label"].rpartition(";")[2] for m in self.world()["machines"].values()}, {".s-99999999"}, "a new set of the same name")
        self.cli("down", "s")
        self.env = {k: v for k, v in self.env.items() if not k.endswith(("SESSION_ID", "CONVERSATION_ID"))}
        self.cli("up", "s", "--gpu", "RTX_5090")
        self.env["CLAUDE_CODE_SESSION_ID"] = "99999999aa"
        self.cli("each", "s", self.units(4), "--count", "2", "--", "sleep 0.3; : {}")
        self.until(lambda: len(self.having("ready")) == 2, "both ready")
        self.assertFalse([m["label"] for m in self.world()["machines"].values() if ".s-" in m["label"]], "made by a person at a shell")

    def test_label_keeps_a_machine_in_its_set(self):
        self.cli("up", "s", "--gpu", "RTX_5090")
        iid, m = next(iter(self.world()["machines"].items()))
        self.cli("label", "vast", iid, "--owner", "s", "--ttl", "5h")
        self.assertIn(m["label"].split(";")[1], self.world()["machines"][iid]["label"])
        self.assertIn("set s", self.cli("ls"))

    def test_mistakes_are_answered_with_what_to_type(self):
        self.assertIn("--gpu RTX_5090 --count 8", self.cli("each", "s", self.units(1), "--", "true", ok=2))
        self.assertIn("no set called", self.cli("wait", "nope", ok=2))
        self.assertIn("no lines", self.cli("each", "s", "/dev/null", "--gpu", "RTX_5090", ok=2))
        self.assertIn("without cards", self.cli("each", "s", self.units(1), "--cores", "8", "--per", "1gpu", "--", "true", ok=2))


class CardsOpen(unittest.TestCase):
    """Whether a program has a card open, read from a made-up /proc."""

    def look(self, *programs):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("compute_runner", ROOT / "bin/compute_runner.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        with tempfile.TemporaryDirectory(prefix="proc-") as folder:
            proc = Path(folder)
            (proc / "uptime").write_text("1000.00 900.00\n")
            for pid, (name, where, ticks) in enumerate(programs, 40):
                (proc / f"{pid}/fd").mkdir(parents=True)
                (proc / f"{pid}/comm").write_text(name + "\n")
                (proc / f"{pid}/stat").write_text(f"{pid} ({name}) S " + "0 " * 10 + f"{ticks} 0 " + "0 " * 6 + "0 0\n")
                if where:
                    (proc / f"{pid}/{where}").mkdir(parents=True, exist_ok=True)
                    (proc / f"{pid}/{where}/3").symlink_to("/dev/nvidia0")
                else:
                    (proc / f"{pid}/fd").chmod(0)
            real = os.readlink

            def readlink(path):  # another user's program in a container: its files can be listed and not read
                if "unread" in (proc / Path(path).relative_to(proc).parts[0] / "comm").read_text():
                    raise PermissionError(path)
                return real(path)
            with mock.patch.object(runner, "PROC", folder), mock.patch.object(runner.os, "readlink", readlink):
                try:
                    return runner.cards_open()
                finally:
                    for pid in range(40, 40 + len(programs)):
                        (proc / f"{pid}/fd").chmod(0o700)

    def test_who_counts(self):
        self.assertFalse(self.look())
        self.assertTrue(self.look(("bash", "other", 0), ("python3", "fd", 0)))
        self.assertTrue(self.look(("python3", "task/41/fd", 0)), "its first thread has ended")
        self.assertFalse(self.look(("nvidia-persiste", "fd", 0)), "the driver's own service has every card open all the time")

    @unittest.skipIf(os.getuid() == 0, "root may look into everything")
    def test_a_program_that_cannot_be_looked_into(self):
        self.assertFalse(self.look(("dbus-daemon", None, 5)), "it does nothing")
        self.assertTrue(self.look(("python3", None, 50000)), "half a processor")

    def test_a_program_whose_files_can_be_listed_and_not_read(self):
        self.assertTrue(self.look(("unread", "fd", 50000)))
        self.assertFalse(self.look(("unread", "fd", 5)))


class DeadMan(unittest.TestCase):
    """What a machine does when nobody calls. The request itself was tried on a rented machine, 2026-12-27."""

    def stops(self, quiet, idle, guard="vast"):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("compute_runner", ROOT / "bin/compute_runner.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        asked, real = [], open
        env = mock.mock_open(read_data=b"CONTAINER_ID=77\0CONTAINER_API_KEY=k\0")
        with mock.patch.object(runner, "age", {"heartbeat": quiet, "busy": idle}.get), mock.patch.object(runner.time, "sleep"), \
                mock.patch("builtins.open", lambda p, *a, **k: env(p, *a) if p == "/proc/1/environ" else real(p, *a, **k)), \
                mock.patch("urllib.request.urlopen", lambda req, timeout: asked.append((req.full_url, req.get_method(), req.data)) or mock.MagicMock()):
            runner.dead_man({"guard": guard})
        return asked

    def test_it_stops_itself_and_never_deletes(self):
        self.assertEqual(self.stops(3 * 3600, 3600), [("https://console.vast.ai/api/v0/instances/77/", "PUT", b'{"state":"stopped"}')])
        self.assertEqual(len(self.stops(7 * 3600, 0)), 1, "whatever it runs, after six hours")
        self.assertEqual(self.stops(3 * 3600, 60), [], "still at work")
        self.assertEqual(self.stops(600, 9999), [], "called ten minutes ago")
        self.assertEqual(self.stops(9 * 3600, 9999, guard=None), [], "no key of its own there")


class Room(unittest.TestCase):
    def test_reusing_a_finished_name_lets_the_old_keeper_leave(self):
        from unittest import mock
        sys.path.insert(0, str(ROOT / 'bin'))
        import compute_pool
        sets = compute_pool.sets
        with tempfile.TemporaryDirectory(prefix='room-') as folder, mock.patch.dict(os.environ, {'XDG_STATE_HOME': folder}):
            home = sets.Home('s')
            with sets.held(home.dir / 'keeper.lock') as keeper:
                sets.write_json(home.dir / 'spec.json', {'asked': 1})
                sets.write_json(home.dir / 'state.json', {'asked': 1, 'state': 'succeeded', 'machines': {}})

                def retire(_):  # keep() takes spec.lock before releasing keeper.lock
                    with sets.held(home.dir / 'spec.lock', wait=False) as spec:
                        self.assertTrue(spec, 'begin is waiting for the keeper with its exit lock held')
                        fcntl.flock(keeper, fcntl.LOCK_UN)

                change = mock.Mock(return_value=({'asked': 2}, True, []))
                with mock.patch.object(sets.time, 'sleep', retire), mock.patch.object(sets, 'wake_keeper') as wake:
                    sets.begin('s', change)
                change.assert_called_once()
                wake.assert_called_once_with('s')
                self.assertEqual(home.spec()['asked'], 2)
                self.assertFalse(home.state())

    def test_what_one_keeper_asks_for_is_taken_for_the_others(self):
        from unittest import mock
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        compute_sets = compute_pool.sets
        with tempfile.TemporaryDirectory(prefix="room-") as cache, mock.patch.dict(os.environ, {"XDG_CACHE_HOME": cache}):
            ours, theirs = (compute_sets.Vast({"name": "vast", "tool": "none"}) for _ in range(2))
            for v in (ours, theirs):
                v._account, v.burning, v.read_at = lambda age: [2.4, 4.0], 2.7, time.time()  # carries $3.70/h
            def left(v):
                with v.room() as (room, _):
                    return round(room, 2)
            with ours.room() as (room, new):
                self.assertAlmostEqual(room, 1.0)
                new["a"], new["b"] = 0.4, 0.5
            self.assertEqual(left(theirs), 0.1, "asked for, no answer yet")
            ours.settle({"a": True, "b": False})
            self.assertEqual((left(theirs), left(ours)), (0.6, 0.6), "one was made, and is not in the list yet")
            theirs.burning, theirs.read_at = 3.1, time.time()
            self.assertEqual((left(theirs), left(ours)), (0.6, 0.6), "the newer list has it, the older one does not")
            for _ in range(3):  # its host has no cards free: it is asked for again and again
                with ours.room(again="start-7") as (room, new):
                    self.assertAlmostEqual(room, 0.6, msg="an ask does not stand in its own way")
                    new["start-7"] = 0.5
                ours.settle({"start-7": True})
            self.assertEqual(left(ours), 0.1)
            theirs._account = lambda age: [2.4, None]
            with theirs.room() as (room, _):
                self.assertIsNone(room, "no automatic refills: nothing to keep up with")


    def test_the_disk_of_a_machine_that_waits_for_room_is_kept(self):
        from unittest import mock
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        with tempfile.TemporaryDirectory(prefix="room-") as home, mock.patch.dict(os.environ, {"XDG_STATE_HOME": home, "XDG_CACHE_HOME": home}):
            t = time.time()
            keeper = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
            keeper.spec, keeper.vendor = {"name": "s"}, mock.Mock(renew=mock.Mock(return_value=None))
            keeper.st = {"machines": {str(i): {"phase": "stopped", "id": str(i), "expires": t + 3600, "waits": w} for i, w in ((1, t), (2, t - 7200))}}
            keeper.renew()
            self.assertEqual([c.args[1]["id"] for c in keeper.vendor.renew.call_args_list], ["1"], "the one nobody asks for goes after its day")
            self.assertGreater(keeper.machines["1"]["expires"], t + 23 * 3600)

    def test_recovered_split_host_needs_a_full_share_for_new_work(self):
        sys.path.insert(0, str(ROOT / 'bin'))
        import compute_pool
        for model, prior in [('?', False), ('known', True)]:
            keeper = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
            keeper.spec = {'name': 's', 'per': {'cores': 4}, 'list': {'split': True}, 'once': True}
            host = {'phase': 'booting', 'asked': 0, 'amount': 4, 'usd_h': .1, 'model': model, 'was_ready': prior}
            keeper.st = {'on': {'previous': '1'}, 'machines': {'1': host}, 'seconds': {}}
            keeper.log = lambda *_: None
            keeper.st['on']['next'] = '1'  # saved locally, absent from the remote queue
            keeper.pending, keeper.bad = [], set()
            reply = {'digest': 'kit', 'slots': 1, 'cores': 3, 'gpus': 0, 'free_gb': 1, 'idle': 0, 'as_of': 0,
                     'queued': [], 'running': [('previous', 1)], 'done': [], 'setup': None}
            keeper.hear('1', host, reply)
            keeper.feed('1', host)
            self.assertEqual((keeper.st['on'], keeper.pending), ({'previous': '1'}, ['next']))
            # A finished result that could not be copied is neither queued nor running.
            keeper.units = {'previous': ('previous', 'run'), 'next': ('next', 'run')}
            keeper.halted, keeper.good = False, set()
            reply.update(running=[], done=[('previous', 0, 1)])
            keeper.hear('1', host, {**reply, 'not_kept': 'local disk full'})
            keeper.feed('1', host)
            self.assertEqual((keeper.on('1'), keeper.pending, keeper.bad), (['previous'], ['next'], set()))
            # Even if another host's transfer succeeds, keep polling for this result without resending it.
            from unittest.mock import Mock
            keeper.st['not_kept'] = None
            keeper.spec['digest'] = 'kit'
            keeper.busy, keeper.vendor, keeper.visits, keeper.out = Mock(), Mock(), {}, None
            host.update(called=0, routes=['local'], listed='running')
            keeper.call()
            self.assertEqual(keeper.busy.submit.call_args.args[2]['feed'], [])
            self.assertEqual(keeper.on('1'), ['previous'])
            with tempfile.TemporaryDirectory() as folder:
                keeper.spec['uid'] = 'test'
                keeper.out = Path(folder)
                (keeper.incoming / '1' / 'previous').mkdir(parents=True)
                keeper.worth = lambda *_: None
                keeper.hear('1', host, reply)
                self.assertTrue((keeper.out / 'previous').is_dir())
            keeper.feed('1', host)
            self.assertEqual((keeper.st['on'], keeper.good, keeper.bad), ({}, {'previous'}, {'next'}))

    def test_which_units_may_go_from_one_machine_to_another(self):
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        t = time.time()

        def keeper(giver, taker):
            k = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
            k.spec = {}
            k.halted, k.pending, k.good, k.bad, k.tries, k.out, k.log = False, [], set(), set(), 1, None, lambda text: None
            k.alias = str
            k.units = {f"u{i}": (f"f{i}",) for i in range(12)}
            line = {"phase": "ready", "slots": 4, "as_of": t, "heard": t, "running": ["u0", "u1", "u2", "u3"], "queued": [f"u{i}" for i in range(4, 12)],
                    "since": {f"u{i}": t - 20 for i in range(4, 12)}, "model": "m"}
            k.st = {"on": dict.fromkeys(k.units, "a"), "seconds": {}, "tries": {},
                    "machines": {"a": line | giver, "b": line | {"running": [], "queued": []} | taker}}
            return k

        def moved(giver={}, taker={}):
            k = keeper(giver, taker)
            k.feed("b", k.machines["b"])
            return sorted(k.on("b"))
        self.assertEqual(moved(), ["u10", "u11", "u8", "u9"], "as many as it can start, from the end of the line")
        self.assertEqual(moved(taker={"silent": t - 30}), [], "one that does not answer gets nobody's work")
        self.assertEqual(moved(giver={"silent": t - 30}), [])
        self.assertEqual(moved(giver={"as_of": t - 600}), [], "what was in line ten minutes ago may be half done, though its results came home just now")
        self.assertEqual(moved(giver={"running": [], "queued": ["u0", "u1", "u2", "u3"]}), [], "these start by themselves")
        self.assertEqual(moved(giver={"since": {f"u{i}": t - 20 * (i == 9) for i in range(4, 12)}}), ["u9"], "the others came a moment ago")
        self.assertTrue(keeper({"since": {}}, {}).waiting("b"))
        self.assertEqual(moved(taker={"last_bad": "u11"}), ["u10", "u7", "u8", "u9"])
        self.assertTrue(keeper({"as_of": t - 600}, {}).waiting("b"), "and until it answers again, the free machine is kept")
        self.assertFalse(keeper({}, {"slots": 0}).waiting("b"))

    def test_an_answer_is_as_old_as_the_question(self):
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        k = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
        with tempfile.TemporaryDirectory(prefix="visit-") as d:
            k.out, k.spec, k.st = Path(d), {"name": "s", "uid": "q"}, {"machines": {}}
            (k.incoming / "a" / "u0").mkdir(parents=True)
            k.alias = lambda name: name
            k.ssh = lambda *a, **kw: json.dumps({"done": [["u0", 0, 1.0]], "saves": [], "queued": [], "running": [], "setup": None, "cores": 4, "gpus": 0,
                                                    "slots": 4, "idle": 0, "free_gb": 9})
            k.collect = lambda *a: time.sleep(0.5) or []  # its results take a while to come home
            t = time.time()
            reply = k.visit("a", {"deploy": False, "saved": []}, "d", {"u0": ("f0",)}, None)
        self.assertLess(reply["as_of"] - t, 0.4)

    def test_a_unit_that_failed_on_one_machine_and_worked_on_another_counts_once(self):
        sys.path.insert(0, str(ROOT / "bin"))
        import compute_pool
        k = compute_pool.sets.Keeper.__new__(compute_pool.sets.Keeper)
        with tempfile.TemporaryDirectory(prefix="twice-") as d:
            k.halted, k.pending, k.good, k.bad, k.tries, k.log, k.out = False, [], set(), set(), 1, lambda text: None, Path(d)
            k.units, k.spec = {"u0": ("f0",), "u1": ("f1",)}, {"name": "s", "uid": "q"}
            k.st = {"on": {"u0": "b", "u1": "a"}, "seconds": {}, "tries": {}, "machines": {n: {"phase": "ready", "model": "m"} for n in "ab"}}
            for n, rc in (("b", 1), ("a", 0)):
                (k.incoming / n / "u0").mkdir(parents=True)
                k.bring(n, k.machines[n], "u0", rc, 1.0)
            self.assertEqual((k.good, k.bad, k.left), ({"u0"}, set(), 1))


def side_by_side():
    """Each case waits on processes of its own most of the time, so they run eight at a time."""
    from concurrent.futures import ThreadPoolExecutor
    names = [f"{c.__name__}.{n}" for c in (Sets, DeadMan, Room) for n in unittest.TestLoader().getTestCaseNames(c)]
    with ThreadPoolExecutor(8) as pool:
        ran = list(pool.map(lambda n: subprocess.run([sys.executable, __file__, n], capture_output=True, text=True), names))
    for name, p in zip(names, ran):
        print(("ok    " if p.returncode == 0 else "FAILED ") + name + ("" if p.returncode == 0 else f"\n{p.stdout}{p.stderr}"))
    return any(p.returncode for p in ran)


if __name__ == "__main__":
    sys.exit(side_by_side()) if len(sys.argv) == 1 else unittest.main()
