#!/usr/bin/env python3
"""Fixture-only compute-pool checks: fake vastai, fake Nebius helper and fake nebius.

No vendor account, key or network is used. The fakes record every argv they get, so
a sweep that destroyed an unlabelled machine, or a dry run that destroyed anything,
fails here.
"""
import concurrent.futures
import contextlib
import fcntl
import hashlib
import http.client
import http.server
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import ssl
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/compute-pool"
MODULE = ROOT / "bin/compute_pool.py"
spec = importlib.util.spec_from_file_location("compute_pool", MODULE)
pool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pool)

NOW = 1_800_000_000  # 2027-01-15 08:00Z, pinned through COMPUTE_POOL_NOW
DAY = 86400

FAKE_VASTAI = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys, time
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["vastai"] + sys.argv[1:]) + "\\n")
    a = sys.argv[1:]
    attempts = 3
    if a[:1] == ["--retry"]:
        attempts = int(a[1])
        a = a[2:]

    def rate_limited():
        print('{"error": true, "status_code": 429, "msg": "API requests too frequent"}', file=sys.stderr)
        print("vastai: the vendor reported an API error and exited 0; exiting 1 instead.", file=sys.stderr)
        sys.exit(1)

    fail = os.environ.get("FAKE_VAST_FAIL", "")
    if a[:1] == ["show"] and attempts <= int(os.environ.get("FAKE_429_" + a[1].upper(), "0")):
        rate_limited()
    asked = [json.loads(line) for line in (d / "calls.log").read_text().splitlines()]
    if a[:1] == ["show"] and sum(a[1] in c for c in asked) <= int(os.environ.get("FAKE_BURST_" + a[1].upper(), "0")):
        rate_limited()  # this read's first commands, whatever number of tries they came with
    if a[:2] == ["show", "user"]:
        print(json.dumps({"credit": 5.6499, "balance": 0, **json.loads(os.environ.get("FAKE_VAST_USER", "{}"))}))
    elif a[:2] == ["show", "instances"]:
        if fail == "instances":
            print("Failed with error 401: bad key", file=sys.stderr); sys.exit(1)
        print((d / "vast_instances.json").read_text())
    elif a[:2] == ["show", "invoices-v1"]:
        assert "--charges" in a and "--raw" in a
        day = a[a.index("--start-date") + 1]
        assert a[a.index("--end-date") + 1] == day
        token = a[a.index("--next-token") + 1] if "--next-token" in a else "first"
        print((d / f"charges-{day}-{token}.json").read_text())
    elif a[:2] == ["show", "instance"]:
        time.sleep(float(os.environ.get("FAKE_SLOW_INSTANCE", "0")))
        if fail == "instance":
            print("Failed with error 502: bad gateway", file=sys.stderr); sys.exit(1)
        override = d / f"recheck_{a[2]}.json"
        if override.exists():
            row = json.loads(override.read_text())
        else:
            rows = json.loads((d / "vast_instances.json").read_text())
            row = next((r for r in rows if str(r["id"]) == a[2]), None)
        # as vast answers (2026-12-08): the bare instance, or {"instances": null} when gone
        print(json.dumps(row if row else {"instances": None}))
    elif a[:2] == ["search", "offers"] and "gpu_arch" in a[-1]:  # every card on the market, for advice beside the prices
        print((d / "vast_any.json").read_text() if (d / "vast_any.json").exists() else "[]")
    elif a[:2] == ["search", "offers"]:
        (d / "last_query.txt").write_text(a[-1])
        tier = "bid" if "--type" in a else "od"
        n = 0  # this call's pass number, claimed atomically: searches run in parallel
        while True:
            try:
                os.close(os.open(d / f"pass_{tier}_{n}", os.O_CREAT | os.O_EXCL)); break
            except FileExistsError:
                n += 1
        if (d / f"fail_{tier}_{n}").exists():  # still rate limited after the vendor's own retries
            rate_limited()
        subset = d / f"vast_{tier}_{n}.json"
        print((subset if subset.exists() else d / f"vast_{tier}.json").read_text())
    elif a[:2] in (["destroy", "instance"], ["label", "instance"]):
        print("ok")
    else:
        print("unexpected " + " ".join(a), file=sys.stderr); sys.exit(9)
''')

FAKE_NEBIUS_HELPER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["nebius-helper"] + (a[:1] if a[:1] == ["--exec"] else a)) + "\\n")
    if a == ["--projects"]:
        print("# region\\tproject")
        print("eu-north1\\tproject-a")
        print("us-central1\\tproject-b")
    elif a[:1] == ["--exec"]:
        os.environ["PATH"] = str(d / "nebius-bin") + os.pathsep + os.environ["PATH"]
        os.execvp(a[1], a[1:])
    elif "get" in a:
        rid = a[a.index("--id") + 1]
        override = d / f"recheck_{rid}.json"
        item = json.loads(override.read_text()) if override.exists() else next(
            (i for f in sorted(d.glob("nebius_*_project-*.json"))
             for i in json.loads(f.read_text())["items"] if i["metadata"]["id"] == rid), None)
        if item is None:
            print(f"Resource not found ResourceNotFound: service compute, resource ID: {rid}", file=sys.stderr)
            sys.exit(13)
        print(json.dumps(item))
    else:
        print("ok")
''')

FAKE_NEBIUS = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["nebius"] + a) + "\\n")
    kind = {"instance": "instance", "disk": "disk", "job": "job"}[a[3] if a[2] == "compute" else "job"]
    project = a[a.index("--parent-id") + 1]
    fixture = d / f"nebius_{kind}_{project}.json"
    print(fixture.read_text() if fixture.exists() else json.dumps({"items": []}))
''')


def vast_row(iid, label, gpu="RTX 4090", dph=0.52, status="running"):
    return {"id": iid, "label": label, "num_gpus": 1, "gpu_name": gpu, "is_bid": False,
            "actual_status": status, "dph_total": dph, "start_date": NOW - 2 * 3600,
            "geolocation": "Spain, ES"}


def nebius_item(iid, labels, kind="instance"):
    spec = ({"resources": {"platform": "gpu-h100-sxm", "preset": "1gpu-16vcpu-200gb"}, "preemptible": {}}
            if kind == "instance" else {"size_gibibytes": 100})
    return {"metadata": {"id": iid, "name": iid, "labels": labels, "created_at": "2027-01-15T06:00:00Z"},
            "spec": spec, "status": {"state": "RUNNING" if kind == "instance" else "READY"}}


AT_REST = {"gpu_util": 0.0, "cpu_util": 0.0, "cpu_cores_effective": 256.0, "mem_limit": 63.0}  # what vast says of an idle machine


class ComputePoolCLI(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-test-")
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        (self.d / "nebius-bin").mkdir()
        for path, body in ((self.d / "vastai", FAKE_VASTAI), (self.d / "nebius-helper", FAKE_NEBIUS_HELPER),
                           (self.d / "nebius-bin/nebius", FAKE_NEBIUS)):
            path.write_text(body)
            path.chmod(0o755)
        self.registry = {"venues": [
            {"name": "vast", "state": "wired", "adapter": "vast", "tool": str(self.d / "vastai"),
             "rents": "GPU machines", "credit": []},
            {"name": "nebius", "state": "wired", "adapter": "nebius", "tool": str(self.d / "nebius-helper"),
             "credit": [{"what": "promo code", "usd": 25, "expires": None, "as_of": "2027-01-10",
                         "source": "grant email"}],
             "missing": ["redeem the code"]},
            {"name": "azure", "state": "granted", "adapter": None, "tool": None,
             "credit": [{"what": "sponsorship", "usd": 200, "expires": "2027-01-25", "as_of": "2027-01-10"}],
             "missing": ["service principal"]},
            {"name": "oldcloud", "state": "granted", "adapter": None, "tool": None,
             "credit": [{"what": "trial", "usd": 50, "expires": "2027-01-01", "as_of": "2026-12-01"}]},
            {"name": "applied-only", "state": "applied", "adapter": None, "tool": None,
             "credit": [{"what": "requested", "usd": 1000, "as_of": "2027-01-10"}]},
        ]}
        self.write_registry()
        # vast: one live labelled, one expired labelled, one unlabelled (a free-text label)
        self.vast_instances = [
            vast_row(101, f"owner=camp-a;expires={NOW + 3600}"),
            vast_row(102, f"expires={NOW - 600};owner=camp-b"),
            vast_row(103, "job-129", gpu="A100 PCIE", dph=0.80),
        ]
        self.write("vast_instances.json", self.vast_instances)
        self.write("vast_od.json", [
            {"id": 7, "gpu_name": "H100 SXM", "dph_total": 2.40, "min_bid": 1.7, "reliability2": 0.997, "geolocation": "LV"},
            {"id": 8, "gpu_name": "H100 SXM", "dph_total": 1.735, "min_bid": 1.7, "reliability2": 0.989, "geolocation": "US"},
        ])
        self.write("vast_bid.json", [
            {"id": 9, "gpu_name": "H100 SXM", "dph_total": 0.9, "min_bid": 0.80, "reliability2": 0.99, "geolocation": "CZ"},
            {"id": 10, "gpu_name": "H100 NVL", "dph_total": 0.7, "min_bid": 0.653, "reliability2": 0.99, "geolocation": "CZ"},
        ])
        # nebius: an expired labelled instance and an unlabelled disk in project-a,
        # a live labelled job in project-b
        self.write("nebius_instance_project-a.json", {"items": [
            nebius_item("computeinstance-exp", {"pool-owner": "camp-a", "pool-expires": str(NOW - 60)})]})
        self.write("nebius_disk_project-a.json", {"items": [
            nebius_item("computedisk-orphan", {}, kind="disk"),
            nebius_item("computedisk-exp", {"pool-owner": "camp-a", "pool-expires": str(NOW - 60)}, kind="disk")]})
        self.write("nebius_job_project-b.json", {"items": [
            {"metadata": {"id": "aijob-live", "labels": {"pool-owner": "camp-c", "pool-expires": str(NOW + 7200)}},
             "spec": {"platform": "gpu-h200-sxm", "preset": "1gpu"}, "status": {"state": "RUNNING"}}]})
        self.write("spot.json", {"items": [
            {"region": "eu-north1", "computeInstance": {"platform": "gpu-h100-sxm"},
             "price": {"value": "1.275"}, "effectiveTime": "2027-01-15T07:31:00Z"},
            {"region": "eu-north1", "computeInstance": {"platform": "gpu-h200-sxm"},
             "price": {"value": "0.9"}, "effectiveTime": "2027-01-15T07:31:00Z"},
        ]})

    def write(self, name, value):
        (self.d / name).write_text(json.dumps(value))

    def write_registry(self):
        self.write("pool.json", self.registry)

    def run_cli(self, *args, env=None, merged=False, redirect=None):
        e = {"PATH": os.environ["PATH"], "HOME": str(self.d), "FAKE_DIR": str(self.d),
             "COMPUTE_POOL_FILE": str(self.d / "pool.json"), "COMPUTE_POOL_NOW": str(NOW),
             "COMPUTE_POOL_LOCK": str(self.d / "label.lock"),
             "COMPUTE_POOL_NEBIUS_SPOT_URL": (self.d / "spot.json").as_uri()}
        e.update(env or {})
        argv = ["bash", "-c", f'"$@" {redirect}', "bash", str(CLI), *args] if redirect else [str(CLI), *args]
        return subprocess.run(argv, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merged else subprocess.PIPE,
                              text=True, env=e, timeout=60)

    def calls(self):
        log = self.d / "calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def destroy_calls(self):
        return [c for c in self.calls() if "destroy" in c or "delete" in c]


    def test_status_live_balance_and_hand_entered_credit(self):
        p = self.run_cli("status")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("prepaid balance: $5.65", p.stdout)
        self.assertIn("live: show user", p.stdout)
        self.assertIn("promo code: $25.00; as of 2027-01-10; grant email", p.stdout)
        self.assertIn("expires 2027-01-25 (9d left, USE SOON)", p.stdout)
        self.assertIn("expires 2027-01-01 (EXPIRED)", p.stdout)
        self.assertIn("missing: service principal", p.stdout)
        # wired venues print before granted ones
        self.assertLess(p.stdout.index("vast  [wired]"), p.stdout.index("azure  [granted]"))

    def test_status_offline_reads_nothing(self):
        p = self.run_cli("status", "--offline", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [])
        venues = {v["name"]: v for v in json.loads(p.stdout)["venues"]}
        self.assertEqual(venues["azure"]["credit"][0]["days_left"], 9)

    def test_missing_registry_says_where(self):
        p = self.run_cli("status", env={"COMPUTE_POOL_FILE": str(self.d / "absent.json")})
        self.assertEqual(p.returncode, 0)
        self.assertIn("absent.json is missing or empty", p.stdout)

    def test_bad_registry_is_usage_error(self):
        for venues, needle in (
            ([{"name": "x", "state": "maybe"}], "state must be one of"),
            ([{"name": "x"}, {"name": "x"}], "duplicate venue"),
            ([{"name": "x", "adapter": "vast"}], 'needs "tool"'),
            ([{"name": "x", "credit": [{"expires": "soon"}]}], "YYYY-MM-DD"),
            ([{"name": "x", "adapter": "azure", "tool": "az-helper", "regions": "eastus"}], "list of region names"),
            ([{"name": "x", "adapter": "gcp", "tool": "gcloud"}], "vast, nebius, azure"),
        ):
            self.registry = {"venues": venues}
            self.write_registry()
            p = self.run_cli("status", "--offline")
            self.assertEqual(p.returncode, 2, (venues, p.stdout))
            self.assertIn(needle, p.stderr)


    def test_ls_flags_expired_and_unlabelled_on_both_venues(self):
        p = self.run_cli("ls", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {r["id"]: r for r in json.loads(p.stdout)["resources"]}
        self.assertEqual(rows["101"]["flag"], "")
        self.assertEqual((rows["101"]["owner"], rows["101"]["expires"]), ("camp-a", NOW + 3600))
        self.assertEqual(rows["102"]["flag"], "EXPIRED")
        self.assertEqual(rows["102"]["owner"], "camp-b")
        self.assertEqual(rows["103"]["flag"], "UNLABELLED")
        self.assertEqual(rows["computeinstance-exp"]["flag"], "EXPIRED")
        self.assertEqual(rows["computedisk-orphan"]["flag"], "UNLABELLED")
        self.assertEqual(rows["aijob-live"]["flag"], "")
        self.assertEqual(rows["aijob-live"]["where"], "us-central1")
        # one Nebius sign-in for the whole listing, then nebius runs per project and kind
        helper = [c for c in self.calls() if c[0] == "nebius-helper"]
        self.assertEqual([c[1] for c in helper], ["--projects", "--exec"])
        self.assertEqual(len([c for c in self.calls() if c[0] == "nebius"]), 6)

    def test_ls_text_puts_expired_first_and_sums_known_burn(self):
        p = self.run_cli("ls")
        lines = p.stdout.splitlines()
        self.assertTrue(lines[0].startswith("EXPIRED"), lines[0])
        self.assertIn("Known burn: $1.84/h", p.stdout)

    def test_exposure_counts_running_rates_and_only_future_hours(self):
        self.write("vast_instances.json", [
            vast_row(101, f"owner=x;expires={NOW + 7200}", dph=1.5),
            vast_row(102, f"owner=x;expires={NOW - 60}", dph=0.5),
            vast_row(103, f"owner=x;expires={NOW + 3600}", status="exited", dph=200),
            vast_row(104, "plain", dph=None)])
        p = self.run_cli("ls", "--venue", "vast", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        doc = json.loads(p.stdout)
        self.assertNotIn("usage", doc)
        self.assertEqual(sum("instances" in c for c in self.calls()), 1)
        self.assertEqual(len(doc["resources"]), 4)
        x, other = doc["exposure"]
        self.assertEqual((x["usd_per_hour"], x["usd_to_expiry"], x["without_future_expiry"], x["not_running"]), (2, 3, 1, 1))
        self.assertEqual(other["unpriced"], 1)
        self.assertIn("Known burn: $2.00/h", self.run_cli("ls", "--venue", "vast").stdout)

    def test_scale_compares_matching_active_rentals_not_unrelated_work(self):
        label = f"owner=campaign;expires={NOW + 3600};.s-1234abcd"
        rows = [vast_row(i, label, dph=p) for i, p in enumerate((0.7, 0.4, 0.6, 0.4))]
        rows += [vast_row(11, "other"), vast_row(12, label, status="exited"),
                 vast_row(13, label.replace("1234abcd", "ff123456")), vast_row(14, label, gpu="H100"),
                 {**vast_row(15, label), "is_bid": True}]
        for row in rows:
            row["cpu_cores_effective"] = 8
        rows += [{**vast_row(i, label), "cpu_cores_effective": 8, "num_gpus": None} for i in (20, 21)]
        rows += [{**vast_row(17, label, dph=1), "cpu_cores_effective": 96},
                 vast_row(18, label), vast_row(19, label)]  # different or missing thread counts
        self.write("vast_instances.json", rows)
        def checks():
            p = self.run_cli("ls", "--venue", "vast", "--json")
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)["scale_checks"]
        comparison, = checks()
        self.assertEqual((comparison["workers"], comparison["baseline_workers"]), (4, 2))
        self.assertAlmostEqual(comparison["extra_usd_per_hour"], 1.3)
        self.assertAlmostEqual(comparison["break_even_speedup"], 2.1 / 0.8)
        self.assertIn("4 vs cheapest 2", self.run_cli("ls", "--venue", "vast").stdout)
        self.assertEqual(comparison["threads"], 8)
        self.write("vast_instances.json", rows + [{**vast_row(16, label, dph=None), "cpu_cores_effective": 8}])
        self.assertFalse(checks())

    def test_usage_joins_days_and_pages_without_dropping_deleted_rentals(self):
        def page(source, label, usd, total=1, token=None):
            row = {"source": source, "type": "instance", "metadata": {"label": label}, "amount": usd}
            return {"success": True, "total": total, "count": 1, "next_token": token, "results": [row]}
        label = f"owner=gone;expires={NOW - 60}"
        self.write("charges-2027-01-14-first.json", page("a", label, 1))
        self.write("charges-2027-01-15-first.json", page("a", label, 0.2, 2, "more"))
        self.write("charges-2027-01-15-more.json", page("b", None, 0.25, 2))
        p = self.run_cli("ls", "--days", "2", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        usage = json.loads(p.stdout)["usage"]
        bill = usage["venues"]["vast"]
        self.assertEqual((usage["unsupported"], bill["usd"]), (["nebius"], 1.45))
        self.assertEqual([(o["owner"], o["usd"]) for o in bill["owners"]], [("gone", 1.2), (None, 0.25)])
        for broken in (page("a", label, 1, 2), page("b", label, 1, 3), page("b", label, 1, 2, "more")):
            self.write("charges-2027-01-15-more.json", broken)
            p = self.run_cli("ls", "--days", "2", "--json")
            self.assertEqual(p.returncode, 1)
            doc = json.loads(p.stdout)
            self.assertTrue(doc["errors"] and doc["resources"])
            self.assertNotIn("vast", doc["usage"]["venues"])
        self.assertFalse(self.destroy_calls())

    def test_instance_costs_follow_the_latest_postings_not_current_inventory(self):
        label = f'owner=ended;expires={NOW - 120}'
        def post(day, amounts):
            rows = [{'source': source, 'type': 'instance', 'metadata': {'label': label}, 'amount': usd}
                    for source, usd in amounts.items()]
            self.write(f'charges-2027-01-{day}-first.json',
                       {'success': True, 'total': len(rows), 'count': len(rows), 'results': rows})

        def cost():
            p = self.run_cli('ls', '--venue', 'vast', '--days', '2', '--json')
            self.assertEqual(p.returncode, 0, p.stderr)
            bill = json.loads(p.stdout)['usage']['venues']['vast']
            self.assertIs(bill['provisional'], True)
            owner, = bill['owners']
            return owner['usd'], owner['instance_usd']

        post(14, {'instance-81': .2, 'unknown': .3})
        post(15, {'instance-81': .4, 'instance-82': .1})
        self.assertEqual(cost(), (1, {'81': .6, '82': .1}))
        post(15, {'instance-81': .6, 'instance-82': .1})
        self.assertEqual(cost(), (1.2, {'81': .8, '82': .1}))

    def test_a_gap_or_mixed_build_needs_a_whole_local_recheck(self):
        with mock.patch.object(pool.sets, 'root', return_value=self.d / 'sets'):
            instance = '81'

            def collect(build, scores):
                pool.outcomes.collect(pool.sets, instance, '2027-01-14', 'ref', build, scores)
                owner = {'instance_usd': {instance: 1}}
                pool.outcomes.join(pool.sets, [owner], '2027-01-14')
                return owner.get('outcomes', {}).get(instance)

            self.assertEqual(collect('one', {'a': 1})['work'], 1)
            self.assertEqual(collect('one', {'a': 2, 'b': 1})['work'], 3)
            self.assertIsNone(collect('one', None))
            self.assertIsNone(collect('one', {'c': 5}))
            instance = '82'
            path = pool.outcomes.filename(pool.sets, instance)
            self.assertEqual(collect('two', {'b': 2})['work'], 2)
            self.assertIsNone(collect('one', {'a': 2}))
            self.assertIsNone(collect('one', {'c': 5}))
            pool.sets.write_json(path, {'source': 'local', 'since': '2027-01-14', 'work': 7})
            self.assertEqual(collect('one', None)['work'], 7)

    def test_interrupted_collection_cannot_price_a_partial_score(self):
        with mock.patch.object(pool.sets, 'root', return_value=self.d / 'sets'):
            def save(scores):
                pool.outcomes.collect(pool.sets, '81', '2027-01-14', 'ref', 'solver', scores)

            save({'a': 1})
            with mock.patch.object(pool.sets, 'write_json', side_effect=OSError('disk full')), self.assertRaises(OSError):
                save({'b': 2})
            save({'c': 3})
            owner = {'instance_usd': {'81': 3}}
            pool.outcomes.join(pool.sets, [owner], '2027-01-14')
            self.assertNotIn('outcomes', owner)
            self.write('checked.json', {'a': 1, 'b': 2, 'c': 3})
            args = mock.Mock(instance='81', since='2027-01-14', target='ref', build='solver', scores=self.d / 'checked.json')
            pool.outcomes.record(pool.sets, args, '2027-01-15')
            pool.outcomes.join(pool.sets, [owner], '2027-01-14')
            self.assertEqual(owner['outcomes']['81']['usd_per_work'], .5)

    def test_pending_pull_does_not_lock_out_keeper_or_supersede_a_local_repair(self):
        with mock.patch.object(pool.sets, 'root', return_value=self.d / 'sets'):
            args = (pool.sets, '81', '2027-01-14', 'ref', 'solver')
            path = pool.outcomes.filename(pool.sets, '81').with_suffix('.lock')
            with pool.outcomes.collecting(*args, 'pull') as first:
                with pool.sets.held(path, wait=False) as lock:
                    self.assertTrue(lock)
                with pool.outcomes.collecting(*args, 'pull') as second:
                    self.assertFalse(first({'case': 1}))
                    self.assertFalse(first({'case': 3}))
                    self.assertEqual(path.stat().st_size, 1)
                    self.assertTrue(second({'case': 2}))
            self.assertEqual(path.stat().st_size, 0)
            with pool.outcomes.collecting(*args, 'pull') as stale:
                self.assertFalse(pool.outcomes.collect(*args, {'case': 8}))
                self.write('local.json', {'case': 4})
                repair = SimpleNamespace(instance='81', target='ref', build='solver', since='2027-01-14', scores=self.d / 'local.json')
                pool.outcomes.record(pool.sets, repair, '2027-01-15')
                self.assertFalse(stale({'case': 9}))
            owner = {'instance_usd': {'81': 1}}
            pool.outcomes.join(pool.sets, [owner], '2027-01-14')
            self.assertEqual(owner['outcomes']['81']['usd_per_work'], .25)

    def test_pull_rates_follow_transfer_state_and_complete_local_repair(self):
        self.write('charges-2027-01-15-first.json', {'success': True, 'total': 1, 'count': 1, 'results': [
            {'source': 'instance-81', 'type': 'instance', 'amount': 1, 'metadata': {'label': f'owner=ended;expires={NOW - 1}'}}]})
        ssh = self.d / 'vast-ssh'
        ssh.write_text('#!/bin/sh\nset -eu\ncd "$FAKE_DIR"; shift; exec "$@"\n')
        ssh.chmod(0o755)
        folder = self.d / 'results'
        folder.mkdir()
        (folder / 'data').write_text('ok')
        checker = self.d / 'verify'
        checker.write_text('#!/bin/sh\nset -eu\ntest -f "$1/data"\nprintf \'{"a":2}\\n\'\n')
        checker.chmod(0o755)
        opts = ('--into', str(self.d / 'raw'))
        check = ('--since', '2027-01-15', '--starts', str(checker), '--solver', str(checker), '--check', str(checker))

        def rate():
            p = self.run_cli('ls', '--venue', 'vast', '--days', '1', '--json')
            self.assertEqual(p.returncode, 0, p.stderr)
            owner, = json.loads(p.stdout)['usage']['venues']['vast']['owners']
            return owner.get('outcomes', {}).get('81', {}).get('usd_per_work')

        self.assertEqual(self.run_cli('pull', '81:results', *opts, *check).returncode, 0)
        self.assertEqual(rate(), .5)
        self.assertEqual(self.run_cli('pull', '81:missing', *opts).returncode, 2)
        self.assertEqual(rate(), .5)
        # Abrupt CLI termination cannot run a Python exception handler.
        ssh.write_text('#!/bin/sh\nset -eu\ntouch "$FAKE_DIR/started"\nexec sleep 15\n')
        env = {'HOME': str(self.d), 'PATH': os.environ['PATH'], 'FAKE_DIR': str(self.d),
               'COMPUTE_POOL_FILE': str(self.d / 'pool.json'), 'COMPUTE_POOL_NOW': str(NOW)}
        with subprocess.Popen([CLI, 'pull', '81:results', *opts, *check], env=env, start_new_session=True) as child:
            try:
                deadline = time.monotonic() + 10
                while not (self.d / 'started').exists():
                    self.assertIsNone(child.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.02)
                self.assertIsNone(rate())
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
        self.assertIsNone(rate())
        self.write('repair.json', {'a': 4})
        repaired = self.run_cli('outcome', '81', '--target', 'ref', '--build', 'v1', '--since', '2027-01-15', str(self.d / 'repair.json'))
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertEqual(rate(), .25)

    def test_pull_uses_only_same_instance_relay_and_rejects_changed_references(self):
        self.write('recheck_81.json', {'id': 81, 'ssh_host': 'relay', 'ssh_port': 42, 'image_runtype': 'jupyter'})
        ssh = self.d / 'vast-ssh'
        ssh.write_text('#!/bin/sh\nset -eu\ntest "${VAST_SSH_URL:-}" = ssh://root@relay:43 || exit 255\n'
                       'cd "$FAKE_DIR"; shift; exec "$@"\n')
        ssh.chmod(0o755)
        (self.d / 'batch').mkdir()
        (self.d / 'batch/score').write_text('1')
        (self.d / 'kit').mkdir()
        solver = self.d / 'kit/run'
        solver.write_text('program')
        checker = self.d / 'verify'
        checker.write_text('#!/bin/sh\nset -eu\ntest -f "$1/score"\nprintf \'{"a":1}\\n\'\n')
        checker.chmod(0o755)
        args = ('pull', '81:batch', '--into', str(self.d / 'raw'), '--json', '--since', '2027-01-15',
                '--solver', str(solver.parent), '--starts', str(solver.parent), '--check', str(checker))

        def receipt():
            p = self.run_cli(*args, env={'VAST_SSH_URL': 'stale'})
            self.assertEqual(p.returncode, 0, p.stderr)
            summary = json.loads(p.stdout)
            return summary['recorded'], json.loads((Path(summary['folder']) / 'origin.json').read_text())

        saved, first = receipt()
        self.assertTrue(saved)
        solver.chmod(0o755)
        saved, changed = receipt()
        self.assertFalse(saved)
        self.assertNotEqual(first['build'], changed['build'])
        (solver.parent / 'empty').mkdir()
        self.assertNotEqual(changed['target'], receipt()[1]['target'])
        for path in ('$1/score', '$2/run'):
            checker.write_text(f'#!/bin/sh\nset -eu\nprintf x >> "{path}"\nprintf \'{{"a":1}}\\n\'\n')
            self.assertIn('check failed', self.run_cli(*args).stderr)
        self.write('recheck_81.json', {'id': 82, 'ssh_host': 'relay', 'ssh_port': 43})
        self.assertIn('incomplete transfer', self.run_cli(*args).stderr)

    def test_pull_enforces_aggregate_limits_before_creating_entries(self):
        for key, limit, extra in [('MAX_BYTES', 2, b'["b",2]\n22'), ('MAX_ENTRIES', 1, b'["d",null]\n'),
                                  ('MAX_METADATA', 9, b'["f",0]\n')]:
            stage = self.d / key
            stage.mkdir()
            with mock.patch.object(pool.pull, key, limit), self.assertRaisesRegex(ValueError, 'limit'):
                pool.pull.unpack(io.BytesIO(b'["a",1]\n1' + extra + b'end\n'), stage)
            self.assertEqual(list(stage.iterdir()), [stage / 'a'])
        with self.assertRaisesRegex(ValueError, 'path'):
            pool.pull.unpack(io.BytesIO(b'["../wrong",1]\nqend\n'), stage)
        with mock.patch.object(pool.pull.os, 'statvfs', return_value=SimpleNamespace(f_bavail=0, f_frsize=1)), self.assertRaises(ValueError):
            pool.pull.unpack(io.BytesIO(b'["b",1]\n1end\n'), stage)
        self.assertFalse((stage / 'b').exists())

    def test_pull_publish_failure_leaves_no_receipt(self):
        args = SimpleNamespace(source='81:results', into=self.d, solver=None, starts=None, since=None, check=None)
        with (mock.patch.object(pool.pull, 'transfer'), mock.patch.object(Path, 'rename', side_effect=OSError),
              self.assertRaises(OSError)):
            pool.pull.receive(args, None, pool.sets, pool.outcomes, '2027-01-15', None)
        self.assertEqual(list(self.d.glob('81-*/origin.json')), [])

    def test_outcome_prices_distinct_results_against_the_revised_whole_rental(self):
        for day, amount in ((14, .2), (15, .4)):
            self.write(f'charges-2027-01-{day}-first.json', {
                'success': True, 'total': 1, 'count': 1, 'results': [
                    {'source': 'instance-81', 'type': 'instance', 'amount': amount,
                     'metadata': {'label': f'owner=ended;expires={NOW - 120}'}}]})
        data = self.d / 'checked.json'
        args = ('outcome', '81', '--since', '2027-01-14', '--target', 'ref1', '--build', 'rev1', str(data))

        def outcome(days):
            p = self.run_cli('ls', '--venue', 'vast', '--days', str(days), '--json')
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)['usage']['venues']['vast']['owners'][0]['outcomes']['81']

        self.write(data.name, {'a': 2, 'b': 0})
        for _ in range(2):
            p = self.run_cli(*args)
            self.assertEqual(p.returncode, 0, p.stderr)
        for bad in ({'a': True}, {'a': -1}, {'a': float('nan')}, {'a': 1e308, 'b': 1e308}, {}):
            self.write(data.name, bad)
            self.assertEqual(self.run_cli(*args).returncode, 2)
        self.assertIsNone(outcome(1)['usd_per_work'])  # truncated bill
        full = outcome(2)
        self.assertEqual((full['cases'], full['work'], full['usd_per_work']), (2, 2, .3))
        self.assertEqual((full['target'], full['build'], full['source']), ('ref1', 'rev1', 'local'))
        day = self.d / 'charges-2027-01-15-first.json'
        row = json.loads(day.read_text())
        row['results'][0]['amount'] = .6
        self.write(day.name, row)
        self.assertEqual(outcome(2)['usd_per_work'], .4)
        self.write(data.name, {'a': 0, 'b': 0})  # corrected local snapshot, not another trial
        self.assertEqual(self.run_cli(*args).returncode, 0)
        self.assertIsNone(outcome(2)['usd_per_work'])
        self.assertIn('no gain', self.run_cli('ls', '--venue', 'vast', '--days', '2').stdout)
        self.assertFalse(self.destroy_calls())

    def test_one_venue_failing_still_prints_the_other(self):
        p = self.run_cli("ls", "--json", env={"FAKE_VAST_FAIL": "instances"})
        self.assertEqual(p.returncode, 1)
        out = json.loads(p.stdout)
        self.assertTrue(any("bad key" in e for e in out["errors"]), out["errors"])
        self.assertIn("computeinstance-exp", {r["id"] for r in out["resources"]})


    def test_sweep_dry_run_destroys_nothing(self):
        p = self.run_cli("sweep")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.destroy_calls(), [])
        self.assertIn("would destroy: vast instance 102", p.stdout)
        self.assertIn("left alone, no owner/expiry label: vast instance 103", p.stdout)
        self.assertIn("Dry run.", p.stdout)

    def test_sweep_apply_destroys_only_expired_labelled_instances_before_disks(self):
        p = self.run_cli("sweep", "--apply", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        destroys = self.destroy_calls()
        self.assertEqual(destroys, [
            ["nebius-helper", "compute", "instance", "delete", "--id", "computeinstance-exp"],
            ["vastai", "destroy", "instance", "102", "-y"],
            ["nebius-helper", "compute", "disk", "delete", "--id", "computedisk-exp"],
        ])
        flat = json.dumps(destroys)
        for untouchable in ("101", "103", "computedisk-orphan", "aijob-live"):
            self.assertNotIn(untouchable, flat)
        report = json.loads(p.stdout)
        self.assertEqual({r["id"] for r in report["destroyed"]},
                         {"102", "computeinstance-exp", "computedisk-exp"})
        # each delete comes straight after a fresh read of that same resource
        calls = self.calls()
        for destroy in destroys:
            before = calls[calls.index(destroy) - 1]
            self.assertIn("get" if destroy[0] == "nebius-helper" else "show", before)
            self.assertIn(destroy[-1] if destroy[0] == "nebius-helper" else destroy[3], before)

    def test_sweep_apply_keeps_what_was_relabelled_or_gone_since_the_listing(self):
        # vast 102: expiry renewed after the listing (the review's reproduction);
        # the Nebius instance: new owner, still past; the expired disk: deleted by hand meanwhile
        self.write("recheck_102.json", vast_row(102, f"owner=camp-b;expires={NOW + 7200}"))
        self.write("recheck_computeinstance-exp.json", nebius_item(
            "computeinstance-exp", {"pool-owner": "camp-d", "pool-expires": str(NOW - 60)}))
        self.write("recheck_computedisk-exp.json", None)
        p = self.run_cli("sweep", "--apply", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.destroy_calls(), [])
        report = json.loads(p.stdout)
        kept = {r["id"]: r["result"] for r in report["skipped"]}
        self.assertEqual(set(kept), {"102", "computeinstance-exp", "computedisk-exp"})
        self.assertIn("relabelled", kept["102"])
        self.assertIn("owner camp-d", kept["computeinstance-exp"])
        self.assertEqual(kept["computedisk-exp"], "gone before the delete")

    def test_sweep_outlasts_a_short_vast_rate_limit_on_both_reads(self):
        p = self.run_cli("sweep", "--apply", "--venue", "vast",
                         env={"FAKE_429_INSTANCES": "3", "FAKE_429_INSTANCE": "3"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [
            ["vastai", "--retry", "8", "show", "instances", "--raw"],
            ["vastai", "--retry", "8", "show", "instance", "102", "--raw"],
            ["vastai", "destroy", "instance", "102", "-y"],
        ])

    def test_sweep_keeps_asking_through_a_burst_that_outlasts_the_vendors_tries(self):
        p = self.run_cli("sweep", "--apply", "--venue", "vast", env={
            "FAKE_BURST_INSTANCES": "3", "FAKE_BURST_INSTANCE": "2", "COMPUTE_POOL_VAST_LIST_WAIT": "20", "COMPUTE_POOL_LOCK_WAIT": "20"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([c[3:5] for c in self.calls()[:-1]], [["show", "instances"]] * 4 + [["show", "instance"]] * 3)
        self.assertEqual(self.destroy_calls(), [["vastai", "destroy", "instance", "102", "-y"]])
        self.assertIn("vast is limiting requests: asking again for up to 20 s", p.stderr)
        self.assertNotIn("READ FAILED", p.stderr)

    def test_only_a_rate_limit_and_only_the_sweep_ask_again(self):
        for argv, env in ((("sweep", "--apply"), {"FAKE_VAST_FAIL": "instances"}), (("ls",), {"FAKE_BURST_INSTANCES": "1"})):
            with self.subTest(argv=argv):
                (self.d / "calls.log").unlink(missing_ok=True)
                p = self.run_cli(*argv, "--venue", "vast", env={"COMPUTE_POOL_VAST_LIST_WAIT": "20", **env})
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertEqual(sum("instances" in c for c in self.calls()), 1)

    def test_sweep_reports_persistent_vast_rate_limits_and_destroys_nothing(self):
        # two expired rentals: their re-checks share one wait, half of what `label` waits for the lock, not the list's
        self.write("vast_instances.json", [*self.vast_instances, vast_row(104, f"owner=camp-b;expires={NOW - 600}")])
        for noun, error, failed, lock in (("INSTANCES", "READ FAILED  vast", 1, "60"), ("INSTANCE", "re-check failed, not destroyed", 2, "8")):
            with self.subTest(noun=noun):
                (self.d / "calls.log").unlink(missing_ok=True)
                p = self.run_cli("sweep", "--apply", "--venue", "vast", env={
                    "FAKE_429_" + noun: "8", "COMPUTE_POOL_VAST_LIST_WAIT": "5" if failed == 1 else "30", "COMPUTE_POOL_LOCK_WAIT": lock})
                self.assertEqual(p.returncode, 1, p.stderr)
                self.assertEqual(p.stderr.count(error), failed)
                self.assertEqual(p.stderr.count(f"asking again for up to {5 if failed == 1 else 4} s"), 1)
                self.assertRegex(p.stderr, r"429.*\(asked for \d+ s\)")
                self.assertGreater(sum(noun.lower() in c for c in self.calls()), failed)
                self.assertNotIn("No labelled resource is past its expiry.", p.stdout)
                self.assertEqual(self.destroy_calls(), [])

    def test_a_label_gets_its_turn_between_the_rentals_a_sweep_ends(self):
        self.write("vast_instances.json", [vast_row(103, "job-129"), *(vast_row(n, f"owner=camp-b;expires={NOW - 600}") for n in range(110, 118))])
        slow = {"FAKE_SLOW_INSTANCE": "1"}
        with concurrent.futures.ThreadPoolExecutor() as workers:
            sweep = workers.submit(self.run_cli, "sweep", "--apply", "--venue", "vast", env=slow)
            end = time.monotonic() + 30
            while not any("instance" in c for c in self.calls()) and time.monotonic() < end:
                time.sleep(0.05)
            p = self.run_cli("label", "vast", "103", "--owner", "job-129", "--ttl", "2h", env={**slow, "COMPUTE_POOL_LOCK_WAIT": "5"})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(sweep.result().returncode, 0)
        self.assertEqual(len(self.destroy_calls()), 8)

    def test_sweep_apply_does_not_destroy_when_the_recheck_fails(self):
        p = self.run_cli("sweep", "--apply", "--venue", "vast", "--json", env={"FAKE_VAST_FAIL": "instance"})
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.destroy_calls(), [])
        report = json.loads(p.stdout)
        self.assertEqual([r["id"] for r in report["failed"]], ["102"])
        self.assertIn("re-check failed", report["failed"][0]["result"])

    def test_sweep_grace_destroys_only_what_expired_before_it(self):
        # vast 102 expired 10 minutes ago, exactly at the edge of a 10m grace, so it goes;
        # the Nebius instance and disk expired a minute ago and stay
        p = self.run_cli("sweep", "--apply", "--grace", "10m", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.destroy_calls(), [["vastai", "destroy", "instance", "102", "-y"]])
        report = json.loads(p.stdout)
        self.assertEqual(report["grace_seconds"], 600)
        self.assertEqual({r["id"] for r in report["in_grace"]}, {"computeinstance-exp", "computedisk-exp"})
        self.assertEqual([r["id"] for r in report["destroyed"]], ["102"])

    def test_sweep_grace_dry_run_names_what_it_leaves_for_now(self):
        p = self.run_cli("sweep", "--grace", "30m")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.destroy_calls(), [])
        self.assertNotIn("would destroy", p.stdout)
        self.assertNotIn("No labelled resource is past its expiry.", p.stdout)
        self.assertIn("inside the 30m grace, left for now: vast instance 102", p.stdout)
        self.assertIn("inside the 30m grace, left for now: nebius instance computeinstance-exp", p.stdout)

    def test_sweep_grace_zero_matches_no_grace(self):
        p = self.run_cli("sweep", "--apply", "--grace", "0", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual({r["id"] for r in json.loads(p.stdout)["destroyed"]},
                         {"102", "computeinstance-exp", "computedisk-exp"})

    def test_sweep_rejects_a_bad_grace_before_reading_any_venue(self):
        for bad in ("30", "-5m", "soon", ""):
            p = self.run_cli("sweep", "--apply", "--grace", bad)
            self.assertEqual(p.returncode, 2, (bad, p.stdout, p.stderr))
            self.assertIn("--grace", p.stderr)
        self.assertEqual(self.calls(), [])

    def test_label_waits_for_a_sweep_holding_the_lock(self):
        import fcntl
        with open(self.d / "label.lock", "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            p = self.run_cli("label", "vast", "103", "--owner", "job-129", "--ttl", "2h",
                             env={"COMPUTE_POOL_LOCK_WAIT": "0.5"})
        self.assertEqual(p.returncode, 2)
        self.assertIn("still holds", p.stderr)
        self.assertEqual([c for c in self.calls() if "label" in c], [])


    def test_stamp_labels_parse_back(self):
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h30m", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual(out["expires"], NOW + 5400)
        label = out["vast"].split("'")[1]
        self.assertEqual(pool.parse_vast_label(label), ("camp-a", NOW + 5400))
        self.assertIn(f"pool-owner=camp-a,pool-expires={NOW + 5400}", out["nebius"])

    def test_stamp_rejects_bad_owner_and_ttl(self):
        for args in (("--owner", "CAMP A", "--ttl", "3h"), ("--owner", "trailing-", "--ttl", "3h"),
                     ("--owner", "ok", "--ttl", "3 hours"),
                     ("--owner", "ok", "--ttl", "0h")):
            p = self.run_cli("stamp", *args)
            self.assertEqual(p.returncode, 2, args)

    def test_label_writes_through_each_venue_tool(self):
        p = self.run_cli("label", "vast", "103", "--owner", "job-129", "--ttl", "2h")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = self.run_cli("label", "nebius", "computedisk-orphan", "--owner", "camp-a", "--ttl", "1d", "--kind", "disk")
        self.assertEqual(p.returncode, 0, p.stderr)
        calls = self.calls()
        # vast: read the label on the machine first (for its session token), then write
        self.assertEqual(calls[0], ["vastai", "--retry", "8", "show", "instance", "103", "--raw"])
        self.assertEqual(calls[1], ["vastai", "label", "instance", "103", f"owner=job-129;expires={NOW + 7200}"])
        self.assertEqual(calls[2], ["nebius-helper", "compute", "disk", "update", "--id", "computedisk-orphan",
                                    "--labels-add", f"pool-owner=camp-a,pool-expires={NOW + DAY}"])

    def label_calls(self):
        return [c for c in self.calls() if c[:2] == ["vastai", "label"]]

    def test_label_keeps_the_renting_session_token(self):
        # rented by session 0a1b2c3d with a free-text label; another session adopts and renews it
        self.write("recheck_103.json", vast_row(103, "job-7.s-0a1b2c3d"))
        other = {"CLAUDE_CODE_SESSION_ID": "ffffeeee-0000-4000-8000-000000000000"}
        p = self.run_cli("label", "vast", "103", "--owner", "camp-a", "--ttl", "2h", env=other)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("session 0a1b2c3d kept", p.stdout)
        first = f"owner=camp-a;expires={NOW + 7200};.s-0a1b2c3d"
        self.write("recheck_103.json", vast_row(103, first))
        p = self.run_cli("label", "vast", "103", "--owner", "camp-a", "--ttl", "3h", env=other)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([c[-1] for c in self.label_calls()],
                         [first, f"owner=camp-a;expires={NOW + 3 * 3600};.s-0a1b2c3d"])
        self.assertEqual(pool.parse_vast_label(self.label_calls()[-1][-1]), ("camp-a", NOW + 3 * 3600))

    def test_label_never_adds_its_own_session_token(self):
        p = self.run_cli("label", "vast", "103", "--owner", "camp-a", "--ttl", "2h",
                         env={"CLAUDE_CODE_SESSION_ID": "ffffeeee-0000-4000-8000-000000000000"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.label_calls()[0][-1], f"owner=camp-a;expires={NOW + 7200}")

    def test_a_label_past_the_end_of_the_hosts_listing_is_not_believed(self):
        # 2026-12-27: vast stopped a full-price machine that four others copied from, seven hours before its label
        plain, in_set = f"owner=camp-a;expires={NOW + 7200}", f"owner=camp-a;set=grid.0a1b;expires={NOW + 7200}"
        off = {"actual_status": "exited", "intended_status": "stopped"}
        for left, label, more, said in (
                (3600, plain, {}, "STOPS in 1h00m, when its host's listing ends: copy its results off before then"),
                (3600, plain, off, "its host's listing ends in 1h00m: start it before then for anything you still need from it"),
                (-600, plain, off, "its host's listing ended 10m ago, so it may not start again"),
                (5 * 3600, in_set, {}, "STOPS in 5h00m, when its host's listing ends: copy off what you put on it yourself before then; its set moves only listed work"),
                (5 * 3600, in_set, off, "its host's listing ends in 5h00m: start it with `compute-pool up NAME`, and a higher `--count` if the set is already full, before then for anything you still need from it"),
                (7200, plain, {}, None), (30 * 3600, in_set, {}, None), (None, plain, {}, None)):
            with self.subTest(left=left, label=label, more=more):
                row = {**vast_row(103, label), "end_date": None if left is None else NOW + left + 0.5, **more}
                self.write("vast_instances.json", [row])
                text = self.run_cli("ls", "--venue", "vast").stdout
                p = self.run_cli("label", "vast", "103", "--owner", "camp-a", "--ttl", "2h")
                self.assertEqual(p.returncode, 0, p.stderr)
                if said:
                    self.assertIn(f"expires in 2h00m  {said}", text)
                    self.assertIn(f"vast 103 {said}. The new label does not change that.", p.stderr)
                else:
                    self.assertNotIn("listing", text + p.stderr)

    def test_label_writes_nothing_when_the_read_fails_or_the_machine_is_gone(self):
        p = self.run_cli("label", "vast", "103", "--owner", "camp-a", "--ttl", "2h", env={"FAKE_VAST_FAIL": "instance"})
        self.assertEqual(p.returncode, 1)
        self.assertIn("nothing was written", p.stderr)
        p = self.run_cli("label", "vast", "999", "--owner", "camp-a", "--ttl", "2h")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no instance 999", p.stderr)
        self.assertEqual(self.label_calls(), [])

    def test_stamp_appends_the_session_token(self):
        cases = (({"CLAUDE_CODE_SESSION_ID": "0a1b2c3d-1111-4000-8000-000000000000"}, "0a1b2c3d"),
                 ({"CODEX_COMPANION_SESSION_ID": "9f8e7d6c-2222-4000-8000-000000000000"}, "9f8e7d6c"),
                 ({"CLAUDE_CODE_SESSION_ID": "0A1B2C3D-upper", "CODEX_COMPANION_SESSION_ID": "9f8e7d6c-x"}, "9f8e7d6c"),
                 ({"CLAUDE_CODE_SESSION_ID": "0a1b2c3"}, None),
                 ({}, None))
        for env, token in cases:
            p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h", "--json", env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            out = json.loads(p.stdout)
            self.assertEqual(out["session"], token, env)
            label = out["vast"].split("'")[1]
            self.assertEqual(pool.parse_vast_label(label), ("camp-a", NOW + 3600))
            self.assertEqual(pool.parse_vast_session(label), token)
            if token:
                self.assertTrue(label.endswith(f";.s-{token}"))
                self.assertIn(f"pool-session={token}", out["nebius"])
                self.assertIn(f"pool-session={token}", out["nebius_boot_disk"])
            else:
                self.assertNotIn(".s-", label)
                self.assertNotIn("pool-session", out["nebius"])

    def test_ls_shows_session_and_idle_now(self):
        self.write("vast_instances.json", [
            {**vast_row(201, f"owner=camp-a;expires={NOW + 3600};.s-0a1b2c3d", dph=0.40),
             "gpu_util": 0.0, "cpu_util": 0.24, "cpu_cores_effective": 3.0},
            {**vast_row(202, f"owner=camp-a;expires={NOW + 3600}", dph=0.60),
             "gpu_util": 0.0, "cpu_util": 33.56333333333333, "cpu_cores_effective": 3.0},
            {**vast_row(203, f"owner=camp-a;expires={NOW + 3600}", status="loading"),
             "gpu_util": None, "cpu_util": 0.0, "cpu_cores_effective": 3.0},
        ])
        self.write("nebius_instance_project-a.json", {"items": [nebius_item(
            "computeinstance-s", {"pool-owner": "camp-a", "pool-expires": str(NOW + 60), "pool-session": "0a1b2c3d"})]})
        p = self.run_cli("ls", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {r["id"]: r for r in json.loads(p.stdout)["resources"]}
        self.assertEqual([rows[i]["idle_now"] for i in ("201", "202", "203")], [True, False, None])
        self.assertEqual(rows["201"]["session"], "0a1b2c3d")
        self.assertIsNone(rows["202"]["session"])
        self.assertEqual(rows["computeinstance-s"]["session"], "0a1b2c3d")
        self.assertIsNone(rows["computeinstance-s"]["idle_now"])
        p = self.run_cli("ls", "--venue", "vast")
        self.assertIn("running  IDLE NOW", p.stdout)
        self.assertIn("owner camp-a, session 0a1b2c3d", p.stdout)
        self.assertIn("Idle now: 1 running vast rental(s) billing $0.40/h", p.stdout)
        self.assertIn("look again in a minute before you end one", p.stdout)

    def test_label_refuses_a_venue_that_is_not_wired(self):
        p = self.run_cli("label", "azure", "vm-1", "--owner", "x", "--ttl", "1h")
        self.assertEqual(p.returncode, 2)
        self.assertIn("not a wired venue", p.stderr)


    def test_prices_sorted_with_floor_basis_and_idle_credit(self):
        p = self.run_cli("prices", "--gpu", "H100", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        query = (self.d / "last_query.txt").read_text()
        self.assertIn("gpu_name in [H100_SXM,H100_PCIE,H100_NVL]", query)
        self.assertIn("verified=true", query)
        by_tier = {}
        for r in out["rows"]:
            by_tier.setdefault((r["venue"], r["tier"]), []).append(r["usd_per_gpu_hour"])
        self.assertEqual(by_tier[("vast", "on-demand")], [1.735, 2.4])
        self.assertEqual(by_tier[("vast", "interruptible")], [0.653, 0.8])  # by min_bid, not dph_total
        self.assertEqual(by_tier[("nebius", "preemptible")], [1.275])  # h200 row not matched
        self.assertEqual([i["venue"] for i in out["credit_not_wired"]], ["azure"])  # oldcloud's expired
        self.assertEqual(out["credit_on_file"]["nebius"], ["$25.00 promo code (as of 2027-01-10)"])
        self.assertEqual(out["vast_interruptible_pct_under_on_demand"], 62)  # 1 - 0.653 / 1.735
        text = self.run_cli("prices", "--gpu", "H100").stdout
        self.assertIn("vast interruptible floor is 62% under on-demand. Bid when the job saves", text)
        lines = text.splitlines()
        held = lines.index("Spend credit before cash: nebius holds $25.00 promo code (as of 2027-01-10)")
        self.assertEqual([(i, line.split()[2]) for i, line in enumerate(lines) if "/h  " in line][:2], [(held + 1, "nebius"), (held + 4, "vast")],
                         "what is paid for comes first, though vast's cheapest costs half as much an hour")
        self.assertTrue(lines[held + 1].endswith("CREDIT ON FILE, 20 h of it"), lines[held + 1])
        self.assertIn("nebius-helper (skill data-source-clis)", lines[held + 2])
        self.assertEqual(text.count("$25.00 promo code"), 1)
        self.assertEqual([(r["venue"], r["credit_hours"]) for r in out["rows"]][:2], [("nebius", 19.6), ("vast", None)])

    def test_prices_name_the_cards_that_do_the_same_work_for_less(self):
        def offer(i, name, usd, gb, memory, score, **more):
            return {"id": i, "machine_id": i, "gpu_name": name, "num_gpus": 1, "dph_total": usd, "min_bid": usd, "reliability2": .99, "geolocation": "US",
                    "gpu_ram": gb * 1024, "gpu_mem_bw": memory, "dlperf": score, **more}
        asked = offer(1, "RTX PRO 6000 WS", 1.39, 96, 1402, 280)
        self.write("vast_od.json", [asked])
        self.write("vast_any.json", [asked, offer(2, "A100 SXM4", .93, 80, 1661, 129), offer(3, "A100 PCIE", .87, 80, 1595, 116), offer(4, "RTX 5090", .40, 32, 1452, 168),
                                     offer(5, "L40S", .80, 45, 626, 94), offer(6, "RTX 4090", .33, 48, 898, 95), offer(7, "CMP 170HX", .37, 64, 1517, 85),
                                     offer(8, "RTX PRO 5000", .1, 48, None, None)])
        out = self.run_cli("prices", "--gpu", "RTX_PRO_6000", "--venue", "vast")
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = [x for x in out.stdout.splitlines() if "less for the work" in x]
        self.assertEqual([re.search(r"on-demand +(.*?) \(", x).group(1) for x in lines], ["A100 PCIE", "RTX 4090"],
                         "no mining card, none under two fifths of the memory, none without figures, none that another beats")
        self.assertIn("RTX PRO 6000 WS (96 GB) at $1.390, give or take a quarter", out.stdout)
        self.assertIn("--gpu-mem 47`", out.stdout)
        better = json.loads(self.run_cli("prices", "--gpu", "RTX_PRO_6000", "--venue", "vast", "--json").stdout)["less_for_the_work"]
        self.assertEqual([(b["gpu"], b["offer"]) for b in better], [("A100 PCIE", "3"), ("RTX 4090", "6")])
        self.assertTrue(20 < better[0]["less_pct"] < 30, "as the cards were measured, not as their memory promises")
        self.write("vast_any.json", {"error": "busy"})
        out = self.run_cli("prices", "--gpu", "RTX_PRO_6000", "--venue", "vast")
        self.assertEqual((out.returncode, "less for the work" in out.stdout), (0, False), "advice that cannot be had is no failure")

    def test_prices_put_a_credit_too_small_for_an_hour_after_the_cash(self):
        self.registry["venues"][1]["credit"][0]["usd"] = 1
        self.write_registry()
        p = self.run_cli("prices", "--gpu", "H100", "--json")
        self.assertEqual([(r["venue"], r["credit_hours"]) for r in json.loads(p.stdout)["rows"]][:3],
                         [("vast", None), ("vast", None), ("nebius", 0.8)], p.stderr)
        self.assertIn("CREDIT ON FILE, under an hour of it", self.run_cli("prices", "--gpu", "H100").stdout)

    def test_prices_name_the_cards_vast_lists_when_it_has_none_of_that_name(self):
        for i in range(6):
            for tier in ("od", "bid"):
                self.write(f"vast_{tier}_{i}.json", [])
        self.write("vast_od.json", [{"gpu_name": n} for n in ("RTX PRO 5000", "RTX PRO 6000 S", "H200", "RTX PRO 5000")])
        p = self.run_cli("prices", "--gpu", "RTX PRO 50")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("vast has no RTX PRO 50 to rent now. Cards it lists with a name like that: RTX PRO 5000, RTX PRO 6000 S (put", p.stdout)

    def test_a_reader_that_stops_early_is_no_error(self):
        for args in (["status", "--offline"], ["--help"]):
            r, w = os.pipe()
            os.close(r)
            p = subprocess.run([str(CLI), *args], check=False, stdout=w, stderr=subprocess.PIPE, text=True, timeout=30,
                               env={"PATH": os.environ["PATH"], "HOME": str(self.d), "COMPUTE_POOL_FILE": str(self.d / "pool.json")})
            os.close(w)
            self.assertEqual((p.returncode, p.stderr), (0, ""), args)

    def test_a_wrong_command_is_answered_with_the_right_one(self):
        for typed, meant in ((["logs", "fit-1", "--json"], "job-logs fit-1 --json"), (["prcies", "--gpu", "H100"], "prices --gpu H100"),
                             (["prices", "H100"], "prices --gpu H100"), (["prices", "64"], "prices --cores 64"),
                             (["prices", "--gpu", "H100", "--jsno"], "prices --gpu H100 --json"),
                             (["--json", "prices", "--gpu", "H100"], "prices --json --gpu H100"), (["--venue", "azure", "jobs"], "jobs --venue azure"),
                             (["run", "--venue", "azure", "--gpus", "A100", "--", "x", "--gpus", "3"], "run --venue azure --gpu A100 -- x --gpus 3")):
            p = self.run_cli(*typed)
            self.assertEqual((p.returncode, p.stdout), (2, ""), typed)
            self.assertIn(f"did you mean: compute-pool {meant}\n", p.stderr)
        for typed in (["sweep", "--no-apply"], ["sweep", "--aply"], ["run", "--key", "k", "--no-detach", "--", "x"], ["stop", "vast", "123"]):
            p = self.run_cli(*typed)
            self.assertEqual((p.returncode, "did you mean" in p.stderr), (2, False), (typed, p.stderr))
        self.assertIn("a machine you rented with its venue's own tool", p.stderr)
        for typed, says in ((["frob"], "It has: status, ls, prices"), ([], "needs one of: status, ls, prices"),
                            (["job-status"], "needs the job's name (its --key); `compute-pool jobs` lists them\n  for example: compute-pool job-status train-1"),
                            (["run", "--zebra", "--", "x"], "does not take --zebra\n  for example: compute-pool run --venue azure --key"),
                            (["run", "--timeout", "2hours", "--", "x"], "'2hours' is not a time: use 45m, 2h, 1h30m, 2d, or seconds")):
            p = self.run_cli(*typed)
            self.assertEqual(p.returncode, 2, typed)
            self.assertIn(says, p.stderr)
            self.assertNotIn("usage:", p.stderr)

    def test_every_example_and_every_verb_meant_is_one_the_parser_takes(self):
        verbs = pool.build_parser()._subparsers._group_actions[0].choices
        self.assertLessEqual(set(pool.MEANT.values()) | set(pool.EXAMPLES), set(verbs))
        for line in (e for lines in pool.EXAMPLES.values() for e in lines):
            pool.build_parser().parse_args(shlex.split(line)[1:])
        for name in ("run", "job-status", "job-logs", "job-result", "job-cancel"):
            bare = [a.dest for a in verbs[name]._actions if not a.help]
            self.assertEqual(bare, [], f"{name} --help says nothing about these")

    def test_prices_recommend_only_credit_that_can_pay_for_a_gpu(self):
        nebius = self.registry["venues"][1]
        for dead in ({"usd": 25, "expires": "2027-01-01"}, {"usd": 0},
                     {"usd": 25, "what": "hosted model API code", "gpu": False},
                     {"amount": "100 hours", "expires": "2027-01-01"}):
            nebius["credit"] = [{"what": "promo code", **dead}]
            self.write_registry()
            text = self.run_cli("prices", "--gpu", "H100").stdout
            self.assertNotIn("CREDIT ON FILE", text, dead)
            self.assertNotIn("Spend credit", text, dead)
            self.assertNotIn("credit on file at nebius", text, dead)
        nebius["credit"] = [{"what": "promo code", "usd": 25, "expires": "2027-01-15"},  # today still counts
                            {"what": "hosted model API code", "usd": 25, "gpu": False}]
        self.write_registry()
        self.assertIn("Spend credit before cash: nebius holds $25.00 promo code, expires 2027-01-15\n",
                      self.run_cli("prices", "--gpu", "H100").stdout)
        nebius["credit"][1]["gpu"] = "no"
        self.write_registry()
        self.assertEqual(self.run_cli("prices", "--gpu", "H100").returncode, 2)

    def test_prices_for_cpu_work_rank_by_thread_hour_and_mark_unverified_hosts(self):
        def offer(oid, threads, dph, verification="verified", **more):
            return {"id": oid, "machine_id": oid, "gpu_name": "RTX 4090", "num_gpus": 2, "dph_total": dph, "min_bid": dph / 4,
                    "cpu_cores_effective": threads, "cpu_name": "AMD EPYC  7K62", "cpu_ghz": 2.6, "cpu_ram": 262144,
                    "verification": verification, "reliability2": 0.99, "geolocation": "VN", **more}
        offers = [offer(1, 192.0, 0.60, inet_down_cost=0.039, end_date=NOW + 5 * 3600), offer(2, 64.0, 0.30, end_date=NOW + 30 * 3600), offer(3, 384.0, 0.96, "unverified"),
                  offer(4, None, 0.01)]
        self.write("vast_od.json", offers)
        self.write("vast_bid.json", offers)
        p = self.run_cli("prices", "--cores", "64", "--mem", "100G", "--limit", "2", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        query = (self.d / "last_query.txt").read_text()
        self.assertIn("cpu_cores_effective>=64 cpu_ram>=100 verified=any", query)
        od = [r for r in json.loads(p.stdout)["rows"] if r["tier"] == "on-demand"]
        # by price per thread-hour, then the cheapest machine per hour, which the first two leave out
        self.assertEqual([(r["offer"], r["usd_per_thread_hour"]) for r in od], [("3", 0.0025), ("1", 0.00312), ("2", 0.00469)])
        self.assertEqual([r["verified"] for r in od], [False, True, True])
        text = self.run_cli("prices", "--cores", "64").stdout
        self.assertIn("384 threads  on-demand     AMD EPYC 7K62 2.6 GHz, 256 GB, 2x RTX 4090  VN  offer 3  rel 0.990  UNVERIFIED host", text)
        self.assertIn("compute-pool prices --gpu CARD --cores 64", text)
        self.assertIn("offer 1  rel 0.990  download $0.039/GB  LISTING ENDS in 5h00m", text)
        self.assertEqual(text.count("LISTING ENDS"), 2, "offer 2 lasts more than a day")  # on-demand and bid
        text = self.run_cli("prices", "--cores", "64", "--duration", "48h").stdout
        self.assertEqual(text.count("LISTING ENDS in 1d6h"), 2, "too short for the run asked about")

    def test_prices_for_cards_and_threads_together_say_what_they_cost_apart(self):
        def offer(oid, cards, threads, dph, bid, **more):
            return {"id": oid, "machine_id": oid, "gpu_name": "RTX 5090", "num_gpus": cards, "dph_total": dph, "min_bid": bid,
                    "cpu_cores_effective": threads, "cpu_name": "AMD EPYC 7B13", "cpu_ram": 131072, "verification": "verified",
                    "reliability2": 0.99, "geolocation": "CA", **more}
        offers = [offer(1, 1, 16.0, 0.45, 0.20), offer(2, 4, 128.0, 1.88, 1.40), offer(3, 4, 192.0, 1.95, 1.30), offer(4, 1, 256.0, 0.768, 0.50),
                  offer(5, 2, 100.0, 1.0, 0.8, cpu_ram=1024), *(offer(n, 1, 16.0, p, 0.3) for n, p in ((6, 0.46), (7, 0.47), (8, 0.48)))]
        self.write("vast_od.json", offers)
        self.write("vast_bid.json", offers)
        p = self.run_cli("prices", "--gpu", "RTX5090", "--cores", "100", "--mem", "100G", "--limit", "1", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        d = json.loads(p.stdout)
        self.assertTrue(any("gpu_name in [RTX_5090]" in c[-1] and "cpu_cores_effective>=100 cpu_ram>=100" in c[-1] for c in self.calls()),
                        "vast answers with a sample, so it is asked for the threads too")
        # fewest cards first, one offer for each number of cards whatever --limit says; offer 1 lacks the threads and offer 5 the memory
        self.assertEqual([(r["tier"], r["offer"], r["cards"], r["threads"]) for r in d["rows"]],
                         [("on-demand", "4", 1, 256), ("on-demand", "2", 4, 128), ("interruptible", "4", 1, 256), ("interruptible", "3", 4, 192)])
        # a card alone is offer 1, and four are the four cheapest single ones at $1.86, not four times the cheapest;
        # 100 threads at offer 4's $0.003 are $0.30, whatever the machine has beyond them
        self.assertEqual([r.get("usd_apart") for r in d["rows"]], [0.75, 2.16, None, None])
        text = self.run_cli("prices", "--gpu", "RTX5090", "--cores", "100", "--mem", "100").stdout
        self.assertIn("4x RTX 5090  128 threads  on-demand     AMD EPYC 7B13, 128 GB  CA  offer 2  rel 0.990  $0.28/h less than apart", text)
        self.assertIn("offer 4  rel 0.990  $0.02/h more than apart", text)
        self.assertEqual(text.count("than apart"), 2, "a bid's floor is not set against on-demand prices")
        for args, why in ((("--gpu", "RTX5090", "--cores", "64", "--duration", "2h"), "--duration"), (("--gpu", "", "--cores", "64"), "--gpu is empty"),
                          (("--gpu", "RTX5090", "--cores", "64", "--venue", "nebius"), "vast only"), ((), "or both")):
            p = self.run_cli("prices", *args)
            self.assertEqual((p.returncode, why in p.stderr), (2, True), (args, p.stderr))

    def test_prices_for_cpu_work_keep_a_hosts_whole_machine_beside_its_parts(self):
        # vast lists one host in several sizes: 90 of 547 machines on 2026-12-24
        def offer(oid, machine, threads, dph):
            return {"id": oid, "machine_id": machine, "dph_total": dph, "min_bid": dph, "cpu_cores_effective": threads,
                    "cpu_ram": 262144, "verification": "verified", "geolocation": "VN"}
        for tier in ("od", "bid"):
            self.write(f"vast_{tier}.json", [offer(1, 70, 64.0, 0.40), offer(2, 70, 384.0, 1.20), offer(3, 80, 96.0, 0.50)])
        p = self.run_cli("prices", "--cores", "64", "--limit", "2", "--json")
        od = [r for r in json.loads(p.stdout)["rows"] if r["tier"] == "on-demand"]
        # one row per host in the ranking, then the cheapest offer per hour, here a part of the first host
        self.assertEqual([(r["offer"], r["threads"]) for r in od], [("2", 384), ("3", 96), ("1", 64)])
        self.assertEqual(od[0]["machines_seen"], 2)

    def test_our_own_machines_are_named_before_any_price(self):
        # stand-in PATHs: the interpreter and the fakes, with and without `fleet`
        bare = self.d / "bare-bin"
        bare.mkdir()
        for tool in ("python3", "bash", "env", "dirname", "readlink"):
            (bare / tool).symlink_to(shutil.which(tool))
        path = f"{bare}{os.pathsep}{self.d / 'nebius-bin'}"
        views = (("status", "--offline"), ("prices", "--gpu", "H100"), ("prices", "--cores", "64"))
        for args in views:
            self.assertNotIn("fleet", self.run_cli(*args, env={"PATH": path}).stdout, args)
        (bare / "fleet").write_text("#!/bin/sh\n")
        (bare / "fleet").chmod(0o755)
        for args in views:
            first = self.run_cli(*args, env={"PATH": path}).stdout.splitlines()[0]
            self.assertIn("Our own machines cost nothing: `fleet --", first, args)
        self.assertIn("compute-pool prices --gpu H100", self.run_cli("status", "--offline").stdout.splitlines()[0])

    def test_prices_refuses_what_it_cannot_read(self):
        for args in ((), ("--gpu", ""), ("--cores", "0"), ("--cores", "x"),
                     ("--gpu", "H100", "--mem", "64"), ("--cores", "8", "--mem", "nan"),
                     ("--cores", "8", "--venue", "nebius")):
            p = self.run_cli("prices", *args)
            self.assertEqual(p.returncode, 2, (args, p.stdout, p.stderr))
            self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(self.calls(), [])

    def test_cost_includes_download_before_limit_and_dedup_and_bid_loss(self):
        def offer(i, host, rate, down):
            return {"id": i, "machine_id": host, "gpu_name": "RTX 5090", "cpu_cores_effective": 64,
                    "dph_total": rate, "min_bid": rate, "inet_down_cost": down}
        self.write("vast_od.json", [offer(1, 1, 0.1, None), offer(2, 2, 0.20, 0.04), offer(3, 2, 0.45, 0)])
        self.write("vast_bid.json", [offer(4, 3, 0.28, 0.001)])
        args = ["prices", "--venue", "vast", "--limit", "1", "--json"]
        def prices(*flags):
            p = self.run_cli(*args, *flags)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertEqual(prices("--gpu", "RTX5090")["rows"][0]["offer"], "1")
        run = ["--duration", "2h", "--download-gb", "50"]
        q = prices("--gpu", "RTX5090", *run, "--bid-yield", "0.5")
        self.assertEqual([r["offer"] for r in q["rows"]], ["3", "4"])
        self.assertAlmostEqual(q["rows"][1]["run_usd"], 1.17)
        c = q["bid_comparisons"]["vast"]
        self.assertAlmostEqual(c["break_even_usd_per_hour"], 0.2125)
        self.assertAlmostEqual(c["min_relative_yield_at_floor"], 0.56 / 0.85)
        self.assertEqual(prices("--gpu", "RTX5090", *run)["rows"][0]["offer"], "4")
        cpu = prices("--cores", "64", *run)["rows"]
        # With a fixed runtime CPU rows, like GPU rows, compare across tiers.
        self.assertEqual([(r["tier"], r["offer"]) for r in cpu], [("interruptible", "4"), ("on-demand", "3")])
        self.assertAlmostEqual(cpu[0]["run_usd"], 2 * 0.28 + 50 * 0.001)
        self.assertAlmostEqual(cpu[1]["run_usd"], 2 * 0.45)
        self.write("vast_od.json", [offer(5, 4, 0.4, None)])
        q = prices("--gpu", "RTX5090", *run)
        self.assertFalse(q["bid_comparisons"])
        self.assertIsNone(q["rows"][-1]["run_usd"])

    def test_an_offer_that_ends_before_a_slower_bid_run_is_marked(self):
        three_days = [{"id": 1, "gpu_name": "RTX 5090", "dph_total": 0.5, "min_bid": 0.2, "end_date": NOW + 72 * 3600}]
        self.write("vast_od.json", three_days)
        self.write("vast_bid.json", three_days)
        def marked(*more):
            text = self.run_cli("prices", "--venue", "vast", "--gpu", "RTX5090", "--duration", "48h", *more).stdout
            return [line.split()[3] for line in text.splitlines() if "LISTING ENDS in 3d0h" in line]
        self.assertEqual(marked(), [])
        self.assertEqual(marked("--bid-yield", "0.5"), ["interruptible"], "48 hours of work take 96 on such a bid")

    def test_transfer_fee_is_not_rounded_away_before_ranking(self):
        self.write("vast_od.json", [{"id": 1, "dph_total": 0.5, "inet_down_cost": 0.00004},
                                    {"id": 2, "dph_total": 0.6, "inet_down_cost": 0}])
        p = self.run_cli("prices", "--venue", "vast", "--gpu", "H100", "--duration", "2h", "--download-gb", "10000",
                         "--limit", "1", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        row, = [r for r in json.loads(p.stdout)["rows"] if r["tier"] == "on-demand"]
        self.assertEqual((row["offer"], row["run_usd"]), ("2", 1.2))  # the other totals $1.40

    def test_overflowing_comparison_keeps_both_finite_offers_as_strict_json(self):
        self.write("vast_od.json", [{"id": 1, "dph_total": 1e-309}])
        self.write("vast_bid.json", [{"id": 2, "min_bid": 1}])
        p = self.run_cli("prices", "--venue", "vast", "--gpu", "H100", "--duration", "1h", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        doc = json.loads(p.stdout, parse_constant=self.fail)
        self.assertEqual([r["run_usd"] for r in doc["rows"]], [1e-309, 1])
        self.assertFalse(doc["bid_comparisons"])

    def test_run_quote_refuses_overflow_without_serializing_infinity(self):
        self.write("vast_od.json", [{"id": 1, "dph_total": 1, "inet_down_cost": 2}])
        p = self.run_cli("prices", "--venue", "vast", "--gpu", "H100", "--duration", "2h", "--download-gb", "1e308", "--json")
        self.assertEqual(p.returncode, 2, p.stderr)
        self.assertIn("overflow", p.stderr)
        self.assertNotIn("Infinity", p.stdout)

    def test_floor_is_not_a_covered_bid(self):
        self.registry["venues"][0]["credit"] = [{"what": "grant", "usd": 0.80}]
        self.write_registry()
        self.write("vast_bid.json", [{"id": 1, "min_bid": 0.40}])
        p = self.run_cli("prices", "--venue", "vast", "--gpu", "H100", "--duration", "2h", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        bid = next(r for r in json.loads(p.stdout)["rows"] if r["tier"] == "interruptible")
        self.assertEqual(bid["run_usd"], 0.80)
        self.assertFalse(bid["credit_covers_estimate"])

    def test_nonfinite_price_is_not_free_or_a_json_number(self):
        self.write("vast_od.json", [{"id": 1, "dph_total": "nan"}, {"id": 2, "dph_total": 1, "inet_down_cost": "inf"}])
        self.write("vast_bid.json", [])
        p = self.run_cli("prices", "--gpu", "H100", "--venue", "vast", "--duration", "2h", "--download-gb", "10", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        row, = json.loads(p.stdout)["rows"]
        self.assertEqual((row["offer"], row["run_usd"], row["usd_per_gb_down"]), ("2", None, None))

    def test_duration_prices_the_full_credit_requirement(self):
        p = self.run_cli("prices", "--gpu", "H100", "--duration", "20h", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = json.loads(p.stdout)["rows"]
        self.assertEqual(rows[0]["venue"], "vast")
        self.assertFalse(next(r for r in rows if r["venue"] == "nebius")["credit_covers_estimate"])

    def test_expiring_credit_must_last_through_the_job(self):
        self.registry["venues"][1]["credit"][0]["expires"] = "2027-01-15"
        self.write_registry()
        for duration, covered in (("16h", True), ("16h1m", False)):
            p = self.run_cli("prices", "--gpu", "H100", "--duration", duration, "--venue", "nebius", "--json")
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIs(json.loads(p.stdout)["rows"][0]["credit_covers_estimate"], covered)

    def test_invalid_run_estimates_do_not_hit_providers(self):
        for flags in (["--download-gb", "1"], ["--duration", "0"], ["--duration", "1h", "--bid-yield", "nan"],
                      ["--duration", "1h", "--bid-yield", "0"], ["--duration", "1h", "--download-gb", "inf"]):
            self.assertEqual(self.run_cli("prices", "--gpu", "H100", *flags).returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_prices_shows_what_a_download_costs(self):
        self.write("vast_od.json", [{"id": 8, "gpu_name": "H100 SXM", "dph_total": 1.7, "inet_down_cost": 0.039}])
        text = self.run_cli("prices", "--gpu", "H100", "--venue", "vast").stdout
        self.assertIn("offer 8  download $0.039/GB", text)

    def test_ls_does_not_call_a_rental_idle_when_vast_has_no_readings(self):
        # 2026-12-24: a host at load 384 on 384 cores read 0% CPU, 0% GPU and a memory limit of 0
        zeros = {"gpu_util": 0.0, "cpu_util": 0.0, "cpu_cores_effective": 384.0, "mem_usage": 0.0}
        self.write("vast_instances.json", [
            {**vast_row(301, f"owner=a;expires={NOW + 3600}"), **zeros, "mem_limit": 0.0},
            {**vast_row(302, f"owner=a;expires={NOW + 3600}"), **zeros, "mem_limit": 63.0}])
        rows = {r["id"]: r for r in json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]}
        self.assertEqual([(rows[i]["idle_now"], rows[i]["load_unreported"], rows[i]["cpu_util"]) for i in ("301", "302")],
                         [(None, True, None), (True, False, 0.0)])
        text = self.run_cli("ls", "--venue", "vast").stdout
        self.assertEqual(text.count("IDLE NOW"), 1)
        self.assertIn("vast-ssh 301 -- uptime", text)

    def fake_vast_ssh(self, body):
        path = self.d / "vast-ssh"
        path.write_text("#!/usr/bin/env bash\n" + body)
        path.chmod(0o755)

    def test_ls_asks_a_machine_vast_has_no_readings_for(self):
        # 2026-12-27: a 208-thread proof machine ran 2 threads for hours; vast sent zeros, and ls only told somebody to look
        zeros = {"gpu_util": 0.0, "cpu_util": 0.0, "cpu_cores_effective": 208.0, "mem_limit": 0.0}
        self.write("vast_instances.json", [
            {**vast_row(i, f"owner=a;expires={NOW + 3600}", dph=0.80), **zeros} for i in (301, 302, 303, 304)])
        self.fake_vast_ssh('case $1 in 301) echo "threads 26.0 gpu 0";; 302) echo "threads 200.4 gpu 0";; '
                           '303) echo "threads 0.1 gpu 0";; *) echo "Connection refused" >&2; exit 255;; esac\n')
        rows = {r["id"]: r for r in json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]}
        self.assertEqual([(rows[i]["threads_in_use"], rows[i]["idle_now"], rows[i]["underused"])
                          for i in ("301", "302", "303", "304")],
                         [(26.0, False, True), (200.4, False, False), (0.1, True, False), (None, None, False)])
        text = self.run_cli("ls", "--venue", "vast").stdout
        self.assertIn("instance 301  Spain, ES  1x RTX 4090  running  26 of 208 threads in use, GPU 0%  $0.800/h", text)
        self.assertIn("instance 302  Spain, ES  1x RTX 4090  running  busy  $0.800/h", text)
        self.assertIn("Unused threads: 1 running vast rental(s) use under a quarter of 64 or more paid threads, "
                      "$0.70/h of their $0.80/h", text)
        self.assertIn("vast-ssh 304 -- uptime", text)
        self.assertNotIn("vast-ssh 301 -- uptime", text)

    def test_hand_rental_teaches_prices_a_quota_not_a_load_reading(self):
        shape = {'cpu_name': 'AMD EPYC 7742', 'cpu_cores_effective': 128.0, 'num_gpus': 1,
                 'gpu_name': 'RTX 4090', 'cpu_ram': 131072, 'verification': 'verified'}
        rows = [vast_row(i, f'owner=a;expires={NOW + 3600}') | shape | {'machine_id': i, 'gpu_util': 0, 'cpu_util': 0}
                for i in (1, 2, 3)]
        self.write('vast_instances.json', rows)
        self.fake_vast_ssh('''case $1 in
        1) echo 'quota 6399900 100000';;
        2) echo 'quota max 100000';;
        3) echo 'quota 123 0';;
        esac
        echo 'threads 1.0 gpu 0' ''')
        def query(*args):
            p = self.run_cli(*args, '--venue', 'vast', '--json')
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)

        self.write('vast_od.json', [shape | {'id': i+10, 'machine_id': i, 'dph_total': i/10} for i in (1, 2, 3)])
        self.write('vast_bid.json', [])
        def prices(*flags):
            return query('prices', '--cores', '64', *flags)['rows']

        self.assertEqual(prices()[0]['offer'], '11')
        self.assertEqual([r.get('quota_cores') for r in query('ls')['resources']], [63.999, None, None])
        self.assertEqual([r['offer'] for r in prices()], ['12', '13', '11'])
        self.assertEqual(prices('--gpu', 'RTX4090')[0]['offer'], '12')
        self.write('vast_od.json', [shape | {'id': 21, 'machine_id': 1, 'num_gpus': 2, 'dph_total': .1}])
        self.assertNotIn('observed_cores', prices()[0])
        self.write('vast_od.json', [shape | {'id': 22, 'machine_id': 1, 'dph_total': .1}])
        self.fake_vast_ssh("echo 'quota max 100000'; echo 'threads 3.0 gpu 0'")
        query('ls')
        self.assertTrue(prices()[0]['below_request'])
        self.fake_vast_ssh("echo 'quota 12800000 100000'; echo 'threads 3.0 gpu 0'")
        query('ls')
        self.assertNotIn('observed_cores', prices()[0])
        self.assertFalse(self.destroy_calls())

    def test_ls_asks_a_machine_vast_calls_idle_or_half_used(self):
        # 2026-12-27: vast read 0% CPU for three machines whose 208 and 384 threads were all busy
        def row(iid, gpu, cpu, cores):
            return {**vast_row(iid, f"owner=a;expires={NOW + 3600}", dph=1.0), "gpu_util": gpu, "cpu_util": cpu,
                    "cpu_cores_effective": cores, "mem_limit": 63.0, "public_ipaddr": "192.0.2.7 ",
                    "ports": {"22/tcp": [{"HostIp": "0.0.0.0", "HostPort": str(40000 + iid)}]}}
        self.write("vast_instances.json", [
            row(1, 0.0, 0.0, 384.0),    # full, by its own counter
            row(2, 0.0, 0.0, 256.0),    # idle, and it says so
            row(3, 0.0, 0.0, 128.0),    # does not answer
            row(4, 0.0, 42.0, 128.0),   # other tenants take the rest of its threads
            row(5, 0.0, 42.0, 128.0),   # a program that wants no more than 54 threads
            row(6, 0.0, 95.0, 256.0),   # well used: not asked
            row(7, 99.0, 1.0, 256.0),   # a GPU job: not asked
            {**row(8, 0.0, 0.0, 256.0), "actual_status": "exited"},
        ])
        self.fake_vast_ssh('echo "$1 ${VAST_SSH_URL:-looked-up}" >> "$FAKE_DIR/asked"; case $1 in 1) echo "wait 0.00 threads 369.0 gpu 0";; '
                           '2) echo "wait 0.00 threads 0.0 gpu 0";; 4) echo "wait 45.01 threads 54.0 gpu 0";; '
                           '5) echo "wait 2.10 threads 54.0 gpu 0";; *) exit 255;; esac\n')
        rows = {r["id"]: r for r in json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]}
        self.assertEqual([(rows[str(i)]["idle_now"], rows[str(i)]["crowded"], rows[str(i)]["load_from"]) for i in range(1, 9)],
                         [(False, False, "machine"), (True, False, "machine"), (True, False, "vast"), (False, True, "machine"),
                          (False, False, "machine"), (False, False, "vast"), (False, False, "vast"), (None, False, "vast")])
        asked = (self.d / "asked").read_text().split("\n")
        self.assertEqual(sorted({a.split()[0] for a in asked if a}), ["1", "2", "3", "4", "5"])
        self.assertIn("1 ssh://root@192.0.2.7:40001", asked)
        self.assertNotIn("looked-up", " ".join(asked), "vast is not asked for an address its list has given")
        text = self.run_cli("ls", "--venue", "vast").stdout
        self.assertIn("instance 1  Spain, ES  1x RTX 4090  running  busy  $1.000/h", text)
        self.assertIn("instance 2  Spain, ES  1x RTX 4090  running  IDLE NOW  $1.000/h", text)
        self.assertIn("instance 3  Spain, ES  1x RTX 4090  running  IDLE NOW by vast's reading; the machine did not say  $1.000/h", text)
        self.assertIn("instance 4  Spain, ES  1x RTX 4090  running  54 of 128 threads in use, more are waiting  $1.000/h", text)
        self.assertIn("Crowded hosts: 1 running vast rental(s)", text)
        self.assertIn("$0.58/h of their $1.00/h", text)

    def test_ls_says_how_much_more_the_refills_can_carry(self):
        # 2026-12-25 and -26: four times the credit ran out between two refills, and every rental on the account stopped
        two, three = ([{**vast_row(i, f"owner=a;expires={NOW + 3600}"), "dph_total": 10.0} for i in range(n)] for n in (2, 3))
        self.write("vast_instances.json", two)
        def said(**user):
            p = self.run_cli("ls", "--venue", "vast", env={"FAKE_VAST_USER": json.dumps(user)})
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout
        self.assertIn("Room on vast: about $16.24/h more. Its automatic refills carry $40/h at most", said(autobill_amount=10.0, autobill_threshold=10.0))
        self.assertIn("carry $40/h at most", said(autobill_amount=100.0, autobill_threshold=10.0), "a check adds nothing while the credit is over the threshold")
        self.assertIn("WARNING: rentals on vast cost $20.00/h and its automatic refills carry $20/h at most", said(autobill_amount=5.0, autobill_threshold=10.0))
        self.assertIn("vast credit: $5.65, 16m at this rate, and nothing refills it", said())
        self.assertEqual([pool.next_refill(900 * 7 + past, credit, 10) - 900 * 7 for past, credit in
                          ((0, 15), (70, 15), (71, 15), (179, 15), (179, 9.9), (180, 9.9), (899, 9.9))], [180, 180, 1080, 1080, 180, 1080, 1080])
        def at(seconds, credit=5.65, amount=10.0):
            p = self.run_cli("ls", "--venue", "vast", env={"COMPUTE_POOL_NOW": str(NOW + seconds), "FAKE_VAST_USER": json.dumps(
                {"credit": credit, "autobill_amount": amount, "autobill_threshold": 10.0})})
            self.assertEqual((p.returncode, p.stderr), (0, ""))
            return p.stdout
        self.assertIn("there is no room for a large one now, so look again after the next check for a refill, by 08:03 UTC", at(0))
        self.assertIn("started now, they can cost about $5.00 in all", at(0, 12), "$1 until 08:03, $5 until 08:18 in case that check adds nothing, $1 spare")
        self.assertIn("WARNING: the credit on vast ($5.65) lasts 16m at $20.00/h, and the next refill comes by 08:18 UTC", at(181))
        self.assertIn("started now, they can cost about $189.33 in all", at(240, 200))
        self.write("vast_instances.json", three)
        self.assertIn("Room on vast: about $6.24/h more", at(0), "30 dollars an hour fit on average")
        self.assertIn("WARNING: the credit on vast ($5.65) lasts 11m at $30.00/h, and the next refill comes by 08:18 UTC. Start no download", at(181))
        self.assertNotIn("end what you can", at(181))
        self.assertIn("The refills carry $20/h at most, less than the rentals cost: end what you can.", at(181, amount=5.0))
        over = at(181, 100, 5.0)
        self.assertIn("Rent nothing more there, start no download and end what you can: when the credit ($100.00) is gone", over)
        self.assertNotIn("they can cost", over)
        self.assertIn("WARNING: the credit on vast is used up, and the next refill comes by 08:18 UTC", at(181, -2))
        self.write("vast_instances.json", [])
        self.assertIn("WARNING: the credit on vast is used up", at(181, -0.2))
        self.assertIn("WARNING: the credit on vast is $0.40, and the next refill", at(181, 0.4))
        self.assertIn("nothing refills it", at(181, -0.2, 0))
        self.write("vast_instances.json", two)
        for user, words in (({}, "Downloads come out of it too"), ({"autobill_amount": 5.0, "autobill_threshold": 10.0}, "tart no download")):
            self.assertIn(words, said(**user), "a big download matters most when there is little room")
        self.assertIn("WARNING: the last refill of vast failed. Its credit: $5.65, 16m at this rate, and nothing refills it",
                      said(autobill_amount=10.0, autobill_threshold=10.0, billing_failed=True))
        d = json.loads(self.run_cli("ls", "--venue", "vast", "--json", env={"FAKE_VAST_USER": '{"credit": "?"}'}).stdout)
        self.assertEqual((d["prepaid"]["vast"]["credit"], d["errors"]), (None, []), "a credit that was not read does not fail the list")
        new, off = ({**vast_row(i, f"owner=a;expires={NOW + 3600}"), "dph_total": 10.0, "actual_status": s, "intended_status": w}
                    for i, s, w in ((1, "loading", "running"), (2, "exited", "stopped")))
        self.write("vast_instances.json", [new, off])
        self.assertIn("about $26.24/h more", said(autobill_amount=10.0, autobill_threshold=10.0), "one that is still starting has its price reserved")
        self.write("vast_instances.json", [])
        self.assertIn("about $36.24/h more", said(autobill_amount=10.0, autobill_threshold=10.0))
        self.assertIn("vast credit: $5.65, and nothing refills it", said())

    def test_ls_reaches_a_machine_whose_own_port_is_dead_over_vasts_relay(self):
        # 68299934, 2026-12-27: its direct port never answered, and vast named that port again when it was asked
        def row(iid):
            return {**vast_row(iid, f"owner=a;expires={NOW + 3600}"), "gpu_util": 0.0, "cpu_util": 0.0, "cpu_cores_effective": 384.0,
                    "mem_limit": 63.0, "public_ipaddr": "192.0.2.7", "ports": {"22/tcp": [{"HostPort": str(40000 + iid)}]}}
        self.write("vast_instances.json", [row(1) | {"ssh_host": "ssh6.vast.ai", "ssh_port": 39548, "image_runtype": "jupyter_direc"},
                                           {k: v for k, v in row(2).items() if k != "ports"}])
        self.fake_vast_ssh('case ${VAST_SSH_URL:-looked-up} in *@192.0.2.7:*) exit 255;; *ssh6.vast.ai:39549) echo "threads 369.0 gpu 0";; '
                           'looked-up) echo "threads 0.0 gpu 0";; esac\n')
        relayed = json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]
        self.assertEqual([(r["threads_in_use"], r["load_from"]) for r in relayed], [(369.0, "machine"), (0.0, "machine")],
                         "a dead direct port is answered over the relay, and vast is asked when its list names no address")

    def test_ls_takes_vasts_word_for_nothing_the_machine_denies(self):
        def row(iid, cpu, cores=384.0):
            return {**vast_row(iid, f"owner=a;expires={NOW + 3600}", dph=1.0), "gpu_util": 0.0, "cpu_util": cpu,
                    "cpu_cores_effective": cores, "mem_limit": 63.0}
        self.write("vast_instances.json", [row(1, 0.0), row(2, 0.0), row(3, 0.0), row(4, 10.0, 128.0)])
        self.fake_vast_ssh('[ -z "${VAST_SSH_URL:-}" ] || { echo "threads 9.0 gpu 9"; exit; }; case $1 in '
                           '1) echo "threads 369.0 gpu Failed to initialize NVML: Unknown Error";; '   # full, its GPU unreadable
                           '2) echo "threads 0.0 gpu No devices were found";; '
                           '3) echo "wait 45.01 threads 0.0 gpu 0";; *) exit 255;; esac\n')         # a job that has just ended
        env = {"VAST_SSH_URL": "ssh://root@192.0.2.99:1"}   # another machine's address, left in the caller's shell
        rows = json.loads(self.run_cli("ls", "--venue", "vast", "--json", env=env).stdout)["resources"]
        self.assertEqual([(r["threads_in_use"], r["idle_now"], r["underused"], r["crowded"], r["load_from"]) for r in rows],
                         [(369.0, False, False, False, "machine"), (0.0, None, False, False, "machine"),
                          (0.0, True, False, False, "machine"), (12.8, False, True, False, "vast")])
        text = self.run_cli("ls", "--venue", "vast", env=env).stdout
        self.assertIn("running  369 of 384 threads in use, GPU not readable  $1.000/h", text)
        self.assertIn("running  0 of 384 threads in use, GPU not readable  $1.000/h", text)
        self.assertIn("instance 3  Spain, ES  1x RTX 4090  running  IDLE NOW  $1.000/h", text)
        self.assertIn("13 of 128 threads in use, GPU 0% by vast's reading; the machine did not say  $1.000/h", text)

    def test_ls_says_when_a_rental_uses_few_of_its_threads(self):
        def row(iid, gpu, cpu, cores):
            return {**vast_row(iid, f"owner=a;expires={NOW + 3600}"), "gpu_util": gpu, "cpu_util": cpu,
                    "cpu_cores_effective": cores, "mem_limit": 63.0}
        self.write("vast_instances.json", [
            row(1, 0.0, 10.0, 256.0),   # a CPU rental at 26 threads
            row(2, 0.0, 95.0, 256.0),   # the same machine, used
            row(3, 99.0, 3.0, 256.0),   # a GPU job needs few threads
            row(4, 0.0, 6.25, 16.0),    # a GPU job between two steps, on a small host
            row(5, 0.0, 0.1, 256.0),    # idle is said already
        ])
        rows = {r["id"]: r for r in json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]}
        self.assertEqual([rows[str(i)]["underused"] for i in range(1, 6)], [True, False, False, False, False])
        self.assertEqual(rows["1"]["threads_in_use"], 25.6)
        self.assertNotIn('["vast-ssh"', (self.d / "calls.log").read_text())

    def idle_sweeps(self):
        """A function that runs one sweep at a minute, and gives (exit status, messages sent, the output)."""
        self.sent, hov, state = self.d / "sent.log", self.d / "hov", self.d / "state"
        hov.write_text(textwrap.dedent(f"""\
            #!/bin/sh
            if [ "$1" = ls ]; then
              echo '[{{"kind": "mailbox", "session_id": null}}, {{"kind": "session", "session_id": "d37d5842-f2da", "status": "busy"}},
                     {{"kind": "session", "session_id": "e0e0e0e0-f2da", "status": null}}]'; exit
            fi
            [ -z "$FAKE_HOV_FAILS" ] || {{ echo "mailbox locked" >&2; exit 1; }}
            printf "%s|" "$@" >> {self.sent}; echo >> {self.sent}
            echo '{{"ids": ["1"], "reach": ['"$FAKE_HOV_REACH"']}}'
            """))
        hov.chmod(0o755)

        def sweep(minute, answer, *more, **env):
            had = self.sent.read_text().count("\n") if self.sent.exists() else 0
            self.fake_vast_ssh(f"""[ $1 != 3 ] || {{ echo "threads 0.0 gpu 0"; exit; }}\n{answer}\n""")
            p = self.run_cli("sweep", "--tell-idle", *more, env={
                "XDG_STATE_HOME": str(state), "COMPUTE_POOL_HOV": str(hov), "COMPUTE_POOL_LOOK_GAP": "0.01",
                "COMPUTE_POOL_NOW": str(NOW + minute * 60), **env})
            return p.returncode, (self.sent.read_text().count("\n") if self.sent.exists() else 0) - had, p.stdout + p.stderr
        self.registry["venues"] = self.registry["venues"][:1]
        self.write_registry()
        return sweep

    IDLE, BUSY, SILENT = 'echo "threads 0.1 gpu 0"', 'echo "threads 240.0 gpu 0"', "exit 255"
    CHAT = f"owner=squares;expires={NOW + 900000};.s-d37d5842"

    def test_sweep_tells_the_chat_whose_machine_stays_idle(self):
        # 2026-12-29: a machine of 256 threads waited 48 minutes for a chat that was writing code
        sweep, mine = self.idle_sweeps(), {**vast_row(1, self.CHAT, dph=0.81), **AT_REST}
        self.write("vast_instances.json", [
            mine, {**vast_row(2, self.CHAT), **AT_REST, "cpu_util": 95.0},
            {**vast_row(3, f"owner=other;expires={NOW + 900000}"), **AT_REST},
            {**vast_row(4, self.CHAT, status="exited"), **AT_REST}])
        rc, told, text = sweep(0, self.IDLE)
        self.assertEqual((rc, told, (self.d / "state").exists()), (0, 0, False), "a dry run tells nobody and writes nothing")
        self.assertIn("idle at this look: vast 1 (1x RTX 4090, owner squares, $0.81/h)", text)
        self.assertNotIn("vast 2 ", text)
        self.assertEqual(sweep(0, self.IDLE, "--apply")[:2], (0, 0), "one look may fall between two batches")
        flips = f'n=$(cat {self.d}/n 2>/dev/null || echo 0); echo $((n+1)) > {self.d}/n; [ $n = 0 ] && {self.IDLE} || {self.BUSY}'
        rc, told, text = sweep(15, flips, "--apply")
        self.assertEqual(told, 0, "work that starts while it looks is work")
        self.assertEqual(rc, 0, "the timer's alert would page a person every hour, for a machine its label ends")
        self.assertIn("idle at this look: vast 3 (1x RTX 4090, owner other, $0.52/h), idle since 2027-01-15 08:00Z, and nobody was told: its label names no chat", text)
        rc, told, text = sweep(30, self.IDLE, "--apply", FAKE_HOV_FAILS="1")
        self.assertEqual((rc, told), (0, 0))
        self.assertIn("nobody was told: mailbox locked", text)
        rc, told, text = sweep(38, self.IDLE, "--apply", FAKE_HOV_FAILS="1")
        self.assertEqual((rc, "no message could be sent about vast 1" in text), (1, True), "a sender that stays broken is a fault")
        rc, told, text = sweep(39, self.IDLE, "--apply", FAKE_HOV_FAILS="1")
        self.assertEqual(rc, 0, "and said once a day")
        rc, told, text = sweep(45, self.IDLE, "--apply")
        self.assertEqual((rc, told), (0, 1), "a message that could not be stored is sent by the next sweep")
        self.assertIn("told chat d37d5842", text)
        self.assertTrue(self.sent.read_text().startswith("send|--to|d37d5842|--as|compute-pool|--json|--subject|Your rental 1 is idle|--|Your rental vast 1 "))
        self.assertIn("has done nothing since about 2027-01-15 08:00Z", self.sent.read_text())
        self.assertEqual(sweep(60, self.SILENT, "--apply")[1], 0, "a machine that does not answer is not called idle to its chat")
        self.assertEqual(sweep(75, self.IDLE, "--apply")[1], 0, "once an hour is enough")
        self.write("vast_instances.json", [mine])
        self.assertEqual(sweep(90, self.IDLE, "--apply", FAKE_VAST_FAIL="instances")[:2], (1, 0))
        self.assertEqual(sweep(100, self.IDLE, "--apply")[1], 0, "a list that could not be read forgets nothing")
        self.assertEqual(sweep(110, self.IDLE, "--apply")[1], 1)
        self.assertEqual(sweep(120, 'echo "net 4.20 threads 0.0 gpu 0"', "--apply")[:2], (0, 0), "data on its way is work")
        self.assertEqual(sweep(135, self.IDLE, "--apply")[1], 0, "work in between starts the count again")
        self.assertEqual(sweep(135 + 3 * 1440, self.IDLE, "--apply")[1], 0, "and so do days without a sweep")
        self.assertEqual(self.destroy_calls(), [])

    def test_sweep_does_not_take_vasts_word_for_an_idle_machine(self):
        sweep = self.idle_sweeps()
        self.write("vast_instances.json", [{**vast_row(1, self.CHAT), **AT_REST}])
        self.assertEqual(sweep(0, self.SILENT, "--apply")[:2], (0, 0))
        self.assertEqual(sweep(15, self.IDLE, "--apply")[:2], (0, 0), "the first reading of its own is the first look")
        looks = [json.loads(x)["idle"] for x in (self.d / "state/compute-pool/use/2027-01.jsonl").read_text().splitlines()]
        self.assertEqual(looks, [None, True])

    def test_sweep_says_when_the_chat_of_an_idle_machine_cannot_hear(self):
        # hov exits 0 for all of these: the mail is stored, and only `reach` and the list of chats say who reads it
        ended = self.CHAT.replace("d37d5842", "e0e0e0e0")
        for label, reach, why in ((self.CHAT, '{"action": "none", "why": "waiting"}', "waits until the chat's next turn (waiting)"),
                                  (self.CHAT.replace("d37d5842", "deadbeef"), "", "hov lists no running chat with that id"),
                                  (ended, '{"action": "restarted", "why": "restart"}', None),
                                  (ended, "", "hov lists no running chat with that id")):  # hov could not list the chats when it sent
            with self.subTest(label=label, reach=reach):
                sweep = self.idle_sweeps()
                (self.d / "state/compute-pool/idle.json").unlink(missing_ok=True)
                self.write("vast_instances.json", [{**vast_row(1, label), **AT_REST}])
                sweep(0, self.IDLE, "--apply")
                rc, sent, text = sweep(15, self.IDLE, "--apply", FAKE_HOV_REACH=reach)
                self.assertEqual((rc, sent), (0, 1), text)
                self.assertIn(f"nobody was told: the message {why}" if reach and why else f"nobody was told: {why}" if why else "told chat e0e0e0e0", text)
                self.assertEqual("told chat" in text, not why)
                self.assertEqual(sweep(30, self.IDLE, "--apply", FAKE_HOV_REACH=reach)[:2], (0, 0), "said once an hour, not at every sweep")

    def test_a_message_from_a_timer_starts_the_chat_outside_the_timers_unit(self):
        # what a oneshot unit started ends with it (checked with systemd 2026-12-29)
        with mock.patch.dict(os.environ, {"INVOCATION_ID": "x"}), mock.patch.object(pool.shutil, "which", return_value="/usr/bin/systemd-run"), \
                mock.patch.object(pool, "run", return_value=(0, '{"reach": [{"action": "restarted", "why": "restart"}]}', "")) as run:
            self.assertEqual(pool.tell_chat("d37d5842", "s", "t"), (True, None))
        self.assertEqual(run.call_args.args[0][:7], ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", "hov"])

    def test_a_rental_that_others_beat_for_its_work_is_told_of_once(self):
        def card(i, name, gb, bw, score, usd, **more):
            return {"id": i, "gpu_name": name, "gpu_ram": gb * 1024, "gpu_mem_bw": bw, "dlperf": score, "num_gpus": 1, "dph_total": usd, **more}
        offers = [card(1, "BIG", 96, 1400, 220, 0.9), card(2, "MID", 48, 1000, 110, 0.4), card(3, "SMALL", 24, 900, 100, 0.1), card(4, "FAST", 80, 3000, 300, 2.0)]
        hand = card(9, "BIG", 96, 1400, 220, 2.0, label=f"owner=a;expires={NOW + 9000};.s-d37d5842", image_uuid="pytorch/pytorch:2", disk_space=140.0)
        of_set = {**hand, "label": f"owner=a;set=one.abc.def;expires={NOW + 9000};.s-d37d5842"}
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_STATE_HOME": home, "COMPUTE_POOL_NOW": str(NOW)}), \
                mock.patch.object(pool, "load_pool", return_value=(None, [{"name": "vast", "adapter": "vast", "tool": "x"}])), mock.patch.object(pool, "LOOK_GAP", 0), \
                mock.patch.object(pool, "vast_cards", return_value=offers) as searched, mock.patch.object(pool, "_vast_inventory") as listed, \
                mock.patch.object(pool, "tell_chat", return_value=(True, None)) as tell:
            def advise(row):
                listed.side_effect = [{}, RuntimeError("not listed yet"), {"instances": row}, row]
                return pool.advise("9")
            for quiet in ({"dph_total": 0.5}, {"is_bid": True}, {"image_uuid": "ubuntu:24.04"}, {"label": "owner=a"}, {"num_gpus": 0}):
                self.assertIsNone(advise({**hand, **quiet}), quiet)
            spec = pool.sets.root() / "one/spec.json"
            for cards in (["any"], None):
                pool.sets.write_json(spec, {"gpu": cards})
                self.assertIsNone(advise(of_set), "the set chose among all cards, or counts threads")
            tell.return_value = False, "exit 1"
            self.assertIsNone(advise(hand))
            tell.return_value = True, None
            said = advise(hand)
            self.assertEqual(searched.call_args.args[1:], (1, 140.0), "its price has its disk in it")
            self.assertRegex(said, r"^You just rented BIG \(96 GB\) at \$2.00/h, vast 9\..*: BIG \(96 GB\) at \$0.90/h, offer 1, about 55% less in 1.0 times the hours; "
                                   r"MID \(48 GB\) at \$0.40/h, offer 2, about 7\d% less in 1.4 times the hours\. ")
            self.assertNotIn("SMALL", said, "a quarter of the memory")
            self.assertIn("vastai destroy instance 9 -y", said)
            self.assertEqual((tell.call_args.args[0], advise(hand)), ("d37d5842", None), "once a day for a kind of card")
            pool.sets.write_json(spec, {"gpu": ["TWIN"]})
            self.assertRegex(advise({**of_set, "gpu_name": "TWIN", "num_gpus": 2}), r"^The set one just rented 2x TWIN .*type the command again with --gpu any --gpu-mem")
            self.assertEqual(searched.call_args.args[1], 2, "compared with machines of as many cards")
        with mock.patch.object(pool, "run", return_value=(0, "[]", "")) as run:
            pool.vast_cards({"name": "vast", "tool": "x"}, 2, 140.0)
        words = run.call_args.args[0]
        self.assertEqual(words[words.index("--storage") + 1], "140")
        self.assertRegex(words[-1], r"num_gpus=2 .*disk_space>=140$")

    def test_sweep_leaves_the_idle_machines_of_a_set_to_the_set(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_STATE_HOME": home}), \
                mock.patch.object(pool, "LOOK_GAP", 0), mock.patch.object(pool, "ask_threads", return_value=(0.0, 0.0, None, None)), \
                mock.patch.object(pool, "tell_chat", return_value=(True, None)) as tell:
            for minute in (0, 15):
                with mock.patch.dict(os.environ, {"COMPUTE_POOL_NOW": str(NOW + minute * 60)}):
                    rows = [{"id": i, "venue": "vast", "what": "x", "state": "running", "owner": "a", "session": "d37d5842", "set": tag, "usd_per_hour": 1.0,
                             "idle_now": True, "gpu_util": 0.0, "cpu_util": 0.0, "cpu_cores_effective": 256.0} for i, tag in (("1", "liver.abc.def"), ("2", None))]
                    found, errors = pool.tell_idle(rows, [{"name": "vast", "adapter": "vast", "tool": "x"}], send=True)
                    self.assertEqual((len(found), errors), (2, []))
        self.assertEqual([c.args[1] for c in tell.call_args_list], ["Your rental 2 is idle"])

    def test_ls_days_says_what_the_money_for_machines_did(self):
        state = self.d / "state"
        log = state / "compute-pool/use/2027-01.jsonl"
        log.parent.mkdir(parents=True)

        def look(owner, used, gpu, idle, threads=256.0, usd=1.0, t=NOW - 60):
            return json.dumps({"t": t, "venue": "vast", "id": "1", "owner": owner, "session": None, "usd_h": usd, "threads": threads,
                               "used": used, "gpu": gpu, "idle": idle}) + "\n"
        log.write_text(look("squares", 256.0, 0.0, False) + look("squares", 128.0, 0.0, False) + look("squares", 0.0, 0.0, True) * 2
                       + look("itu", 1.0, 100.0, False, usd=3.0) + look("itu", 2.0, 0.0, False, threads=16.0) + look("itu", 0.0, 0.0, True)
                       + look("squares", None, None, None) + look("old", 0.0, 0.0, True, t=NOW - 40 * 86400) + '{"t": 17')
        self.write("vast_instances.json", [])
        env = {"XDG_STATE_HOME": str(state)}
        p = self.run_cli("ls", "--venue", "vast", "--days", "2", env=env)
        self.assertIn("  itu: 80% went to work (3 looks, idle at 1)\n  squares: 38% went to work (4 looks, idle at 2)\n", p.stdout, p.stderr)
        self.assertNotIn("old", p.stdout)
        doc = json.loads(self.run_cli("ls", "--venue", "vast", "--days", "2", "--json", env=env).stdout)
        self.assertEqual([(o["owner"], o["worked_share"]) for o in doc["usage"]["recorded_use"]], [("itu", 0.8), ("squares", 0.375)])
        self.assertNotIn("What the money", self.run_cli("ls", "--venue", "vast", "--days", "2").stdout, "nothing recorded, nothing said")

    def test_a_reading_that_is_not_one_stays_unreported(self):
        # nvidia-smi prints its errors on stdout; a host can also answer anything at all
        zeros = {"gpu_util": 0.0, "cpu_util": 0.0, "cpu_cores_effective": 208.0, "mem_limit": 0.0}
        answers = ["threads 0.1 gpu Failed to initialize NVML: Driver/library version mismatch", "threads 26.0 gpu [N/A]",
                   "threads 26.0 gpu No devices were found", "threads 26.0 gpu ", "threads 1.2.3 gpu 0", "\\377\\376 gpu 0", ""]
        self.write("vast_instances.json", [
            {**vast_row(301 + n, f"owner=a;expires={NOW + 3600}"), **zeros} for n in range(len(answers))])
        self.fake_vast_ssh("case $1 in " + " ".join(f"{301 + n}) printf '{a}\\n';;" for n, a in enumerate(answers)) + " esac\n")
        rows = json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]
        # the threads count even when the GPU cannot be read; then they can say busy, never idle
        self.assertEqual([(r["threads_in_use"], r["idle_now"], r["underused"], r["gpu_util"]) for r in rows],
                         [(0.1, None, False, None)] + [(26.0, False, False, None)] * 3 + [(None, None, False, None)] * 3)

    def test_a_machine_that_is_sent_its_data_is_at_work(self):
        # 2026-12-29: two machines in ten minutes looked idle, one while a chat uploaded to it and one while it fetched a model
        zeros = {"gpu_util": 0.0, "cpu_util": 0.0, "cpu_cores_effective": 128.0, "mem_limit": 63.0}
        self.write("vast_instances.json", [{**vast_row(n, f"owner=a;expires={NOW + 3600}"), **zeros} for n in (1, 2, 3, 4)])
        self.fake_vast_ssh('case $1 in 1) echo "wait 0.00 net 128.69 threads 0.1 gpu 0";; 4) echo "wait 40.00 net 5.00 threads 2.0 gpu 0";; 2) echo "net 0.02 threads 0.1 gpu 0";; '
                           '3) echo "net 3.10 threads 0.1 gpu N/A";; esac\n')
        rows = json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]
        self.assertEqual([(r["idle_now"], r["underused"] or r["crowded"], r["net_mb_s"]) for r in rows],
                         [(False, False, 128.69), (True, False, 0.02), (False, False, 3.1), (False, False, 5.0)])  # the last one sends results home

    def test_a_card_that_reads_100_and_holds_nothing_is_idle(self):
        # 2026-12-30: vast said 75% and the driver 100% on a machine where no program ran
        row = {"cpu_util": 0.001, "cpu_cores_effective": 80.0, "mem_limit": 63.0}
        self.write("vast_instances.json", [{**vast_row(n, f"owner=a;expires={NOW + 3600}"), **row, "gpu_util": 75.0} for n in (1, 2)]
                   + [{**vast_row(3, f"owner=a;expires={NOW + 3600}"), **row, "gpu_util": 97.0, "cpu_util": 3.0}])
        self.fake_vast_ssh('case $1 in 1) echo "net 0.00 threads 0.0 gpu 0";; 2) echo "net 0.00 threads 0.1 gpu 100";; *) echo asked >&2; exit 1;; esac\n')
        rows = json.loads(self.run_cli("ls", "--venue", "vast", "--json").stdout)["resources"]
        self.assertEqual([(r["idle_now"], r["load_from"]) for r in rows], [(True, "machine"), (False, "machine"), (False, "vast")])

    def test_the_cards_are_read_with_what_they_hold(self):
        smi = self.d / "nvidia-smi"
        spec = importlib.util.spec_from_file_location("compute_runner", ROOT / "bin/compute_runner.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        for said, busiest, loads in (("100, 2\\n0, 2", "0", [0, 0]), ("100, 578\\n0, 2", "100", [100, 0]), ("37\\n0", "37", [37, 0]),
                                     ("88, [N/A]", "88", [88]), ("[N/A], 5", "[N/A], 5", [0]), ("Failed to initialize NVML", "Failed to initialize NVML", [0])):
            with self.subTest(said):
                smi.write_text(f"#!/bin/sh\nprintf '{said}\\n'\n")
                smi.chmod(0o755)
                with mock.patch.dict(os.environ, {"PATH": f"{self.d}:{os.environ['PATH']}"}):
                    out = subprocess.run(["sh", "-c", pool.THREADS_CMD.replace("sleep 3", "true")], capture_output=True, text=True, timeout=20).stdout
                    self.assertEqual((out.split("gpu ")[-1].strip(), runner.gpus()), (busiest, loads))

    def test_thread_count_keeps_the_time_of_processes_that_ended(self):
        # the first version summed /proc: 8 threads of short jobs read as 0 threads, which ls would call idle
        for name, first, second in (("cpu.stat", "usage_usec 1000000\\nuser_usec 5\\n", "usage_usec 7000000\\nuser_usec 5\\n"),
                                    ("cpuacct/cpuacct.usage", "1000000000\\n", "7000000000\\n"), ("nothing", "", "")):
            with self.subTest(name):
                root = Path(tempfile.mkdtemp(dir=self.d))
                (root / "cpuacct").mkdir()
                card = "a\\nb\\n    lo: 9{0} 1 0 0 0 0 0 0 9{0} 1\\n  eth0:{0} 7 0 0 0 0 0 0 5000000 7\\n"  # what came in, and what went out
                (root / "net").write_text(card.format("1000000").replace("\\n", "\n"))
                cmd = pool.THREADS_CMD.replace("/sys/fs/cgroup", str(root)).replace("/proc/net/dev", f"{root}/net").replace(
                    "sleep 3", f"printf '{second}' > {root}/{name}; printf '{card.format('31000000')}' > {root}/net")
                out = subprocess.run(["sh", "-c", f"printf '{first}' > {root}/{name}; {cmd}"],
                                     capture_output=True, text=True, timeout=20).stdout
                if name == "nothing":
                    self.assertNotIn("threads", out)
                else:
                    self.assertRegex(out, r"^net 10\.00 threads 2\.0 gpu ")
                (root / "net").unlink()  # a kernel that does not say
                cmd = cmd.replace(f"{root}/net", f"{root}/nowhere/net")
                (root / "cpu.pressure").write_text("some avg10=9.00 avg60=45.01 avg300=1.00 total=5\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
                out = subprocess.run(["sh", "-c", f"printf '{first}' > {root}/{name}; {cmd}"],
                                     capture_output=True, text=True, timeout=20).stdout
                self.assertTrue(out.startswith("wait 45.01 " + ("" if name == "nothing" else "threads 2.0 gpu ")), out)

    def test_stamp_for_one_venue_prints_the_label_alone(self):
        # 2026-12-16: the whole report was passed as --label and vast refused it (over 256 characters)
        env = {"ANTIGRAVITY_CONVERSATION_ID": "6fcc085b-1111-2222-3333-444444444444"}
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h", "--venue", "vast", env=env)
        self.assertEqual(p.stdout, f"owner=camp-a;expires={NOW + 3600};.s-6fcc085b\n")
        self.assertEqual(pool.parse_vast_label(p.stdout.strip()), ("camp-a", NOW + 3600))
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h", "--venue", "nebius")
        self.assertEqual(p.stdout, f"pool-owner=camp-a,pool-expires={NOW + 3600}\n")

    def looks(self, *rows, month="2027-01"):
        """What the timer wrote down: (seconds ago, $/h, session, owner)."""
        log = self.d / f"state/compute-pool/use/{month}.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(json.dumps({"t": NOW - ago, "venue": "vast", "id": "1", "owner": owner, "session": session, "usd_h": usd, "threads": 8.0,
                                           "used": 8.0, "gpu": 0.0, "idle": False}) + "\n" for ago, usd, session, owner in rows) + '{"t": 17')
        return {"XDG_STATE_HOME": str(self.d / "state"), "CLAUDE_CODE_SESSION_ID": "d37d5842-1111"}

    def test_stamp_tells_a_chat_what_its_rentals_cost_in_the_last_day(self):
        stamp = ("stamp", "--owner", "camp-a", "--ttl", "1h", "--venue", "vast")
        label = f"owner=camp-a;expires={NOW + 3600};.s-d37d5842\n"
        day, new_year = range(900, 86400, 900), 1798761600  # a look every quarter of an hour, all day
        p = self.run_cli(*stamp, env=self.looks(*[(ago, 1.0, "d37d5842", "squares") for ago in day], *[(ago, 9.0, "eeeeeeee", "camp-a") for ago in day]))
        self.assertEqual(p.stdout, label)
        self.assertIn("this chat has rented for about $24 on vast.ai in the last 24 hours. Before you rent more", p.stderr, "its own, whatever it called them")
        for why, rows in (("under $20", [(ago, 0.8, "d37d5842", "camp-a") for ago in day]),
                          ("older than a day", [(ago + 85500, 50.0, "d37d5842", "camp-a") for ago in day]),
                          ("one look after a long gap stands for 20 minutes, not for the gap", [(80000, 25.0, "d37d5842", "camp-a"), (60, 25.0, "d37d5842", "camp-a")]),
                          ("nothing written down", [])):
            with self.subTest(why):
                p = self.run_cli(*stamp, env=self.looks(*rows))
                self.assertEqual((p.stdout, p.stderr), (label, ""))
        env = self.looks(*[(NOW - new_year + ago, 1.0, "d37d5842", "camp-a") for ago in day], month="2026-12")
        p = self.run_cli(*stamp, env={**env, "COMPUTE_POOL_NOW": str(new_year)})
        self.assertIn("this chat has rented for about $24", p.stderr, "the day before the first of a month is in another file")
        env = {**self.looks(*[(ago, 1.0, None, "camp-a") for ago in day]), "CLAUDE_CODE_SESSION_ID": ""}
        self.assertIn("camp-a has rented for about $24", self.run_cli(*stamp, env=env).stderr, "without a chat it goes by the owner")

    def test_the_line_about_money_stays_out_of_a_label(self):
        # 33 of 282 stamps in three days had 2>&1 on the line, some of them inside --label "$(...)"
        env = self.looks(*[(ago, 1.0, "d37d5842", "squares") for ago in range(900, 86400, 900)])
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h", "--venue", "vast", env=env, merged=True)
        self.assertEqual(p.stdout, f"owner=camp-a;expires={NOW + 3600};.s-d37d5842\n")
        for why, end in (("stderr is closed", "2>&-"), ("stderr is full", "2>/dev/full"), ("nobody reads stderr", "2> >(exec true)")):
            with self.subTest(why):
                p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h", "--venue", "vast", env=env, redirect=end)
                self.assertEqual((p.returncode, p.stdout), (0, f"owner=camp-a;expires={NOW + 3600};.s-d37d5842\n"))
        log = self.d / "state/compute-pool/use/2027-01.jsonl"
        log.write_bytes(b"\xff\xfe\n[1]\n3\n" + json.dumps({"t": NOW, "session": "d37d5842", "owner": "camp-a", "usd_h": 10 ** 400}).encode() + b"\n" + log.read_bytes())
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h", "--venue", "vast", env=env)
        self.assertEqual((p.returncode, p.stdout), (0, f"owner=camp-a;expires={NOW + 3600};.s-d37d5842\n"), "a broken record costs nobody a label")

    def test_prices_merges_vast_searches_that_return_different_machines(self):
        # vast answers each search with a different subset of machines: here only the fourth
        # and sixth searches return machine 80, under two offer ids (one per GPU slot)
        def offer(oid, machine, dph):
            return {"id": oid, "machine_id": machine, "gpu_name": "H100 SXM", "dph_total": dph,
                    "min_bid": 1.7, "reliability2": 0.99, "geolocation": "US"}
        dear, mid = offer(7, 70, 2.40), offer(10, 90, 2.0)
        for n in range(6):
            self.write(f"vast_od_{n}.json", [dear, mid] + ([offer(8, 80, 1.735)] if n == 3 else [])
                       + ([offer(9, 80, 1.735)] if n == 5 else []))
        p = self.run_cli("prices", "--gpu", "H100", "--venue", "vast", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        on_demand = [r for r in json.loads(p.stdout)["rows"] if r["tier"] == "on-demand"]
        # one row per machine: the twin offer 9 does not take a place in the top 3
        self.assertEqual([r["usd_per_gpu_hour"] for r in on_demand], [1.735, 2.0, 2.4])
        self.assertEqual((on_demand[0]["searches"], on_demand[0]["machines_seen"]), (6, 3))
        self.assertIn("6 of 6 searches merged, 3 machines seen", on_demand[0]["basis"])
        searches = [c for c in self.calls() if c[3:5] == ["search", "offers"]]
        self.assertEqual(len([c for c in searches if "gpu_arch" not in c[-1]]), 12)  # six per tier
        self.assertTrue(all(c[1:3] == ["--retry", "8"] for c in searches))
        # one search alone, as before the merge, misses the floor
        for f in self.d.glob("pass_*"):
            f.unlink()
        p = self.run_cli("prices", "--gpu", "H100", "--venue", "vast", "--json",
                         env={"COMPUTE_POOL_VAST_PASSES": "1"})
        one = [r for r in json.loads(p.stdout)["rows"] if r["tier"] == "on-demand"]
        self.assertEqual([r["usd_per_gpu_hour"] for r in one], [2.0, 2.4])

    def test_prices_reports_vast_searches_lost_to_the_rate_limit(self):
        for n in (1, 4):
            (self.d / f"fail_od_{n}").touch()
        for n in range(6):
            (self.d / f"fail_bid_{n}").touch()
        p = self.run_cli("prices", "--gpu", "H100", "--venue", "vast", "--json")
        out = json.loads(p.stdout)
        on_demand = [r for r in out["rows"] if r["tier"] == "on-demand"]
        self.assertEqual([r["searches"] for r in on_demand], [4, 4])  # merged what answered
        self.assertIn("4 of 6 searches merged", on_demand[0]["basis"])
        self.assertFalse([r for r in out["rows"] if r["tier"] == "interruptible"])
        self.assertEqual(p.returncode, 1)  # a tier with no answer is a failed read, not an empty market
        self.assertEqual(len(out["errors"]), 1)
        self.assertIn("vast interruptible", out["errors"][0])
        self.assertIn("429", out["errors"][0])

    def test_prices_for_a_gpu_nebius_does_not_rent(self):
        p = self.run_cli("prices", "--gpu", "RTX4090", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        out = json.loads(p.stdout)
        self.assertEqual({r["venue"] for r in out["rows"]}, {"vast"})
        self.assertIn("gpu_name in [RTX_4090]", (self.d / "last_query.txt").read_text())

    def test_prices_nebius_read_failure_is_exit_1(self):
        p = self.run_cli("prices", "--gpu", "H100", env={"COMPUTE_POOL_NEBIUS_SPOT_URL": (self.d / "nope.json").as_uri()})
        self.assertEqual(p.returncode, 1)
        self.assertIn("READ FAILED  nebius spot-price", p.stderr)
        self.assertIn("vast", p.stdout)


FAKE_AZURE_HELPER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["azure-helper"] + (a[:1] if a[:1] == ["--exec"] else a)) + "\\n")
    if a[:1] == ["--exec"]:
        os.environ["PATH"] = str(d / "azure-bin") + os.pathsep + os.environ["PATH"]
        os.execvp(a[1], a[1:])
    elif a[:2] == ["tag", "list"]:
        rid = a[a.index("--resource-id") + 1]
        recheck = json.loads((d / "az_recheck.json").read_text()) if (d / "az_recheck.json").exists() else {}
        recheck = {k.lower(): v for k, v in recheck.items()}
        if rid.lower() in recheck:
            tags = recheck[rid.lower()]
        else:
            # Azure matches ids without regard to case
            items = json.loads((d / "az_groups.json").read_text()) + json.loads((d / "az_resources.json").read_text())
            hit = [i for i in items if i["id"].lower() == rid.lower()]
            tags = hit[0].get("tags") or {} if hit else None
        if tags is None:
            print(f"ERROR: (ResourceNotFound) The Resource '{rid}' was not found.", file=sys.stderr)
            sys.exit(3)
        print(json.dumps({"name": "default", "properties": {"tags": tags}}))
    else:
        print("ok")
''')

FAKE_AZ = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["az"] + a) + "\\n")
    url = a[a.index("--url") + 1] if a[0] == "rest" else ""
    if a[0] in ("vm", "disk", "resource"):  # the real helper's default resource group, which holds no machine
        print("[]"); sys.exit(0)
    name = "groups" if a[0] == "group" else next(n for n, path in (("vms", "/virtualMachines?"), ("disks", "/disks?"), ("resources", "/resources?")) if path in url)
    if os.environ.get("FAKE_AZ_FAIL") == name:
        print("ERROR: (AuthorizationFailed) no read access", file=sys.stderr); sys.exit(1)
    items = json.loads((d / f"az_{name}.json").read_text())
    if a[0] == "rest":
        assert url.startswith("https://management.azure.com/subscriptions/{subscriptionId}/"), url
        if name in ("vms", "disks"):  # files hold what `az vm list -d` prints; Azure nests it, and says the power state apart
            top = ("id", "name", "location", "tags")
            items = [{**{k: i.get(k) for k in top}, "properties": {k: v for k, v in i.items() if k not in top}} for i in items]
        if name == "vms":
            for i in items:
                power = i["properties"].pop("powerState", None)
                if "statusOnly=true" in url:
                    i["properties"] = {"instanceView": {"statuses": [{"code": "ProvisioningState/succeeded", "displayStatus": "Provisioning succeeded"},
                                                                     {"code": "PowerState/x", "displayStatus": power}]}}
        page = int(url.split("page=")[1]) if "page=" in url else 0  # one item a page
        items = {"value": items[page:page + 1], "nextLink": f"{url.split('&page=')[0]}&page={page + 1}" if page + 1 < len(items) else None}
    print(json.dumps(items))
''')

SUB = "/subscriptions/00000000-0000-4000-8000-000000000000"


def az_id(group, rtype=None, name=None):
    return f"{SUB}/resourceGroups/{group}" + (f"/providers/{rtype}/{name}" if rtype else "")


def az_price(size, sku_suffix, price, region="eastus", windows=False):
    return {"armSkuName": size, "skuName": f"{size}{sku_suffix}", "armRegionName": region, "retailPrice": price,
            "productName": f"Series {'Windows' if windows else 'Linux'}", "type": "Consumption"}


class AzureAdapter(unittest.TestCase):
    """The Azure adapter alone: a fake venue tool (`--exec`, tag reads and writes, deletes)
    and a fake `az` for the listing; nothing reaches Azure."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-azure-")
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        (self.d / "azure-bin").mkdir()
        for path, body in ((self.d / "azure-helper", FAKE_AZURE_HELPER), (self.d / "azure-bin/az", FAKE_AZ)):
            path.write_text(body)
            path.chmod(0o755)
        self.write("pool.json", {"venues": [
            {"name": "azure", "state": "wired", "adapter": "azure", "tool": str(self.d / "azure-helper"),
             "regions": ["eastus"], "credit": [{"what": "sponsorship", "usd": 200, "as_of": "2027-01-10"}]}]})
        self.rental = f"pool-camp-a-{NOW - 60}"
        self.vm = az_id(self.rental.upper(), "Microsoft.Compute/virtualMachines", "gpu1")
        self.stray = az_id("shared-rg", "Microsoft.Compute/virtualMachines", "stray")
        self.ip = az_id("shared-rg", "Microsoft.Network/publicIPAddresses", "ip1")
        self.disk = az_id("shared-rg", "Microsoft.Compute/disks", "data1")
        expired = {"pool-owner": "camp-a", "pool-expires": str(NOW - 60), "pool-session": "abcdef12"}
        self.write("az_groups.json", [
            {"id": az_id(self.rental), "name": self.rental, "location": "eastus", "tags": expired,
             "properties": {"provisioningState": "Succeeded"}},
            {"id": az_id("pool-camp-b-1"), "name": "pool-camp-b-1", "location": "eastus",
             "tags": {"pool-owner": "camp-b", "pool-expires": str(NOW + 3600)},
             "properties": {"provisioningState": "Succeeded"}},
            {"id": az_id("shared-rg"), "name": "shared-rg", "location": "eastus", "tags": {"managed-by": "x"},
             "properties": {"provisioningState": "Succeeded"}},
        ])
        self.write("az_resources.json", [
            {"id": self.vm, "name": "gpu1", "type": "Microsoft.Compute/virtualMachines", "location": "eastus",
             "resourceGroup": self.rental.upper(), "tags": None},
            {"id": az_id(self.rental, "Microsoft.Compute/disks", "gpu1_os"), "name": "gpu1_os",
             "type": "Microsoft.Compute/disks", "location": "eastus", "resourceGroup": self.rental, "tags": {}},
            {"id": self.stray, "name": "stray", "type": "Microsoft.Compute/virtualMachines", "location": "westus",
             "resourceGroup": "shared-rg", "tags": None},
            {"id": self.ip, "name": "ip1", "type": "Microsoft.Network/publicIPAddresses", "location": "eastus",
             "resourceGroup": "shared-rg", "tags": {"pool-owner": "camp-c", "pool-expires": str(NOW - 5)}},
            {"id": self.disk, "name": "data1", "type": "Microsoft.Compute/disks", "location": "eastus",
             "resourceGroup": "shared-rg", "tags": {"pool-owner": "camp-c", "pool-expires": str(NOW + 600)}},
            {"id": az_id("shared-rg", "Microsoft.Network/virtualNetworks", "vnet"), "name": "vnet",
             "type": "Microsoft.Network/virtualNetworks", "location": "eastus", "resourceGroup": "shared-rg"},
        ])
        self.write("az_vms.json", [
            {"id": self.vm, "hardwareProfile": {"vmSize": "Standard_NC24ads_A100_v4"}, "priority": "Spot",
             "powerState": "VM running", "timeCreated": "2027-01-15T07:00:00.1234567+00:00"},
            {"id": self.stray.upper(), "hardwareProfile": {"vmSize": "Standard_D2as_v5"}, "priority": None,
             "powerState": "VM deallocated"},
        ])
        self.write("az_disks.json", [
            {"id": az_id(self.rental, "Microsoft.Compute/disks", "gpu1_os"), "diskSizeGB": 30, "diskState": "Attached"},
            {"id": self.disk, "diskSizeGB": 256, "diskState": "Unattached", "timeCreated": "2027-01-15T06:00:00Z"},
        ])

    def write(self, name, value):
        (self.d / name).parent.mkdir(parents=True, exist_ok=True)
        (self.d / name).write_text(json.dumps(value))

    def run_cli(self, *args, env=None):
        e = {"PATH": os.environ["PATH"], "HOME": str(self.d), "FAKE_DIR": str(self.d),
             "COMPUTE_POOL_FILE": str(self.d / "pool.json"), "COMPUTE_POOL_NOW": str(NOW),
             "COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "absent.json").as_uri(),  # never the public list: it takes ten questions a minute
             "COMPUTE_POOL_LOCK": str(self.d / "label.lock")}
        e.update(env or {})
        return subprocess.run([str(CLI), *args], check=False, capture_output=True, text=True, env=e, timeout=60)

    def calls(self):
        log = self.d / "calls.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def destroy_calls(self):
        return [c for c in self.calls() if "delete" in c]

    def test_ls_lists_rental_groups_as_one_row_and_flags_strays(self):
        p = self.run_cli("ls", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = {r["id"]: r for r in json.loads(p.stdout)["resources"]}
        group = rows[az_id(self.rental)]
        self.assertEqual((group["kind"], group["flag"], group["owner"], group["session"]),
                         ("group", "EXPIRED", "camp-a", "abcdef12"))
        # the VM is matched to its group although Azure upper-cased the group name in its id
        self.assertEqual(group["what"], "resource group: vm Standard_NC24ads_A100_v4 Spot, disk 30 GiB")
        self.assertNotIn(self.vm, rows)
        self.assertEqual(rows[az_id("pool-camp-b-1")]["what"], "resource group: nothing billable")
        self.assertEqual(rows[az_id("pool-camp-b-1")]["flag"], "")
        stray = rows[self.stray]
        self.assertEqual((stray["kind"], stray["flag"], stray["state"], stray["what"]),
                         ("vm", "UNLABELLED", "VM deallocated", "vm Standard_D2as_v5"))
        self.assertEqual((rows[self.ip]["kind"], rows[self.ip]["flag"]), ("ip", "EXPIRED"))
        self.assertEqual((rows[self.disk]["what"], rows[self.disk]["flag"]), ("disk 256 GiB", ""))
        self.assertEqual(rows[self.disk]["started"], NOW - 2 * 3600)
        # the shared group, the network and the second rental's absent VM add no rows
        self.assertEqual(len(rows), 5)
        # one sign-in: the helper runs once, with --exec. No call per group: 20 groups took over two minutes
        self.assertEqual([c for c in self.calls() if c[0] == "azure-helper"], [["azure-helper", "--exec"]])
        self.assertNotIn(self.rental, str(self.calls()).lower())

    def test_ls_read_failure_is_exit_1_with_the_rest_printed(self):
        p = self.run_cli("ls", "--json", env={"FAKE_AZ_FAIL": "vms"})
        self.assertEqual(p.returncode, 1)
        out = json.loads(p.stdout)
        self.assertTrue(any("no read access" in e for e in out["errors"]), out["errors"])
        self.assertIn(self.ip, {r["id"] for r in out["resources"]})

    def test_ls_says_when_a_machine_in_a_group_is_switched_off(self):
        # 2026-12-27: a deallocated VM with 13 days left read as a machine without a price
        vms = json.loads((self.d / "az_vms.json").read_text())
        vms[0]["powerState"] = "VM deallocated"
        self.write("az_vms.json", vms)
        rows = {r["id"]: r for r in json.loads(self.run_cli("ls", "--json").stdout)["resources"]}
        self.assertEqual(rows[az_id(self.rental)]["what"], "resource group: vm Standard_NC24ads_A100_v4 Spot (switched off), disk 30 GiB")

    def test_without_the_group_list_no_loose_resource_can_be_swept(self):
        # a rental group renewed to the future, its VM still carrying the stamp's past expiry:
        # without the group list that VM would read as a loose, expired resource
        groups = json.loads((self.d / "az_groups.json").read_text())
        groups[0]["tags"]["pool-expires"] = str(NOW + 3600)
        self.write("az_groups.json", groups)
        resources = json.loads((self.d / "az_resources.json").read_text())
        resources[0]["tags"] = {"pool-owner": "camp-a", "pool-expires": str(NOW - 60)}
        self.write("az_resources.json", resources)
        p = self.run_cli("sweep", "--apply", "--json", env={"FAKE_AZ_FAIL": "groups"})
        self.assertEqual(p.returncode, 1)
        out = json.loads(p.stdout)
        self.assertEqual(self.destroy_calls(), [])
        self.assertEqual(out["expired"], [])
        self.assertTrue(any("cannot be told from a loose one" in e for e in out["errors"]), out["errors"])

    def test_sweep_keeps_a_loose_resource_whose_group_became_a_rental_group(self):
        self.write("az_recheck.json", {az_id("shared-rg"): {"pool-owner": "camp-c", "pool-expires": str(NOW + 600)}})
        p = self.run_cli("sweep", "--apply", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn(self.ip, json.dumps(self.destroy_calls()))
        kept = {r["id"]: r["result"] for r in json.loads(p.stdout)["skipped"]}
        self.assertIn("inside the rental group", kept[self.ip])

    def test_sweep_dry_run_deletes_nothing(self):
        p = self.run_cli("sweep")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.destroy_calls(), [])
        self.assertIn(f"would destroy: azure group {az_id(self.rental)}", p.stdout)
        self.assertIn(f"left alone, no owner/expiry label: azure vm {self.stray}", p.stdout)

    def test_sweep_apply_deletes_the_expired_group_whole_then_loose_resources(self):
        p = self.run_cli("sweep", "--apply", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        destroys = self.destroy_calls()
        self.assertEqual(destroys, [
            ["azure-helper", "group", "delete", "--name", self.rental, "--yes", "--no-wait"],
            ["azure-helper", "resource", "delete", "--ids", self.ip],
        ])
        flat = json.dumps(destroys)
        for untouchable in (self.stray, self.disk, "pool-camp-b-1", self.vm):
            self.assertNotIn(untouchable, flat)
        calls = self.calls()
        for destroy, rid in zip(destroys, (az_id(self.rental), self.ip)):
            self.assertEqual(calls[calls.index(destroy) - 1], ["azure-helper", "tag", "list", "--resource-id", rid,
                                                                 "-o", "json"])

    def test_sweep_apply_keeps_what_was_renewed_or_gone_since_the_listing(self):
        self.write("az_recheck.json", {
            az_id(self.rental): {"pool-owner": "camp-a", "pool-expires": str(NOW + 3600)},
            self.ip: None,
        })
        p = self.run_cli("sweep", "--apply", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.destroy_calls(), [])
        kept = {r["id"]: r["result"] for r in json.loads(p.stdout)["skipped"]}
        self.assertIn("relabelled", kept[az_id(self.rental)])
        self.assertEqual(kept[self.ip], "gone before the delete")

    def test_sweep_grace_leaves_a_group_that_expired_a_minute_ago(self):
        p = self.run_cli("sweep", "--apply", "--grace", "30m", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.destroy_calls(), [])
        self.assertEqual({r["id"] for r in json.loads(p.stdout)["in_grace"]}, {az_id(self.rental), self.ip})

    def test_label_merges_owner_and_expiry_without_its_own_session(self):
        p = self.run_cli("label", "azure", self.stray, "--owner", "camp-z", "--ttl", "2h",
                         env={"CLAUDE_CODE_SESSION_ID": "ffffeeee-0000-4000-8000-000000000000"})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.calls(), [
            ["azure-helper", "tag", "list", "--resource-id", az_id("shared-rg"), "-o", "json"],
            ["azure-helper", "tag", "update", "--resource-id", self.stray, "--operation", "Merge", "--tags",
             "pool-owner=camp-z", f"pool-expires={NOW + 7200}"]])

    def test_label_refuses_a_resource_inside_a_rental_group_and_names_the_group(self):
        p = self.run_cli("label", "azure", self.vm, "--owner", "camp-a", "--ttl", "3h")
        self.assertEqual(p.returncode, 2)
        self.assertIn(f"compute-pool label azure {az_id(self.rental.upper())} --owner camp-a --ttl 3h", p.stderr)
        self.assertEqual([c for c in self.calls() if "update" in c], [])

    def test_stamp_gives_each_rental_its_own_group(self):
        names = set()
        for _ in range(2):
            p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "3h", "--json")
            self.assertEqual(p.returncode, 0, p.stderr)
            names.add(json.loads(p.stdout)["azure_group"])
        self.assertEqual(len(names), 2, names)
        for name in names:
            self.assertRegex(name, rf"^pool-camp-a-{NOW + 3 * 3600}-[0-9a-f]{{6}}$")

    def test_stamp_prints_a_tagged_rental_group_and_spot_vm_flags(self):
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "3h",
                         env={"CLAUDE_CODE_SESSION_ID": "abcdef12-0000-4000-8000-000000000000"})
        self.assertEqual(p.returncode, 0, p.stderr)
        tags = f"--tags pool-owner=camp-a pool-expires={NOW + 3 * 3600} pool-session=abcdef12"
        group = p.stdout.split("az group create --name ")[1].split()[0]
        self.assertRegex(group, rf"^pool-camp-a-{NOW + 3 * 3600}-[0-9a-f]{{6}}$")
        self.assertIn(f"az group create --name {group} --location <region> {tags}", p.stdout)
        self.assertIn(f"az vm create --resource-group {group} ... {tags} --priority Spot --eviction-policy Delete",
                      p.stdout)
        self.assertIn(f"az group delete --name {group} --yes --no-wait", p.stdout)
        # what stamp writes, ls reads back
        owner, expires = pool.parse_nebius_labels(dict(t.split("=") for t in tags.split()[1:]))
        self.assertEqual((owner, expires), ("camp-a", NOW + 3 * 3600))

    def test_prices_per_gpu_linux_spot_and_on_demand_in_the_venue_regions(self):
        page2 = self.d / "prices2.json"
        page2.write_text(json.dumps({"Items": [
            az_price("Standard_NC48ads_A100_v4", " Spot", 1.357541),
            az_price("Standard_NC24ads_A100_v4", " Spot", 0.5, region="westus"),
        ], "NextPageLink": None}))
        self.write("prices1.json", {"Items": [
            az_price("Standard_NC24ads_A100_v4", " Spot", 0.67877),
            az_price("Standard_NC24ads_A100_v4", " Spot", 0.88279, windows=True),
            az_price("Standard_NC24ads_A100_v4", " Low Priority", 0.4),
            az_price("Standard_NC24ads_A100_v4", "", 3.673),
            az_price("Standard_NC24ads_A100_v9", " Spot", 0.1),
        ], "NextPageLink": page2.as_uri()})
        p = self.run_cli("prices", "--gpu", "A100", "--json",
                         env={"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "prices1.json").as_uri()})
        self.assertEqual(p.returncode, 0, p.stderr)
        rows = [(r["tier"], r["gpu"].split()[0], r["usd_per_gpu_hour"], r["vcpus"], r["where"],
                 r["usd_per_vm_hour"], r["max_price"])
                for r in json.loads(p.stdout)["rows"]]
        # max_price rounds up to Azure's five decimals: a ceiling under the price is refused
        self.assertEqual(rows, [
            ("spot", "Standard_NC24ads_A100_v4", 0.6788, 24, "eastus", 0.67877, 0.67877),
            ("spot", "Standard_NC48ads_A100_v4", 0.6788, 48, "eastus", 1.357541, 1.35755),
            ("on-demand", "Standard_NC24ads_A100_v4", 3.673, 24, "eastus", 3.673, None),
        ])

    def test_duration_compares_whole_vms_before_truncating(self):
        self.write("prices1.json", {"Items": [az_price("Standard_NC48ads_A100_v4", " Spot", 1.2),
                                                az_price("Standard_NC24ads_A100_v4", " Spot", 0.8)]})
        p = self.run_cli("prices", "--gpu", "A100", "--limit", "1", "--duration", "2h", "--json",
                         env={"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "prices1.json").as_uri()})
        self.assertEqual(p.returncode, 0, p.stderr)
        row, = json.loads(p.stdout)["rows"]
        self.assertEqual((row["usd_per_vm_hour"], row["run_usd"]), (0.8, 1.6))

    def test_cpu_credit_reports_a_shortfall_for_a_long_run(self):
        p = self.run_cli("prices", "--cores", "50", "--duration", "6d", env=self.cpu_venue())
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Full run not covered by known credit", p.stdout)
        self.assertIn("run estimate $239.616", p.stdout)

    def test_prices_rate_limit_names_the_retry_and_exits_1(self):
        p = self.run_cli("prices", "--gpu", "H100", "--json",
                         env={"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "absent.json").as_uri()})
        self.assertEqual(p.returncode, 1)
        self.assertIn("azure retail prices", json.dumps(json.loads(p.stdout)["errors"]))

    def test_prices_for_a_family_azure_does_not_rent_reads_nothing(self):
        p = self.run_cli("prices", "--gpu", "RTX4090", "--json",
                         env={"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "absent.json").as_uri()})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["rows"], [])

    def cpu_venue(self, **more):
        self.write("pool.json", {"venues": [
            {"name": "azure", "state": "wired", "adapter": "azure", "tool": str(self.d / "azure-helper"),
             "cpu_only": True, "regions": ["eastus"], "cpu_regions": ["centralindia", "eastus2"],
             "missing": ["GPU quota"],
             "credit": [{"what": "sponsorship", "usd": 200, "as_of": "2027-01-10"},
                        {"what": "lapsed", "usd": 500, "expires": "2027-01-01", "as_of": "2026-12-01"}], **more}]})
        self.write("cpu.json", {"Items": [
            az_price("Standard_D64als_v6", "", 2.9, region="eastus2"),
            az_price("Standard_D64als_v6", "", 1.664, region="centralindia"),
            az_price("Standard_D64as_v6", "", 1.875, region="centralindia"),
            az_price("Standard_D64als_v6", " Spot", 0.3, region="centralindia"),
            az_price("Standard_D64als_v6", " Low Priority", 0.3, region="centralindia"),
            az_price("Standard_D64als_v6", "", 0.9, region="centralindia", windows=True),
            az_price("Standard_D64als_v6", "", 0.5, region="mars"),
        ], "NextPageLink": None})
        return {"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "cpu.json").as_uri()}

    def test_cpu_prices_offer_the_credit_as_hours_of_the_cheapest_size_that_fits(self):
        env = self.cpu_venue()
        p = self.run_cli("prices", "--cores", "50", "--json", env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        got = json.loads(p.stdout)["free_credit_options"]
        # expired credit is not counted
        self.assertEqual([(o["size"], o["region"], o["threads"], o["usd_per_hour"], o["credit_left_usd"], o["hours_left"])
                          for o in got], [("Standard_D64als_v6", "centralindia", 64, 1.664, 200, 120.2)])
        text = self.run_cli("prices", "--cores", "64", "--mem", "200G", env=env).stdout
        self.assertIn("Free while the credit lasts: azure, 64 threads (Standard_D64as_v6 in centralindia, AMD EPYC 9004, "
                      "256 GB) use $1.88 an hour of the $200.00 on file (read 2027-01-10; use since then is not counted), "
                      "about 106.7 h", text)
        # a job short on memory at its own thread count gets the next size up
        got = json.loads(self.run_cli("prices", "--cores", "8", "--mem", "200G", "--json", env=env).stdout)
        self.assertEqual([(o["size"], o["mem_gb"]) for o in got["free_credit_options"]], [("Standard_D64as_v6", 256)])

    def test_cpu_prices_read_nothing_when_azure_cannot_cover_the_job(self):
        self.cpu_venue()
        absent = {"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "absent.json").as_uri()}
        for need in (["--cores", "96"], ["--cores", "64", "--mem", "300G"]):
            p = self.run_cli("prices", *need, "--json", env=absent)
            self.assertEqual((p.returncode, json.loads(p.stdout)["free_credit_options"]), (0, []), p.stderr)
        self.assertEqual(self.run_cli("prices", "--cores", "64", env=absent).returncode, 1)
        self.cpu_venue(credit=[])
        self.assertEqual(self.run_cli("prices", "--cores", "64", env=absent).returncode, 0)

    def test_ls_gives_each_running_machine_its_list_price(self):
        self.write("az_resources.json", [])  # a new machine can be missing there; the machine list has it
        self.write("az_disks.json", [])
        self.write("az_vms.json", [
            {"id": self.vm, "name": "a", "location": "eastus", "powerState": "VM running", "hardwareProfile": {"vmSize": "Standard_D64als_v6"}},
            {"id": self.vm + "2", "name": "b", "location": "westus", "powerState": "VM running", "hardwareProfile": {"vmSize": "Standard_D8als_v6"}},
            {"id": self.vm + "3", "name": "c", "location": "eastus", "powerState": "VM deallocated", "hardwareProfile": {"vmSize": "Standard_D64als_v6"}}])
        self.write("list.json", {"Items": [az_price("Standard_D64als_v6", "", 2.5), az_price("Standard_D64als_v6", " Spot", 0.4),
                                           az_price("Standard_D64als_v6", " Low Priority", 0.3), az_price("Standard_D64als_v6", "", 5.0, windows=True)]})
        listed = {"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "list.json").as_uri()}
        group = lambda env: next(r for r in json.loads(self.run_cli("ls", "--json", env=env).stdout)["resources"] if r["label"] == self.rental)
        # westus has no price in the list, so its 8 threads are estimated; the stopped one costs nothing
        self.assertAlmostEqual(group(listed)["usd_per_hour"], 2.5 + 8 * pool.azure_jobs.THREAD_USD)
        gone = {"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "absent.json").as_uri()}
        self.assertAlmostEqual(group(gone)["usd_per_hour"], 2.5 + 8 * pool.azure_jobs.THREAD_USD, msg="a price is kept")

    def test_a_price_that_does_not_come_leaves_the_last_one_or_a_guess_that_is_not_too_low(self):
        jobs, vm = pool.azure_jobs, lambda size: {"location": "eastus", "powerState": "VM running", "hardwareProfile": {"vmSize": size}}
        self.write(".cache/compute-pool/azure-vm-prices.json", {"Standard_D64als_v6|eastus|Regular": [2.5, 1.0]})  # from 1970
        for answer in (http.client.IncompleteRead(b"{"), http.client.BadStatusLine("x"), TimeoutError(), ValueError()):
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.d / ".cache")}), \
                    mock.patch.object(jobs.urllib.request, "urlopen", side_effect=answer) as asked:
                got = [v["usd_per_hour"] for v in jobs.price([vm("Standard_D64als_v6"), vm("Standard_D8als_v6"), vm("Standard_NC6s_v3")])]
            self.assertEqual((asked.call_count, got), (1, [2.5, round(8 * jobs.THREAD_USD, 3), round(6 * jobs.GPU_THREAD_USD, 3)]))

    def test_what_a_machine_may_still_use(self):
        jobs, hour = pool.azure_jobs, 3600
        def used(expires, up, state="Succeeded", power="VM running", more=()):
            group = {"name": "pool-a", "tags": {"pool-expires": str(expires)} if expires else {}, "properties": {"provisioningState": state}}
            vm = {"resourceGroup": "POOL-A", "location": "eastus", "powerState": power, "timeCreated": pool.iso(NOW - up).replace(" ", "T") if up else None}
            with mock.patch.dict(os.environ, {"COMPUTE_POOL_NOW": str(NOW)}), mock.patch.object(jobs, "groups", return_value=[group, *more]), \
                    mock.patch.object(jobs, "machines", return_value=[vm]), mock.patch.object(jobs, "_size", return_value=("Standard_D10x", "eastus", "Regular")), \
                    mock.patch.object(jobs.urllib.request, "urlopen", side_effect=OSError), mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.d)}):
                held = jobs.committed()
            return round(held["usd"] / (10 * jobs.THREAD_USD)), held["machines"], held["jobs"]  # hours at its rate
        for case, hours in (((NOW + 9 * hour, hour), 10), ((NOW - hour, 2 * hour), 2), ((None, 3 * hour), 27), ((NOW + hour, 90 * hour), 25),
                            ((NOW + hour, None), 25), ((NOW + 9 * hour, hour, "Deleting"), 1), ((NOW + 9 * hour, hour, "Succeeded", "VM stopped"), 10),
                            ((NOW + 9 * hour, hour, "Succeeded", None), 10)):
            self.assertEqual(used(*case), (hours, 1, 0), case)
        self.assertEqual(used(NOW + 9 * hour, hour, power="VM deallocated"), (0, 0, 0), "a deallocated machine bills no hours")
        job = lambda n, state: {"name": n, "tags": {"pool-job": n, "pool-usd": "7"}, "properties": {"provisioningState": state}}
        self.assertEqual(used(NOW - 60, 1, more=(job("j1", "Succeeded"), job("j2", "Deleting"))), (10, 1, 1), "$7 at $0.70 an hour; the deleted job is not counted")

    def test_a_cpu_only_venue_prices_no_gpu_and_says_what_is_missing(self):
        self.cpu_venue()
        p = self.run_cli("prices", "--gpu", "H100", env={"COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "absent.json").as_uri()})
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("credit not spendable on GPUs yet at azure [wired]: $200.00 sponsorship", p.stdout)
        self.assertIn("missing: GPU quota", p.stdout)
        self.cpu_venue(credit=[])
        self.assertIn("no GPUs yet at azure [wired] -- missing: GPU quota", self.run_cli("prices", "--gpu", "H100").stdout)
        self.cpu_venue(cpu_only="yes")
        self.assertEqual(self.run_cli("status").returncode, 2)

    def test_prices_url_names_every_size_of_the_family_and_each_region(self):
        url = pool.azure_prices_url(pool.azure_sizes_for("a100", "a100"), ["eastus", "westus3"])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["$filter"][0]
        for size in ("Standard_NC24ads_A100_v4", "Standard_NC48ads_A100_v4", "Standard_NC96ads_A100_v4",
                     "Standard_ND96asr_v4", "Standard_ND96amsr_A100_v4"):
            self.assertIn(f"armSkuName eq '{size}'", query)
        self.assertNotIn("H100", query)
        self.assertIn("(armRegionName eq 'eastus' or armRegionName eq 'westus3')", query)
        self.assertIn("priceType eq 'Consumption'", query)


FAKE_MODAL_HELPER = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    if a[:1] == ["--exec"]:
        os.environ["PATH"] = str(d / "modal-bin") + os.pathsep + os.environ["PATH"]
        os.execvp(a[1], a[1:])
    os.execv(str(d / "modal-bin/modal"), ["modal", *a])
''')

FAKE_MODAL = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["modal"] + a) + "\\n")
    if a[:2] == ["app", "stop"]:
        print("stopped"); sys.exit(0)
    if a[:2] == ["environment", "list"]:
        print(json.dumps([{"name": "main"}, {"name": "dev"}])); sys.exit(0)
    name = {"rates": "rates", "summary": "summary", "list": "apps"}[a[1]]
    if os.environ.get("FAKE_MODAL_FAIL") == name:
        print("Error: token refused", file=sys.stderr); sys.exit(1)
    if name == "apps" and a[a.index("--env") + 1] == "dev":
        dev = d / "modal_dev.json"
        print(dev.read_text() if dev.exists() else "[]"); sys.exit(0)
    seen = d / f"modal_{name}.seen"
    later = d / f"modal_{name}_later.json"
    print((later if later.exists() and seen.exists() else d / f"modal_{name}.json").read_text())
    seen.touch()
''')


class ModalAdapter(unittest.TestCase):
    write = ComputePoolCLI.write
    run_cli = ComputePoolCLI.run_cli
    calls = ComputePoolCLI.calls

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-modal-")
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        (self.d / "modal-bin").mkdir()
        for path, body in ((self.d / "modal-helper", FAKE_MODAL_HELPER), (self.d / "modal-bin/modal", FAKE_MODAL)):
            path.write_text(body)
            path.chmod(0o755)
        self.venue()
        self.use(credits=-2.5)
        self.write("modal_rates.json", {
            "cpu_hour_cost": "0.0473", "mem_gib_hour_cost": "0.008", "gpu_hour_cost_h100": "4.29",
            "gpu_hour_cost_a100_40gb": "2.19", "gpu_hour_cost_a100_80gb": "2.69", "gpu_hour_cost_rtx6000": "3.39",
            "gpu_hour_cost_a10g": "0.99"})
        self.expired = f"pool-camp-a-{NOW - 600}-sabcdef12"
        self.write("modal_apps.json", [
            self.app("ap-live", f"pool-camp-b-{NOW + 600}", tasks="2"),
            self.app("ap-old", self.expired),
            self.app("ap-free", "my-experiment"),
            self.app("ap-idle", "a-service", state="deployed", tasks="0"),
            self.app("ap-serving", "a-service-2", state="deployed"),
            self.app("ap-done", self.expired, state="stopped", tasks="0"),
        ])

    def venue(self, **more):
        self.write("pool.json", {"venues": [
            {"name": "modal", "state": "wired", "adapter": "modal", "tool": str(self.d / "modal-helper"),
             "monthly_credit_usd": 30, "credit": [], **more}]})

    def use(self, credits):
        self.write("modal_summary.json", {"billed_cost": "0.00", "adjustments": {"credits": str(credits)}})

    @staticmethod
    def app(app_id, name, state="ephemeral (detached)", tasks="1"):
        return {"app_id": app_id, "description": name, "state": state, "tasks": tasks,
                "created_at": "2027-01-15T07:00:00+00:00", "stopped_at": None}

    def test_status_reads_what_is_left_of_the_monthly_credit(self):
        p = self.run_cli("status", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        credit = json.loads(p.stdout)["venues"][0]["credit"]
        self.assertEqual([(c["what"], c["usd"]) for c in credit], [("free credit left this month, of $30", 27.5)])
        self.use(credits=-31)
        self.assertEqual(json.loads(self.run_cli("status", "--json").stdout)["venues"][0]["credit"][0]["usd"], 0)
        self.venue(monthly_credit_usd=None)
        self.assertIn("credit used this month: $31.00", self.run_cli("status").stdout)
        self.assertEqual(self.run_cli("status", env={"FAKE_MODAL_FAIL": "summary"}).returncode, 1)
        self.venue(monthly_credit_usd="30")
        self.assertEqual(self.run_cli("status").returncode, 2)

    def test_prices_put_the_live_credit_first_and_match_the_family(self):
        p = self.run_cli("prices", "--gpu", "H100")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("Spend credit before cash: modal holds $27.50 free credit left this month, of $30", p.stdout)
        self.assertIn("$  4.290/h  modal    serverless    H100  any region  CREDIT ON FILE", p.stdout)
        for gpu, want in (("A100", [2.19, 2.69]), ("A10", [0.99]), ("RTX PRO 6000", [3.39]), ("H200", [])):
            rows = json.loads(self.run_cli("prices", "--gpu", gpu, "--json").stdout)["rows"]
            self.assertEqual([r["usd_per_gpu_hour"] for r in rows], want, gpu)

    def test_gpu_only_price_is_not_a_covered_run(self):
        self.use(credits=-25.70)
        p = self.run_cli("prices", "--gpu", "H100", "--duration", "1h", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        row, = json.loads(p.stdout)["rows"]
        self.assertEqual(row["run_usd"], 4.29)
        self.assertFalse(row["credit_covers_estimate"])

    def test_prices_with_the_credit_used_up_offer_no_credit(self):
        self.use(credits=-30)
        out = self.run_cli("prices", "--gpu", "H100").stdout
        self.assertNotIn("CREDIT ON FILE", out)
        self.assertIn("this month's free credit is used up", out)
        self.assertEqual(json.loads(self.run_cli("prices", "--cores", "64", "--json").stdout)["free_credit_options"], [])

    def test_a_typed_grant_counts_beside_the_monthly_credit(self):
        grant = {"what": "startup grant", "usd": 500, "as_of": "2027-01-02"}
        self.venue(credit=[grant])
        self.assertIn("modal holds $27.50 free credit left this month, of $30 (as of 2027-01-15); $500.00 startup grant",
                      self.run_cli("prices", "--gpu", "H100").stdout)
        self.assertIn("of the $527.50 on file (read 2027-01-02; use since then is not counted), about",
                      self.run_cli("prices", "--cores", "64").stdout)
        self.use(credits=-30)
        out = self.run_cli("prices", "--gpu", "H100").stdout
        self.assertIn("modal holds $500.00 startup grant", out)
        self.assertNotIn("used up", out)

    def test_renamed_rates_are_an_error_not_an_empty_answer(self):
        self.write("modal_rates.json", {"core_cost": "0.0473", "h100_cost": "4.29"})
        for args in (("--gpu", "H100"), ("--cores", "64")):
            p = self.run_cli("prices", *args)
            self.assertEqual(p.returncode, 1, args)
            self.assertIn("modal billing rates: no GPU, CPU or memory price", p.stderr)

    def test_a_failed_read_is_exit_1_with_the_rest_printed(self):
        p = self.run_cli("prices", "--gpu", "H100", "--json", env={"FAKE_MODAL_FAIL": "summary"})
        body = json.loads(p.stdout)
        self.assertEqual((p.returncode, len(body["rows"]), body["errors"]),
                         (1, 1, ["modal billing summary: Error: token refused"]))
        for args, name in ((("prices", "--gpu", "H100"), "rates"), (("ls",), "apps")):
            self.assertEqual(self.run_cli(*args, env={"FAKE_MODAL_FAIL": name}).returncode, 1, args)

    def test_cpu_prices_offer_the_credit_up_to_the_container_limit(self):
        p = self.run_cli("prices", "--cores", "63", "--mem", "128G")
        self.assertEqual(p.returncode, 0, p.stderr)
        # 32 physical cores and 128 GiB: 32 * 0.0473 + 128 * 0.008
        self.assertIn("Free while the credit lasts: modal, 64 threads (cpu=32, memory=131072) use $2.54 an hour of the "
                      "$27.50 on file, about 10.8 h", p.stdout)
        got = [len(json.loads(self.run_cli("prices", "--cores", n, "--json").stdout)["free_credit_options"])
               for n in ("128", "129")]
        self.assertEqual(got, [1, 0])

    def test_ls_reads_owner_expiry_and_session_from_the_name(self):
        rows = {r["id"]: r for r in json.loads(self.run_cli("ls", "--json").stdout)["resources"]}
        self.assertEqual(sorted(rows), ["ap-free", "ap-live", "ap-old", "ap-serving"])
        self.assertEqual([rows["ap-old"][k] for k in ("owner", "expires", "session")], ["camp-a", NOW - 600, "abcdef12"])
        self.assertEqual([rows["ap-free"][k] for k in ("owner", "expires", "session")], [None] * 3)
        self.assertIn("2 containers", rows["ap-live"]["what"])

    def test_sweep_stops_only_an_app_past_its_own_expiry(self):
        p = self.run_cli("sweep", "--apply")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual([c for c in self.calls() if c[1:3] == ["app", "stop"]],
                         [["modal", "app", "stop", "ap-old", "--yes"]])

    def test_sweep_finds_an_expired_app_that_is_idle_or_in_another_environment(self):
        # one with a schedule or a web address wakes again, however long after its expiry
        self.write("modal_apps.json", [self.app("ap-sleeper", self.expired, state="deployed", tasks="0")])
        self.write("modal_dev.json", [self.app("ap-dev", self.expired)])
        self.assertEqual(self.run_cli("sweep", "--apply").returncode, 0)
        self.assertEqual(sorted(c[3] for c in self.calls() if c[1:3] == ["app", "stop"]), ["ap-dev", "ap-sleeper"])

    def test_sweep_leaves_an_app_that_stopped_since_the_listing(self):
        self.write("modal_apps_later.json", [self.app("ap-old", self.expired, state="stopped", tasks="0")])
        self.assertEqual(self.run_cli("sweep", "--apply").returncode, 0)
        self.assertEqual([c for c in self.calls() if c[1:3] == ["app", "stop"]], [])

    def test_label_refuses_and_says_how_to_stop_the_app(self):
        p = self.run_cli("label", "modal", "ap-old", "--owner", "camp-a", "--ttl", "2h")
        self.assertEqual(p.returncode, 2)
        self.assertIn("app stop ap-old --yes", p.stdout + p.stderr)

    def test_stamp_prints_a_name_modal_takes_and_ls_reads_back(self):
        env = {"CLAUDE_CODE_SESSION_ID": "abcdef12-0000-4000-8000-000000000000"}
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "3h", "--venue", "modal", env=env)
        self.assertEqual(p.stdout, f"pool-camp-a-{NOW + 3 * 3600}-sabcdef12\n")
        self.assertEqual(pool.parse_modal_name(p.stdout.strip()), ("camp-a", NOW + 3 * 3600, "abcdef12"))
        # Modal refuses a name over 64 characters, so the longest owners lose the session, never the expiry
        for n in (38, 39, 40):
            name = pool.modal_name("a" * n, NOW, "abcdef12")
            self.assertLessEqual(len(name), 64)
            self.assertEqual(pool.parse_modal_name(name), ("a" * n, NOW, "abcdef12" if n == 38 else None))
        for other in ("pool-check", "pool-camp-a", "pool-Camp-1798094824", "pool-nightly-202612240", "", None):
            self.assertEqual(pool.parse_modal_name(other), (None, None, None))


FAKE_AWS = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["aws"] + a) + "\\n")
    region, verb = a[a.index("--region") + 1], a[3]  # after --profile agent SERVICE
    if verb in os.environ.get("FAKE_AWS_FAIL", "").split(","):
        print("An error occurred (AccessDenied) when calling the operation", file=sys.stderr); sys.exit(254)
    empty = {"describe-instances": "Reservations", "describe-volumes": "Volumes", "describe-snapshots": "Snapshots",
             "get-metric-statistics": "Datapoints", "get-products": "PriceList", "describe-spot-price-history": "SpotPriceHistory", "list-rules": "Rules"}
    answers = json.loads((d / "aws.json").read_text())
    machines = {m["InstanceId"]: m for g in answers.get(f"{region} describe-instances", {}).get("Reservations", []) for m in g.get("Instances", [])}
    if verb == "describe-instance-types":
        answers.setdefault(f"{region} {verb}", {"InstanceTypes": [{"InstanceStorageSupported": False}]})
    if verb == "stop-instances" and os.environ.get("FAKE_AWS_REFUSES"):
        print(f"An error occurred ({os.environ['FAKE_AWS_REFUSES']}) when calling the StopInstances operation: no", file=sys.stderr); sys.exit(254)
    if verb == "stop-instances":
        m = machines[a[a.index("--instance-ids") + 1]]
        m["State"]["Name"] = os.environ.get("FAKE_AWS_STOPS_TO", "stopping")
        answers[f"{region} {verb}"] = {"StoppingInstances": [{"InstanceId": "i-other", "CurrentState": {"Name": "running"}},
                                                             {"InstanceId": m["InstanceId"], "CurrentState": m["State"]}]}
        (d / "aws.json").write_text(json.dumps(answers))
    copies = answers.get(f"{region} describe-snapshots", {}).get("Snapshots", [])
    if verb == "delete-snapshot":
        if os.environ.get("FAKE_AWS_REFUSES"):
            print(f"An error occurred ({os.environ['FAKE_AWS_REFUSES']}) when calling the DeleteSnapshot operation: no", file=sys.stderr); sys.exit(254)
        copies[:] = [c for c in copies if c["SnapshotId"] != a[a.index("--snapshot-id") + 1]]
        (d / "aws.json").write_text(json.dumps(answers)); sys.exit()
    if verb == "describe-snapshots" and "--snapshot-ids" in a:
        rid = a[a.index("--snapshot-ids") + 1]
        for c in copies:
            if c["SnapshotId"] == rid and os.environ.get("FAKE_AWS_MEANWHILE"):
                c.update(json.loads(os.environ["FAKE_AWS_MEANWHILE"]))
        copies = [c for c in copies if c["SnapshotId"] == rid and not c.get("Gone")]
        if not copies:
            print("An error occurred (InvalidSnapshot.NotFound) when calling the DescribeSnapshots operation: no", file=sys.stderr); sys.exit(254)
        answers[f"{region} {verb}"] = {"Snapshots": copies}
    if verb == "get-rule":
        answers[f"{region} {verb}"] = next(r for r in answers[f"{region} list-rules"]["Rules"] if r["Identifier"] == a[a.index("--identifier") + 1])
    if verb == "create-tags":
        m, new = {**machines, **{c["SnapshotId"]: c for c in copies}}[a[a.index("--resources") + 1]], [dict(x.split("=", 1) for x in t.split(",")) for t in a[a.index("--tags") + 1:a.index("--region")]]
        m["Tags"] = [t for t in m.get("Tags", []) if t["Key"] not in [n["Key"] for n in new]] + new
        (d / "aws.json").write_text(json.dumps(answers)); sys.exit()
    answer = answers.get(f"{region} {verb}", {empty[verb]: []} if verb in empty else None)
    if verb == "describe-instances" and "--filters" in a:
        want = dict(f.removeprefix("Name=").split(",Values=") for f in a if f.startswith("Name="))
        if "instance-id" in want and os.environ.get("FAKE_AWS_MEANWHILE"):  # what someone did between the list and the second look
            machines[want["instance-id"]].update(json.loads(os.environ["FAKE_AWS_MEANWHILE"]))
        if "instance-id" in want and os.environ.get("FAKE_AWS_FAIL") == "second-look":
            print("Could not connect to the endpoint URL", file=sys.stderr); sys.exit(255)
        for g in answer.get("Reservations", []) if isinstance(answer, dict) else []:
            if "Instances" in g:
                g["Instances"] = [m for m in g["Instances"] if m["State"]["Name"] in want["instance-state-name"].split(",")
                                  and m["InstanceId"] == want.get("instance-id", m["InstanceId"])]
    if answer is None:
        print("unexpected " + " ".join(a), file=sys.stderr); sys.exit(9)
    print(json.dumps(answer))
''')


class AwsListing(unittest.TestCase):
    write = ComputePoolCLI.write
    run_cli = ComputePoolCLI.run_cli
    calls = ComputePoolCLI.calls

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-aws-")
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        (self.d / "aws").write_text(FAKE_AWS)
        (self.d / "aws").chmod(0o755)
        self.venue()

        def tags(**kv):
            return [{"Key": k.replace("_", "-"), "Value": v} for k, v in kv.items()]

        def machine(rid, state, **more):
            return {"InstanceId": rid, "InstanceType": "r7a.4xlarge", "State": {"Name": state}, "LaunchTime": "2027-01-15T07:00:00+00:00",
                    "UsageOperation": "RunInstances", "PlatformDetails": "Linux/UNIX", "Placement": {"AvailabilityZone": "us-east-1d"}, **more}

        def price(usd):
            return json.dumps({"terms": {"OnDemand": {"t": {"priceDimensions": {"d": {"pricePerUnit": {"USD": usd}}}}}}})
        self.answers = {
            "us-east-1 describe-regions": {"Regions": [{"RegionName": "us-east-1"}, {"RegionName": "eu-west-1"}]},
            "us-east-1 describe-instances": {"Reservations": [
                {"Instances": [machine("i-old", "running", Tags=tags(pool_owner="camp-a", pool_expires=str(NOW - 600), pool_session="abcdef12"))]},
                {"Instances": [machine("i-off", "stopped", Tags=tags(owner="camp-b", expires="2027-01-15"))]}]},
            "eu-west-1 describe-instances": {"Reservations": [{"Instances": [machine("i-spot", "running", InstanceLifecycle="spot")]}]},
            "us-east-1 describe-volumes": {"Volumes": [
                {"VolumeId": "vol-loose", "Size": 850, "VolumeType": "gp3", "State": "available", "Attachments": []}]},
            "us-east-1 describe-snapshots": {"Snapshots": [{"SnapshotId": "snap-1", "VolumeSize": 600, "State": "completed"}]},
            "us-east-1 get-products": {"PriceList": [price("1.2172000000")]},
            "eu-west-1 describe-spot-price-history": {"SpotPriceHistory": [
                {"Timestamp": "2027-01-15T06:00:00Z", "SpotPrice": "0.9"}, {"Timestamp": "2027-01-15T07:30:00Z", "SpotPrice": "0.5"}]},
            "us-east-1 get-metric-statistics": {"Datapoints": [{"Timestamp": "2027-01-15T07:00:00Z", "Average": 23.6}]},
        }
        self.write("aws.json", self.answers)

    def venue(self, **more):
        self.write("pool.json", {"venues": [{"name": "aws", "state": "paid", "adapter": None, "list_adapter": "aws",
                                             "tool": f"{self.d / 'aws'} --profile agent", "credit": [], **more}]})

    def rows(self, *args, code=0, **env):
        p = self.run_cli("ls", "--json", *args, env=env)
        self.assertEqual(p.returncode, code, p.stderr)
        doc = json.loads(p.stdout)
        return {r["id"]: r for r in doc["resources"]}, doc

    def test_ls_reads_every_region_with_price_load_and_tags(self):
        rows, _ = self.rows()
        self.assertEqual(set(rows), {"i-old", "i-off", "i-spot", "vol-loose", "snap-1"})
        old = rows["i-old"]
        self.assertEqual((old["usd_per_hour"], old["owner"], old["session"], old["flag"]), (1.2172, "camp-a", "abcdef12", "EXPIRED"))
        self.assertEqual(old["what"], "vm r7a.4xlarge, CPU 24% over the last hour")
        self.assertEqual((rows["i-spot"]["usd_per_hour"], rows["i-spot"]["flag"], rows["i-spot"]["where"]), (0.5, "UNLABELLED", "eu-west-1"))
        # switched off: no rate, and a plain `expires` date holds to the end of that day
        self.assertEqual((rows["i-off"]["usd_per_hour"], rows["i-off"]["owner"], rows["i-off"]["flag"]), (None, "camp-b", ""))
        self.assertEqual(rows["vol-loose"]["what"], "disk 850 GiB gp3, attached to nothing")
        self.assertIn("Known burn: $1.72/h", self.run_cli("ls").stdout)
        self.venue(regions=["us-east-1"])
        self.assertNotIn("i-spot", self.rows()[0])

    def test_nothing_but_reads_ever_reaches_aws(self):
        for args in (("sweep", "--apply"), ("sweep",), ("sweep", "--apply", "--venue", "aws"), ("label", "aws", "i-old", "--owner", "x", "--ttl", "1h")):
            p = self.run_cli(*args)
        self.assertIn('aws is only read here. "stop_expired": true on it in', p.stderr)
        self.assertEqual(self.calls(), [])
        self.rows()
        verbs = {c[c.index("agent") + 2] for c in self.calls()}
        self.assertTrue(verbs and all(v.startswith(("describe-", "get-")) for v in verbs), verbs)

    def sweep(self, *args, code=0, **env):
        """The orders AWS got from one sweep that may stop machines, and what it said."""
        before = len(self.calls())
        p = self.run_cli("sweep", *args, env={"XDG_STATE_HOME": str(self.d / "state"), **env})
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return [" ".join(c[3:]) for c in self.calls()[before:] if not c[4].startswith(("describe-", "list-", "get-"))], p.stdout + p.stderr

    STOP = "ec2 stop-instances --instance-ids i-old --region us-east-1 --output json"

    def test_sweep_stops_a_machine_past_its_end_and_deletes_nothing(self):
        # 2026-12-30: until then nothing ended an AWS machine, and one at $1.22 an hour had no stop of its own
        self.venue(stop_expired=True)
        orders, text = self.sweep()
        self.assertEqual(orders, [], "a dry run")
        self.assertIn("would stop, disks kept: aws vm i-old (vm r7a.4xlarge, us-east-1, owner camp-a, expired 2027-01-15 07:50Z)", text)
        self.assertIn("Re-run with --apply to stop the machines above.", text)
        orders, text = self.sweep("--apply", "--grace", "30m")
        self.assertEqual(orders, [], "ten minutes past its end, inside the grace")
        self.assertIn("left running for now: aws vm i-old", text)
        self.assertNotIn("No labelled resource is past its expiry", text)
        for only in (("--venue", "aws"), ()):
            self.write("aws.json", self.answers)
            orders, text = self.sweep("--apply", "--grace", "5m", *only)
            self.assertEqual(orders, [self.STOP])
            self.assertIn("stopped, disks kept and still billed: aws vm i-old", text)
            self.assertIn("left alone, no owner/expiry label: aws vm i-spot", text)
            self.assertNotIn("i-off", text, "one that is off already")
        self.assertEqual(self.sweep("--apply")[0], [], "it is off now")
        self.assertEqual({c[4] for c in self.calls() if not c[4].startswith("describe-")}, {"stop-instances"})

    def test_sweep_reads_a_machine_again_before_it_stops_it(self):
        self.venue(stop_expired=True)
        moved = [{"Key": "pool-owner", "Value": "camp-a"}, {"Key": "pool-expires", "Value": str(NOW + 3600)}]
        other = [{"Key": "pool-owner", "Value": "camp-z"}, {"Key": "pool-expires", "Value": str(NOW - 600)}]
        for meanwhile, said in (({"Tags": moved}, "left running: aws vm i-old: relabelled"), ({"Tags": []}, "left running: aws vm i-old: relabelled"),
                                ({"Tags": other}, "left running: aws vm i-old: relabelled"),
                                ({"State": {"Name": "stopped"}}, "left running: aws vm i-old: no longer running")):
            orders, text = self.sweep("--apply", FAKE_AWS_MEANWHILE=json.dumps(meanwhile))
            self.assertEqual((orders, said in text), ([], True), text)
        orders, text = self.sweep("--apply", code=1, FAKE_AWS_FAIL="second-look")
        self.assertEqual((orders, "re-check failed, not stopped" in text), ([], True), text)

    def first(self, **more):
        """Change i-old, and hand it back."""
        m = self.answers["us-east-1 describe-instances"]["Reservations"][0]["Instances"][0]
        m.update(more)
        self.write("aws.json", self.answers)
        return m

    def fake_hov(self):
        """A mailbox that a chat reads; how many messages it got so far."""
        sent, hov = self.d / "sent.log", self.d / "hov"
        hov.write_text(f"""#!/bin/sh\n[ -z "$FAKE_HOV_FAILS" ] || {{ echo locked >&2; exit 1; }}\necho "$@" >> {sent}\n"""
                       """echo '{"reach": [{"action": "'"${FAKE_HOV_DOES:-restarted}"'", "why": "x"}]}'\n""")
        hov.chmod(0o755)
        return {"COMPUTE_POOL_HOV": str(hov)}, lambda: sent.read_text().count("\n") if sent.exists() else 0

    def test_a_machine_that_could_not_be_stopped_fails_the_sweep(self):
        self.venue(stop_expired=True)
        for _ in range(2):  # at every sweep: the next one may work
            self.assertIn("FAILED to stop aws vm i-old, which still bills: us-east-1 stop-instances: An error occurred (RequestLimitExceeded)",
                          self.sweep("--apply", code=1, FAKE_AWS_REFUSES="RequestLimitExceeded")[1])
        self.assertIn("AWS says it is running", self.sweep("--apply", code=1, FAKE_AWS_STOPS_TO="running")[1])
        self.assertIn("did not say whether a r7a.4xlarge has disks of its own", self.sweep_types({"InstanceTypes": []}, code=1)[1])
        with open(self.d / "label.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            orders, text = self.sweep("--apply", code=1, COMPUTE_POOL_LOCK_WAIT="0.1")
        self.assertEqual((orders, "FAILED to stop aws vm i-old" in text and "still holds" in text), ([], True), text)
        self.write("aws.json", self.answers)
        self.assertEqual(self.sweep("--apply", FAKE_AWS_STOPS_TO="stopped")[0], [self.STOP])

    def sweep_types(self, types, **kw):
        self.write("aws.json", {**self.answers, "us-east-1 describe-instance-types": types})
        return self.sweep("--apply", **kw)

    def test_a_machine_that_loses_something_when_it_stops_is_not_stopped(self):
        self.venue(stop_expired=True)
        # an i4i, a g5: AWS wipes the disks that come with such a machine
        orders, text = self.sweep_types({"InstanceTypes": [{"InstanceStorageSupported": True}]}, code=1)
        self.assertEqual((orders, "has disks of its own, and AWS wipes them when the machine stops. End it by hand" in text), ([], True), text)
        shutil.rmtree(self.d / "state")
        group = [{"Key": "aws:autoscaling:groupName", "Value": "web"}]
        orders, text = self.sweep("--apply", code=1, FAKE_AWS_MEANWHILE=json.dumps({"Tags": self.first()["Tags"] + group}))
        self.assertEqual((orders, "Auto Scaling group web, which deletes a machine that stops" in text), ([], True), "joined it since the list: " + text)

    def test_a_machine_that_can_never_be_stopped_alerts_once_a_day_and_tells_its_chat(self):
        # one-time Spot, AWS's default, cannot be stopped; an alert at every sweep would be ninety a day
        self.venue(stop_expired=True)
        hov, sent = self.fake_hov()
        for refusal in ("UnsupportedOperation", "OperationNotPermitted", "UnauthorizedOperation", "AccessDeniedException"):
            shutil.rmtree(self.d / "state", ignore_errors=True)
            had = sent()

            def sweep(hours, code, *more, **env):
                text = self.sweep("--apply", *more, code=code, FAKE_AWS_REFUSES=refusal, COMPUTE_POOL_NOW=str(NOW + int(hours * 3600)), **hov, **env)[1]  # noqa: B023
                self.assertIn("CANNOT be stopped from here, and still bills: aws vm i-old", text)
                return text
            self.assertIn("READ FAILED  aws i-old (vm r7a.4xlarge, owner camp-a) is past its end and still bills, and nothing here can stop it",
                          sweep(0, 1, "--tell-idle"))
            self.assertEqual(sent() - had, 1)
            self.assertIn("Your machine i-old is past its end and still bills", (self.d / "sent.log").read_text())
            sweep(0.25, 0, "--tell-idle")
            self.assertEqual(sent() - had, 1)
            sweep(24.5, 1, "--tell-idle")
            self.assertEqual(sent() - had, 2)
        # by hand, nothing is sent, and the timer still says it all afterwards
        shutil.rmtree(self.d / "state")
        had = sent()
        for more, code in (((), 1), ((), 0), (("--tell-idle",), 1), (("--tell-idle",), 0)):
            sweep(0, code, *more)
        self.assertEqual(sent() - had, 1)
        # a message that cannot be sent is tried again; the alert about the machine is not raised again for it
        shutil.rmtree(self.d / "state")
        for code, said in ((1, "past its end and still bills, and nothing here"), (1, "no message could be sent about aws i-old at 2 sweeps in a row"), (0, "locked")):
            self.assertIn(said, sweep(0, code, "--tell-idle", FAKE_HOV_FAILS="1"))
        had = sent()
        for _ in range(2):
            sweep(0, 0, "--tell-idle")
        self.assertEqual(sent() - had, 1)
        self.assertIn("An error occurred (AccessDenied)", self.sweep("--apply", FAKE_AWS_FAIL="describe-instance-types", code=1)[1])

    def test_one_region_that_fails_hides_no_other(self):
        self.venue(stop_expired=True)
        self.write("aws.json", {**self.answers, "eu-west-1 describe-instances": {"Reservations": [{}]}})
        orders, text = self.sweep("--apply", code=1)
        self.assertEqual((orders, "READ FAILED  aws: eu-west-1: unexpected answer" in text), ([self.STOP], True), text)
        text = self.sweep("--apply", code=1, FAKE_AWS_FAIL="describe-regions")[1]
        self.assertIn("READ FAILED  aws: us-east-1 describe-regions", text)
        self.assertNotIn("No labelled resource is past its expiry", text, "nobody looked")

    def test_an_end_that_is_none_stops_nothing(self):
        self.venue(stop_expired=True)
        tags = self.first()["Tags"]
        tags.append({"Key": "expires", "Value": "2027-01-01"})  # an older date that someone wrote over with pool-expires
        for end in ("0", str(NOW * 1000), "-5", "never", "2027-01-20", "2027-01-20T00:00:00Z", "20270115", "2027", "24"):
            tags[1]["Value"] = end
            self.write("aws.json", self.answers)
            orders, text = self.sweep("--apply")
            self.assertEqual((orders, "left alone, no owner/expiry label: aws vm i-old" in text), ([], True), text)
            self.assertEqual(self.rows()[0]["i-old"]["flag"], "UNLABELLED")

    def test_an_end_days_off_is_said_and_its_chat_told_once(self):
        self.venue(stop_expired=True)
        tags, (hov, sent) = self.first()["Tags"], self.fake_hov()

        def told(end, *more, code=0, **env):
            tags[1]["Value"] = str(end)
            self.write("aws.json", self.answers)
            had = sent()
            orders, text = self.sweep(*more, code=code, **hov, **env)
            self.assertEqual(orders, [])
            return sent() - had, text
        far = NOW + 8 * 86400
        self.assertEqual(told(NOW + 86400, "--apply", "--tell-idle")[0], 0, "a day is a day")
        count, text = told(far, "--tell-idle")
        self.assertEqual((count, (self.d / "state/compute-pool/aws-ends.json").exists()), (0, False), "a dry run")
        self.assertIn("ends late: aws vm i-old (vm r7a.4xlarge, owner camp-a) runs until 2027-01-23 08:00Z, 8d0h from now", text)
        self.assertEqual(told(far, "--apply")[0], 0, "only the timer's flag sends")
        count, text = told(far, "--apply", "--tell-idle", FAKE_HOV_FAILS="1")
        self.assertEqual((count, "nobody was told: locked" in text), (0, True), text)
        self.assertIn("no message could be sent about aws i-old at 2 sweeps in a row", told(far, "--apply", "--tell-idle", code=1, FAKE_HOV_FAILS="1")[1])
        self.assertEqual([told(far, "--apply", "--tell-idle", FAKE_HOV_DOES="none")[0] for _ in range(2)], [1, 0], "once for each end, read or not")
        self.assertIn("--to abcdef12 ", (self.d / "sent.log").read_text())
        self.assertIn("compute-pool label aws i-old --owner camp-a --ttl 12h", (self.d / "sent.log").read_text())
        self.assertEqual(told(far + 60, "--apply", "--tell-idle")[0], 1, "a new end")
        (self.d / "state/compute-pool/aws-ends.json").write_text("[1")
        self.assertEqual(told(far, "--apply", "--tell-idle")[0], 1, "a memory cut short by a full disk")
        shutil.rmtree(self.d / "state")
        (self.d / "state").write_text("a file where the folder goes")
        for _ in range(2):
            count, text = told(far, "--apply", "--tell-idle", code=1)
            self.assertEqual((count, "so no chat is told of an AWS machine's end" in text), (0, True), "what cannot be remembered is not sent")
        (self.d / "state").unlink()
        self.assertIn("so nothing stops it before then if it is forgotten", self.run_cli("ls").stdout)
        self.first(State={"Name": "stopped"})
        self.assertNotIn("nothing stops it", self.run_cli("ls").stdout)
        self.first(State={"Name": "running"})
        self.venue()
        self.assertNotIn("nothing stops it", self.run_cli("ls").stdout, "where nothing ever does")
        self.venue(stop_expired=True)
        del tags[2]
        self.assertIn("and its tags name no chat", told(far, "--apply", "--tell-idle")[1])

    def test_an_end_without_an_owner_and_a_machine_that_is_off_are_left_alone(self):
        self.venue(stop_expired=True)
        tags = self.first()["Tags"]
        self.first(Tags=tags[1:])
        orders, text = self.sweep("--apply")
        self.assertEqual((orders, "left alone, no owner/expiry label: aws vm i-old" in text), ([], True), text)
        for state in ("stopped", "stopping", "pending"):
            self.first(Tags=tags, State={"Name": state})
            orders, text = self.sweep("--apply")
            self.assertEqual((orders, "i-old" in text), ([], False), text)

    def test_a_fault_at_one_venue_hides_nothing_done_at_another(self):
        self.venue(stop_expired=True)
        venues = json.loads((self.d / "pool.json").read_text())["venues"]
        for tool in (str(self.d / "aws.json"), "aws 'x", f"{self.d / 'absent'}"):  # not executable, bad quoting, not there
            for order in (1, -1):
                self.write("aws.json", self.answers)
                self.write("pool.json", {"venues": [venues[0], {**venues[0], "name": "second", "tool": tool}][::order]})
                orders, text = self.sweep("--apply", code=1)
                self.assertEqual((orders, "stopped, disks kept and still billed: aws vm i-old" in text, "READ FAILED  second: " in text),
                                 ([self.STOP], True, True), text)
        self.write("aws.json", self.answers)
        self.assertEqual(self.sweep("--apply", "--venue", "second", code=1)[0], [], "only the one that was named")

    GONE = "ec2 delete-snapshot --snapshot-id snap-1 --region us-east-1"

    def copy(self, end=NOW - 7200, rules=({},), **more):
        """A venue that deletes snapshots, one snapshot with that end, and the region's Recycle Bin rules."""
        self.venue(**{"stop_expired": True, "delete_expired_snapshots": True, **more})
        self.first(State={"Name": "stopped"})
        tags = [{"Key": k, "Value": v} for k, v in (("pool-owner", "camp-a"), ("pool-expires", str(end)), ("pool-session", "abcdef12"))]
        self.answers["us-east-1 describe-snapshots"] = {"Snapshots": [{"SnapshotId": "snap-1", "VolumeSize": 600, "State": "completed", "Tags": tags}]}
        self.answers["us-east-1 list-rules"] = {"Rules": [{"Identifier": f"r{n}", "Status": "available", "ResourceTags": [],
                                                           "RetentionPeriod": {"RetentionPeriodValue": 7, "RetentionPeriodUnit": "DAYS"}, **r} for n, r in enumerate(rules)]}
        self.write("aws.json", self.answers)

    def test_sweep_deletes_a_snapshot_past_its_end(self):
        # 2026-12-30: one that nobody needed waited for a person to delete it
        self.copy()
        orders, text = self.sweep("--grace", "30m")
        self.assertEqual(orders, [], "a dry run")
        self.assertIn("would delete: aws snapshot snap-1 (snapshot of a 600 GiB disk, us-east-1, owner camp-a, expired 2027-01-15 06:00Z)", text)
        self.assertIn("Re-run with --apply to delete the snapshots above.", text)
        hov, sent = self.fake_hov()
        orders, text = self.sweep("--apply", "--grace", "30m", "--tell-idle", **hov)
        self.assertEqual((orders, sent()), ([self.GONE], 1), text)
        back = "--profile agent ec2 restore-snapshot-from-recycle-bin --region us-east-1 --snapshot-id snap-1"
        self.assertIn("deleted: aws snapshot snap-1", text)
        self.assertIn("for 7 days it still bills and comes back with: ", text)
        self.assertIn(back, text)
        for said in ("--to abcdef12 ", f"{back} && compute-pool label aws snap-1 --owner camp-a --ttl 7d"):
            self.assertIn(said, (self.d / "sent.log").read_text())
        self.assertEqual(self.sweep("--apply")[0], [])
        self.copy()
        self.assertEqual((self.sweep("--apply", **hov)[0], sent()), ([self.GONE], 1), "only the timer's flag sends")

    def test_a_snapshot_is_left_alone(self):
        for end, more in ((NOW - 600, {}), (NOW + 60, {}), ("never", {}), (NOW - 7200, {"delete_expired_snapshots": False}), (NOW - 7200, {"state": "off"})):
            self.copy(end, **more)
            orders, text = self.sweep("--apply", "--grace", "30m")
            self.assertEqual((orders, "snap-1" in text), ([], end == NOW - 600), text)
        self.copy()
        for meanwhile, said in (({"Tags": []}, "relabelled since the listing"), ({"Gone": True}, "gone before the delete")):
            self.write("aws.json", self.answers)
            orders, text = self.sweep("--apply", FAKE_AWS_MEANWHILE=json.dumps(meanwhile))
            self.assertEqual((orders, f"kept: aws snapshot snap-1: {said}" in text), ([], True), text)
        self.write("aws.json", self.answers)
        self.assertIn("kept: aws snapshot snap-1: a machine image of ours uses it", self.sweep("--apply", FAKE_AWS_REFUSES="InvalidSnapshot.InUse")[1])
        for _ in range(2):  # it may work next time, so each failure counts
            self.assertIn("FAILED to delete aws snapshot snap-1, which still bills: An error occurred (InternalError)",
                          self.sweep("--apply", code=1, FAKE_AWS_REFUSES="InternalError")[1])
        text = self.sweep("--apply", code=1, FAKE_AWS_FAIL="describe-snapshots")[1]
        self.assertIn("READ FAILED  aws: us-east-1 describe-snapshots", text)
        self.assertNotIn("No labelled resource is past its expiry", text, "nobody looked")

    def test_a_snapshot_goes_only_where_it_can_be_brought_back(self):
        # a snapshot can carry its machine's end, copied with the tags, and be the only copy of the work
        short = {"RetentionPeriod": {"RetentionPeriodValue": 3, "RetentionPeriodUnit": "DAYS"}}
        some = [{"ResourceTagKey": "a", "ResourceTagValue": "b"}]
        for rules in ((), (short,), ({"Status": "pending"},), ({"ResourceTags": some},), ({"ExcludeResourceTags": some},)):
            self.copy(rules=rules)
            shutil.rmtree(self.d / "state", ignore_errors=True)
            orders, text = self.sweep("--apply", code=1)
            self.assertEqual(orders, [], rules)
            self.assertIn("CANNOT be deleted from here, and still bills: aws snapshot snap-1 (snapshot of a 600 GiB disk, us-east-1, owner camp-a, expired "
                          "2027-01-15 06:00Z): not deleted, because it could not be brought back", text)
            self.assertIn("rbin create-rule --region us-east-1 --resource-type EBS_SNAPSHOT --retention-period RetentionPeriodValue=7,RetentionPeriodUnit=DAYS", text)
        self.assertEqual(self.sweep("--apply", FAKE_AWS_FAIL="list-rules")[0], [], "nobody knows")
        self.copy(rules=(short, {}))
        self.assertEqual(self.sweep("--apply")[0], [self.GONE], "the longest rule counts")

    def test_a_snapshot_that_can_never_be_deleted_alerts_once_a_day(self):
        for more, env in (({"rules": ()}, {}), ({}, {"FAKE_AWS_REFUSES": "SnapshotLocked"}), ({}, {"FAKE_AWS_FAIL": "list-rules"})):
            shutil.rmtree(self.d / "state", ignore_errors=True)
            self.copy(**more)
            for hours, code in ((0, 1), (0.25, 0), (23, 0), (24.5, 1)):
                text = self.sweep("--apply", code=code, COMPUTE_POOL_NOW=str(NOW + int(hours * 3600)), **env)[1]
                self.assertIn("CANNOT be deleted from here, and still bills: aws snapshot snap-1", text)
                self.assertEqual("READ FAILED  aws snap-1 (snapshot of a 600 GiB disk, owner camp-a) is past its end" in text, code == 1, text)
        for more, code in (((), 0), (("--tell-idle",), 1), (("--tell-idle",), 0)):
            self.sweep("--apply", *more, code=code, COMPUTE_POOL_NOW=str(NOW + 25 * 3600), **env)  # by hand, then the timer

    def test_the_way_back_is_sent_again_until_it_arrives(self):
        self.copy()
        hov, sent = self.fake_hov()

        def sweep(hours, code=0, **env):
            return self.sweep("--apply", "--tell-idle", code=code, COMPUTE_POOL_NOW=str(NOW + int(hours * 3600)), **hov, **env)
        orders, text = sweep(0, FAKE_HOV_FAILS="1")
        self.assertEqual((orders, "nobody was told: locked" in text), ([self.GONE], True), text)
        self.assertIn("no message could be sent about aws snap-1 at 2 sweeps in a row", sweep(0.25, 1, FAKE_HOV_FAILS="1")[1])
        self.assertEqual((sweep(0.5)[0], sent()), ([], 1))
        self.assertIn("restore-snapshot-from-recycle-bin", (self.d / "sent.log").read_text())
        sweep(0.75)
        self.assertEqual(sent(), 1, "once")
        self.copy()
        sweep(1, FAKE_HOV_FAILS="1")
        sweep(1 + 7 * 24)
        self.assertEqual(sent(), 1, "by then it cannot be brought back")

    def test_label_moves_a_snapshots_end(self):
        self.copy()
        for rid, code, said in (("snap-1", 0, "labelled aws snap-1: owner camp-c, expires 2027-01-15 09:00Z, session abcdef12 kept"),
                                ("snap-9", 1, "aws has no snapshot snap-9 in the regions it lists"), ("vol-1", 1, "is no machine's or snapshot's id")):
            p = self.run_cli("label", "aws", rid, "--owner", "camp-c", "--ttl", "1h")
            self.assertEqual((p.returncode, said in p.stdout + p.stderr), (code, True), p.stdout + p.stderr)
        self.assertEqual(self.sweep("--apply")[0], [])

    def test_label_sets_an_end_where_sweep_keeps_it(self):
        self.venue(stop_expired=True)

        def label(rid, code=0, **env):
            p = self.run_cli("label", "aws", rid, "--owner", "camp-c", "--ttl", "1h", env={"CLAUDE_CODE_SESSION_ID": "0123abcd-1", **env})
            self.assertEqual(p.returncode, code, p.stderr)
            return p.stdout + p.stderr
        self.assertIn("labelled aws i-old: owner camp-c, expires 2027-01-15 09:00Z, session abcdef12 kept", label("i-old"))
        label("i-spot")
        rows = self.rows()[0]
        self.assertEqual([(rows[i]["owner"], rows[i]["expires"], rows[i]["session"], rows[i]["flag"]) for i in ("i-old", "i-spot")],
                         [("camp-c", NOW + 3600, "abcdef12", ""), ("camp-c", NOW + 3600, "0123abcd", "")])
        self.assertEqual(self.sweep("--apply")[0], [])
        label("i-off")  # one that is off gets its new end before it is started again
        self.assertEqual(self.rows()[0]["i-off"]["owner"], "camp-c")
        self.assertIn("aws has no machine i-gone in the regions it lists", label("i-gone", code=1))
        for rid in ("", "vol-loose", "i-old,i-spot"):
            self.assertIn("is no machine's or snapshot's id", label(rid, code=1))
        self.assertIn("AccessDenied", label("i-old", code=1, FAKE_AWS_FAIL="create-tags"))

    def test_stamp_prints_the_tags_for_a_machine_and_its_disks(self):
        p = self.run_cli("stamp", "--owner", "camp-a", "--ttl", "1h", "--venue", "aws", env={"CLAUDE_CODE_SESSION_ID": "0123abcd-1"})
        tags = [{"Key": "pool-owner", "Value": "camp-a"}, {"Key": "pool-expires", "Value": str(NOW + 3600)}, {"Key": "pool-session", "Value": "0123abcd"}]
        self.assertEqual(json.loads(p.stdout), [{"ResourceType": "instance", "Tags": tags}, {"ResourceType": "volume", "Tags": tags}])
        self.assertEqual(pool.aws_tags({"Tags": tags}), ("camp-a", NOW + 3600, "0123abcd", None))

    def test_a_failed_read_is_reported_and_the_rest_still_listed(self):
        rows, doc = self.rows(code=1, FAKE_AWS_FAIL="describe-volumes,get-products")
        self.assertIn("i-old", rows)
        self.assertIsNone(rows["i-old"]["usd_per_hour"])
        self.assertTrue(any("us-east-1 describe-volumes" in e and "AccessDenied" in e for e in doc["errors"]), doc["errors"])
        self.assertTrue(any("get-products" in e for e in doc["errors"]), doc["errors"])

    def test_a_machine_without_one_price_is_said_to_be_uncounted(self):
        one = self.answers["us-east-1 get-products"]["PriceList"][0]
        for prices, said in (([], "no price for r7a.4xlarge"), ([one, one.replace("1.2172", "2")], "2 prices for r7a.4xlarge")):
            self.write("aws.json", {**self.answers, "us-east-1 get-products": {"PriceList": prices}})
            rows, doc = self.rows(code=1)
            self.assertIsNone(rows["i-old"]["usd_per_hour"])
            self.assertTrue(any("i-old" in e and said in e for e in doc["errors"]), doc["errors"])

    def test_each_machine_is_priced_as_what_it_is(self):
        def asked(verb, **more):
            (self.d / "calls.log").unlink(missing_ok=True)
            answers = json.loads(json.dumps(self.answers))
            answers["us-east-1 describe-instances"]["Reservations"][0]["Instances"][0].update(more)
            self.write("aws.json", answers)
            self.run_cli("ls")
            return [" ".join(c) for c in self.calls() if verb in c]
        plain = asked("get-products")
        self.assertEqual(len(plain), 1)
        for part in ("Field=instanceType,Value=r7a.4xlarge", "Field=regionCode,Value=us-east-1", "Field=operation,Value=RunInstances ",
                     "Field=tenancy,Value=Shared", "Field=capacitystatus,Value=Used"):
            self.assertIn(part, plain[0])
        windows = asked("get-products", UsageOperation="RunInstances:0002", Placement={"Tenancy": "dedicated"})
        self.assertIn("Field=operation,Value=RunInstances:0002", windows[0])
        self.assertIn("Field=tenancy,Value=Dedicated", windows[0])
        self.assertEqual(asked("get-products", Placement={"Tenancy": "host"}), [])
        self.assertIn("which bills whole and is not listed here", self.run_cli("ls").stderr)
        spot = asked("describe-spot-price-history", InstanceLifecycle="spot", PlatformDetails="Windows", Placement={"AvailabilityZone": "us-east-1b"})
        mine = next(c for c in spot if "--region us-east-1" in c)
        self.assertIn("--availability-zone us-east-1b --product-descriptions Windows --start-time 2027-01-15T08:00:00Z", mine)

    def test_stopped_machines_and_only_our_snapshots_are_asked_for(self):
        self.rows()
        asked = [" ".join(c) for c in self.calls()]
        self.assertEqual(sum("Name=instance-state-name,Values=pending,running,stopping,stopped " in c for c in asked), 2)
        self.assertEqual([c for c in asked if "describe-snapshots" in c and "--owner-ids self" not in c], [])

    def test_an_odd_answer_is_reported_and_hides_nothing_else(self):
        for odd in ({"us-east-1 describe-volumes": {"Volumes": [{"Size": 1}]}}, {"us-east-1 describe-volumes": ["x"]},
                    {"eu-west-1 describe-instances": {"Reservations": [{}]}}, {"us-east-1 describe-snapshots": {"Snapshots": ["x"]}}):
            self.write("aws.json", {**self.answers, **odd})
            rows, doc = self.rows(code=1)
            self.assertIn("i-old", rows)
            self.assertTrue(doc["errors"])
        self.write("aws.json", {**self.answers, "us-east-1 describe-regions": {}})
        self.assertIn("no list of regions", self.rows(code=1)[1]["errors"][0])

    def test_the_bill_is_the_whole_account_by_service(self):
        def group(service, usd, unit="USD"):
            return {"Keys": [service], "Metrics": {"UnblendedCost": {"Amount": usd, "Unit": unit}}}
        periods = [{"Groups": [group("EC2 - Other", "2.5"), group("Tax", "0")]}, {"Groups": [group("EC2 - Other", "1.5"), group("Bedrock", "3")]}]
        self.answers["us-east-1 get-cost-and-usage"] = {"ResultsByTime": periods}
        self.write("aws.json", self.answers)
        bill = self.rows("--days", "2")[1]["usage"]
        self.assertEqual((bill["unsupported"], bill["venues"]["aws"]["usd"]), ([], 7))
        self.assertEqual(bill["venues"]["aws"]["owners"][0]["services"], {"EC2 - Other": 4, "Bedrock": 3})
        asked = next(c for c in self.calls() if "get-cost-and-usage" in c)
        self.assertIn("Start=2027-01-14,End=2027-01-16", asked)  # AWS leaves the end day out
        self.assertEqual(json.loads(asked[asked.index("--filter") + 1]), {"Not": {"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Credit", "Refund"]}}})
        for broken in ({"ResultsByTime": periods, "NextPageToken": "x"}, {"ResultsByTime": [{"Groups": [group("Tax", "1", "EUR")]}]}):
            self.write("aws.json", {**self.answers, "us-east-1 get-cost-and-usage": broken})
            self.assertNotIn("aws", self.rows("--days", "2", code=1)[1]["usage"]["venues"])

    def test_a_bad_entry_is_a_usage_error_and_off_is_not_read(self):
        for bad in ({"list_adapter": "gcp"}, {"adapter": "vast"}, {"tool": None}):
            self.venue(**bad)
            p = self.run_cli("ls")
            self.assertEqual((p.returncode, "list_adapter must be aws" in p.stderr), (2, True), p.stderr)
        for bad in ({"stop_expired": "yes"}, {"stop_expired": True, "list_adapter": None}):
            self.venue(**bad)
            self.assertIn('"stop_expired" is true or false, on a venue with a list_adapter', self.run_cli("ls").stderr)
        for bad in ({"delete_expired_snapshots": True}, {"stop_expired": True, "delete_expired_snapshots": 1}):
            self.venue(**bad)
            self.assertIn('"delete_expired_snapshots" is true or false, on a venue with "stop_expired": true', self.run_cli("ls").stderr)
        self.venue(state="off", stop_expired=True)
        self.sweep("--apply")
        self.venue(state="off")
        self.run_cli("ls")
        self.assertEqual(self.calls(), [])


class Split(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'cases').write_text('\n'.join(map(str, range(10))))
        self.script('solve', 'printf "%s:%s" "$1" "$OMP_NUM_THREADS" > "$OUT/value"')
        self.script('check', 'test "$(cat "$OUT/value")" = "$1:$OMP_NUM_THREADS" || exit 2\n'
                    'if [ "$OMP_NUM_THREADS" = 4 ]; then echo 1; else echo 10; fi')

    def script(self, name, body):
        path = self.root / name
        path.write_text('#!/bin/sh\nset -eu\n' + body + '\n')
        path.chmod(0o755)

    def trial(self, out='result', rc=0, width=2, extra=()):
        p = subprocess.run([str(CLI), 'split', 'cases', '--cores', '4', '--split', str(width), '--out', out,
                            '--hourly', '3.6', '--check', './check', '--json', *extra, '--', './solve', '{}'],
                           cwd=self.root, env=dict(os.environ, XDG_STATE_HOME=str(self.root / 'state')),
                           capture_output=True, text=True, timeout=20, check=False)
        self.assertEqual(p.returncode, rc, p.stderr)
        if rc != 2:
            report = json.loads((self.root / out / 'report.json').read_text())
            self.assertEqual(json.loads(p.stdout), report)
            return report

    def test_measures_twice_then_runs_the_rest_and_counts_each_case_once(self):
        report = self.trial()
        self.assertEqual(report['parallel'], 2)
        self.assertEqual(report['work'], 100)
        self.assertEqual([r['order'] for r in report['pairs']], [['control', 'split'], ['split', 'control']])
        self.assertAlmostEqual(report['estimated_usd_per_work'], report['seconds'] / 100000)
        for i, row in enumerate(report['best']):
            self.assertEqual((self.root / 'result' / row['path'] / 'value').read_text(), f'{i}:2')
        self.assertEqual(len(list((self.root / 'result').glob('*/*/value'))), 14)
        self.trial(rc=2)  # never overwrite an existing run

    def test_memory_requires_fresh_gain_and_expires_on_a_changed_checker(self):
        self.script('check', 'if [ "$OMP_NUM_THREADS" = 4 ]; then echo 1; elif test -f hard; then echo 0; else echo 10; fi')
        first = self.trial()
        self.assertEqual(len(first['pairs']), 2)
        warm = self.trial('warm')
        self.assertEqual((warm['parallel'], len(warm['pairs']), len(warm['attempts'])), (2, 1, 12))
        self.assertEqual(warm['prior'], 'split')
        (self.root / 'hard').touch()
        loss = self.trial('loss')
        self.assertEqual((loss['parallel'], loss['work']), (1, 10))
        (self.root / 'hard').unlink()
        self.assertEqual(len(self.trial('reset')['pairs']), 2)
        self.script('check', 'if [ "$OMP_NUM_THREADS" = 4 ]; then echo 1; else echo 11; fi')
        self.assertEqual(len(self.trial('new')['pairs']), 2)

    def test_no_gain_redirects_to_a_supplied_solver_and_validates_it_twice(self):
        self.script('check', 'if test -f "$OUT/found"; then echo 1; else echo 0; fi')
        self.script('other', 'touch "$OUT/found"')
        alt = ('--challenger', './other')
        result = self.trial(extra=alt)
        self.assertEqual((result['work'], result['parallel'], result['selected']), (10, 2, 'challenger'))
        self.assertTrue(all(row['path'].startswith('challenger/') for row in result['best']))
        self.assertEqual(sum('challenger' in p for p in result['pairs']), 2)
        self.assertTrue((self.root / 'result/split/0/value').exists())
        self.assertTrue((self.root / 'result/control/0/value').exists())
        warm = self.trial('warm', extra=alt)
        self.assertEqual((warm['prior'], warm['selected']), (None, 'challenger'))
        self.assertEqual(len(warm['pairs']), 2)  # zero baseline: no shortcut
        self.assertTrue((self.root / 'warm/split/0/value').exists())
        self.script('other', 'if [ "$1" -ge 2 ]; then exit 1; fi; touch "$OUT/found"')
        failed = self.trial('failed', extra=alt)
        self.assertEqual((failed['selected'], failed['work']), ('control', 2))
        self.assertEqual(len([a for a in failed['attempts'] if a['threads'] == 4]), 10)
        self.assertTrue(failed['complete'])

    def test_recovery_in_the_second_group_also_stops_a_challenger(self):
        self.script('check', '''if test -f "$OUT/found"; then echo 1
        elif test "$1" -ge 2 && test "$OMP_NUM_THREADS" = 2; then echo 10
        else echo 0; fi''')
        self.script('other', 'touch "$OUT/found"')
        result = self.trial(extra=('--challenger', './other'))
        self.assertEqual((result['selected'], result['work']), ('control', 22))
        self.assertEqual(len([a for a in result['attempts'] if a['threads'] == 4]), 10)

    def test_a_former_challenger_cannot_skip_a_recovered_split(self):
        self.script('check', '''if test -f "$OUT/found"; then echo 1
        elif test -f recovered && test "$OMP_NUM_THREADS" = 2; then echo 10
        else echo 0; fi''')
        self.script('other', 'touch "$OUT/found"')
        alt = ('--challenger', './other')
        self.assertEqual(self.trial(extra=alt)['selected'], 'challenger')
        (self.root / 'recovered').touch()
        result = self.trial('changed', extra=alt)
        self.assertNotEqual(result['selected'], 'challenger')
        self.assertEqual(result['pairs'][0]['split']['work'], 20)
        self.assertFalse((self.root / 'changed/challenger').exists())

    def test_no_signal_never_means_free_progress(self):
        self.script('check', 'echo 0')
        r = self.trial()
        self.assertEqual((r['selected'], r['work'], r['plateau']), ('control', 0, True))
        self.assertIsNone(r['estimated_usd_per_work'])
        self.assertEqual(len(r['best']), 10)

    def test_a_bad_second_block_does_not_select_the_split_or_discard_the_first(self):
        self.script('check', 'if [ "$OMP_NUM_THREADS" = 4 ]; then echo 1; elif [ "$1" -lt 2 ]; then echo 20; else echo 0; fi')
        r = self.trial()
        self.assertEqual((r['parallel'], r['work']), (1, 48))
        self.assertEqual(r['best'][-1]['work'], 1)

    def test_invalid_checker_cannot_win_and_a_failed_control_is_an_error(self):
        self.script('check', 'if [ "$OMP_NUM_THREADS" = 4 ]; then echo 1; else echo nan; fi')
        r = self.trial()
        self.assertEqual((r['parallel'], r['work']), (1, 10))
        self.script('check', 'echo -1')
        r = self.trial('failed', rc=6)
        self.assertFalse(r['complete'])

    def test_failure_after_promotion_returns_to_control_without_repeating_successes(self):
        self.script('solve', 'if [ "$OMP_NUM_THREADS:$1" = 2:4 ]; then exit 9; fi\n'
                    'printf "%s:%s" "$1" "$OMP_NUM_THREADS" > "$OUT/value"')
        r = self.trial()
        self.assertEqual(r['parallel'], 1)
        self.assertEqual([row['work'] for row in r['best']], [10]*4 + [1, 10] + [1]*4)

    def test_wide_pilots_charge_the_whole_wave_but_only_credit_matching_cases(self):
        (self.root / 'cases').write_text('\n'.join(map(str, range(17))))
        self.script('check', 'if [ "$OMP_NUM_THREADS" = 4 ]; then echo 1; else echo $((100+$1)); fi')
        r = self.trial(width=4)
        self.assertEqual((r['parallel'], len(r['attempts']), len(r['best'])), (4, 23, 17))
        for start, pair in zip((0, 4), r['pairs']):
            controls = {int(row['case']) for row in r['attempts'] if row['threads'] == 4
                        and start <= int(row['case']) < start+4}
            self.assertEqual(len(controls), 3)
            self.assertEqual(set(pair['matched']), controls)
            self.assertEqual(pair['split']['work'], sum(100+i for i in controls))
        self.assertEqual(r['work'], sum(100+i for i in range(17)))

    def test_unsampled_checker_rejection_still_disqualifies_the_split(self):
        (self.root / 'cases').write_text('\n'.join(map(str, range(16))))
        self.script('check', '''if [ "$OMP_NUM_THREADS" = 4 ]; then echo 1; exit; fi
        test -e "result/control/$1/value" || exit 3
        echo 100''')
        r = self.trial(width=4)
        self.assertEqual((r['parallel'], len(r['pairs']), len(r['best'])), (1, 1, 16))
        pair, = r['pairs']
        self.assertEqual(set(pair['split']['failed']), set(range(4))-set(pair['matched']))
        self.assertEqual(sum(row['threads'] == 4 for row in r['attempts']), 16)

    def test_overflow_keeps_individual_scores_and_does_not_promote(self):
        self.script('check', 'echo 1e308')
        r = self.trial(rc=6)
        self.assertEqual((r['complete'], r['parallel'], r['work']), (False, 1, None))
        self.assertIsNone(r['pairs'][0]['saving'])
        self.assertEqual([row['work'] for row in r['best']], [1e308]*10)

    def test_stop_after_first_loss_and_backfill_unsampled_cases(self):
        (self.root / 'cases').write_text('\n'.join(map(str, range(16))))
        self.script('check', 'if [ "$OMP_NUM_THREADS" = 4 ]; then echo 2; else echo 0; fi')
        r = self.trial(width=4)
        self.assertEqual((r['parallel'], len(r['pairs']), len(r['attempts']), r['work']), (1, 1, 20, 32))
        self.assertEqual([a['path'] for a in r['best']], [f'control/{i}' for i in range(16)])

    def test_a_free_slot_takes_the_next_case_without_waiting_for_a_slow_peer(self):
        self.script('solve', '''if [ "$1" = 4 ]; then
            for i in $(seq 200); do test ! -e sixth || break; sleep 0.01; done
            test -e sixth || exit 3
        fi
        if [ "$1" = 6 ]; then touch sixth; fi
        printf "%s:%s" "$1" "$OMP_NUM_THREADS" > "$OUT/value"''')
        r = self.trial()
        self.assertEqual((r['parallel'], r['work']), (2, 100))

    def test_explicit_budget_reaches_worker_and_zero_opts_out(self):
        result = self.trial(extra=('--trial-threads', '3', '--cold'))
        self.assertEqual(result['trial_threads'], 3)
        self.assertIsNone(result['prior'])
        self.assertFalse((self.root / 'state').exists())
        pilot = [row for row in result['attempts'] if row['path'].startswith('calibrated/') and int(row['case']) < 2]
        self.assertEqual(sorted(row['threads'] for row in pilot), [1, 2])
        for row in pilot:
            self.assertEqual((self.root / 'result' / row['path'] / 'value').read_text(),
                             f"{row['case']}:{row['threads']}")
        disabled = self.trial('disabled', extra=('--trial-threads', '0'))
        self.assertIsNone(disabled['trial_threads'])
        self.assertNotIn('calibrated', disabled['pairs'][0])
        self.trial('invalid', rc=2, extra=('--trial-threads', '4'))
        self.assertFalse((self.root / 'invalid').exists())

    def test_short_batch_and_literal_case_names(self):
        (self.root / 'cases').write_text('x; touch bad\n../a\n')
        report = self.trial()
        self.assertEqual((report['pairs'], report['work']), ([], 2))
        self.assertFalse((self.root / 'bad').exists())
        (self.root / 'cases').write_text('dup\ndup\n')
        self.trial('duplicates', rc=2)


class SplitCalibration(unittest.TestCase):
    def test_auto_requires_visible_siblings_and_a_share_that_uses_them(self):
        split = pool.split
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allowed = {2, 3, 6, 7, 10, 12, 14, 16}
            for cpu, siblings in zip(sorted(allowed), ['2-3', '2-3', '6-7', '6-7', '10,12', '10,12', '14,16', '14,16']):
                path = root / f'cpu{cpu}/topology/thread_siblings_list'
                path.parent.mkdir(parents=True)
                path.write_text(siblings + '\n')
            with (mock.patch.object(split.sys, 'platform', 'linux'),
                  mock.patch.object(split.os, 'sched_getaffinity', return_value=allowed, create=True) as affinity):
                with mock.patch.object(split.sys, 'platform', 'darwin'):
                    self.assertIsNone(split.visible_cores(root))
                    affinity.assert_not_called()
                self.assertEqual(split.visible_cores(root), (8, 4))
                affinity.return_value = {2, 6, 10, 14}
                self.assertEqual(split.visible_cores(root), (4, 4))
                affinity.return_value = allowed
                (root / 'cpu3/topology/thread_siblings_list').write_text('3\n')
                self.assertIsNone(split.visible_cores(root))
                (root / 'cpu3/topology/thread_siblings_list').unlink()
                self.assertIsNone(split.visible_cores(root))
        args = SimpleNamespace(cores=8, split=3, trial_threads=None)
        with mock.patch.object(split, 'visible_cores') as topology:
            for detected, expected in [((8, 4), 4), ((8, 8), None), ((16, 8), None), ((6, 3), None), (None, None)]:
                topology.return_value = detected
                self.assertEqual(split.calibration_threads(args), expected)
            topology.reset_mock()
            args.trial_threads = 5
            self.assertEqual(split.calibration_threads(args), 5)
            args.trial_threads = 0
            self.assertIsNone(split.calibration_threads(args))
            topology.assert_not_called()
            for count in (-1, 2, 6, 8):
                args.trial_threads = count
                with self.assertRaisesRegex(ValueError, '--trial-threads'):
                    split.calibration_threads(args)

    def measure(self, durations, work, hint=None, challenger=None):
        args = SimpleNamespace(cores=8, split=2, hourly=3600, challenger=challenger)
        split = pool.split
        times = [0]
        elapsed = 0
        for duration in durations:
            times.extend((elapsed, elapsed + duration))
            elapsed += duration
        times.append(elapsed)
        clock = mock.Mock(side_effect=times)

        def attempt(args, arm, index, threads, case):
            return {'case': case, 'path': f'{arm}/{index}', 'threads': threads, 'work': work(arm, index)}

        with mock.patch.object(split, 'attempt', side_effect=attempt), mock.patch.object(split, 'time', SimpleNamespace(monotonic=clock)):
            report = split.measure(args, list(range(8)), hint, trial_threads=3)
        self.assertEqual(clock.call_count, len(times))
        self.assertEqual(report['estimated_usd'], elapsed)
        self.assertTrue(report['complete'])
        return report

    def test_warm_split_cannot_skip_a_competing_budget_and_remainder_uses_it(self):
        report = self.measure([10, 5, 4, 2, 5, 10, 6], lambda arm, i: 1, hint='split')
        self.assertEqual(report['pairs'][1]['order'], report['pairs'][0]['order'][::-1])
        self.assertEqual((report['selected'], report['parallel'], report['threads'], report['trial_threads']),
                         ('calibrated', 2, 3, 3))
        self.assertEqual(len(report['pairs']), 2)
        self.assertEqual(report['estimated_usd_per_work'], 42 / 8)
        for indices in ((0, 1), (2, 3), (4, 5)):
            self.assertEqual(sorted(row['threads'] for row in report['attempts']
                                    if row['path'].startswith('calibrated/') and row['case'] in indices), [1, 2])
        self.assertEqual([row['case'] for row in report['best']], list(range(8)))

    def test_slower_than_split_never_wins_and_keeps_checked_work(self):
        report = self.measure([10, 2, 7, 7, 2, 10, 4], lambda arm, i: 1.1 if arm == 'calibrated' else 1)
        self.assertEqual(report['selected'], 'split')
        self.assertAlmostEqual(report['work'], 8.4)
        self.assertTrue(all(row['path'].startswith('calibrated/') for row in report['best'][:4]))

    def test_rejects_low_work_invalid_and_inconsistent_calibration(self):
        for bad_work, second_duration in ((0.8, 1), (None, 1), (1, 8)):
            with self.subTest(bad_work=bad_work, second_duration=second_duration):
                report = self.measure([10, 4, 2, second_duration, 4, 10, 3],
                                      lambda arm, i, bad=bad_work: bad if arm == 'calibrated' and i >= 2 else 1)
                self.assertEqual(report['selected'], 'split')
                self.assertFalse(any(row['path'].startswith('calibrated/') and row['case'] >= 4
                                     for row in report['attempts']))

    def test_failed_calibrated_remainder_retries_only_missing_cases(self):
        def work(arm, i):
            if arm == 'calibrated':
                return None if i == 5 else 2
            return 1

        report = self.measure([10, 6, 2, 2, 6, 10, 4, 4], work)
        self.assertEqual((report['selected'], report['threads']), ('control', 8))
        self.assertIn('calibrated failed after selection', report['reason'])
        self.assertEqual(report['best'][4]['path'], 'calibrated/4')
        self.assertEqual(report['best'][5]['path'], 'control/5')
        self.assertFalse(any(row['path'] == 'control/4' for row in report['attempts']))

    def test_two_group_savings_can_still_fail_the_overall_gate(self):
        # The first group dominates the control work; the second dominates the calibrated work.
        def work(arm, i):
            return {'control': (100, 1), 'split': (0, 0), 'calibrated': (100, 1000)}[arm][i >= 2]
        report = self.measure([2, 1, 1, 2900, 4, 3], work)
        self.assertEqual(report['pairs'][1]['order'], ['calibrated', 'control'])
        self.assertEqual(report['selected'], 'control')
        self.assertTrue(all(pair['calibrated_saving'] >= .25 for pair in report['pairs']))
        self.assertIsNone(report['pairs'][1]['saving'])  # no ordinary split in this group

    def test_no_speculative_work_when_the_remaining_time_is_needed_for_controls(self):
        args = SimpleNamespace(cores=8, split=2, hourly=None, challenger=None, managed=True, unit_timeout=12)
        with (mock.patch.object(pool.split, 'time', SimpleNamespace(monotonic=iter([0, 0, 3, 3, 6, 6, 6, 12, 12]).__next__)),
              mock.patch.object(pool.split, 'attempt', side_effect=lambda a, arm, i, threads, case: {'work': 1}) as run):
            report = pool.split.measure(args, list(range(8)), trial_threads=4)
        self.assertTrue(report['complete'])
        self.assertNotIn('calibrated', [c.args[1] for c in run.call_args_list])
        self.assertIn('skipped', report['pairs'][0]['calibrated'])

    def test_timeout_before_older_worker_creates_its_process_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            interpreter = Path(tmp) / 'delayed'
            interpreter.write_text('#!/bin/sh\nexec sleep 2\n')
            interpreter.chmod(0o700)
            old = SimpleNamespace(version_info=(3, 10), executable=str(interpreter))
            with mock.patch.object(pool.split, 'sys', old), self.assertRaises(subprocess.TimeoutExpired):
                pool.split.checked_run(['true'], time.monotonic() + .1)

    def test_calibration_does_not_replace_stall_rechecks(self):
        def work(arm, i):
            return int(arm == 'challenger' or (arm == 'split' and i >= 2))
        report = self.measure([1] * 7, work, hint='split', challenger='alt')
        self.assertEqual(report['selected'], 'control')
        self.assertTrue(all('challenger' in pair and 'calibrated' not in pair for pair in report['pairs']))

    def test_history_is_scoped_to_candidate_budget(self):
        split = pool.split
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / 'profile'
            trial = {'complete': True, 'selected': 'split', 'pairs': [{}, {}], 'remainder_work': 1, 'trial_threads': 3}
            split.remember(base, trial)
            self.assertEqual(split.matching_prior(split.prior(base), 3), 'split')
            self.assertIsNone(split.matching_prior(split.prior(base), 2))
            self.assertIsNone(split.matching_prior(split.prior(base), None))
            split.remember(base, {**trial, 'selected': 'calibrated'})
            self.assertEqual(split.matching_prior(split.prior(base), 3), 'calibrated')
            self.assertIsNone(split.matching_prior(split.prior(base), 4))


class Helpers(unittest.TestCase):
    def test_gpu_family(self):
        self.assertEqual(pool.gpu_family("H100")[1:], (["H100_SXM", "H100_PCIE", "H100_NVL"], "h100"))
        self.assertEqual(pool.gpu_family("rtx 4090")[1:], (["RTX_4090"], "4090"))
        self.assertEqual(pool.gpu_family("L40S")[2], "l40s")
        self.assertEqual(pool.gpu_family("RTX PRO 5000")[1], ["RTX_PRO_5000"])
        self.assertEqual(pool.gpu_family("RTX PRO 6000")[1], ["RTX_PRO_6000_S", "RTX_PRO_6000_WS", "RTX_PRO_6000_Max-Q"])

    def test_vast_label_needs_both_fields(self):
        self.assertEqual(pool.parse_vast_label("owner=x"), (None, None))
        self.assertEqual(pool.parse_vast_label("expires=1800000000"), (None, None))
        self.assertEqual(pool.parse_vast_label(None), (None, None))
        self.assertEqual(pool.parse_vast_label("job owner=a-1;expires=1800000000 note"), ("a-1", 1800000000))

    def test_session_token_parse(self):
        self.assertEqual(pool.parse_vast_session("owner=a;expires=1800000000;.s-0a1b2c3d"), "0a1b2c3d")
        self.assertEqual(pool.parse_vast_session("job-7.s-0a1b2c3d"), "0a1b2c3d")
        self.assertIsNone(pool.parse_vast_session("job-7.s-0a1b2c3d note"))
        self.assertIsNone(pool.parse_vast_session("job-7.s-0A1B2C3D"))
        self.assertIsNone(pool.parse_vast_session(None))
        self.assertEqual(pool.parse_nebius_session({"pool-session": "0a1b2c3d"}), "0a1b2c3d")
        self.assertIsNone(pool.parse_nebius_session({"pool-session": "nope"}))

    def test_idle_now_vectors(self):
        # readings recorded from a 3-core test rental on 2026-12-06, then the edges
        cases = [
            ((None, None, 0.0, 3.0), None), (("loading", None, 0.0, 3.0), None),
            (("running", 0.0, 0.24, 3.0), True), (("running", 0.0, 33.56333333333333, 3.0), False),
            (("running", 0.0, 66.74333333333333, 3.0), False), (("running", 0.0, 0.0, 3.0), True),
            (("exited", 0.0, 0.0, 3.0), None),
            (("running", 0.0, 12.49, 4.0), True), (("running", 0.0, 12.5, 4.0), False),
            (("running", 37.0, 0.0, 3.0), False),
            (("running", None, 0.0, 3.0), None), (("running", -1, 0.0, 3.0), None),
            (("running", "0", 0.0, 3.0), None), (("running", float("nan"), 0.0, 3.0), None),
            (("running", 0.0, None, 3.0), None), (("running", 0.0, -2, 3.0), None),
            (("running", 0.0, 0.0, 0), None), (("running", True, 0.0, 3.0), None),
        ]
        for args, want in cases:
            self.assertIs(pool.idle_now(*args), want, args)

    def test_iso_timestamps_parse_on_any_python(self):
        # Nebius sends a "Z" and up to nine fraction digits; Python before 3.11 takes neither
        self.assertEqual(pool._iso_to_ts("2027-01-15T08:00:00Z"), NOW)
        self.assertEqual(pool._iso_to_ts("2027-01-15T08:00:00.783547123Z"), NOW)
        self.assertEqual(pool._iso_to_ts("2027-01-15T08:00:00+00:00"), NOW)
        self.assertIsNone(pool._iso_to_ts("yesterday"))

    def test_ttl(self):
        self.assertEqual(pool.parse_ttl("2d"), 2 * DAY)
        self.assertEqual(pool.parse_ttl("45m"), 2700)
        with self.assertRaises(pool.UsageError):
            pool.parse_ttl("")

    def test_explicit_adapter_dispatch_fails_closed(self):
        """Unknown adapter names must raise UsageError rather than falling through to Azure."""
        for table, action in (
            (pool.PRICE_ADAPTERS, "prices"),
            (pool.RESOURCE_ADAPTERS, "ls/sweep"),
            (pool.LABEL_ADAPTERS, "label"),
            (pool.CURRENT_ADAPTERS, "sweep current"),
            (pool.DESTROY_ADAPTERS, "sweep destroy"),
        ):
            with self.assertRaises(pool.UsageError):
                pool._dispatch(table, "bogus-provider", action)


FAKE_COLAB_SDK = textwrap.dedent('''\
    #!/usr/bin/env python3
    import hashlib, json, os, sys, time
    from pathlib import Path

    d = Path(os.environ["FAKE_COLAB_DIR"])
    req = json.loads(sys.stdin.read() or "{}")
    op = sys.argv[1]
    payload = req.get("payload") or {}
    with open(d / "colab_calls.log", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"op": op, "payload": payload}) + "\\n")

    def save(path, doc):
        # whole or not at all, as the runner writes it: `job-status` reads this file while a job runs
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc), encoding="utf-8")
        os.replace(tmp, path)


    def read_assignments():
        p = d / "assignments.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []

    def write_assignments(rows):
        (d / "assignments.json").write_text(json.dumps(rows), encoding="utf-8")

    mode = os.environ.get("FAKE_COLAB_MODE", "ok")

    if op == "usage":
        if mode == "usage_fail":
            print(json.dumps({"error": "401 unauthorized"}))
            sys.exit(0)
        print(json.dumps({
            "balance_cu": 2725.45,
            "usage_rate_per_hr": 0.0,
            "active_assignments": len(read_assignments()),
            "observed_at": "2027-01-15T08:00:00Z",
        }))
    elif op == "assignments":
        print(json.dumps({"assignments": read_assignments(), "observed_at": "2027-01-15T08:00:00Z"}))
    elif op == "unassign":
        ep = payload["endpoint"]
        if mode == "unassign_fail":
            print(json.dumps({"released": False, "error": "backend 503"}))
            sys.exit(0)
        rows = [r for r in read_assignments() if r["endpoint"] != ep]
        write_assignments(rows)
        print(json.dumps({"released": True}))
    elif op == "reconcile":
        nbh = payload["notebook_hash"]
        rec_map = json.loads((d / "reconcile.json").read_text()) if (d / "reconcile.json").is_file() else {}
        ep = rec_map.get(nbh)
        print(json.dumps({"found": bool(ep), "endpoint": ep}))
    elif op == "run_job":
        binding = payload["binding"]
        attempt_dir = Path(payload["attempt_dir"])
        receipt_path = Path(payload["receipt_path"])
        receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
        if mode == "crash_mid_assign":
            ep = "m-h100-orphan-1"
            rows = read_assignments()
            rows.append({"endpoint": ep, "accelerator": "H100", "variant": "GPU", "machine_shape": "STANDARD"})
            write_assignments(rows)
            (d / "reconcile.json").write_text(json.dumps({binding["notebook_hash"]: ep}), encoding="utf-8")
            print("simulated crash with user@example.com and https://proxy.example.com/?token=secret", file=sys.stderr)
            sys.exit(1)
        ep = "m-h100-job-1"
        if mode == "slow_assign":
            receipt["phase"] = "allocating"
            save(receipt_path, receipt)
            (d / "asking").touch()
            for _ in range(600):
                if (d / "grant").exists():
                    break
                time.sleep(0.05)
            (d / "granted").touch()
        if mode == "no_answer":
            receipt.update({"state": "refused", "phase": "done", "cleanup_status": "not_allocated",
                            "grant_unsettled": True, "finished_at": "2027-01-15T08:01:00Z", "reason": "HTTP 503"})
            save(receipt_path, receipt)
            print(json.dumps({"receipt": receipt}))
            sys.exit(0)
        if mode == "running":
            receipt.update({"runtime_id": ep, "state": "running", "phase": "running", "cleanup_status": "active"})
            save(receipt_path, receipt)
            (d / "asking").touch()
            while not Path(payload["cancel_flag"]).exists():
                time.sleep(0.05)
            time.sleep(1.0)
            receipt.update({"state": "cancelled", "phase": "done", "cleanup_status": "released", "stdout": "42 rows so far"})
            save(receipt_path, receipt)
            print(json.dumps({"receipt": receipt}))
            sys.exit(0)
        if mode == "wrong_hw":
            actual = {"machine": "x86_64", "cpus": 12, "mem_total_bytes": 80 * 2**30,
                      "gpus": [{"name": "NVIDIA A100-SXM4-40GB", "compute_cap": "8.0", "memory_total_mib": 40960}]}
            ok_hw, reason = False, "runtime GPU 'NVIDIA A100-SXM4-40GB' compute capability '8.0' does not match required '9.0'"
            receipt.update({
                "runtime_id": ep,
                "actual_hardware": actual,
                "state": "refused",
                "phase": "done",
                "cleanup_status": "released",
                "finished_at": "2027-01-15T08:01:00Z",
                "reason": f"hardware verification failed: {reason}",
            })
            save(receipt_path, receipt)
            print(json.dumps({"receipt": receipt}))
            sys.exit(0)
        actual = {"machine": "x86_64", "cpus": 26, "mem_total_bytes": 167 * 2**30,
                  "gpus": [{"name": "NVIDIA H100 80GB HBM3", "compute_cap": "9.0", "memory_total_mib": 81559}]}
        out_dir = attempt_dir / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        verified_outputs = {}
        for name in binding.get("outputs") or []:
            body = f"result for {name}\\n".encode("utf-8")
            (out_dir / name).write_bytes(body)
            verified_outputs[name] = hashlib.sha256(body).hexdigest()
        cleanup_status = "released"
        if mode == "release_failed":
            cleanup_status = "release_failed"
            rows = read_assignments()
            rows.append({"endpoint": ep, "accelerator": "H100", "variant": "GPU", "machine_shape": "STANDARD"})
            write_assignments(rows)
        receipt.update({
            "runtime_id": ep,
            "actual_hardware": actual,
            "state": "succeeded",
            "phase": "done",
            "returncode": 0,
            "stdout": "QK PASS\\nPV PASS\\n",
            "stderr": "",
            "outputs": verified_outputs,
            "cleanup_status": cleanup_status,
            "finished_at": "2027-01-15T08:02:00Z",
            "quota_observation": {
                "before": {"balance_cu": 2725.45, "usage_rate_per_hr": 0.0, "active_assignments": 0, "observed_at": "2027-01-15T08:00:00Z"},
                "after": {"balance_cu": 2725.00, "usage_rate_per_hr": 0.0, "active_assignments": 0, "observed_at": "2027-01-15T08:02:00Z"},
            },
        })
        save(receipt_path, receipt)
        print(json.dumps({"receipt": receipt}))
    else:
        print(json.dumps({"error": f"unexpected op {op}"}))
        sys.exit(2)
''')


class NotebookPlacement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.config = self.d / 'venues.json'
        self.venues = [{'name': 'kaggle', 'job_adapter': 'kaggle', 'account': 'example', 'tool': 'unused'},
                       {'name': 'colab', 'adapter': 'colab', 'tool': 'unused'}]
        self.config.write_text(json.dumps({'venues': self.venues}))
        env = mock.patch.dict(os.environ, COMPUTE_POOL_FILE=str(self.config), COMPUTE_POOL_STATE_DIR=str(self.d))
        env.start()
        self.addCleanup(env.stop)
        self.hours = 'resource,used,remaining,total,refreshAt\nGPU,0h,30h,30h,2027-01-01\nTPU,0h,20h,20h,2027-01-01'
        self.remote = 'QUEUED'
        self.data = b'computed result'
        self.pushes = []
        self.corrupt = False
        fake = mock.patch.object(pool.kaggle, 'call', side_effect=self.vendor)
        self.calls = fake.start()
        self.addCleanup(fake.stop)
        self.base = ['run', '--venue', 'included', '--accelerator', 'T4', '--key', 'case1', '--output', 'answer']

    def vendor(self, venue, *args, **kwargs):
        if args[0] == 'quota':
            return self.hours
        if args[1] == 'push':
            folder = Path(args[args.index('-p') + 1])
            meta = json.loads((folder / 'kernel-metadata.json').read_text())
            self.assertIs(meta['is_private'], True)
            self.assertIs(meta['enable_internet'], False)
            self.assertEqual(meta['machine_shape'], 'NvidiaTeslaT4')
            self.pushes.append(meta['id'])
            self.run_script = (folder / 'main.py').read_text()
            if self.remote == 'lost':
                raise pool.kaggle.Unavailable('response lost')
            return 'Kernel version 1 successfully pushed.'
        self.assertEqual(args[2], self.pushes[-1] + '/1')
        if args[1] == 'status':
            return f'{args[2]} has status "KernelWorkerStatus.{self.remote}"'
        self.assertEqual(args[1], 'output')
        folder = Path(args[args.index('-p') + 1])
        record = json.loads((self.d / 'kaggle/example/case1.json').read_text())
        (folder / 'receipt.json').write_text(json.dumps({
            'nonce': 'wrong' if self.remote == 'complete' else record['nonce'], 'state': 'succeeded',
            'exit_code': 0, 'hashes': [hashlib.sha256(self.data).hexdigest()], 'log': 'actual log'}))
        (folder / 'result-0.bin').write_bytes(b'changed' if self.corrupt else self.data)
        return ''

    def cli(self, *argv, rc=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            actual = pool.main([*argv, '--json'] if argv[0] != 'run' else [*argv, '--json', '--', 'python3', 'model.py'])
        self.assertEqual(actual, rc, out.getvalue())
        return json.loads(out.getvalue())

    def test_quota_price_fit_and_no_calls_offline(self):
        self.cli('status', '--offline')
        self.calls.assert_not_called()
        # No live subscription query: only Kaggle is under test for this read.
        self.config.write_text(json.dumps({'venues': self.venues[:1]}))
        self.assertEqual(self.cli('status')['venues'][0]['credit'][1]['hours']['remaining'], 20)
        self.config.write_text(json.dumps({'venues': self.venues}))
        prices = self.cli('prices', '--gpu', 'T4', '--duration', '13h')['weekly_options']
        self.assertIn('12h', prices[0]['reason'])
        self.assertEqual(self.cli(*self.base, '--plan')['venue'], 'kaggle')
        self.assertFalse((self.d / 'included/case1.json').exists())
        for flag, amount in [('--gpu-mem', '24G'), ('--mem', '96G')]:
            self.assertIn('no included shape fits', self.cli(*self.base, flag, amount, '--plan', rc=4)['reason'])
        self.assertEqual(self.cli(*self.base, '--timeout', '13h', '--plan')['venue'], 'colab')
        self.cli(*self.base, '--input', 'credentials.json', '--plan', rc=4)
        self.assertFalse(self.pushes)
        self.hours = self.hours.replace('0h,30h,30h', '30h,0h,30h')
        self.assertEqual(self.cli(*self.base, '--plan')['venue'], 'colab')
        self.assertFalse(self.pushes)
        self.hours = 'invalid response'
        self.assertEqual(self.cli(*self.base, '--plan')['venue'], 'colab')
        self.assertEqual(self.cli('run', '--venue', 'kaggle', '--accelerator', 'T4', rc=4)['state'], 'refused')

    def test_lost_reply_does_not_reroute_or_duplicate_and_results_are_pinned(self):
        self.remote = 'lost'
        self.assertEqual(self.cli(*self.base, '--detach', rc=7)['state'], 'unknown')
        self.hours = 'unreadable'
        self.remote = 'RUNNING'
        self.assertEqual(self.cli(*self.base, '--detach')['state'], 'running')
        self.assertEqual(self.cli('jobs')['jobs'][0]['state'], 'running')
        self.assertEqual(self.cli('job-cancel', 'case1', rc=4)['state'], 'refused')
        self.assertEqual(self.cli(*self.base, '--timeout', '1h', rc=4)['state'], 'refused')
        self.assertEqual(len(self.pushes), 1)
        self.remote = 'complete'  # mismatched nonce despite a successful provider exit
        self.assertEqual(self.cli('job-status', 'case1', rc=7)['state'], 'unknown')
        self.remote = 'COMPLETE'
        self.assertEqual(self.cli('job-logs', 'case1')['stdout'], 'actual log')
        dest = self.d / 'results'
        self.corrupt = True
        self.cli('job-result', 'case1', '--into', str(dest), rc=7)
        self.assertFalse(dest.exists())
        self.corrupt = False
        self.cli('job-result', 'case1', '--into', str(dest))
        self.assertEqual((dest / 'answer').read_bytes(), self.data)
        self.cli('job-result', 'case1', '--into', str(dest), rc=7)
        self.assertEqual((dest / 'answer').read_bytes(), self.data)

    def test_real_script_wrapper_and_unsafe_input(self):
        bad = self.d / '.env'
        bad.write_text('do not upload')
        self.cli('run', '--venue', 'kaggle', '--accelerator', 'T4', '--input', str(bad), rc=4)
        self.assertFalse(self.pushes)
        model = self.d / 'model.py'
        model.write_text('from pathlib import Path\nPath("answer").write_bytes(b"computed result")\n')
        self.cli(*self.base, '--input', str(model), '--detach')
        (self.d / 'main.py').write_text(self.run_script)
        fake = self.d / 'nvidia-smi'
        fake.write_text('#!/bin/sh\nprintf "Tesla T4\\nTesla T4\\n"\n')
        fake.chmod(0o700)
        env = {**os.environ, 'PATH': str(self.d) + os.pathsep + os.environ['PATH']}
        subprocess.run([sys.executable, '-I', 'main.py'], cwd=self.d, check=True, env=env)
        self.assertEqual((self.d / 'result-0.bin').read_bytes(), self.data)
        fake.write_text('#!/bin/sh\nprintf "Tesla T4\\n"\n')
        subprocess.run([sys.executable, '-I', 'main.py'], cwd=self.d, check=True, env=env)
        self.assertEqual(json.loads((self.d / 'receipt.json').read_text())['state'], 'failed')

    def test_protected_directory_alias_and_bad_outputs_never_bind(self):
        private = self.d / '.secrets'
        private.mkdir()
        (private / 'data.txt').write_text('fixture')
        alias = self.d / 'alias'
        alias.symlink_to(private, target_is_directory=True)
        for v in ('kaggle', 'included'):
            doc = self.cli('run', '--key', 'case1', '--venue', v, '--accelerator', 'T4',
                           '--detach', '--input', str(alias / 'data.txt'), rc=4)
            self.assertIn('stay home', doc['reason'])
        self.hours = 'unavailable'
        for extra in (['--plan'], ['--detach']):
            self.cli(*self.base, '--output', '../escape', *extra, rc=4)
        self.assertFalse((self.d / 'included/case1.json').exists())
        self.assertFalse(self.pushes)

    def test_confirmed_push_survives_one_status_miss(self):
        self.remote = 'COMPLETE'
        def one_miss(v, *args, **kw):
            if args[1] == 'status':
                self.calls.side_effect = self.vendor
                raise pool.kaggle.Unavailable('404')
            return self.vendor(v, *args, **kw)
        self.calls.side_effect = one_miss
        with mock.patch.object(pool.kaggle, 'POLL', 0):
            doc = self.cli(*self.base)
        self.assertEqual(doc['state'], 'succeeded')
        self.assertEqual(len(self.pushes), 1)

    def test_no_outputs_still_needs_explicit_empty_hashes(self):
        self.cli(*self.base[:-2], '--detach')
        self.remote = 'COMPLETE'
        def incomplete(v, *args, **kw):
            out = self.vendor(v, *args, **kw)
            if args[1] == 'output':
                file = Path(args[args.index('-p') + 1]) / 'receipt.json'
                receipt = json.loads(file.read_text())
                del receipt['hashes']
                file.write_text(json.dumps(receipt))
            return out
        self.calls.side_effect = incomplete
        self.cli('job-status', 'case1', rc=7)
        self.assertEqual(json.loads((self.d / 'kaggle/example/case1.json').read_text())['state'], 'starting')

    def test_included_rejects_incompatible_requests_before_binding(self):
        for extra in (['--dataset', 'example'], ['--gpu', 'cuda', '--accelerator', 'CPU'],
                      ['--gpu', 'cuda', '--accelerator', 'V5E1'], ['--gpu', 'tpu', '--accelerator', 'T4']):
            self.cli('run', '--venue', 'included', '--key', 'conflict', '--plan', *extra, rc=4)
        self.cli('run', '--venue', 'included', '--key', 'conflict', '--dataset', 'example', rc=4)
        self.assertFalse((self.d / 'included/conflict.json').exists())

    def test_tpu_worker_rejects_different_family(self):
        for kind, count, expected in [('TPU v5p', 8, 'failed'), ('TPU v5 lite', 8, 'succeeded'),
                                      ('TPU v5e', 7, 'failed'), ('TPU v5e', 8, 'succeeded')]:
            probe = self.d / 'python3'
            probe.write_text("#!/bin/sh\nprintf '%s' '" + json.dumps([kind] * count) + "'\n")
            probe.chmod(0o700)
            job = {'nonce': 'fixture', 'card': 'TPUV5E8', 'files': {}, 'timeout': 10, 'argv': ['true'], 'outputs': []}
            script = 'JOB = ' + repr(job) + '\n' + pool.kaggle.WORKER
            env = {**os.environ, 'PATH': str(self.d) + os.pathsep + os.environ['PATH']}
            subprocess.run([sys.executable, '-I', '-c', script], cwd=self.d, check=True, env=env)
            self.assertEqual(json.loads((self.d / 'receipt.json').read_text())['state'], expected, kind)

    def test_two_launchers_one_push(self):
        args = pool.build_parser().parse_args([*self.base, '--detach', '--', 'python3', 'model.py'])
        pushing, release = threading.Event(), threading.Event()
        def delayed(v, *argv, **kw):
            if argv[1] == 'push':
                pushing.set()
                self.assertTrue(release.wait(10))
            elif argv[1] == 'status' and not release.is_set():
                record = json.loads((self.d / 'kaggle/example/case1.json').read_text())
                self.assertEqual(argv[2], record['kernel'] + '/1')
                raise pool.kaggle.Unavailable('not visible yet')
            return self.vendor(v, *argv, **kw)
        self.calls.side_effect = delayed
        with concurrent.futures.ThreadPoolExecutor(2) as workers, mock.patch.object(pool, '_emit_job', side_effect=lambda d, *_: d):
            first = workers.submit(pool.cmd_run, args)
            try:
                self.assertTrue(pushing.wait(10))
                second = workers.submit(pool.cmd_run, args).result(timeout=10)
                self.assertEqual(second['state'], 'unknown')
            finally:
                release.set()
            self.assertEqual(first.result()['kernel'], second['kernel'])
            recovered = pool.cmd_run(args)
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(recovered['kernel'], second['kernel'])
        self.assertEqual(recovered['state'], 'starting')


class ComputePoolColab(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-colab-")
        self.d = Path(self.temp.name)
        self.fake_sdk = self.d / "fake-colab-sdk"
        self.fake_sdk.write_text(FAKE_COLAB_SDK, encoding="utf-8")
        self.fake_sdk.chmod(0o755)
        self.fake_colab_cli = self.d / "colab"
        self.fake_colab_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.fake_colab_cli.chmod(0o755)
        (self.d / "assignments.json").write_text("[]", encoding="utf-8")
        self.pool_file = self.d / "compute-pool.json"
        self.pool_file.write_text(json.dumps({
            "venues": [{
                "name": "colab",
                "state": "wired",
                "adapter": "colab",
                "tool": str(self.fake_colab_cli),
                "adc_path": str(self.d / "adc.json"),
                "rents": "Colab GPU/CPU/TPU runtimes",
                "allowed": "bounded ML/compute; no Docker, no deepfake/proxy serving",
                "credit": [],
                "missing": [],
                "notes": "live CU balance",
            }]
        }), encoding="utf-8")
        self.state_dir = self.d / "state"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.d),
            "COMPUTE_POOL_FILE": str(self.pool_file),
            "COMPUTE_POOL_STATE_DIR": str(self.state_dir),
            "COMPUTE_POOL_NOW": str(NOW),
            "COMPUTE_POOL_LOCK": str(self.d / "pool.lock"),
            "COLAB_RUNNER_FAKE_BIN": str(self.fake_sdk),
            "FAKE_COLAB_DIR": str(self.d),
            "CLAUDE_CODE_SESSION_ID": "deadbeef-1111-2222-3333-444444444444",
        }

    def tearDown(self):
        self.temp.cleanup()

    def run_cli(self, *args, extra_env=None):
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        return subprocess.run([str(CLI), *args], capture_output=True, text=True, env=env, check=False)

    def calls(self):
        p = self.d / "colab_calls.log"
        if not p.is_file():
            return []
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_status_reads_live_cu_without_fabricating_usd(self):
        p = self.run_cli("status", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        v = data["venues"][0]
        self.assertEqual(v["name"], "colab")
        c = v["credit"][0]
        self.assertEqual(c["billing_surface"], "colab_compute_units")
        self.assertEqual(c["balance_cu"], 2725.45)
        self.assertNotIn("usd", c)

        p_off = self.run_cli("status", "--offline", "--json")
        self.assertEqual(p_off.returncode, 0, p_off.stderr)
        self.assertEqual(json.loads(p_off.stdout)["venues"][0]["credit"], [])

    def test_prices_exposes_subscription_options_without_fake_usd_rows(self):
        p = self.run_cli("prices", "--gpu", "H100", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["rows"], [])
        self.assertEqual(len(data["subscription_options"]), 1)
        opt = data["subscription_options"][0]
        self.assertEqual(opt["shape"], "H100")
        self.assertEqual(opt["compute_cap"], "9.0")
        self.assertEqual(opt["billing_surface"], "colab_compute_units")

    def test_assignment_list_recovers_from_a_wrapped_tls_eof(self):
        runner = pool.colab_runner
        client = mock.Mock()
        # Requests wraps urllib3's MaxRetryError even with retries set to zero.
        error = OSError("Max retries exceeded")
        error.__context__ = Exception("transport error")
        error.__context__.__cause__ = ssl.SSLEOFError()
        item = mock.Mock(endpoint="m-owned", accelerator="T4", variant="GPU", machine_shape="STANDARD")
        client.list_assignments.side_effect = [error, [item]]
        with mock.patch.object(runner, "_build_sdk_client", return_value=client), mock.patch.object(time, "sleep"):
            self.assertEqual(runner._sdk_assignments()["assignments"][0]["endpoint"], "m-owned")
        self.assertEqual(client.list_assignments.call_count, 2)

    def test_assignment_list_retries_eof_wrapped_as_an_argument_but_not_a_bad_certificate(self):
        runner = pool.colab_runner
        for error in (ssl.SSLEOFError, ssl.SSLCertVerificationError):
            with self.subTest(error=error):
                # During a request urllib3 can keep the TLS exception only in SSLError.args.
                wrapped = OSError("Max retries exceeded")
                wrapped.__context__ = Exception("transport error")
                wrapped.__context__.__cause__ = Exception(error())
                client = mock.Mock()
                client.list_assignments.side_effect = [wrapped, []]
                with mock.patch.object(runner, "_build_sdk_client", return_value=client), mock.patch.object(time, "sleep"):
                    if error is ssl.SSLEOFError:
                        self.assertEqual(runner._sdk_assignments()["assignments"], [])
                        self.assertEqual(client.list_assignments.call_count, 2)
                    else:
                        with self.assertRaises(OSError):
                            runner._sdk_assignments()
                        client.list_assignments.assert_called_once_with()

    def test_assignment_list_propagates_persistent_eof_and_fails_fast_on_bad_certificates(self):
        runner = pool.colab_runner
        for error, attempts in ((ssl.SSLEOFError, 3), (ssl.SSLCertVerificationError, 1)):
            with self.subTest(error=error):
                client = mock.Mock()
                client.list_assignments.side_effect = error
                with mock.patch.object(runner, "_build_sdk_client", return_value=client), mock.patch.object(time, "sleep"), \
                        self.assertRaises(error):
                    runner._sdk_assignments()
                self.assertEqual(client.list_assignments.call_count, attempts)

    def test_tls_eof_during_release_verification_retries_only_the_read(self):
        runner = pool.colab_runner
        client = mock.Mock()
        client.list_assignments.side_effect = [ssl.SSLEOFError(), []]
        with mock.patch.object(runner, "_build_sdk_client", return_value=client), mock.patch.object(time, "sleep"):
            self.assertTrue(runner._sdk_unassign({"endpoint": "m-owned"})["released"])
        client.unassign.assert_called_once_with("m-owned")
        self.assertEqual(client.list_assignments.call_count, 2)

    def test_eof_on_unassign_does_not_make_a_different_read_error_retryable(self):
        runner = pool.colab_runner
        client = mock.Mock()
        client.unassign.side_effect = ssl.SSLEOFError
        client.list_assignments.side_effect = ssl.SSLCertVerificationError
        with mock.patch.object(runner, "_build_sdk_client", return_value=client), mock.patch.object(time, "sleep"), \
                self.assertRaises(ssl.SSLCertVerificationError):
            runner._sdk_unassign({"endpoint": "m-owned"})
        client.unassign.assert_called_once_with("m-owned")
        client.list_assignments.assert_called_once_with()

    def test_sweep_destroys_only_expired_owned_endpoint_never_external_browser_notebook(self):
        (self.d / "assignments.json").write_text(json.dumps([
            {"endpoint": "m-browser-1", "accelerator": "T4", "variant": "GPU", "machine_shape": "STANDARD"},
            {"endpoint": "m-owned-expired", "accelerator": "H100", "variant": "GPU", "machine_shape": "STANDARD"},
            {"endpoint": "m-owned-fresh", "accelerator": "G4", "variant": "GPU", "machine_shape": "STANDARD"},
        ]), encoding="utf-8")
        leases_dir = self.state_dir / "colab"
        leases_dir.mkdir(parents=True, exist_ok=True)
        (leases_dir / "leases.json").write_text(json.dumps({
            "run-exp": {"run_id": "run-exp", "endpoint": "m-owned-expired", "owner": "camp-a", "expires": NOW - 3600, "status": "active", "created_at": NOW - 7200},
            "run-ok": {"run_id": "run-ok", "endpoint": "m-owned-fresh", "owner": "camp-a", "expires": NOW + 3600, "status": "active", "created_at": NOW - 600},
        }), encoding="utf-8")

        p = self.run_cli("sweep", "--venue", "colab", "--apply", "--grace", "30m", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        rep = json.loads(p.stdout)
        self.assertEqual([r["id"] for r in rep["destroyed"]], ["m-owned-expired"])
        self.assertEqual([r["id"] for r in rep["unlabelled"]], ["m-browser-1"])
        remaining = [r["endpoint"] for r in json.loads((self.d / "assignments.json").read_text())]
        self.assertEqual(sorted(remaining), ["m-browser-1", "m-owned-fresh"])

    def test_label_renews_endpoint_and_protects_from_sweep(self):
        (self.d / "assignments.json").write_text(json.dumps([
            {"endpoint": "m-ep-1", "accelerator": "G4", "variant": "GPU", "machine_shape": "STANDARD"},
        ]), encoding="utf-8")
        p = self.run_cli("label", "colab", "m-ep-1", "--owner", "camp-b", "--ttl", "2h")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("labelled colab m-ep-1: owner camp-b", p.stdout)
        p_ls = self.run_cli("ls", "--venue", "colab", "--json")
        rows = json.loads(p_ls.stdout)["resources"]
        self.assertEqual(rows[0]["owner"], "camp-b")
        self.assertEqual(rows[0]["flag"], "")

    def test_run_names_the_way_round_the_input_limit(self):
        big, folder = self.d / "big.npz", self.d / "folder"
        folder.mkdir()
        with open(big, "wb") as f:
            f.truncate(48 * 2**20)
        self.assertEqual(self.run_cli("run", "--key", "fits", "--input", str(big), "--detach", "--", "true").returncode, 0, "the limit is 64 MiB")
        for more, says in ((["--transfer", "16M", "--input", str(big)], "come to 48 MiB, and this job may carry 16 MiB: add --transfer 64M"),
                           (["--input", str(folder)], "is a folder, and Colab takes files"),):
            p = self.run_cli("run", "--key", "k", *more, "--", "true")
            self.assertEqual(p.returncode, 4, p.stderr)
            self.assertIn(says, p.stdout)
        with open(big, "wb") as f:
            f.truncate(65 * 2**20)
        self.assertIn("compute-pool dataset-put NAME FOLDER", self.run_cli("run", "--key", "k", "--input", str(big), "--", "true").stdout)

    def test_run_refuses_incompatible_needs_before_any_sdk_call(self):
        for bad_args in (
            ("--needs", "docker", "--", "python3", "-c", "print(1)"),
            ("--needs", "deepfake", "--", "python3", "-c", "print(1)"),
            ("--gpu", "metal", "--", "python3", "-c", "print(1)"),
            ("--platform", "darwin-arm64", "--", "python3", "-c", "print(1)"),
            ("--needs", "sm_90a", "--accelerator", "A100", "--", "python3", "-c", "print(1)"),
        ):
            p = self.run_cli("run", "--venue", "colab", "--json", *bad_args)
            self.assertEqual(p.returncode, 4, (bad_args, p.stdout, p.stderr))
            self.assertEqual(json.loads(p.stdout)["state"], "refused")
        self.assertEqual(self.calls(), [])

    def test_run_succeeds_verifies_outputs_idempotent_key_and_result_into(self):
        inp = self.d / "wgmma_test.py"
        inp.write_text("print('QK PASS')\n", encoding="utf-8")
        p = self.run_cli(
            "run", "--venue", "colab", "--key", "hopper-1", "--needs", "sm_90a",
            "--input", str(inp), "--output", "report.txt", "--json",
            "--", "python3", "wgmma_test.py",
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        doc = json.loads(p.stdout)
        self.assertEqual(doc["state"], "succeeded")
        self.assertEqual(doc["cleanup_status"], "released")
        self.assertEqual(doc["actual_hardware"]["gpus"][0]["compute_cap"], "9.0")
        self.assertIn("report.txt", doc["outputs"])

        # Same key + same request returns existing receipt without a second run_job call.
        before_runs = sum(1 for c in self.calls() if c["op"] == "run_job")
        p_retry = self.run_cli(
            "run", "--venue", "colab", "--key", "hopper-1", "--needs", "sm_90a",
            "--input", str(inp), "--output", "report.txt", "--json",
            "--", "python3", "wgmma_test.py",
        )
        self.assertEqual(p_retry.returncode, 0, p_retry.stderr)
        after_runs = sum(1 for c in self.calls() if c["op"] == "run_job")
        self.assertEqual(before_runs, after_runs)

        # Same key + changed command refuses cleanly.
        p_conflict = self.run_cli(
            "run", "--venue", "colab", "--key", "hopper-1", "--needs", "sm_90a",
            "--input", str(inp), "--output", "report.txt", "--json",
            "--", "python3", "other.py",
        )
        self.assertEqual(p_conflict.returncode, 4)
        self.assertIn("key conflict", json.loads(p_conflict.stdout)["reason"])

        # job-result --into copies SHA-256 verified output into a new directory.
        out_dest = self.d / "collected"
        p_res = self.run_cli("job-result", "hopper-1", "--into", str(out_dest), "--json")
        self.assertEqual(p_res.returncode, 0, p_res.stderr)
        self.assertEqual((out_dest / "report.txt").read_text(encoding="utf-8"), "result for report.txt\n")
        p = self.run_cli("job-status", "hopper-1", "--venue", "colab")
        self.assertIn(f"outputs: {out_dest}", p.stdout)
        self.assertNotIn("next:", p.stdout, "it is home already")
        shutil.rmtree(out_dest)
        self.assertIn("next: compute-pool job-result hopper-1", self.run_cli("job-status", "hopper-1", "--venue", "colab").stdout)

    def test_run_hardware_mismatch_refuses_and_releases(self):
        p = self.run_cli(
            "run", "--venue", "colab", "--key", "hw-mismatch", "--needs", "sm_90a", "--json",
            "--", "python3", "-c", "print(1)",
            extra_env={"FAKE_COLAB_MODE": "wrong_hw"},
        )
        self.assertEqual(p.returncode, 4)
        doc = json.loads(p.stdout)
        self.assertEqual(doc["state"], "refused")
        self.assertEqual(doc["cleanup_status"], "released")
        self.assertIn("hardware verification failed", doc["reason"])

    def test_crash_mid_assign_reconciles_by_notebook_hash_and_scrubs_secrets(self):
        p = self.run_cli(
            "run", "--venue", "colab", "--key", "crash-1", "--needs", "sm_90a", "--json",
            "--", "python3", "-c", "print(1)",
            extra_env={"FAKE_COLAB_MODE": "crash_mid_assign"},
        )
        self.assertEqual(p.returncode, 7)
        doc = json.loads(p.stdout)
        self.assertEqual(doc["state"], "unknown")
        self.assertEqual(doc["runtime_id"], "m-h100-orphan-1")
        self.assertEqual(doc["cleanup_status"], "released")
        self.assertNotIn("user@example.com", doc["reason"])
        self.assertNotIn("token=secret", doc["reason"])
        self.assertEqual(json.loads((self.d / "assignments.json").read_text()), [])

    def start_slow_run(self, key, mode="slow_assign", stdout=subprocess.DEVNULL):
        """A foreground run whose Colab request is under way; the caller is killed at cleanup."""
        caller = subprocess.Popen(
            [str(CLI), "run", "--venue", "colab", "--key", key, "--needs", "sm_90a", "--owner", "camp-a", "--json",
             "--", "python3", "-c", "print(1)"],
            stdout=stdout, stderr=subprocess.DEVNULL, start_new_session=True, text=True,
            env={**self.env, "FAKE_COLAB_MODE": mode})
        self.addCleanup(caller.wait)
        self.addCleanup(self.kill_group, caller.pid)
        self.wait_for(lambda: (self.d / "asking").exists())
        return caller

    @staticmethod
    def kill_group(pid):
        with contextlib.suppress(OSError):
            os.killpg(pid, signal.SIGKILL)

    def wait_for(self, ready, seconds=20):
        end = time.monotonic() + seconds
        while not ready():
            self.assertLess(time.monotonic(), end, "timed out")
            time.sleep(0.05)

    def job(self, key):
        return json.loads(self.run_cli("job-status", key, "--json").stdout)

    def test_a_killed_caller_leaves_the_run_going(self):
        # 2026-12-24: `timeout 280 compute-pool run` died between Colab's grant and the receipt,
        # and the machine stayed up with nobody's name on it
        caller = self.start_slow_run("killed-1")
        self.kill_group(caller.pid)
        caller.wait()
        self.assertIn(self.job("killed-1")["state"], ("starting", "running"))
        (self.d / "grant").touch()
        self.wait_for(lambda: self.job("killed-1")["state"] not in ("starting", "running"))
        doc = self.job("killed-1")
        self.assertEqual((doc["state"], doc["cleanup_status"]), ("succeeded", "released"))

    def test_cancel_stops_the_request_and_a_late_grant_is_swept(self):
        self.start_slow_run("cancel-1")
        p = self.run_cli("job-cancel", "cancel-1", "--json")
        doc = json.loads(p.stdout)
        self.assertEqual((doc["state"], doc["cleanup_status"]), ("cancelled", "not_allocated"))
        (self.d / "grant").touch()
        time.sleep(0.5)
        self.assertFalse((self.d / "granted").exists(), "the child kept asking Colab after the cancel")

        # Colab grants the request it already had, beside a notebook opened in a browser
        (self.d / "assignments.json").write_text(json.dumps([
            {"endpoint": "m-late", "accelerator": "H100", "variant": "GPU", "machine_shape": "STANDARD"},
            {"endpoint": "m-browser", "accelerator": "T4", "variant": "GPU", "machine_shape": "STANDARD"}]))
        (self.d / "reconcile.json").write_text(json.dumps({doc["notebook_hash"]: "m-late"}))
        rows = {r["id"]: r for r in json.loads(self.run_cli("ls", "--venue", "colab", "--json").stdout)["resources"]}
        self.assertEqual((rows["m-late"]["owner"], rows["m-browser"]["flag"]), ("camp-a", "UNLABELLED"))
        later = {"COMPUTE_POOL_NOW": str(NOW + 3600)}
        rep = json.loads(self.run_cli("sweep", "--venue", "colab", "--apply", "--grace", "30m", "--json", extra_env=later).stdout)
        self.assertEqual([r["id"] for r in rep["destroyed"]], ["m-late"])
        self.assertEqual([r["endpoint"] for r in json.loads((self.d / "assignments.json").read_text())], ["m-browser"])

    def test_cancel_releases_a_machine_granted_after_the_worker_died(self):
        self.start_slow_run("cancel-2")
        doc = self.job("cancel-2")
        self.kill_group(doc["supervisor_pid"])
        self.wait_for(lambda: self.job("cancel-2")["state"] == "unknown")
        (self.d / "assignments.json").write_text(json.dumps([
            {"endpoint": "m-late", "accelerator": "H100", "variant": "GPU", "machine_shape": "STANDARD"}]))
        (self.d / "reconcile.json").write_text(json.dumps({doc["notebook_hash"]: "m-late"}))
        doc = json.loads(self.run_cli("job-cancel", "cancel-2", "--json").stdout)
        self.assertEqual((doc["runtime_id"], doc["cleanup_status"]), ("m-late", "released"))
        self.assertEqual(json.loads((self.d / "assignments.json").read_text()), [])

    def test_cancelling_a_running_job_keeps_what_it_printed(self):
        self.start_slow_run("cancel-3", mode="running")
        doc = json.loads(self.run_cli("job-cancel", "cancel-3", "--json").stdout)
        self.assertEqual((doc["state"], doc["cleanup_status"], doc["stdout"]), ("cancelled", "released", "42 rows so far"))

    def test_the_caller_of_a_cancelled_run_is_told_it_was_cancelled(self):
        caller = self.start_slow_run("cancel-4", stdout=subprocess.PIPE)
        self.run_cli("job-cancel", "cancel-4", "--json")
        self.assertEqual(json.loads(caller.communicate(timeout=30)[0])["state"], "cancelled")

    def test_a_cancel_before_the_request_asks_colab_for_nothing(self):
        # the worker starts after the cancel: `run --detach`, then `job-cancel` at once
        self.run_cli("run", "--venue", "colab", "--key", "cancel-5", "--needs", "sm_90a", "--json", "--", "true")
        attempt = next((self.state_dir / "colab/attempts").glob("*/receipt.json")).parent
        doc = json.loads((attempt / "receipt.json").read_text())
        (attempt / "receipt.json").write_text(json.dumps(
            {**doc, "state": "starting", "phase": "queued", "runtime_id": None, "cleanup_status": "not_allocated"}))
        (attempt / "cancel.flag").touch()
        (self.d / "colab_calls.log").unlink()
        subprocess.run([sys.executable, str(ROOT / "bin/colab_runner.py"), "_worker", str(attempt / "worker_spec.json")],
                       env=self.env, check=True)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.job("cancel-5")["state"], "cancelled")

    def test_a_request_colab_never_answered_stays_open_after_a_cancel(self):
        self.run_cli("run", "--venue", "colab", "--key", "cancel-6", "--needs", "sm_90a", "--owner", "camp-a", "--json",
                     "--", "true", extra_env={"FAKE_COLAB_MODE": "no_answer"})
        doc = json.loads(self.run_cli("job-cancel", "cancel-6", "--json").stdout)
        self.assertEqual((doc["state"], doc["cleanup_status"]), ("refused", "not_allocated"))
        (self.d / "assignments.json").write_text(json.dumps([
            {"endpoint": "m-late", "accelerator": "H100", "variant": "GPU", "machine_shape": "STANDARD"}]))
        (self.d / "reconcile.json").write_text(json.dumps({doc["notebook_hash"]: "m-late"}))
        rows = json.loads(self.run_cli("ls", "--venue", "colab", "--json").stdout)["resources"]
        self.assertEqual([(r["id"], r["owner"]) for r in rows], [("m-late", "camp-a")])

    def test_a_request_that_times_out_or_drops_is_unsettled(self):
        runner = pool.colab_runner
        client_mod = mock.MagicMock()
        client_mod.ColabRequestError = type("ColabRequestError", (Exception,), {})
        client_mod.TooManyAssignmentsError = type("TooManyAssignmentsError", (Exception,), {})
        modules = {name: mock.MagicMock() for name in
                   ("colab_cli", "colab_cli.contents", "colab_cli.runtime", "colab_cli.state")}
        modules["colab_cli.client"] = client_mod
        for n, error in enumerate((TimeoutError, ConnectionError)):
            receipt = self.d / f"receipt-{n}.json"
            client = mock.MagicMock()
            client.assign.side_effect = error("no answer")
            client.get_consumption_user_info.side_effect = RuntimeError
            payload = {
                "binding": {"attempt": f"a{n}", "notebook_hash": "0" * 32, "timeout": 60, "argv": ["true"],
                            "requested_hardware": {"variant": "GPU", "accelerator": "H100"}},
                "tar_path": str(self.d / "none.tgz"), "attempt_dir": str(self.d), "receipt_path": str(receipt),
                "cancel_flag": str(self.d / "cancel.flag"), "expires": NOW + 60,
            }
            with mock.patch.dict(sys.modules, modules), mock.patch.dict(os.environ, self.env), \
                    mock.patch.object(runner, "_build_sdk_client", return_value=client), \
                    mock.patch.object(runner, "_sdk_resolve_enums", return_value=(None, None, None)), \
                    self.assertRaises(error):
                runner._sdk_run_job(payload)
            saved = json.loads(receipt.read_text())
            self.assertEqual((saved["phase"], saved.get("grant_unsettled")), ("done", True), error)

    def test_status_does_not_write_over_a_run_that_just_finished(self):
        self.run_cli("run", "--venue", "colab", "--key", "race-1", "--needs", "sm_90a", "--json", "--", "true")
        runner = pool.colab_runner
        path = next((self.state_dir / "colab/attempts").glob("*/receipt.json"))
        done = json.loads(path.read_text())
        looks = [{**done, "state": "running", "phase": "running"}, done]  # it finishes between the two looks
        with mock.patch.dict(os.environ, self.env), mock.patch.object(runner, "_read_receipt", side_effect=looks):
            self.assertEqual(runner.job_status({"name": "colab"}, "race-1")["state"], "succeeded")
        self.assertEqual(json.loads(path.read_text())["state"], "succeeded")

    def test_a_reused_process_number_is_not_the_worker(self):
        runner = pool.colab_runner
        # "ready" comes from the child, so its command line is in place: just after exec, /proc shows none.
        proc = subprocess.Popen(["sh", "-c", "echo ready; read sleep"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.addCleanup(proc.stdin.close)
        self.addCleanup(proc.stdout.close)
        self.assertEqual(proc.stdout.readline(), b"ready\n")
        for where in ("/proc", "/no-proc-as-on-macos"):
            with mock.patch.object(runner, "PROC", Path(where)):
                self.assertFalse(runner._worker_alive({"attempt": "attempt-1", "supervisor_pid": proc.pid}), where)
                self.assertTrue(runner._worker_alive({"attempt": "sleep", "supervisor_pid": proc.pid}), where)

    def test_an_old_job_without_a_process_number_is_not_still_starting(self):
        # a foreground run of an earlier version, killed: it read "starting" from 2026-12-17 on
        self.run_cli("run", "--venue", "colab", "--key", "old-1", "--needs", "sm_90a", "--json",
                     "--", "python3", "-c", "print(1)")
        receipt = next((self.state_dir / "colab/attempts").glob("*/receipt.json"))
        doc = json.loads(receipt.read_text())
        receipt.write_text(json.dumps({**doc, "state": "starting", "phase": "allocating", "supervisor_pid": None}))
        self.assertEqual(self.job("old-1")["state"], "starting")
        receipt.write_text(json.dumps({**doc, "state": "starting", "phase": "allocating", "supervisor_pid": os.getpid()}))
        self.assertEqual(self.job("old-1")["state"], "unknown", "another process holds that number now")
        receipt.write_text(json.dumps({**doc, "state": "starting", "phase": "allocating", "supervisor_pid": None}))
        p = self.run_cli("job-status", "old-1", "--json", extra_env={"COMPUTE_POOL_NOW": str(NOW + 3600)})
        self.assertEqual(json.loads(p.stdout)["state"], "unknown")

    def test_cores_beyond_the_shape_are_refused_by_name(self):
        def run(*args):
            return json.loads(self.run_cli("run", "--venue", "colab", "--json", *args, "--", "true").stdout)
        doc = run("--cores", "20")
        self.assertEqual(doc["state"], "refused")
        self.assertIn("CPU_HM has 8 cores, not the 20 asked for", doc["reason"])
        self.assertIn("--accelerator V5E1 (24 cores", doc["reason"])
        self.assertIn("compute-pool prices --cores 200", run("--cores", "200")["reason"])
        self.assertEqual(self.calls(), [])
        shape = pool.colab_runner.resolve_shape({"gpu": "cuda", "cores": 10})
        self.assertEqual(shape["shape_name"], "L4")  # the first GPU shape with the cores, not a 2-core T4
        with self.assertRaises(pool.colab_runner.ColabRefused):  # an H100's cores were never read
            pool.colab_runner.resolve_shape({"gpu": "cuda", "cores": 60})

    def test_prices_for_cpu_work_names_the_shapes_that_have_the_cores(self):
        p = self.run_cli("prices", "--cores", "8", "--mem", "40", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        opts = json.loads(p.stdout)["subscription_options"]
        self.assertEqual((opts[0]["shape"], opts[0]["run_flags"]), ("CPU_HM", "--accelerator CPU --high-mem"))
        self.assertTrue(all(o["cores"] >= 8 and o["ram_gb"] >= 40 for o in opts))
        self.assertEqual(self.calls(), [])

    def test_release_failed_keeps_lease_active_for_sweep(self):
        p = self.run_cli(
            "run", "--venue", "colab", "--key", "leak-1", "--needs", "sm_90a", "--json",
            "--", "python3", "-c", "print(1)",
            extra_env={"FAKE_COLAB_MODE": "release_failed"},
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        doc = json.loads(p.stdout)
        self.assertEqual(doc["cleanup_status"], "release_failed")
        p_ls = self.run_cli("ls", "--venue", "colab", "--json")
        rows = json.loads(p_ls.stdout)["resources"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "m-h100-job-1")
        self.assertEqual(rows[0]["owner"], "colab-job")


FAKE_COLAB_STREAM_SDK = textwrap.dedent('''\
    #!/usr/bin/env python3
    import base64, hashlib, importlib.util, json, os, subprocess, sys, tarfile, tempfile
    from pathlib import Path

    runner_path = Path(os.environ["COLAB_RUNNER_PY"])
    spec = importlib.util.spec_from_file_location("real_colab_runner", runner_path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)

    req = json.loads(sys.stdin.read() or "{}")
    op = sys.argv[1]
    payload = req.get("payload") or {}
    if op == "usage":
        print(json.dumps({"balance_cu": 2725.0, "usage_rate_per_hr": 0.0, "active_assignments": 0, "observed_at": "2027-01-15T08:00:00Z"}))
        sys.exit(0)
    if op != "run_job":
        print(json.dumps({"released": True, "assignments": []}))
        sys.exit(0)

    binding = payload["binding"]
    tar_path = Path(payload["tar_path"])
    attempt_dir = Path(payload["attempt_dir"])
    receipt_path = Path(payload["receipt_path"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
    stream_plan = payload.get("stream_plan")

    with tempfile.TemporaryDirectory(prefix="fake-colab-vm-") as vm_tmp:
        job_dir = Path(vm_tmp) / f"hov-job-{binding['attempt']}"
        work_dir = job_dir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)
        if tar_path.is_file():
            with tarfile.open(tar_path, "r:gz") as tf:
                try:
                    tf.extractall(work_dir, filter="data")
                except TypeError:
                    tf.extractall(work_dir)
        sup_path = job_dir / "supervisor.py"
        sup_path.write_text(runner._build_remote_supervisor_script(), encoding="utf-8")
        ckpt_bind = binding.get("checkpoint") or {}
        cfg_obj = {
            "job_dir": str(job_dir),
            "token": "tok1",
            "argv": binding["argv"],
            "outputs": binding.get("outputs") or [],
            "checkpoint_id": ckpt_bind.get("checkpoint_id"),
            "restored_generation": ckpt_bind.get("restore_generation"),
        }
        cfg_path = job_dir / "cfg.json"
        cfg_path.write_text(json.dumps(cfg_obj), encoding="utf-8")
        if stream_plan:
            up = job_dir / "urls.json"
            up.write_text(json.dumps(stream_plan), encoding="utf-8")
            os.chmod(up, 0o600)
        if os.environ.get("FAKE_COLAB_VANISH"):  # Colab takes the machine away while the job runs
            import signal, time
            sup = subprocess.Popen([sys.executable, str(sup_path), str(cfg_path)], start_new_session=True)
            blob, end = Path(os.environ["COMPUTE_POOL_STORAGE_FAKE_DIR"]), time.time() + float(os.environ["FAKE_COLAB_VANISH"])
            while time.time() < end and not list(blob.glob("checkpoints/*/gen-*-" + binding["attempt"][:8] + "/checkpoint.tar.gz")):
                time.sleep(0.05)
            os.killpg(sup.pid, signal.SIGKILL)
            sup.wait()
            print(json.dumps({"error": "kernel execution failed after 3 attempts: 404 Client Error: Not Found"}))
            sys.exit(1)
        subprocess.run([sys.executable, str(sup_path), str(cfg_path)], check=True)
        meta = json.loads((job_dir / "meta.json").read_text(encoding="utf-8"))
        stdout = (job_dir / "stdout.log").read_text(encoding="utf-8", errors="replace") if (job_dir / "stdout.log").is_file() else ""
        stderr = (job_dir / "stderr.log").read_text(encoding="utf-8", errors="replace") if (job_dir / "stderr.log").is_file() else ""

        ds_timings = meta.get("dataset_timings") or {}
        for entry in receipt.get("datasets") or []:
            if entry.get("name") in ds_timings:
                entry["staging_seconds"] = ds_timings[entry["name"]]
        if meta.get("checkpoint_restore_seconds") is not None and isinstance(receipt.get("checkpoint"), dict):
            receipt["checkpoint"]["restore_seconds"] = meta["checkpoint_restore_seconds"]

        out_dir = attempt_dir / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        verified_outputs = {}
        rc = meta.get("returncode")
        if not meta.get("staging_error") and rc == 0:
            for name in binding.get("outputs") or []:
                src = work_dir / name
                if src.is_file():
                    raw = src.read_bytes()
                    (out_dir / name).write_bytes(raw)
                    verified_outputs[name] = hashlib.sha256(raw).hexdigest()

        receipt.update({
            "runtime_id": f"m-stream-{binding['attempt'][:8]}",
            "actual_hardware": {"machine": "x86_64", "cpus": 2, "mem_total_bytes": 13 * 2**30, "gpus": []},
            "returncode": rc,
            "stdout": runner.scrub_text(stdout),
            "stderr": runner.scrub_text(stderr),
            "outputs": verified_outputs,
            "cleanup_status": "released",
            "phase": "done",
            "finished_at": "2027-01-15T08:05:00Z",
        })
        if meta.get("staging_error"):
            receipt["state"] = "incomplete"
            receipt["reason"] = runner.scrub_text(f"streaming staging failed: {meta['staging_error']}")
        elif rc == 0:
            receipt["state"] = "succeeded"
        else:
            receipt["state"] = "failed"
            receipt["reason"] = meta.get("error") or f"command exited {rc}"
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        print(json.dumps({"receipt": receipt, "checkpoint_upload": meta.get("checkpoint_upload") or {}}))
''')


class ComputePoolColabStreaming(unittest.TestCase):
    """End-to-end offline tests running the real remote supervisor + real curl against local HTTP."""

    def setUp(self):
        import http.server
        import threading

        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-stream-")
        self.d = Path(self.temp.name)
        self.gcs_dir = self.d / "fake-gcs"
        self.gcs_dir.mkdir()
        self.faults = {"tamper_get": False, "fail_put": False, "hang_puts": 0}

        gcs_base = os.path.normpath(str(self.gcs_dir.resolve()))
        faults = self.faults

        class FakeGCSHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                obj = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path.lstrip("/"))
                fullpath = os.path.normpath(os.path.join(gcs_base, obj))
                if not fullpath.startswith(gcs_base + os.sep):
                    self.send_response(403)
                    self.end_headers()
                    return
                if not os.path.isfile(fullpath):
                    self.send_response(404)
                    self.end_headers()
                    return
                with open(fullpath, "rb") as fh:
                    body = fh.read()
                if faults["tamper_get"]:
                    body = b"corrupted-" + body
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_PUT(self):
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length) if length > 0 else b""
                if faults["hang_puts"]:
                    faults["hang_puts"] -= 1
                    time.sleep(40)
                    return
                if faults["fail_put"]:
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"simulated gcs outage")
                    return
                obj = urllib.parse.unquote(urllib.parse.urlsplit(self.path).path.lstrip("/"))
                fullpath = os.path.normpath(os.path.join(gcs_base, obj))
                if not fullpath.startswith(gcs_base + os.sep):
                    self.send_response(403)
                    self.end_headers()
                    return
                os.makedirs(os.path.dirname(fullpath), exist_ok=True)
                with open(fullpath, "wb") as fh:
                    fh.write(body)
                self.send_response(200)
                self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGCSHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self.fake_sdk = self.d / "fake-stream-sdk"
        self.fake_sdk.write_text(FAKE_COLAB_STREAM_SDK, encoding="utf-8")
        self.fake_sdk.chmod(0o755)
        self.fake_colab_cli = self.d / "colab"
        self.fake_colab_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        self.fake_colab_cli.chmod(0o755)
        self.pool_file = self.d / "compute-pool.json"
        self.pool_file.write_text(json.dumps({
            "storage": {
                "provider": "gcs",
                "bucket": "test-stage-bucket",
                "project": "test-project",
                "account": "tester@example.com",
                "signer_sa": "colab-stage@test-project.example",
                "region": "us-central1",
                "sign_ttl_seconds": 1800,
            },
            "venues": [{
                "name": "colab",
                "state": "wired",
                "adapter": "colab",
                "tool": str(self.fake_colab_cli),
                "adc_path": str(self.d / "adc.json"),
                "rents": "Colab runtimes",
                "allowed": "bounded jobs",
                "credit": [],
                "missing": [],
                "notes": "streaming test",
            }],
        }), encoding="utf-8")
        self.state_dir = self.d / "state"
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.d),
            "COMPUTE_POOL_FILE": str(self.pool_file),
            "COMPUTE_POOL_STATE_DIR": str(self.state_dir),
            "COMPUTE_POOL_NOW": str(NOW),
            "COMPUTE_POOL_LOCK": str(self.d / "pool.lock"),
            "COLAB_RUNNER_FAKE_BIN": str(self.fake_sdk),
            "COLAB_RUNNER_PY": str(ROOT / "bin" / "colab_runner.py"),
            "COMPUTE_POOL_STORAGE_FAKE_DIR": str(self.gcs_dir),
            "COMPUTE_POOL_STORAGE_FAKE_URL": f"http://127.0.0.1:{self.port}",
        }

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.temp.cleanup()

    def run_cli(self, *args, extra_env=None):
        env = dict(self.env)
        if extra_env:
            env.update(extra_env)
        return subprocess.run([str(CLI), *args], capture_output=True, text=True, env=env, check=False)

    def test_dataset_put_dedup_conflict_replace_and_ls_show(self):
        src = self.d / "ds-src"
        src.mkdir()
        (src / "a.txt").write_text("alpha\n", encoding="utf-8")
        (src / "sub").mkdir()
        (src / "sub" / "b.bin").write_bytes(b"\x00\x01\x02\x03" * 256)

        p1 = self.run_cli("dataset-put", "vesuvius-mini", str(src), "--note", "v1", "--json")
        self.assertEqual(p1.returncode, 0, p1.stderr)
        d1 = json.loads(p1.stdout)
        self.assertFalse(d1["deduplicated"])
        self.assertEqual(d1["file_count"], 2)
        old_blob = self.gcs_dir / d1["object_path"]
        self.assertTrue(old_blob.is_file())

        # Identical repeat deduplicates cleanly.
        p2 = self.run_cli("dataset-put", "vesuvius-mini", str(src), "--json")
        self.assertEqual(p2.returncode, 0, p2.stderr)
        self.assertTrue(json.loads(p2.stdout)["deduplicated"])

        # Modified content without --replace refuses (exit 2).
        (src / "a.txt").write_text("alpha-v2\n", encoding="utf-8")
        p_ref = self.run_cli("dataset-put", "vesuvius-mini", str(src), "--json")
        self.assertEqual(p_ref.returncode, 2)

        # With --replace updates manifest while retaining old immutable blob.
        p_rep = self.run_cli("dataset-put", "vesuvius-mini", str(src), "--replace", "--json")
        self.assertEqual(p_rep.returncode, 0, p_rep.stderr)
        d2 = json.loads(p_rep.stdout)
        self.assertNotEqual(d2["digest"], d1["digest"])
        self.assertTrue(old_blob.is_file())
        self.assertTrue((self.gcs_dir / d2["object_path"]).is_file())

        # dataset-ls and dataset-show report the current manifest.
        ls_doc = json.loads(self.run_cli("dataset-ls", "--json").stdout)
        self.assertEqual([x["name"] for x in ls_doc["datasets"]], ["vesuvius-mini"])
        show_doc = json.loads(self.run_cli("dataset-show", "vesuvius-mini", "--json").stdout)
        self.assertEqual(show_doc["digest"], d2["digest"])

    def test_two_runtime_streaming_dataset_and_checkpoint_restore_and_pull(self):
        src = self.d / "ds-exp"
        src.mkdir()
        (src / "input.txt").write_text("frozen-chart-payload\n", encoding="utf-8")
        ds = json.loads(self.run_cli("dataset-put", "exp-ds", str(src), "--json").stdout)
        pin = ds["digest"][:12]

        # Runtime 1: streams dataset, asserts urls.json unlinked, writes gen-1 checkpoint.
        script1 = (
            "import os; from pathlib import Path; "
            "assert not (Path('..') / 'urls.json').exists(), 'urls.json must be unlinked'; "
            "txt = (Path(os.environ['HOV_DATASETS_DIR']) / 'exp-ds' / 'input.txt').read_text().strip(); "
            "assert txt == 'frozen-chart-payload', txt; "
            "(Path(os.environ['HOV_CHECKPOINT_OUT']) / 'state.txt').write_text(txt + ':step1\\n'); "
            "Path('out1.txt').write_text('run1-ok\\n'); print('run1-done')"
        )
        r1 = self.run_cli(
            "run", "--venue", "colab", "--key", "stream-r1", "--mem", "2G",
            "--dataset", f"exp-ds@{pin}", "--checkpoint-id", "exp-ckpt",
            "--output", "out1.txt", "--json",
            "--", sys.executable, "-c", script1,
        )
        self.assertEqual(r1.returncode, 0, (r1.stdout, r1.stderr))
        doc1 = json.loads(r1.stdout)
        self.assertEqual(doc1["state"], "succeeded", doc1)
        self.assertEqual(doc1["datasets"][0]["digest"], ds["digest"])
        self.assertIsNotNone(doc1["datasets"][0]["staging_seconds"])
        self.assertEqual(doc1["checkpoint"]["status"], "committed")
        gen1 = doc1["checkpoint"]["committed_generation"]
        self.assertTrue(gen1.startswith("000001-"), gen1)
        # Signed URLs must NEVER appear in receipts or bindings.
        self.assertNotIn("X-Goog-Signature", r1.stdout)
        req1_text = (self.state_dir / "colab" / "requests" / "stream-r1.json").read_text(encoding="utf-8")
        self.assertNotIn("X-Goog-Signature", req1_text)

        # Runtime 2 (brand-new runtime): restores gen-1, writes gen-2, retains both generations.
        script2 = (
            "import os; from pathlib import Path; "
            "prev = (Path(os.environ['HOV_CHECKPOINT_IN']) / 'state.txt').read_text().strip(); "
            "assert prev == 'frozen-chart-payload:step1', prev; "
            "out = Path(os.environ['HOV_CHECKPOINT_OUT']); "
            "(out / 'state.txt').write_text(prev + ':step2\\n'); "
            "(out / 'extra.txt').write_text('gen2\\n'); "
            "print('restored=' + os.environ['HOV_CHECKPOINT_GEN'])"
        )
        r2 = self.run_cli(
            "run", "--venue", "colab", "--key", "stream-r2", "--mem", "2G",
            "--checkpoint-id", "exp-ckpt", "--json",
            "--", sys.executable, "-c", script2,
        )
        self.assertEqual(r2.returncode, 0, (r2.stdout, r2.stderr))
        doc2 = json.loads(r2.stdout)
        self.assertEqual(doc2["state"], "succeeded", doc2)
        self.assertEqual(doc2["checkpoint"]["restored_generation"], gen1)
        self.assertEqual(doc2["checkpoint"]["status"], "committed")
        gen2 = doc2["checkpoint"]["committed_generation"]
        self.assertTrue(gen2.startswith("000002-"), gen2)
        self.assertIn(f"restored={gen1}", doc2["stdout"])

        # checkpoint-show lists both generations with latest == gen2.
        ck_show = json.loads(self.run_cli("checkpoint-show", "exp-ckpt", "--json").stdout)
        self.assertEqual(ck_show["latest_generation"], gen2)
        self.assertEqual([g["generation"] for g in ck_show["generations"]], [gen1, gen2])

        # checkpoint-pull verifies SHA-256 and extracts latest (gen2) and pinned older (gen1).
        pull_latest = self.d / "pulled-latest"
        p_lat = self.run_cli("checkpoint-pull", "exp-ckpt", "--into", str(pull_latest), "--json")
        self.assertEqual(p_lat.returncode, 0, p_lat.stderr)
        self.assertEqual((pull_latest / "state.txt").read_text().strip(), "frozen-chart-payload:step1:step2")
        self.assertEqual((pull_latest / "extra.txt").read_text().strip(), "gen2")

        pull_old = self.d / "pulled-gen1"
        p_old = self.run_cli("checkpoint-pull", "exp-ckpt", "--gen", gen1, "--into", str(pull_old), "--json")
        self.assertEqual(p_old.returncode, 0, p_old.stderr)
        self.assertEqual((pull_old / "state.txt").read_text().strip(), "frozen-chart-payload:step1")
        self.assertFalse((pull_old / "extra.txt").exists())

    def colab_job(self, key, script, vanish=None, detach=False):
        p = self.run_cli(
            "run", "--venue", "colab", "--key", key, "--mem", "2G", "--checkpoint-id", "long", "--json", *["--detach"] * detach, "--", sys.executable, "-c",
            "import os, time; from pathlib import Path; out = Path(os.environ['HOV_CHECKPOINT_OUT']); old = Path(os.environ['HOV_CHECKPOINT_IN'])\n" + script,
            extra_env={"COLAB_SAVE_EVERY_S": "1", **({"FAKE_COLAB_VANISH": str(vanish)} if vanish else {})},
        )
        return json.loads(p.stdout)

    def test_a_save_made_while_running_survives_the_machine(self):
        # 2026-12-29: Colab took a machine away after 2 h 18 min, and a checkpoint was only uploaded at the end
        doc = self.colab_job("lost-1", "(out / 'step').write_text('7'); (out / '.complete').touch(); time.sleep(60)", vanish=20)
        self.assertEqual((doc["state"], doc["checkpoint"]["status"], doc["checkpoint"]["from_a_save_while_running"]), ("unknown", "committed", True), doc)
        gen = doc["checkpoint"]["committed_generation"]
        self.assertRegex(doc["reason"], f"404.*; its last save while it ran is kept as long generation {gen}")
        # the machine was not dead after all, and writes to its URL again
        (self.gcs_dir / f"checkpoints/long/gen-{gen}/checkpoint.tar.gz").write_bytes(b"something else")
        doc = self.colab_job("lost-2", "print('went on from', (old / 'step').read_text())")
        self.assertIn("went on from 7", doc["stdout"])
        self.assertEqual(doc["checkpoint"]["restored_generation"], gen)

    def test_what_is_not_said_to_be_complete_or_is_being_written_is_not_saved(self):
        for key, script in (("no-word", "(out / 'step').write_text('7'); time.sleep(60)"),
                            ("nothing-else", "(out / '.complete').touch(); time.sleep(60)"),
                            ("busy", "(out / '.complete').touch()\nwhile True: (out / 'step').write_text(str(time.time())); time.sleep(0.05)")):
            with self.subTest(key):
                doc = self.colab_job(key, script, vanish=4)
                self.assertEqual((doc["state"], doc["checkpoint"].get("committed_generation")), ("unknown", None), doc)
        self.assertNotIn("long", self.run_cli("checkpoint-ls").stdout)

    def detached(self, key, script):
        """A job that has made a save and still runs; returns its receipt's path."""
        self.colab_job(key, "(out / 'step').write_text('1'); (out / 'same').hardlink_to(out / 'step'); (out / '.complete').touch()\n" + script, detach=True)
        until = time.time() + 20
        while not (found := list(self.gcs_dir.glob("checkpoints/long/gen-*/checkpoint.tar.gz"))) and time.time() < until:
            time.sleep(0.05)
        self.assertTrue(found, "no save arrived")
        attempt = json.loads((self.state_dir / f"colab/requests/{key}.json").read_text())["attempt"]
        return self.state_dir / f"colab/attempts/{attempt}/receipt.json"

    def test_an_older_job_s_save_does_not_replace_what_a_newer_one_finished(self):
        go = self.d / "go"
        self.detached("older", f"while not Path({str(go)!r}).exists(): time.sleep(0.1)\n(out / '.complete').unlink(); raise SystemExit(3)")
        newer = self.colab_job("newer", "(out / 'step').write_text('9')")["checkpoint"]["committed_generation"]
        go.touch()
        until = time.time() + 20
        while (doc := json.loads(self.run_cli("job-status", "older", "--json").stdout))["state"] in ("starting", "running", "stopping") and time.time() < until:
            time.sleep(0.2)
        kept = doc["checkpoint"]["committed_generation"]
        self.assertRegex(doc["reason"], f"another job has committed since.*--checkpoint-gen {kept}")
        shown = json.loads(self.run_cli("checkpoint-show", "long", "--json").stdout)
        self.assertEqual((shown["latest_generation"], {g["generation"] for g in shown["generations"]}), (newer, {newer, kept}))

    def test_cancel_keeps_the_save_when_the_worker_is_gone(self):  # stopped by the cancel, or by a restart of this computer
        receipt = self.detached("gone", "time.sleep(60)")
        os.killpg(json.loads(receipt.read_text())["supervisor_pid"], signal.SIGKILL)
        doc = json.loads(self.run_cli("job-cancel", "gone", "--json").stdout)
        self.assertEqual((doc["state"], doc["checkpoint"]["status"]), ("cancelled", "committed"), doc)
        self.assertIn("went on from 1 1", self.colab_job("gone-2", "print('went on from', (old / 'step').read_text(), (old / 'same').read_text())")["stdout"])

    def test_an_upload_that_hangs_does_not_hold_up_the_end_for_long(self):
        self.faults["hang_puts"] = 1
        began = time.time()
        doc = self.colab_job("hangs", "(out / 'step').write_text('1'); (out / '.complete').touch(); time.sleep(3); (out / 'step').write_text('2')")
        self.assertLess(time.time() - began, 25)
        self.assertEqual((doc["state"], doc["checkpoint"]["status"]), ("succeeded", "committed"), doc)

    def test_a_job_is_not_over_until_its_checkpoint_is_put_away(self):
        self.colab_job("over", "(out / 'step').write_text('1')")
        path = next(self.state_dir.glob("colab/attempts/*/receipt.json"))
        doc = json.loads(path.read_text())
        sleeper = subprocess.Popen(["tail", "-f", "/dev/null", path])  # known by the attempt's id in its command line
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        doc["checkpoint"]["status"] = "pending"
        path.write_text(json.dumps({**doc, "supervisor_pid": sleeper.pid}))
        self.assertEqual(json.loads(self.run_cli("job-status", "over", "--json").stdout)["state"], "stopping")

    def test_a_checkpoint_job_longer_than_its_links_is_refused(self):
        p = self.run_cli("run", "--venue", "colab", "--key", "day", "--timeout", "20h", "--checkpoint-id", "long", "--json", "--", "true")
        self.assertIn("at most 705m", p.stdout + p.stderr)

    def test_a_job_that_fails_after_a_good_save_keeps_it(self):
        doc = self.colab_job("fails", "(out / 'step').write_text('7'); (out / '.complete').touch(); time.sleep(4)\n"
                                      "(out / '.complete').unlink(); (out / 'step').write_text('half'); raise SystemExit(3)")
        self.assertEqual((doc["state"], doc["returncode"], doc["checkpoint"]["status"]), ("failed", 3, "committed"), doc)
        self.assertNotIn("another job", doc["reason"])
        self.assertIn("went on from 7", self.colab_job("fails-2", "print('went on from', (old / 'step').read_text())")["stdout"])

    def test_dataset_sha256_mismatch_fails_closed_before_workload(self):
        src = self.d / "ds-bad"
        src.mkdir()
        (src / "data.txt").write_text("good\n", encoding="utf-8")
        self.run_cli("dataset-put", "bad-ds", str(src), "--json")

        self.faults["tamper_get"] = True
        r = self.run_cli(
            "run", "--venue", "colab", "--key", "tamper-1", "--mem", "2G",
            "--dataset", "bad-ds", "--json",
            "--", sys.executable, "-c", "print('SHOULD_NOT_RUN')",
        )
        self.assertEqual(r.returncode, 7)
        doc = json.loads(r.stdout)
        self.assertEqual(doc["state"], "incomplete")
        self.assertIn("SHA-256 mismatch", doc["reason"])
        self.assertNotIn("SHOULD_NOT_RUN", doc["stdout"])

    def test_checkpoint_upload_failure_preserves_prior_manifest(self):
        src = self.d / "ds-ckpt-fail"
        src.mkdir()
        (src / "a.txt").write_text("ok\n", encoding="utf-8")
        self.run_cli("dataset-put", "ok-ds", str(src), "--json")

        r1 = self.run_cli(
            "run", "--venue", "colab", "--key", "cf-1", "--mem", "2G",
            "--checkpoint-id", "cf-ckpt", "--json",
            "--", sys.executable, "-c",
            "import os; from pathlib import Path; (Path(os.environ['HOV_CHECKPOINT_OUT']) / 'v.txt').write_text('v1')",
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        gen1 = json.loads(r1.stdout)["checkpoint"]["committed_generation"]

        self.faults["fail_put"] = True
        r2 = self.run_cli(
            "run", "--venue", "colab", "--key", "cf-2", "--mem", "2G",
            "--checkpoint-id", "cf-ckpt", "--json",
            "--", sys.executable, "-c",
            "import os; from pathlib import Path; (Path(os.environ['HOV_CHECKPOINT_OUT']) / 'v.txt').write_text('v2')",
        )
        self.assertEqual(r2.returncode, 7)
        doc2 = json.loads(r2.stdout)
        self.assertEqual(doc2["state"], "incomplete")
        self.assertEqual(doc2["checkpoint"]["status"], "upload_failed")
        # Manifest MUST still point to gen1 untouched.
        ck_show = json.loads(self.run_cli("checkpoint-show", "cf-ckpt", "--json").stdout)
        self.assertEqual(ck_show["latest_generation"], gen1)
        self.assertEqual(len(ck_show["generations"]), 1)

    def test_missing_storage_config_refuses_dataset_and_checkpoint(self):
        no_storage = self.d / "no-storage.json"
        no_storage.write_text(json.dumps({
            "venues": [{
                "name": "colab",
                "state": "wired",
                "adapter": "colab",
                "tool": str(self.fake_colab_cli),
                "rents": "Colab",
                "allowed": "bounded",
                "credit": [],
                "missing": [],
                "notes": None,
            }]
        }), encoding="utf-8")
        r = self.run_cli(
            "run", "--venue", "colab", "--key", "no-st-1", "--mem", "2G",
            "--dataset", "anything", "--json",
            "--", sys.executable, "-c", "print(1)",
            extra_env={"COMPUTE_POOL_FILE": str(no_storage)},
        )
        self.assertEqual(r.returncode, 4)
        self.assertEqual(json.loads(r.stdout)["state"], "refused")

    def test_composite_gcs_dataset_verifies_crc32c_when_md5_absent(self):
        src = self.d / "composite_ds"
        src.mkdir()
        (src / "big.bin").write_bytes(b"composite-payload-" * 256)
        r = self.run_cli(
            "dataset-put", "comp-ds", str(src), "--json",
            extra_env={"COMPUTE_POOL_STORAGE_FAKE_COMPOSITE": "1"},
        )
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        doc = json.loads(r.stdout)
        self.assertFalse(doc["deduplicated"])
        r2 = self.run_cli(
            "dataset-put", "comp-ds", str(src), "--json",
            extra_env={"COMPUTE_POOL_STORAGE_FAKE_COMPOSITE": "1"},
        )
        self.assertEqual(r2.returncode, 0, (r2.stdout, r2.stderr))
        self.assertTrue(json.loads(r2.stdout)["deduplicated"])


FAKE_AZ_JOBS = textwrap.dedent('''\
    #!/usr/bin/env python3
    # An Azure that remembers: resource groups, the standing environment, one job per group, one blob store
    import json, os, shutil, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    a = sys.argv[1:]
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["az"] + a) + "\\n")
    path = d / "azure.json"
    st = json.loads(path.read_text()) if path.exists() else {"groups": {}, "env": None, "jobs": {}, "used": 0}
    was = json.dumps(st)
    opt = lambda name: a[a.index(name) + 1]
    def done(value=None, code=0, err=""):
        if json.dumps(st) != was:  # several reads run at once, and none may meet a half-written file
            new = path.with_name(f"azure.json.{os.getpid()}")
            new.write_text(json.dumps(st))
            new.replace(path)
        if err:
            print("ERROR: " + err, file=sys.stderr)
        elif value is not None:
            print(json.dumps(value))
        sys.exit(code)
    sub = "/subscriptions/s-1/resourceGroups/"
    if os.environ.get("FAKE_AZ_FAIL_AT") and os.environ["FAKE_AZ_FAIL_AT"] in " ".join(a):
        done(code=1, err="(Boom) no")
    if a[:2] == ["account", "show"]:
        print("s-1"); sys.exit(0)
    if a[:2] == ["group", "show"]:
        done({"id": sub + opt("--name"), "name": opt("--name")})
    if a[:2] == ["group", "create"]:
        n = opt("--name")
        tags = dict(t.split("=", 1) for t in a[a.index("--tags") + 1:a.index("-o")])
        st["groups"][n] = {"id": sub + n, "name": n, "location": opt("--location"), "tags": tags,
                           "properties": {"provisioningState": "Succeeded"}}
        done(st["groups"][n])
    if a[:2] == ["group", "list"]:
        want = opt("--tag").split("=", 1) if "--tag" in a else []
        done([g for g in st["groups"].values() if not want or (want[0] in g["tags"] and want[1:] in ([], [g["tags"][want[0]]]))])
    if a[:2] == ["group", "delete"]:
        st["groups"].pop(opt("--name")); st["jobs"].pop(opt("--name"), None); done()
    if a[0] in ("resource", "vm", "disk"):
        done([])
    if a[0] == "storage":
        blobs = d / "blobs"; blobs.mkdir(exist_ok=True)
        if a[1:3] == ["account", "list"]:
            done([{"name": "poolx"}])
        if a[1:4] == ["account", "keys", "list"]:
            done([{"value": "KEY-SECRET"}])
        if a[1:3] == ["blob", "upload"]:
            shutil.copyfile(opt("-f"), blobs / opt("-n"))
            if opt("-n") == "stop" and not os.environ.get("FAKE_AZ_DEAF"):  # the container reads the note and ends
                (d / "run.json").write_text(json.dumps({"status": "Failed", "startTime": "2027-01-15T08:00:00+00:00"}))
            done({})
        if a[1:3] == ["blob", "download"]:
            if not (blobs / opt("-n")).exists():
                done(code=3, err="The specified blob does not exist. ErrorCode:BlobNotFound")
            shutil.copyfile(blobs / opt("-n"), opt("-f")); done({})
        done("sv=1&sig=SAS-SECRET" if a[1:3] == ["container", "generate-sas"] else {})
    method, url = opt("--method"), opt("--url").split("management.azure.com")[1].split("?")[0]
    if url.endswith("/virtualMachines"):
        done({"value": [{"id": sub + g + "/providers/Microsoft.Compute/virtualMachines/v", "name": "v", "location": "eastus", "properties":
                         {"instanceView": {"statuses": [{"code": "PowerState/running", "displayStatus": "VM running"}]}} if "statusOnly" in opt("--url") else
                         {"hardwareProfile": {"vmSize": "Standard_D64als_v6"}, "timeCreated": made}} for g, made in st.get("vms", {}).items()]})
    if url.endswith(("/disks", "/resources")):
        done({"value": []})
    body = json.loads(Path(opt("--body")[1:]).read_text()) if "--body" in a else None
    if "CostManagement" in url:
        if os.environ.get("FAKE_COST") == "fail":
            done(code=1, err="(429) Too many requests")
        (d / "cost_query.json").write_text(json.dumps(body))
        if body["dataset"].get("grouping") or os.environ.get("FAKE_COST") == "partial":
            done({"properties": json.loads((d / "breakdown.json").read_text())})
        done({"properties": {"columns": [{"name": "Cost"}, {"name": "Currency"}],
                             "rows": [[float(os.environ.get("FAKE_COST", "20")), "USD"], [0.5, "USD"]]}})
    group = url.split("/")[4]
    if url.endswith("/usages"):
        done({"value": [{"name": {"value": "ManagedEnvironmentConsumptionNCA100Gpus"}, "currentValue": st["used"], "limit": 2}]})
    if "/managedEnvironments/" in url:
        if method in ("put", "patch"):
            if method == "put":
                assert len(body["properties"]["workloadProfiles"]) == 1, "GPU types at creation take 15 minutes"
                st["env"] = body
            else:
                st["env"]["properties"].update(body["properties"])
            if os.environ.get("FAKE_AZ_ENV_BUSY"):
                done(code=1, err='Conflict({"error":{"code":"ManagedEnvironmentOperationInProgress"}})')
            done(body)
        done({"properties": {**st["env"]["properties"], "provisioningState": "Succeeded"}}) if st["env"] else done(code=3, err="Not Found(ResourceNotFound)")
    if url.endswith("/executions"):
        if group not in st["jobs"]:
            done(code=3, err="Not Found(ResourceNotFound)")
        run = (d / "run.json")
        done({"value": [{"properties": json.loads(run.read_text())}] if st["jobs"][group].get("on") and run.exists() else []})
    if url.endswith("/start"):
        st["jobs"][group]["on"] = True; done({"name": "job-1"})
    if url.endswith("/stop"):
        (d / "run.json").write_text(json.dumps({"status": "Stopped", "startTime": "2027-01-15T08:00:00+00:00"})); done()
    if method == "put":
        st["jobs"][group] = {"body": body}; done(body)
    done({"properties": {"provisioningState": "Succeeded"}})
''')


class AzureJobs(unittest.TestCase):
    """`run --venue azure` and its job verbs, against an Azure that remembers what was made."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-azure-jobs-")
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        (self.d / "azure-bin").mkdir()
        for path, body in ((self.d / "azure-helper", FAKE_AZURE_HELPER), (self.d / "azure-bin/az", FAKE_AZ_JOBS)):
            path.write_text(body)
            path.chmod(0o755)
        self.venue()
        self.write("job_prices.json", {"Items": [
            {"meterName": n, "unitOfMeasure": u, "retailPrice": p} for n, u, p in (
                ("Standard NC A100 v4 GPU Usage", "1 Second", 0.000529), ("Standard NC T4 v3 GPU Usage", "1 Second", 0.000073),
                ("Standard vCPU Active Usage", "1 Second", 0.000024), ("Standard Memory Active Usage", "1 GiB Second", 0.000003),
                ("Dedicated GPU Usage", "1 Hour", 4.4))]})
        self.run_state("Running")

    write = AzureAdapter.write
    calls = AzureAdapter.calls

    def venue(self, usd=200, **more):
        self.write("pool.json", {"venues": [
            {"name": "azure", "state": "wired", "adapter": "azure", "tool": str(self.d / "azure-helper"), "cpu_only": True,
             "gpu_jobs": {"region": "eastus", "group": "home-rg"}, "missing": ["GPU VM quota"],
             "credit": [{"what": "sponsorship", "usd": usd, "since": "2027-01-02", "as_of": "2027-01-10"}], **more}]})

    def run_state(self, status):
        self.write("run.json", {"status": status, "startTime": "2027-01-15T08:00:00.123+00:00", "endTime": None})

    def azure(self):
        return json.loads((self.d / "azure.json").read_text())

    def receipt(self, tar=None, **more):
        """What the container left: a receipt, a log and, given files, the tar of its one output."""
        (self.d / "blobs").mkdir(exist_ok=True)
        r = {"final": True, "exit_code": 0, "saved_at": NOW, "gpu": "NVIDIA A100 80GB PCIe", "missing": [], "outputs": {}, **more}
        if tar:
            with tarfile.open(self.d / "blobs/out-0-1.tar", "w") as t:
                for name, text in tar.items():
                    m = tarfile.TarInfo(name)
                    m.size = len(text)
                    t.addfile(m, io.BytesIO(text.encode()))
            r["outputs"]["out"] = {"tar": "out-0-1.tar", "sha256": hashlib.sha256((self.d / "blobs/out-0-1.tar").read_bytes()).hexdigest()}
        self.write("blobs/receipt.json", r)
        (self.d / "blobs/log.txt").write_text("the log\n")

    def run_cli(self, *args, env=None):
        return AzureAdapter.run_cli(self, *args, env={
            "COMPUTE_POOL_AZURE_JOB_PRICES_URL": (self.d / "job_prices.json").as_uri(), "COMPUTE_POOL_AZURE_POLL": "0.01",
            "COMPUTE_POOL_AZURE_PRICES_URL": (self.d / "absent.json").as_uri(), **(env or {})})

    def start(self, *more, key="fit-1", env=None, cmd=("python3", "fit.py")):
        p = self.run_cli("run", "--venue", "azure", "--key", key, "--accelerator", "A100", "--timeout", "3600", "--detach",
                         "--output", "out", *more, "--json", "--", *cmd, env=env)
        return p.returncode, json.loads(p.stdout)

    def verb(self, verb, *more, key="fit-1", env=None):
        p = self.run_cli(verb, key, "--venue", "azure", *more, "--json", env=env)
        return p.returncode, json.loads(p.stdout)

    def test_malformed_azure_rows_are_not_zero_usage_or_fresh_credit(self):
        columns = [{"name": k} for k in ("Cost", "Currency", "ResourceGroup", "ServiceName")]
        self.write("breakdown.json", {"columns": columns, "rows": {}})
        p = self.run_cli("prices", "--gpu", "A100", "--duration", "1h", "--json", env={"FAKE_COST": "partial"})
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertFalse(json.loads(p.stdout)["rows"][0]["credit_covers_estimate"])
        p = self.run_cli("ls", "--days", "1", "--json")
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertNotIn("azure", json.loads(p.stdout)["usage"]["venues"])
        self.write("breakdown.json", {"columns": columns, "rows": []})
        p = self.run_cli("ls", "--days", "1", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["usage"]["venues"]["azure"]["usd"], 0)

    def test_incomplete_azure_bill_is_not_cached_as_available_credit(self):
        self.write("breakdown.json", {"columns": [{"name": "Cost"}, {"name": "Currency"}],
                                      "rows": [[10, "USD"]], "nextLink": "more"})
        p = self.run_cli("prices", "--gpu", "A100", "--duration", "1h", "--json", env={"FAKE_COST": "partial"})
        self.assertEqual(p.returncode, 1, p.stderr)
        doc = json.loads(p.stdout)
        self.assertIn("incomplete Azure cost report", str(doc["errors"]))
        self.assertFalse(doc["rows"][0]["credit_covers_estimate"])
        self.assertFalse((self.d / ".cache/compute-pool/azure-used.json").exists())
        self.assertEqual(self.start(env={"FAKE_COST": "partial"})[0], 4)

    def test_azure_usage_groups_services_without_touching_admission(self):
        data = {"columns": [{"name": n} for n in ("Currency", "Cost", "ServiceName", "ResourceGroup")],
                "rows": [["USD", 7.5, "Foundry Models", "POOL-TRAIN-1800000000-ABC123"],
                         ["USD", 2, "Virtual Machines", "pool-train-1800000001-012abc-westus"],
                         ["USD", 1, "Storage", "other"]]}
        self.write("breakdown.json", data)
        p = self.run_cli("ls", "--days", "3", "--json")
        self.assertEqual(p.returncode, 0, (p.stderr, p.stdout))
        usage = json.loads(p.stdout)["usage"]["venues"]["azure"]
        self.assertEqual(usage["usd"], 10.5)
        self.assertEqual(usage["owners"][0], {"owner": "train", "usd": 9.5,
                         "services": {"Virtual Machines": 2, "Foundry Models": 7.5}})
        self.assertIsNone(usage["owners"][1]["owner"])
        query = json.loads((self.d / "cost_query.json").read_text())
        self.assertEqual(query["timePeriod"]["from"], "2027-01-13T00:00:00Z")
        for bad in ({**data, "nextLink": "another-page"}, {**data, "rows": [["EUR", 10, "Storage", "other"]]}):
            self.write("breakdown.json", bad)
            p = self.run_cli("ls", "--days", "3", "--json")
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("azure", json.loads(p.stdout)["usage"]["venues"])

    def test_run_starts_one_labelled_job_in_the_standing_environment(self):
        (self.d / "data").mkdir()
        (self.d / "data/x.txt").write_text("7")
        rc, doc = self.start("--input", str(self.d / "data"), "--owner", "camp-a")
        self.assertEqual((rc, doc["state"], doc["usd_per_hour"], doc["usd_at_most"]), (0, "starting", 2.596, 3.9), doc)  # an hour, and half of one to start
        az = self.azure()
        (name, group), = az["groups"].items()
        expires = NOW + 3600 + 1800 + DAY  # the longest it can run, then a day to collect it
        self.assertTrue(name.startswith(f"pool-camp-a-{expires}-"))
        self.assertEqual({k: group["tags"][k] for k in ("pool-owner", "pool-expires", "pool-job", "pool-gpu")},
                         {"pool-owner": "camp-a", "pool-expires": str(expires), "pool-job": "fit-1", "pool-gpu": "A100"})
        body = az["jobs"][name]["body"]["properties"]
        self.assertTrue(body["environmentId"].endswith("/resourceGroups/home-rg/providers/Microsoft.App/managedEnvironments/gpu-jobs-eastus"))
        self.assertEqual({w["name"] for w in az["env"]["properties"]["workloadProfiles"]}, {"Consumption", "a100", "t4"})
        job_url, = [c[c.index("--url") + 1] for c in self.calls() if "/jobs/" in str(c) and "/start" in str(c)]
        self.assertIn(f"/jobs/job-{name[-6:]}/start", job_url, "one environment takes a job name once, whatever the group")
        self.assertEqual((body["workloadProfileName"], body["configuration"]["replicaTimeout"], body["configuration"]["replicaRetryLimit"]),
                         ("a100", 5400, 0))
        self.assertEqual(body["template"]["containers"][0]["resources"], {"cpu": 4, "memory": "32Gi"})
        with tarfile.open(self.d / "blobs/in.tar") as t:
            self.assertIn("data/x.txt", t.getnames())
        argv = json.dumps(self.calls())
        self.assertNotIn("SECRET", argv, "a storage key or link on a command line")
        self.assertNotIn("SECRET", json.dumps(body["template"]))
        # a second start under the key starts nothing
        rc, doc = self.start()
        self.assertEqual((rc, len(self.azure()["groups"])), (0, 1))
        self.assertIn("already names a job", doc["reason"])

    def test_run_refuses_before_anything_is_made(self):
        for more, why in ((["--gpu-mem", "20G"], "--gpu-mem: colab only"), (["--cores", "25"], "at most 24 threads"),
                          (["--mem", "300G"], "220 GB"), (["--ttl", "1h"], "sweep would delete"), (["--input", "/nope"], "no such file"),
                          (["--output", "../x"], "inside the job's folder")):
            rc, doc = self.start(*more)
            self.assertEqual((rc, doc["state"]), (4, "refused"), more)
            self.assertIn(why, doc["reason"])
        for key in ("Bad_Key", "-x"):
            self.assertEqual(self.run_cli("run", "--venue", "azure", f"--key={key}", "--accelerator", "A100", "--", "x").returncode, 4)
        self.assertEqual(self.run_cli("run", "--venue", "azure", "--key", "k", "--accelerator", "H100", "--", "x").returncode, 4)
        self.assertFalse([c for c in self.calls() if c[:3] == ["az", "group", "create"]])

    def test_run_refuses_what_the_credit_left_cannot_cover(self):
        rc, doc = self.start(env={"FAKE_COST": "186"})  # $13.50 left, $10 of it kept back, up to $3.90 asked
        self.assertEqual((rc, doc["state"]), (4, "refused"))
        self.assertIn("can cost up to $3.90. Of the $13.50 of credit left, $10.00 is kept back", doc["reason"])
        shutil.rmtree(self.d / ".cache")
        self.assertEqual(self.start(env={"FAKE_COST": "182.5"})[0], 0)  # $17.00 left
        # the first job's cost is in no report yet, so it is held against the second
        rc, doc = self.start(key="fit-2")
        self.assertEqual((rc, doc["state"], len(self.azure()["groups"])), (4, "refused", 1))
        self.assertIn("what is already started may still use $3.90 (1 job; ", doc["reason"])

    def test_running_machines_count_against_the_credit(self):
        # no list price here, so 64 threads at the estimate, from an hour ago to nine hours from now
        hourly = 64 * pool.azure_jobs.THREAD_USD
        name = "pool-camp-m-1"
        self.write("azure.json", {"groups": {name: {"id": "/subscriptions/s-1/resourceGroups/" + name, "name": name, "location": "eastus",
                                                    "tags": {"pool-owner": "camp-m", "pool-expires": str(NOW + 9 * 3600)}, "properties": {}}},
                                  "env": None, "jobs": {}, "used": 0, "vms": {name.upper(): pool.iso(NOW - 3600).replace(" ", "T")}})
        credit = json.loads(self.run_cli("status", "--json").stdout)["venues"][0]["credit"][0]
        self.assertEqual((credit["unspent"], credit["usd"], credit["usd_per_hour"]), (179.5, round(179.5 - 10 * hourly, 2), hourly))
        self.assertIn(f"${10 * hourly:,.2f} that 1 machine already started may still use", credit["what"])
        self.assertIn(f"The machines use ${hourly:,.2f} an hour: kept up, that is all of it in 1d16h, and then the card is charged", credit["source"])
        shutil.rmtree(self.d / ".cache")
        rc, doc = self.start(env={"FAKE_COST": "150"})  # $49.50 left would cover the job alone
        self.assertEqual((rc, doc["state"]), (4, "refused"))
        self.assertIn(f"what is already started may still use ${10 * hourly:,.2f} (1 machine; ", doc["reason"])
        # $70 left covers the job, the machine and the reserve once; taking the machine off twice would refuse it
        shutil.rmtree(self.d / ".cache")
        rc, doc = self.start(env={"FAKE_COST": "129.5"})
        self.assertEqual(rc, 0, doc)
        # the hour a reading is kept keeps the machine's share too
        credit = json.loads(self.run_cli("status", "--json", env={"FAKE_COST": "fail"}).stdout)["venues"][0]["credit"][0]
        self.assertEqual((credit["unspent"], credit["usd_per_hour"], credit["usd"]), (70, hourly, round(70 - 10 * hourly, 2)))

    def test_no_count_of_the_machines_is_no_reading_of_the_credit(self):
        (self.d / "sitecustomize.py").write_text("import time; time.sleep = lambda s: None\n")
        rc, doc = self.start(env={"FAKE_AZ_FAIL_AT": "/virtualMachines", "PYTHONPATH": str(self.d)})
        self.assertEqual((rc, doc["state"]), (4, "refused"))
        self.assertIn("no reading of the credit left, so nothing was started", doc["reason"])
        self.assertIn("what runs there", doc["reason"])

    def test_run_needs_a_reading_of_the_credit_no_older_than_a_day(self):
        kept = {"since": "2027-01-02", "used": 5}
        (self.d / "sitecustomize.py").write_text("import time; time.sleep = lambda s: None\n")  # its waits between tries
        for at, rc in ((None, 4), (NOW - 86401, 4), (NOW - 7200, 0)):
            if at:
                (self.d / ".cache/compute-pool").mkdir(parents=True, exist_ok=True)
                self.write(".cache/compute-pool/azure-used.json", {**kept, "at": at})
            got, doc = self.start(env={"FAKE_COST": "fail", "PYTHONPATH": str(self.d)})
            self.assertEqual(got, rc, (at, doc))
            self.assertIn("" if rc == 0 else "no reading of the credit left, so nothing was started", doc.get("reason") or "")
        self.venue(credit=[{"what": "sponsorship", "usd": 200, "as_of": "2027-01-10"}])
        rc, doc = self.start(key="fit-3")
        self.assertEqual(rc, 4)
        self.assertIn('says when it began ("since")', doc["reason"])

    def test_one_start_at_a_time_takes_the_key_and_the_credit(self):
        import fcntl
        with open(f"{self.d / 'lock'}.azure-start", "a") as f, concurrent.futures.ThreadPoolExecutor(1) as other:
            fcntl.flock(f, fcntl.LOCK_EX)
            begun = other.submit(self.start, env={"COMPUTE_POOL_LOCK": str(self.d / "lock")})
            time.sleep(2)
            self.assertNotIn("create", str(self.calls()), "it went ahead while another start was deciding")
            fcntl.flock(f, fcntl.LOCK_UN)
            self.assertEqual(begun.result(60)[0], 0)

    def test_run_without_a_price_starts_nothing(self):
        rc, doc = self.start(env={"COMPUTE_POOL_AZURE_JOB_PRICES_URL": (self.d / "absent.json").as_uri()})
        self.assertEqual((rc, doc["state"]), (4, "refused"))
        self.assertIn("no price, so nothing was started", doc["reason"])

    def test_run_says_busy_when_every_gpu_is_taken(self):
        self.start()
        self.write("azure.json", {**self.azure(), "used": 2})
        rc, doc = self.start(key="fit-2")
        self.assertEqual((rc, doc["state"], len(self.azure()["groups"])), (5, "busy", 1))
        self.assertIn("2 of 2 A100 in use, so nothing was started; held by fit-1", doc["reason"])
        self.assertIn("compute-pool prices --gpu A100", doc["next"])
        self.run_state("Succeeded")  # ended and not yet collected: it holds no GPU
        self.receipt()
        self.assertNotIn("held by", self.start(key="fit-2")[1]["reason"])

    def test_a_job_azure_holds_back_says_so(self):
        self.start()
        for minutes, said in ((1, "fetching the image"), (6, "not started after 6 minutes. Azure holds a job back"), (20, "is the image public")):
            began = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 60 * minutes))
            self.write("run.json", {"status": "Running", "startTime": began})
            self.assertIn(said, self.verb("job-status")[1]["reason"])

    def test_a_start_that_fails_leaves_no_group_and_a_cut_off_one_is_replaced(self):
        rc, doc = self.start(env={"FAKE_AZ_FAIL_AT": "/start"})
        self.assertEqual((rc, doc["state"], self.azure()["groups"]), (7, "unknown", {}))
        self.start()
        az = self.azure()
        (name, group), = az["groups"].items()
        group["tags"]["pool-made"] = "1700000000"
        az["jobs"] = {}
        self.write("azure.json", az)
        self.assertEqual(self.verb("job-status")[1]["state"], "incomplete")
        rc, doc = self.start()
        self.assertEqual((rc, doc["state"], len(self.azure()["groups"])), (0, "starting", 1), doc)
        self.assertNotIn(name, self.azure()["groups"])

    def test_two_first_jobs_at_once_share_the_environment_one_of_them_makes(self):
        rc, doc = self.start(env={"FAKE_AZ_ENV_BUSY": "1"})
        self.assertEqual((rc, doc["state"]), (0, "starting"), doc)

    def with_colab(self, **jobs):
        """Colab beside azure, with these jobs of its own: name -> its record."""
        doc = json.loads((self.d / "pool.json").read_text())
        doc["venues"].append({"name": "colab", "state": "wired", "adapter": "colab", "tool": "colab"})
        self.write("pool.json", doc)
        for name, record in jobs.items():
            name, home = name.replace("_", "-"), self.d / ".local/state/compute-pool/colab"
            for path, body in ((home / f"requests/{name}.json", {"id": name, "attempt": f"a-{name}", "fingerprint": "f", "created": NOW - 9000}),
                               (home / f"attempts/a-{name}/receipt.json", {"id": name, "attempt": f"a-{name}", **record})):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(body))

    def test_a_job_is_found_without_naming_its_venue(self):
        self.with_colab(fit_1={"state": "refused", "reason": "Colab gave no machine"}, old_1={"state": "succeeded", "outputs": {"m.pt": "x"}},
                        both={"state": "succeeded"})
        self.start()
        self.start(key="both", env={"FAKE_USED": "0"})
        self.run_state("Succeeded")
        self.receipt(tar={"out/a.txt": "one"})
        ask = lambda *a: self.run_cli(*a)
        p = ask("job-status", "fit-1")
        self.assertEqual((p.returncode, p.stdout.split()[:3]), (0, ["fit-1", "azure", "succeeded"]), p.stderr)
        self.assertIn("next: compute-pool job-result fit-1 --venue azure --into fit-1-out\n", p.stdout)
        p = ask("job-status", "old-1")
        self.assertEqual(p.stdout.split()[:3], ["old-1", "colab", "succeeded"])
        self.assertIn("next: compute-pool job-result old-1 --venue colab --into old-1-out\n", p.stdout)
        p = ask("job-cancel", "both")
        self.assertEqual(p.returncode, 2, "it could have stopped the wrong one")
        self.assertIn("  compute-pool job-cancel both --venue colab    (succeeded)\n  compute-pool job-cancel both --venue azure    (succeeded)", p.stderr)
        p = ask("job-status", "nope")
        self.assertEqual((p.returncode, p.stdout), (7, "nope  -  unknown  no job called nope on colab or azure\n  next: compute-pool jobs\n"))
        self.assertEqual(ask("job-logs", "fit-1").stdout.splitlines()[-1], "the log", "a log ends with the log")
        rows = {(r["id"], r["venue"]): r["state"] for r in json.loads(ask("jobs", "--json").stdout)["jobs"]}
        self.assertEqual(rows, {("fit-1", "colab"): "refused", ("old-1", "colab"): "succeeded", ("both", "colab"): "succeeded",
                                ("fit-1", "azure"): "succeeded", ("both", "azure"): "succeeded"})
        self.assertRegex(ask("jobs").stdout, r"(?m)^fit-1  azure  succeeded  started ")

    def test_a_job_is_not_called_missing_when_azure_could_not_be_read(self):
        self.with_colab(old_1={"state": "succeeded"})
        (self.d / "azure-helper").write_text("#!/bin/sh\necho 'azure-agent: could not sign in' >&2; exit 4\n")
        p = self.run_cli("job-status", "fit-1")
        self.assertEqual(p.returncode, 7)
        self.assertIn("no job called fit-1 on colab; azure could not be read (azure-agent: could not sign in), so the job may be there", p.stdout)
        p = self.run_cli("job-status", "old-1")
        self.assertEqual((p.returncode, p.stdout.split()[:3]), (0, ["old-1", "colab", "succeeded"]))
        self.assertIn("READ FAILED  azure could not be read", p.stderr)
        p = self.run_cli("jobs")
        self.assertEqual((p.returncode, p.stdout.split()[:3]), (1, ["old-1", "colab", "succeeded"]))
        self.assertIn("READ FAILED  could not read azure", p.stderr)

    def test_nothing_is_cancelled_or_collected_while_a_venue_cannot_be_read(self):
        self.with_colab(gone={"state": "refused", "reason": "Colab gave no machine"}, live={"state": "running", "supervisor_pid": os.getpid()},
                        done={"state": "succeeded", "outputs": {"m.pt": "x"}})
        (self.d / "azure-helper").write_text("#!/bin/sh\necho 'azure-agent: could not sign in' >&2; exit 4\n")
        for ask in (("job-cancel", "live"), ("job-cancel", "gone"), ("job-result", "done", "--into", str(self.d / "x")), ("job-status", "gone")):
            p = self.run_cli(*ask)
            self.assertEqual(p.returncode, 7, ask)
            self.assertIn("nothing done: colab has a job of this name", p.stdout)
            self.assertIn(f"azure could not be read (azure-agent: could not sign in), so the job may be there\n"
                          f"  next: compute-pool {ask[0]} {ask[1]} --venue colab, if you mean that one", p.stdout)
        self.assertEqual((list(self.d.rglob("cancel.flag")), (self.d / "x").exists()), ([], False))

    def test_a_venue_that_hangs_is_given_up_on(self):
        self.with_colab(old_1={"state": "succeeded"})
        (self.d / "azure-helper").write_text("#!/bin/sh\nexec sleep 30\n")
        began = time.monotonic()
        p = self.run_cli("job-status", "old-1", env={"COMPUTE_POOL_LOOKUP": "1"})
        self.assertLess(time.monotonic() - began, 20)
        self.assertEqual((p.returncode, p.stdout.split()[:3]), (0, ["old-1", "colab", "succeeded"]), p.stderr)
        self.assertIn("azure could not be read (no answer after 1 s", p.stderr)

    def test_one_damaged_job_does_not_hide_the_others(self):
        self.start()
        self.run_state("Running")
        for bad in ("not json{", "[1]"):
            (self.d / "blobs").mkdir(exist_ok=True)
            (self.d / "blobs/started.json").write_text(bad)
            p = self.run_cli("jobs", "--venue", "azure")
            self.assertEqual((p.returncode, p.stdout.split()[:3]), (0, ["fit-1", "azure", "unknown"]), p.stdout + p.stderr)
            self.assertIn("could not be read", p.stdout)

    def test_a_first_guess_at_run_works_or_is_told_what_to_type(self):
        self.with_colab()
        run = lambda *a: self.run_cli("run", "--venue", "azure", *a)
        p = run("--key", "fit-1", "--gpu", "a100", "--timeout", "1h", "--save-every", "10m", "--detach", "--", "python3", "fit.py")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("reading --gpu A100 as --accelerator A100", p.stderr)
        self.assertIn("next: compute-pool job-status fit-1 --venue azure\n", p.stdout)
        self.assertIn("at most $3.90", p.stdout, "an hour, as 3600 seconds")
        for more, rc, says in (
                (["--accelerator", "A100"], 4, "an Azure job needs --key NAME"),
                (["--accelerator", "A100", "--key", "Fit_2 b"], 4, "try --key fit-2-b"),
                (["--accelerator", "H100", "--key", "k"], 4, "`compute-pool prices --gpu H100` lists who has it"),
                (["--key", "k"], 4, "say which GPU: Azure jobs take --accelerator A100 (80 GB) or --accelerator T4 (16 GB)"),
                (["--key", "k", "--gpu", "cuda", "--gpu-mem", "40G"], 4, "--gpu-mem, --gpu: colab only. Here name the card: --accelerator A100"),
                (["--key", "k", "--gpu", "A100", "--accelerator", "T4"], 2, "both name a card"),
                (["--key", "k", "--accelerator", "A100", "--timeout", "7d"], 4, "from 60 seconds to 6d")):
            p = run(*more, "--", "x")
            self.assertEqual(p.returncode, rc, more)
            self.assertIn(says, p.stdout + p.stderr)
        p = self.run_cli("run", "python3", "fit.py", "--venue", "azure", "--key", "k")
        self.assertEqual(p.returncode, 2)
        self.assertIn("--venue, --key came after the command, so it would go to python3", p.stderr)
        # each of these started a paid job with 10 minutes and nothing to save
        before = self.azure()["groups"]
        p = run("--key", "k", "--accelerator", "A100", "python3", "fit.py", "--timeout", "2h", "--output=r")
        self.assertEqual((p.returncode, self.azure()["groups"]), (2, before))
        self.assertIn("--timeout, --output=r came after the command", p.stderr)
        self.assertIn("  compute-pool run --venue azure --key k --accelerator A100 -- python3 fit.py --timeout 2h --output=r\n", p.stderr)
        self.assertEqual(self.run_cli("run", "--venue", "azure", "--key", "k", "--accelerator", "A100").returncode, 2)
        for venue, says in (("vast", "run --venue vast needs --gpu-mem 24G for any card with that much memory, --accelerator CARD, or --cores N"), ("nowhere", "runs no jobs (azure or colab can)")):
            doc = json.loads((self.d / "pool.json").read_text())
            doc["venues"] = doc["venues"][:2] + [{"name": "vast", "state": "wired", "adapter": "vast", "tool": "vastai"}]
            self.write("pool.json", doc)
            p = self.run_cli("run", "--venue", venue, "--", "x")
            self.assertEqual(p.returncode, 2)
            self.assertIn(says, p.stderr)

    def test_a_job_colab_has_no_machine_for_is_pointed_at_the_credit(self):
        page = "Failed to issue request POST <url-redacted> Service Unavailable (<!DOCTYPE html> <html lang=en> <title>Error 503"
        said = pool.colab_runner.refusal(503, page)
        self.assertEqual(said, "Colab gave no machine, as it does when none of that kind is free (HTTP 503: Failed to issue request POST "
                               "<url-redacted> Service Unavailable)")
        self.assertIn("allocation unavailable (HTTP 400: bad shape)", pool.colab_runner.refusal(400, "bad shape"))
        self.with_colab(**{k: {"state": "refused", "reason": said, "requested_hardware": {"accelerator": a}}
                           for k, a in (("a", "A100"), ("h", "H100"), ("c", "NONE"))})
        for key, step in (("a", "run the same command with --venue azure --accelerator A100"), ("h", "run the same command with --venue vast --accelerator H100"),
                          ("c", "run the same command with --venue vast --cores 8")):
            self.assertIn(f"next: {step}", self.run_cli("job-status", key, "--venue", "colab").stdout)

    def test_result_without_a_folder_says_where_the_job_stands(self):
        self.start()
        self.assertEqual(self.verb("job-result")[1]["state"], "starting")
        self.run_state("Succeeded")
        self.receipt(tar={"out/a.txt": "one"})
        doc = self.verb("job-result")[1]
        self.assertEqual((doc["state"], doc["next"]), ("succeeded", "compute-pool job-result fit-1 --venue azure --into fit-1-out"))
        self.assertIn("nothing collected yet", doc["reason"])
        self.assertTrue(self.azure()["groups"], "the outputs are still there")
        doc = self.verb("job-result", "--into", str(self.d / "got"))[1]
        self.assertNotIn("next", doc, "it is home")
        self.assertEqual(self.verb("job-result", key="gone")[1]["state"], "unknown", "no --into is asked for a job that is not there")

    def test_status_and_logs_follow_the_container(self):
        self.assertEqual(self.verb("job-status")[1]["state"], "unknown")
        self.start()
        self.assertEqual(self.verb("job-status")[1]["state"], "starting")
        self.write("blobs/started.json", {"started": NOW, "gpu": "A100"}) if (self.d / "blobs").exists() else None
        for status, receipt, state, why in (
                ("Running", None, "running", None),
                ("Succeeded", {}, "succeeded", None),
                ("Succeeded", {"missing": ["out"]}, "succeeded", "not written: out"),
                ("Failed", {"exit_code": 3}, "failed", "exited 3"),
                ("Failed", {"exit_code": -15, "timed_out": True, "ran_seconds": 3600}, "timeout", "--timeout"),
                ("Failed", {"final": False, "exit_code": None, "tar": {"out": "x"}}, "incomplete", "last save"),
                ("Failed", {"exit_code": None, "error": "the command did not start: x"}, "failed", "did not start"),
                ("Succeeded", {"gone": ["out"], "left_out": ["a", "b", "c", "d"], "left_out_count": 9}, "succeeded",
                 "gone by the end, so you get its save before that: out; left out: a, b, c and 6 more"),
                ("Stopped", {"stopped": True}, "cancelled", "nothing was saved")):
            self.run_state(status)
            if receipt is not None:
                self.receipt(**receipt)
            doc = self.verb("job-status")[1]
            self.assertEqual(doc["state"], state)
            self.assertIn(why or "", doc.get("reason") or "")
        self.assertEqual(self.verb("job-logs")[1]["stdout"], "the log\n")

    def test_a_finished_job_says_what_it_cost(self):
        self.start()
        self.write("run.json", {"status": "Succeeded", "startTime": "2027-01-15T08:00:00+00:00", "endTime": "2027-01-15T08:10:00+00:00"})
        self.receipt(ran_seconds=360)
        self.assertEqual(self.verb("job-status")[1]["usd_used"],
                         {"least": 0.26, "most": 0.43, "command_seconds": 360, "whole_seconds": 600})  # at $2.596 an hour
        self.assertIn("cost $0.26 to $0.43: the command ran 360 s", self.run_cli("job-status", "fit-1").stdout)

    def test_ls_says_a_group_azure_is_deleting_needs_nothing(self):
        self.start()
        az = self.azure()
        for g in az["groups"].values():
            g["properties"]["provisioningState"] = "Deleting"
        self.write("azure.json", az)
        self.assertIn("Deleting already, nothing to do", self.run_cli("ls").stdout)

    def test_result_brings_the_outputs_home_and_deletes_the_group(self):
        self.start()
        into = self.d / "home/got"
        self.assertEqual(self.verb("job-result", "--into", str(into))[0], 7, "a running job has nothing to collect")
        self.run_state("Failed")
        self.receipt(tar={"out/a.txt": "one", "out/deep/b.txt": "two"}, timed_out=True, exit_code=-15)
        rc, doc = self.verb("job-result", "--into", str(into))
        self.assertEqual((rc, doc["state"], doc["into"]), (7, "timeout", str(into)), doc)
        self.assertIn("Azure is deleting it", doc["cleanup_status"])
        self.assertEqual(((into / "out/a.txt").read_text(), (into / "out/deep/b.txt").read_text(), (into / "log.txt").read_text()),
                         ("one", "two", "the log\n"))
        self.assertEqual(self.azure()["groups"], {})
        self.assertEqual([x.name for x in into.parent.iterdir()], ["got"], "a leftover download folder")

    def test_result_keeps_the_group_when_the_outputs_did_not_arrive_whole(self):
        self.start()
        self.run_state("Succeeded")
        into = self.d / "got"
        mine = self.d / "mine.txt"
        mine.write_text("keep")

        def spoil_row(**row):
            r = json.loads((self.d / "blobs/receipt.json").read_text())
            r["outputs"]["out"].update(row)
            self.write("blobs/receipt.json", r)

        for name, spoil in (("damaged", lambda: spoil_row(sha256="0" * 64)), ("not what its container writes", lambda: spoil_row(tar=str(mine))),
                            ("not what its container writes", lambda: spoil_row(tar="../../mine.txt")),
                            ("refused '../evil'", lambda: self.receipt(tar={"../evil": "x"}))):
            self.receipt(tar={"out/a.txt": "one"})
            spoil()
            rc, doc = self.verb("job-result", "--into", str(into))
            self.assertEqual((rc, doc["state"], len(self.azure()["groups"]), into.exists()), (7, "unknown", 1, False))
            self.assertIn(name, doc["reason"])
            self.assertEqual(mine.read_text(), "keep", "a job's receipt reached a file of ours")
        self.receipt(tar={"out/a.txt": "one"})
        into.mkdir()
        self.assertEqual(self.verb("job-result", "--into", str(into))[0], 4, "an existing folder is never written into")

    def test_cancel_asks_the_container_to_save_and_a_second_one_ends_it(self):
        stops = lambda: len([c for c in self.calls() if "/stop?" in str(c)])
        self.start()
        self.receipt(tar={"out/a.txt": "one"}, stopped=True, exit_code=-15)
        self.write("blobs/started.json", {"started": NOW, "gpu": "A100"})
        doc = self.verb("job-cancel", env={"FAKE_AZ_DEAF": "1"})[1]
        self.assertEqual((doc["state"], stops()), ("running", 0))
        self.assertIn("Cancel it again", doc["reason"])
        self.assertEqual((self.verb("job-cancel")[1]["state"], stops()), ("cancelled", 1))
        self.run_state("Running")
        (self.d / "blobs/stop").unlink()
        rc, doc = self.verb("job-cancel")
        self.assertEqual((rc, doc["state"], len(self.azure()["groups"]), stops()), (0, "cancelled", 1, 1))
        self.assertIn("what it had written is saved", doc["reason"])

    def test_cancel_before_the_command_began_ends_it_at_once(self):
        self.start()
        self.assertEqual(self.verb("job-cancel")[1]["state"], "cancelled")
        self.assertFalse((self.d / "blobs/stop").exists())

    def test_waiting_rides_out_failed_reads(self):
        jobs, err = pool.azure_jobs, pool.azure_jobs.JobError("(503) try later")
        for answers, ends in (([err] * 5 + [{"name": "g"}], True), ([err] * 6, False)):
            with mock.patch.object(jobs, "POLL", 0), mock.patch.object(jobs, "find", side_effect=answers), \
                    mock.patch.object(jobs, "describe", return_value={"state": "succeeded"}):
                if ends:
                    self.assertEqual(jobs.do_wait({"key": "k", "timeout": 60}), {"state": "succeeded"})
                else:
                    with self.assertRaisesRegex(jobs.JobError, "goes on without this command: ask with job-status"):
                        jobs.do_wait({"key": "k", "timeout": 60})

    def test_ls_names_the_job_before_the_resource_list_shows_it(self):
        self.start()
        row, = json.loads(self.run_cli("ls", "--json").stdout)["resources"]
        self.assertEqual((row["kind"], row["what"]), ("group", "resource group: A100 job fit-1"))
        row, = json.loads(self.run_cli("jobs", "--venue", "azure", "--json").stdout)["jobs"]
        self.assertEqual((row["id"], row["accelerator"]), ("fit-1", "A100"))

    def test_job_quote_accounts_for_the_same_startup_allowance_as_run(self):
        self.venue(usd=25)  # 25 - 20.50 used - 1.25 reserve covers an hour but not the start allowance
        p = self.run_cli("prices", "--gpu", "A100", "--duration", "1h", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        row, = json.loads(p.stdout)["rows"]
        self.assertEqual(row["run_usd"], 3.90)
        self.assertFalse(row["credit_covers_estimate"])
        self.assertIn("--timeout 3600", row["start"])
        self.assertNotIn("Spend credit before cash", self.run_cli("prices", "--gpu", "A100", "--duration", "1h").stdout)

    def test_prices_offer_the_job_with_the_credit_that_is_left(self):
        p = self.run_cli("prices", "--gpu", "A100", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        doc = json.loads(p.stdout)
        self.assertEqual([(r["tier"], r["usd_per_gpu_hour"], r["gpu"], r["where"]) for r in doc["rows"]],
                         [("job", 2.596, "A100 80GB", "eastus")])
        self.assertEqual(doc["rows"][0]["credit_hours"], 65.3)  # of $179.50 less the $10 that `run` keeps back
        self.assertIn("$179.50 sponsorship: $200.00 less $20.50 used since 2027-01-02", doc["credit_on_file"]["azure"][0])
        self.assertEqual(json.loads((self.d / "cost_query.json").read_text())["timePeriod"],
                         {"from": "2027-01-02T00:00:00Z", "to": "2027-01-15T23:59:59Z"})
        text = self.run_cli("prices", "--gpu", "H100").stdout
        self.assertIn("No H100 at azure, but if an A100 (80 GB) or T4 (16 GB) would do, its credit pays: $179.50", text)
        self.assertIn("$179.50 sponsorship", text, "the typed figure, with what was used still in it")
        self.assertNotIn("not spendable", text)

    def test_prices_at_another_venue_do_not_fail_with_azure(self):
        (self.d / "sitecustomize.py").write_text("import time; time.sleep = lambda s: None\n")  # azure's waits between tries
        doc = json.loads((self.d / "pool.json").read_text())
        doc["venues"].append({"name": "other", "state": "wired", "adapter": "azure", "tool": str(self.d / "azure-helper"), "cpu_only": True})
        self.write("pool.json", doc)
        for venue, rc in (("other", 0), ("azure", 1)):
            p = self.run_cli("prices", "--gpu", "H100", "--venue", venue, env={"FAKE_COST": "fail", "PYTHONPATH": str(self.d)})
            self.assertEqual(p.returncode, rc, p.stderr)
            self.assertIn("azure use of the credit", p.stderr)

    def test_the_credit_falls_with_use_and_a_failed_read_says_so(self):
        credit = lambda p: [(c.get("usd"), c.get("error")) for c in json.loads(p.stdout)["venues"][0]["credit"]]
        p = self.run_cli("status", "--json")
        self.assertEqual((p.returncode, credit(p)), (0, [(179.5, None)]))
        later = {"FAKE_COST": "999", "COMPUTE_POOL_NOW": str(NOW + 3599)}
        self.assertEqual(credit(self.run_cli("status", "--json", env=later)), [(179.5, None)], "a reading is kept for an hour")
        later["COMPUTE_POOL_NOW"] = str(NOW + 3600)
        self.assertEqual(credit(self.run_cli("status", "--json", env=later)), [(0, None)])
        p = self.run_cli("status", "--json", "--offline")
        self.assertEqual((p.returncode, credit(p)), (0, [(200, None)]))
        with mock.patch.dict(os.environ, {"FAKE_COST": "fail"}), mock.patch.object(pool.time, "sleep"), \
                mock.patch.object(pool, "run", side_effect=[(0, "s-1\n", "")] + [(1, "", "ERROR: (429) Too many requests")] * 3) as run:
            self.assertEqual(pool.azure_cost("q.json"), 1)
            self.assertEqual(run.call_count, 4)
        # a reading from the last day stands without a word: a job may start on it, and `prices` used to exit 1 over it
        v = {"name": "azure", "tool": "x", "credit": [{"usd": 200, "since": "2026-01-02"}]}
        for age, errors in ((86399, 0), (86400, 1)):
            self.write(".cache/compute-pool/azure-used.json", {"since": "2026-01-02", "used": 60, "at": NOW - age})
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.d / ".cache"), "COMPUTE_POOL_NOW": str(NOW)}), \
                    mock.patch.object(pool, "run", return_value=(1, "", "ERROR: (429) Too many requests")):
                self.assertEqual(len(pool.azure_live_credit(v)), errors, age)
            self.assertEqual(v["credit"][0].pop("usd"), 140)
            v["credit"][0]["usd"] = 200
        # an older one stands too, and the failed read is said; with none, the typed figure
        for kept, usd in (({"since": "2026-01-02", "used": 60, "at": 1_700_000_000}, 140), ({"since": "2025-01-01", "used": 60, "at": 1}, 200)):
            self.write(".cache/compute-pool/azure-used.json", kept)
            v = {"name": "azure", "tool": "x", "credit": [{"usd": 200, "since": "2026-01-02"}]}
            with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.d / ".cache")}), \
                    mock.patch.object(pool, "run", return_value=(1, "", "ERROR: (429) Too many requests")):
                self.assertEqual(pool.azure_live_credit(v), ["azure use of the credit: ERROR: (429) Too many requests"])
            self.assertEqual(v["credit"][0]["usd"], usd)

    def test_sweep_pages_once_at_each_share_of_the_credit_left(self):
        sent = self.d / "sent.log"
        notify = self.d / "notify"
        notify.write_text(f'#!/bin/sh\n[ -z "$FAKE_NOTIFY_FAILS" ] || {{ echo "HTTP 500" >&2; exit 1; }}\nprintf "%s|" "$@" >> {sent}\n')
        notify.chmod(0o755)

        def sweep(cost, hour, *args, **env):
            """(exit status, pages sent, the output), the cost read afresh because each call is an hour later"""
            had = len(sent.read_text().split("--title")) if sent.exists() else 1
            p = self.run_cli("sweep", *args, env={"FAKE_COST": str(cost), "COMPUTE_POOL_NOTIFY": str(notify), "COMPUTE_POOL_NOW": str(NOW + hour * 3600), **env})
            return p.returncode, (len(sent.read_text().split("--title")) if sent.exists() else 1) - had, p.stdout + p.stderr

        entry = {"what": "sponsorship", "usd": 200, "since": "2027-01-02", "as_of": "2027-01-10"}
        self.venue(credit=[entry])
        self.assertEqual(sweep(199, 0, "--apply")[:2], (0, 0), "a host that did not ask for it is never paged")
        self.venue(credit=[{**entry, "page_at": [0.2, 0.05]}])
        self.assertEqual(sweep(159, 1, "--apply")[:2], (0, 0))
        rc, pages, text = sweep(160, 2)
        self.assertEqual((rc, pages), (0, 0), "a dry run says it and sends nothing")
        self.assertIn("$39.50 of the $200.00 credit at azure is left", text)
        rc, pages, text = sweep(160, 3, "--apply", FAKE_NOTIFY_FAILS="1")
        self.assertEqual((rc, pages), (1, 0), "a page that did not go out fails the sweep, whose own alert then says so")
        self.assertIn("could not page that the credit is low: HTTP 500. $39.50 of the", text)
        self.assertEqual(sweep(160, 4, "--apply")[:2], (0, 1), "and is sent by the next one")
        self.assertIn("When it is gone, the card is charged", sent.read_text())
        self.assertEqual(sweep(170, 5, "--apply")[:2], (0, 0))
        self.assertEqual(sweep(195, 7, "--apply")[:2], (0, 1))
        self.assertEqual(sweep(240, 8, "--apply")[:2], (0, 0))
        self.venue(credit=[{**entry, "usd": 1000, "since": "2027-01-09", "page_at": [0.2, 0.05]}])
        self.assertEqual(sweep(990, 41, "--apply")[:2], (0, 1), "a new credit starts over, and both shares at once are one page")
        self.assertEqual(sweep(990, 42, "--apply")[:2], (0, 0))
        self.venue(credit=[{**entry, "usd": 5000, "since": "2027-01-09", "page_at": [0.2, 0.05]}])
        self.assertEqual(sweep(4900, 43, "--apply")[:2], (0, 1), "and so does one that was topped up")
        self.venue(credit=[{**entry, "since": "2027-01-08", "page_at": [0.2]}])
        notify.chmod(0o644)
        rc, pages, text = sweep(190, 44, "--apply")
        self.assertEqual((rc, pages), (1, 0))
        self.assertIn("No labelled resource is past its expiry.", text, "a sender that cannot start does not lose the report")
        self.assertIn("could not page that the credit is low: [Errno 13]", text)
        notify.chmod(0o755)
        self.assertEqual(sweep(190, 45, "--apply")[:2], (0, 1))
        self.venue(credit=[entry, {**entry, "since": "2027-01-09", "page_at": [0.2]}])
        rc, pages, text = sweep(190, 46, "--apply")
        self.assertEqual((rc, pages), (1, 0))
        self.assertIn('"page_at" on another one watches nothing', text)
        for bad in ([], [0], [1], [20], ["0.2"], 0.2):
            self.venue(credit=[{**entry, "page_at": bad}])
            self.assertEqual(self.run_cli("status", "--offline").returncode, 2, bad)
        self.venue(credit=[{"what": "typed by hand", "usd": 200, "page_at": [0.2]}])
        self.assertEqual(self.run_cli("status", "--offline").returncode, 2, "a figure nobody reads live never falls")

    def test_credit_held_for_running_jobs_does_not_use_up_the_page(self):
        with tempfile.TemporaryDirectory() as state, \
                mock.patch.dict(os.environ, {"XDG_STATE_HOME": state, "COMPUTE_POOL_NOTIFY": "send", "COMPUTE_POOL_NOW": str(NOW)}):
            for spent, held, pages in ((25, 170, 0), (30, 0, 0), (165, 30, 1), (170, 0, 0), (192, 0, 1)):
                v = {"name": "azure", "adapter": "azure", "credit": [{"usd": 200, "since": "2027-01-02", "page_at": [0.2, 0.05]}]}

                def read(venue, spent=spent, held=held):
                    venue["credit"][0].update(whole=200, unspent=200 - spent, usd=200 - spent - held)
                    return []
                with mock.patch.object(pool, "azure_live_credit", side_effect=read), mock.patch.object(pool, "run", return_value=(0, "", "")) as run:
                    low, errors = pool.credit_pages([v], send=True)
                self.assertEqual((run.call_count, errors), (pages, []), (spent, held))
                if held == 30:
                    self.assertIn("$35.00 of the $200.00 credit at azure is left, and what runs there now may still use $30.00 of it.", low[0]["text"])

    def test_a_low_credit_cannot_keep_an_expired_machine_alive(self):
        self.venue(credit=[{"what": "sponsorship", "usd": 200, "since": "2027-01-02", "page_at": [0.2]}])
        with mock.patch.dict(os.environ, {"COMPUTE_POOL_FILE": str(self.d / "pool.json"), "COMPUTE_POOL_NOW": str(NOW), "HOME": str(self.d),
                                          "COMPUTE_POOL_LOCK": str(self.d / "label.lock")}):
            order = []
            old = {"venue": "azure", "kind": "group", "id": "g", "what": "vm", "owner": "a", "expires": NOW - 9, "flag": "EXPIRED", "state": "x"}
            with mock.patch.object(pool, "gather", return_value=([old], [])), mock.patch.object(pool.sets, "revive"), \
                    mock.patch.object(pool.sets, "guard_sweep", return_value=False), \
                    mock.patch.dict(pool.CURRENT_ADAPTERS, {"azure": lambda v, r: ("a", NOW - 9)}), \
                    mock.patch.dict(pool.DESTROY_ADAPTERS, {"azure": lambda v, r: order.append("delete") or (0, "", "")}), \
                    mock.patch.object(pool, "azure_live_credit", side_effect=lambda v: order.append("read the bill") or ["azure: no reading"]), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(pool.main(["sweep", "--apply"]), 1)
                pool.azure_live_credit.side_effect = OSError("no space left")
                said = io.StringIO()
                with contextlib.redirect_stdout(said):
                    self.assertEqual(pool.main(["sweep", "--apply"]), 1)
                self.assertIn("destroyed: azure group g", said.getvalue())
            self.assertEqual(order, ["delete", "read the bill", "delete"])

    def test_a_card_azure_does_not_let_us_have_is_not_offered(self):
        self.venue(gpu_jobs={"region": "eastus", "group": "home-rg", "cards": ["T4"]})
        text = self.run_cli("prices", "--gpu", "A100").stdout
        self.assertNotIn("--accelerator A100", text)
        self.assertIn("No A100 at azure, but if a T4 (16 GB) would do", text)
        self.assertIn("--venue azure --accelerator T4", self.run_cli("prices", "--gpu", "T4").stdout)

    def test_a_bad_gpu_jobs_entry_is_a_usage_error(self):
        for bad in ("eastus", {"region": "eastus"}, {"region": "", "group": "g"}, {"region": "r", "group": "g", "cards": ["H100"]},
                    {"region": "r", "group": "g", "cards": "T4"}):
            self.venue(gpu_jobs=bad)
            self.assertEqual(self.run_cli("status", "--offline").returncode, 2, bad)
        self.venue(gpu_jobs=None)
        p = self.run_cli("run", "--venue", "azure", "--key", "k", "--accelerator", "A100", "--", "x")
        self.assertEqual(p.returncode, 2)
        self.assertIn("runs no jobs", p.stderr)


class AzureJobContainer(unittest.TestCase):
    """The program that runs inside the container, against a blob store on this machine."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="compute-pool-wrapper-")
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        blobs, blocks = self.blobs, self.blocks = {}, {}
        saves = self.d / "saves"
        saves.touch()
        # for a script: go on once a save that began after this line has ended
        self.saved = f'n=$(wc -c < {saves}); while [ "$(wc -c < {saves})" -lt $((n + 2)) ]; do sleep 0.05; done'

        class Store(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_PUT(self):
                u = urllib.parse.urlsplit(self.path)
                q, name = urllib.parse.parse_qs(u.query), u.path.lstrip("/")
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if q.get("comp") == ["block"]:
                    blocks[name, q["blockid"][0]] = data
                elif q.get("comp") == ["blocklist"]:
                    blobs[name] = b"".join(blocks[name, i] for i in re.findall("<Latest>([^<]*)</Latest>", data.decode()))
                else:
                    blobs[name] = data
                if name.endswith("receipt.json"):
                    with open(saves, "a") as f:
                        f.write("x")
                self.send_response(201 if q["sig"] == ["x"] else 403)
                self.end_headers()

            def do_GET(self):
                data = blobs.get(urllib.parse.urlsplit(self.path).path.lstrip("/"))
                self.send_response(404 if data is None else 200)
                self.end_headers()
                self.wfile.write(data or b"")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def go(self, script, outputs, stop_when=None, home=None, **job):
        (self.d / "tmp").mkdir(exist_ok=True)
        spec = {"argv": ["sh", "-c", script], "outputs": outputs, "timeout": 30, "save_every": 30, "log_every": 1,
                "tmp": str(self.d / "tmp"), **job}
        p = subprocess.Popen([sys.executable, "-u", "-c", pool.azure_jobs.WRAPPER], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             env={**os.environ, **({"HOME": home} if home else {}), "HOV_JOB": json.dumps(spec), "HOV_STORE": f"http://127.0.0.1:{self.server.server_port}?sig=x"})
        if stop_when:
            for _ in range(200):
                if (self.d / "tmp/work" / stop_when).exists():
                    break
                time.sleep(0.05)
            p.send_signal(signal.SIGTERM)
        out = p.communicate(timeout=60)[0].decode()
        if "receipt.json" not in self.blobs:
            return p.returncode, None, [], out
        r = json.loads(self.blobs["receipt.json"])
        names = []
        for row in r["outputs"].values():
            self.assertEqual(hashlib.sha256(self.blobs[row["tar"]]).hexdigest(), row["sha256"])
            with tarfile.open(fileobj=io.BytesIO(self.blobs[row["tar"]])) as t:
                names += sorted(t.getnames())
        return p.returncode, r, names, out

    def test_inputs_arrive_outputs_and_log_leave_and_the_link_stays_hidden(self):
        (self.d / "data.bin").write_bytes(b"z" * (33 << 20))  # more than one 32 MiB block
        self.assertEqual(pool.azure_jobs.pack([str(self.d / "data.bin")], str(self.d / "in.tar")),
                         digest := hashlib.sha256((self.d / "in.tar").read_bytes()).hexdigest())
        self.blobs["in.tar"] = (self.d / "in.tar").read_bytes()
        rc, r, names, out = self.go("mkdir r; mv data.bin r/copy; env | grep -c HOV_STORE; echo done >&2", ["r", "nope"], input_sha256=digest)
        self.assertEqual((rc, r["final"], r["exit_code"], r["missing"], names), (0, True, 0, ["nope"], ["r", "r/copy"]))
        self.assertEqual((out, self.blobs["log.txt"].decode()), ("0\ndone\n", "0\ndone\n"))

    def test_a_job_cut_off_by_its_limit_leaves_what_it_had_written(self):
        rc, r, names, _ = self.go("mkdir r; echo 1 > r/a; sleep 60", ["r"], timeout=1.5, save_every=0.5)
        self.assertEqual((rc, r["timed_out"], names), (124, True, ["r", "r/a"]))

    def test_a_stop_saves_even_when_the_command_ignores_it(self):
        with mock.patch.object(pool.azure_jobs, "WRAPPER", pool.azure_jobs.WRAPPER.replace("p.wait(10)", "p.wait(0.5)")):
            rc, r, names, _ = self.go("trap '' TERM; mkdir r; echo 1 > r/a; touch ready; sleep 60", ["r"], stop_when="ready")
        self.assertEqual((rc, r["stopped"], names), (143, True, ["r", "r/a"]))

    def test_a_cancel_note_ends_the_command_and_saves(self):
        self.blobs["stop"] = b"job-cancel"
        rc, r, names, _ = self.go("mkdir r; echo 1 > r/a; sleep 60", ["r"])
        self.assertEqual((rc, r["stopped"], names), (143, True, ["r", "r/a"]))

    def test_what_cannot_be_saved_is_named_and_the_rest_is_saved(self):
        rc, r, names, _ = self.go("mkdir -p r/in; echo 1 > r/a; ln -s /nope r/latest; mkfifo r/pipe; ln -s .. r/in/up; ln -s ../a r/in/b", ["r"])
        self.assertEqual((rc, names), (0, ["r", "r/a", "r/in", "r/in/b"]))
        self.assertEqual((r["left_out_count"], sorted(x.split(" (")[0] for x in r["left_out"])), (3, ["r/in/up", "r/latest", "r/pipe"]))

    def test_a_file_that_cannot_be_read_any_more_keeps_its_earlier_save(self):
        rc, r, names, _ = self.go(f"mkdir -p r/d; echo good > r/a; echo good > r/d/b; {self.saved}; mkdir ../new; mkfifo ../new/a ../new/d; "
                                  f"echo new > ../new/c; mv r ../old; mv ../new r; {self.saved}", ["r"], save_every=0.2)
        self.assertEqual((rc, names), (0, ["r", "r/a", "r/c", "r/d", "r/d/b"]))
        with tarfile.open(fileobj=io.BytesIO(self.blobs[r["outputs"]["r"]["tar"]])) as t:
            self.assertEqual([t.extractfile(n).read() for n in ("r/a", "r/c", "r/d/b")], [b"good\n", b"new\n", b"good\n"])
        self.assertIn("r/a (not a plain file; its earlier save is kept)", r["left_out"])

    def test_a_command_that_clears_tmp_can_still_be_cancelled(self):
        note = threading.Timer(2.5, self.blobs.update, ({"stop": b"job-cancel"},))
        note.start()
        rc, r, names, _ = self.go("rm ../hov-log.txt; mkdir r; echo 1 > r/a; sleep 60", ["r"])
        self.assertEqual((rc, r["stopped"], names), (143, True, ["r", "r/a"]))

    def test_an_output_deleted_at_the_end_keeps_its_earlier_save(self):
        rc, r, names, _ = self.go(f"mkdir r s; echo 1 > r/a; echo 1 > s/b; {self.saved}; echo 2 > s/b; mv r ../old", ["r", "s"], save_every=0.2)
        self.assertEqual((rc, r["gone"], names), (0, ["r"], ["r", "r/a", "s", "s/b"]))
        with tarfile.open(fileobj=io.BytesIO(self.blobs[r["outputs"]["s"]["tar"]])) as t:
            self.assertEqual(t.extractfile("s/b").read(), b"2\n")

    def test_a_home_the_image_s_user_cannot_write_is_replaced(self):
        rc, _, _, out = self.go('touch "$HOME/x" && echo "$HOME"', [], home="/proc")
        self.assertEqual((rc, out.strip()), (0, str(self.d / "tmp/home")))

    def test_a_command_that_cannot_start_says_why_in_the_log(self):
        rc, r, _, _ = self.go("", [], argv=["no-such-program"])
        self.assertEqual((rc, r["final"]), (70, True))
        self.assertIn("did not start: FileNotFoundError", r["error"])
        self.assertIn(r["error"], self.blobs["log.txt"].decode())
        self.assertNotIn("started.json", self.blobs)

    def test_the_command_s_own_failure_is_the_exit_status(self):
        rc, r, names, _ = self.go("exit 3", ["r"])
        self.assertEqual((rc, r["exit_code"], r["final"], names), (3, 3, True, []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
