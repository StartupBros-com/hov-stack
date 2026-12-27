#!/usr/bin/env python3
"""Compute sets against a vendor that lies, loses answers and takes machines away.

The keeper, the on-machine runner, rsync and every command are the real ones. Only two programs are
fake: `vastai`, a small vendor whose machines are folders here, and `ssh`, which runs a command in
such a folder. No account, key, network or money is used.
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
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
        (home / "cg/cpu.max").write_text("%d 100000" % (offer.get("cpu_cores_effective", 2) * 100000))
        (home / "cg/cpu.stat").write_text("usage_usec 0\\n")
        (home / "bin/nvidia-smi").write_text("#!/bin/sh\\n" + "echo 0\\n" * offer.get("num_gpus", 0) + ("" if offer.get("num_gpus") else "exit 9\\n"))
        (home / "bin/nvidia-smi").chmod(0o755)
        return iid
    if a[:2] == ["show", "user"]:
        print(json.dumps({"credit": w["credit"]}))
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
        offer = next(o for o in w["offers"] if str(o["id"]) == a[2])
        if how == "gone":
            iid = make(offer, opt("--label")); w["machines"][iid].update(intended_status="stopped", cur_state="stopped", actual_status="loading"); save()
            print(json.dumps({"success": False, "new_contract": int(iid)}))
        elif how == "never":
            save(); print("Read timed out", file=sys.stderr); sys.exit(1)
        else:
            iid = make(offer, opt("--label"))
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
        if w["credit"] > 0: w["machines"][a[2]].update(intended_status="running", cur_state="running", actual_status="running"); save()
    elif a[:2] == ["label", "instance"]:
        w["machines"][a[2]]["label"] = a[3]; save()
    else:
        sys.exit("fake vastai: %r" % a)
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
    os.chdir(home)
    env = {"HOME": str(home), "PATH": "%s/bin:%s" % (home, os.environ["PATH"]), "POOL_CGROUP": str(home / "cg"), "POOL_NETWORK": "/dev/null", "POOL_SAMPLE": "0.5", "HOSTDIR": str(home)}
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
        for name, text in (("vastai", VASTAI), ("ssh", SSH)):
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
        import fcntl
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

    def log(self):
        return "\n".join(p.read_text() for p in (self.dir / "state/compute-pool/sets").glob("*/log"))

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

    # -- a list

    def test_a_list_starts_with_one_machine_and_ends_with_none(self):
        self.cli("each", "s", self.units(12), "--gpu", "RTX_5090", "--count", "3", "--", 'echo "did {}" > $OUT/answer; echo said {}; sleep 0.3')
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
        self.cli("each", "s", "--gpu", "RTX_5090", "--detach", "--",
                 'mkdir -p $OUT/save; echo x >> $OUT/save/n; for i in $(seq 40); do [ $(wc -l < $OUT/save/n) -ge 2 ] && exit 0; sleep 0.5; done; exit 9')
        self.until(lambda: list((self.dir / "work/s-out/.saves").glob("*/n")), "its save at home")
        self.world(machines={})
        self.cli("wait", "s")
        (rc, folder), = self.results().values()
        self.assertEqual((rc, (folder / "save/n").read_text()), ("0", "x\nx\n"))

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
        self.world(offers=[cpu(1, 4, 0.10, "Xeon E5-2680 v2"), cpu(2, 4, 0.12), cpu(3, 4, 0.50, "AMD EPYC 9654")])
        self.cli("each", "s", self.units(6), "--cores", "4", "--at-least", "4", "--per", "2cores", "--", ": {}; echo $OMP_NUM_THREADS $SLOT > $OUT/a")
        self.assertEqual(self.calls("create", "instance")[0][3], "2")
        self.assertEqual({(d / "a").read_text() for _, d in self.results().values()}, {"2 0\n", "2 1\n"})

    def test_a_dear_download_counts_against_a_cheap_card(self):
        self.world(offers=[gpu(1, 0.40, inet_down_cost=0.05), gpu(2, 0.45)])
        self.cli("each", "s", self.units(1), "--gpu", "RTX_5090", "--", "true")
        self.assertEqual(self.calls("create", "instance")[0][3], "2")

    # -- a vendor that lies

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

    # -- a set someone uses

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

    # -- the other commands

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


def side_by_side():
    """Each case waits on processes of its own most of the time, so they run eight at a time."""
    from concurrent.futures import ThreadPoolExecutor
    names = unittest.TestLoader().getTestCaseNames(Sets)
    with ThreadPoolExecutor(8) as pool:
        ran = list(pool.map(lambda n: subprocess.run([sys.executable, __file__, f"Sets.{n}"], capture_output=True, text=True), names))
    for name, p in zip(names, ran):
        print(("ok    " if p.returncode == 0 else "FAILED ") + name + ("" if p.returncode == 0 else f"\n{p.stdout}{p.stderr}"))
    return any(p.returncode for p in ran)


if __name__ == "__main__":
    sys.exit(side_by_side()) if len(sys.argv) == 1 else unittest.main()
