#!/usr/bin/env python3
"""Fixture-only compute-pool checks: fake vastai, fake Nebius helper and fake nebius.

No vendor account, key or network is used. The fakes record every argv they get, so
a sweep that destroyed an unlabelled machine, or a dry run that destroyed anything,
fails here.
"""
import importlib.util
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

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
    import json, os, sys
    from pathlib import Path
    d = Path(os.environ["FAKE_DIR"])
    with open(d / "calls.log", "a") as f:
        f.write(json.dumps(["vastai"] + sys.argv[1:]) + "\\n")
    a = sys.argv[1:]
    if a[:1] == ["--retry"]:
        a = a[2:]
    fail = os.environ.get("FAKE_VAST_FAIL", "")
    if a[:2] == ["show", "user"]:
        print(json.dumps({"credit": 5.6499, "balance": 0}))
    elif a[:2] == ["show", "instances"]:
        if fail == "instances":
            print("Failed with error 401: bad key", file=sys.stderr); sys.exit(1)
        print((d / "vast_instances.json").read_text())
    elif a[:2] == ["show", "instance"]:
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
            print('{"error": true, "status_code": 429, "msg": "API requests too frequent"}', file=sys.stderr)
            print("vastai: the vendor reported an API error and exited 0; exiting 1 instead.", file=sys.stderr)
            sys.exit(1)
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

    def run_cli(self, *args, env=None):
        e = {"PATH": os.environ["PATH"], "HOME": str(self.d), "FAKE_DIR": str(self.d),
             "COMPUTE_POOL_FILE": str(self.d / "pool.json"), "COMPUTE_POOL_NOW": str(NOW),
             "COMPUTE_POOL_LOCK": str(self.d / "label.lock"),
             "COMPUTE_POOL_NEBIUS_SPOT_URL": (self.d / "spot.json").as_uri()}
        e.update(env or {})
        return subprocess.run([str(CLI), *args], check=False, capture_output=True, text=True, env=e, timeout=60)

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

    def test_sweep_apply_does_not_destroy_when_the_recheck_fails(self):
        p = self.run_cli("sweep", "--apply", "--venue", "vast", "--json", env={"FAKE_VAST_FAIL": "instance"})
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.destroy_calls(), [])
        report = json.loads(p.stdout)
        self.assertEqual([r["id"] for r in report["failed"]], ["102"])
        self.assertIn("re-check failed", report["failed"][0]["result"])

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
        self.assertEqual(calls[0], ["vastai", "label", "instance", "103", f"owner=job-129;expires={NOW + 7200}"])
        self.assertEqual(calls[1], ["nebius-helper", "compute", "disk", "update", "--id", "computedisk-orphan",
                                    "--labels-add", f"pool-owner=camp-a,pool-expires={NOW + DAY}"])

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
        self.assertEqual([i["venue"] for i in out["credit_not_wired"]], ["azure", "oldcloud"])
        self.assertEqual(out["credit_on_file"]["nebius"], ["$25.00 promo code (as of 2027-01-10)"])
        self.assertEqual(out["vast_interruptible_pct_under_on_demand"], 62)  # 1 - 0.653 / 1.735
        text = self.run_cli("prices", "--gpu", "H100").stdout
        self.assertIn("vast interruptible floor is 62% under on-demand. Bid when the job saves", text)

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
        self.assertEqual(len(searches), 12)  # six per tier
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


class Helpers(unittest.TestCase):
    def test_gpu_family(self):
        self.assertEqual(pool.gpu_family("H100")[1:], (["H100_SXM", "H100_PCIE", "H100_NVL"], "h100"))
        self.assertEqual(pool.gpu_family("rtx 4090")[1:], (["RTX_4090"], "4090"))
        self.assertEqual(pool.gpu_family("L40S")[2], "l40s")
        self.assertEqual(pool.gpu_family("RTX PRO 6000")[1], ["RTX_PRO_6000"])

    def test_vast_label_needs_both_fields(self):
        self.assertEqual(pool.parse_vast_label("owner=x"), (None, None))
        self.assertEqual(pool.parse_vast_label("expires=1800000000"), (None, None))
        self.assertEqual(pool.parse_vast_label(None), (None, None))
        self.assertEqual(pool.parse_vast_label("job owner=a-1;expires=1800000000 note"), ("a-1", 1800000000))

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
