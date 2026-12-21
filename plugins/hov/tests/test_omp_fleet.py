"""Tests for omp fleet interchange (plan U9, U10, U12):
- U9: HOV_SESSION_ID identity fallback, per-session omp-<sid8> mail name & setSessionName.
- U10: unified `hov-agents` roster (Claude rows unchanged under corrupt presence / missing dir /
  hanging lease probe), `hov ls` harness field, and `hov send` restart for finished omp sessions.
- U12: `hov launch --harness omp [--model <id>]` bounded job execution, detached Stop verdict
  wait/restart, missing result-line retry, and wall-clock timeout.

Stdlib unittest only.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from test_hov import HOV, SID_A, HovFixture

HOV_AGENTS = HOV.parent / "hov-agents"
HOV_MAIL_EXT = HOV.parents[1] / "omp" / "hov-mail.ts"
NODE = shutil.which("node")

OMP_LIVE_SID = "1111aaaa-1111-2222-3333-444444444444"
OMP_DEAD_SID = "2222bbbb-1111-2222-3333-444444444444"
OMP_DONE_SID = "3333cccc-1111-2222-3333-444444444444"
OMP_JOB_SID = "4444dddd-1111-2222-3333-444444444444"

FAKE_OMP = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

argv = sys.argv[1:]
log_path = os.environ.get("FAKE_OMP_LOG")
if log_path:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "argv": argv,
            "cwd": os.getcwd(),
            "HOV_JOB": os.environ.get("HOV_JOB"),
            "HOV_AS": os.environ.get("HOV_AS"),
            "HOV_SESSION_ID": os.environ.get("HOV_SESSION_ID"),
        }) + "\n")

mode = os.environ.get("FAKE_OMP_MODE", "ok")
count_file = os.environ.get("FAKE_OMP_COUNT")
call_num = 1
if count_file:
    p = Path(count_file)
    call_num = (int(p.read_text()) if p.exists() else 0) + 1
    p.write_text(str(call_num))

sid = os.environ.get("HOV_SESSION_ID", "unknown")
vdir = os.environ.get("HOV_OMP_STOP_VERDICT_DIR")
agent_dir = os.environ.get("PI_CODING_AGENT_DIR")
session_mode = os.environ.get("FAKE_OMP_SESSION_MODE", "auto")

def _write_session_jsonl(records):
    if not agent_dir or sid == "unknown":
        return
    sdir = Path(agent_dir) / "sessions" / "--tmp-omp-work--"
    sdir.mkdir(parents=True, exist_ok=True)
    path = sdir / f"2026-12-14T20-00-00-000Z_{sid}.jsonl"
    if session_mode in ("rewrite", "in-place"):
        replacement = path.with_suffix(".tmp") if session_mode == "rewrite" else path
        header, history = path.read_bytes().split(b"\n", 1)
        title = json.dumps({"type": "title", "title": "repaired" * 64}).encode()
        replacement.write_bytes(b"\n".join((header, title, history)))
        replacement.replace(path)
        return
    if session_mode == "append":
        records = records[1:]  # The existing transcript already has its session header.
    with path.open("a" if session_mode == "append" else "w", encoding="utf-8") as fh:
        for rec in records:
            if isinstance(rec, str):
                fh.write(rec + "\n")
            else:
                fh.write(json.dumps(rec) + "\n")

req_model = None
if "--model" in argv:
    idx = argv.index("--model")
    if idx + 1 < len(argv):
        req_model = argv[idx + 1]

if session_mode == "retry":
    session_mode = "auto" if call_num == 1 else "append"
    req_model = "test/first" if call_num == 1 else "test/second"
if session_mode in ("auto", "append", "rewrite", "in-place") and req_model:
    prov, mod = (req_model.split("/", 1) if "/" in req_model else (None, req_model))
    msg = {"role": "assistant", "model": mod, "stopReason": "stop", "content": [{"type": "text", "text": "result: ok"}]}
    if prov:
        msg["provider"] = prov
    _write_session_jsonl([
        {"type": "session", "version": 3, "id": sid, "cwd": os.getcwd()},
        {"type": "model_change", "model": req_model, "resolvedModelIsFallback": False},
        {"type": "message", "message": msg},
    ])
elif session_mode == "fallback":
    _write_session_jsonl([
        {"type": "session", "version": 3, "id": sid, "cwd": os.getcwd()},
        {"type": "model_change", "model": "hov-router/claude-bccf-route-codex", "resolvedModelIsFallback": True},
        {"type": "message", "message": {"role": "assistant", "provider": "hov-router", "model": "claude-bccf-route-codex", "stopReason": "stop", "content": [{"type": "text", "text": "result: ok"}]}},
    ])
elif session_mode == "corrupt":
    _write_session_jsonl([
        "{not valid json",
        {"type": "session", "version": 3, "id": sid, "cwd": os.getcwd()},
        {"type": "model_change", "model": req_model or "google-ai-ultra/gemini-4-neon", "resolvedModelIsFallback": False},
    ])

if mode == "ok":
    print("All done.\nresult: ok")
elif mode == "hang":
    time.sleep(30)
elif mode == "missing":
    print("Done without any outcome prefix.")
elif mode == "missing-then-ok":
    if call_num == 1:
        print("Forgot the prefix.")
    else:
        print("result: fixed after prompt")
elif mode == "block-then-ok":
    if call_num == 1 and vdir:
        Path(vdir).mkdir(parents=True, exist_ok=True)
        (Path(vdir) / f"{sid}.json").write_text(json.dumps({"decision": "block", "reason": "lint failed", "mode": "detached"}))
        print("result: first try")
    else:
        print("result: clean after lint fix")
elif mode == "double-block":
    if vdir:
        Path(vdir).mkdir(parents=True, exist_ok=True)
        (Path(vdir) / f"{sid}.json").write_text(json.dumps({"decision": "block", "reason": f"still failing #{call_num}", "mode": "detached"}))
    print("result: tried anyway")
elif mode == "null-handoff-then-ok":
    if call_num == 1 and vdir:
        import subprocess
        Path(vdir).mkdir(parents=True, exist_ok=True)
        vp = Path(vdir) / f"{sid}.json"
        vp.write_text(json.dumps({"decision": "pending", "reason": "", "mode": "detached", "workerPid": None}))
        helper = (
            "import json, os, sys, time\n"
            "vp = sys.argv[1]\n"
            "time.sleep(0.15)\n"
            "with open(vp, 'w') as f: json.dump({'decision': 'pending', 'reason': '', 'mode': 'detached', 'workerPid': os.getpid()}, f)\n"
            "time.sleep(0.15)\n"
            "with open(vp, 'w') as f: json.dump({'decision': 'block', 'reason': 'delayed detached lint failure', 'mode': 'detached'}, f)\n"
        )
        subprocess.Popen([sys.executable, "-c", helper, str(vp)], start_new_session=True)
        print("result: premature ok")
    else:
        print("result: clean after delayed block")
elif mode == "missing-then-block":
    if call_num == 1:
        print("Forgot the prefix on attempt 1.")
    else:
        if vdir:
            Path(vdir).mkdir(parents=True, exist_ok=True)
            (Path(vdir) / f"{sid}.json").write_text(json.dumps({"decision": "block", "reason": "stop failed on retry", "mode": "detached"}))
        print("result: retry emitted line but stop blocked")
elif mode == "block-then-missing":
    if call_num == 1 and vdir:
        Path(vdir).mkdir(parents=True, exist_ok=True)
        (Path(vdir) / f"{sid}.json").write_text(json.dumps({"decision": "block", "reason": "lint failed", "mode": "detached"}))
        print("result: first try")
    else:
        print("Fixed lint but forgot outcome prefix.")
elif mode == "rpc-wait-mail":
    # Speak omp's JSONL RPC protocol: emit ready, read prompt from stdin, stay idle until
    # direct mail arrives in hov, then emit a second turn with a terminal `result:` line
    # and exit cleanly only once stdin closes (EOF).
    import subprocess
    assert "--mode" in argv and "rpc" in argv, f"missing --mode rpc: {argv}"
    print(json.dumps({"type": "ready", "protocolVersion": 1, "supportedProtocolVersions": [1, 2]}), flush=True)
    first = sys.stdin.readline()
    req = json.loads(first)
    assert req.get("type") == "prompt" and req.get("message"), f"bad rpc prompt frame: {req}"
    print(json.dumps({"type": "response", "id": req.get("id"), "command": "prompt", "success": True}), flush=True)
    print(json.dumps({"type": "agent_end", "messages": [{"role": "assistant", "content": [{"type": "text", "text": "Idle, waiting for mail."}]}]}), flush=True)
    print(json.dumps({"type": "session_settled"}), flush=True)
    # Poll hov notify --wake while idle (simulating hov-mail.ts) until mail arrives.
    hov_bin = os.environ["HOV_BIN"]
    as_name = os.environ.get("HOV_AS", "rpc-box")
    woken_text = None
    for _ in range(100):
        r = subprocess.run([hov_bin, "notify", "--as", as_name, "--session", sid, "--event", "poll", "--wake", "--json"],
                           capture_output=True, text=True, env=os.environ)
        if r.returncode == 0 and r.stdout.strip():
            payload = json.loads(r.stdout)
            if payload.get("text"):
                woken_text = payload["text"]
                break
        time.sleep(0.05)
    assert woken_text, "timed out waiting for mail wake in rpc-wait-mail"
    print(json.dumps({"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "Received wake.\nresult: woke on mail"}]}}), flush=True)
    print(json.dumps({"type": "agent_end", "messages": [{"role": "assistant", "content": [{"type": "text", "text": "Received wake.\nresult: woke on mail"}]}]}), flush=True)
    print(json.dumps({"type": "session_settled"}), flush=True)
    # Stay alive until launcher closes stdin (EOF), per omp://rpc.md.
    while sys.stdin.readline() != "":
        pass
elif mode == "refuse":
    sys.stderr.write("cannot open session\n")
    sys.exit(1)
'''


class OmpFleetCase(HovFixture):
    def setUp(self):
        super().setUp()
        tmp = Path(self.tmp.name)
        self.work = tmp / "omp-work"
        self.work.mkdir()
        self.omp_agent_dir = tmp / "omp-agent"
        self.verdict_dir = tmp / "verdicts"
        self.fake_omp = tmp / "fake_omp.py"
        self.fake_omp.write_text(FAKE_OMP)
        self.fake_omp.chmod(0o755)
        self.omp_log = tmp / "omp-calls.jsonl"
        self.omp_count = tmp / "omp-count.txt"
        self.env.update({
            "PI_CODING_AGENT_DIR": str(self.omp_agent_dir),
            "HOV_OMP_STOP_VERDICT_DIR": str(self.verdict_dir),
            "HOV_OMP_CMD": f"{sys.executable} -I {self.fake_omp}",
            "FAKE_OMP_LOG": str(self.omp_log),
            "FAKE_OMP_COUNT": str(self.omp_count),
        })

    def write_presence(self, sid, payload):
        pdir = self.state / "omp"
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / f"{sid}.json").write_text(json.dumps(payload))

    def write_omp_session(self, sid, title, cwd):
        sdir = self.omp_agent_dir / "sessions" / "--tmp-proj--"
        sdir.mkdir(parents=True, exist_ok=True)
        path = sdir / f"2026-12-12T01-00-00-000Z_{sid}.jsonl"
        line1 = json.dumps({"type": "title", "v": 1, "title": title, "source": "auto"})
        line2 = json.dumps({"type": "session", "version": 3, "id": sid, "cwd": cwd, "title": title})
        path.write_text(line1 + "\n" + line2 + "\n")
        return path

    def test_u9_identify_accepts_hov_session_id(self):
        me = json.loads(self.hov(
            "whoami", "--json",
            env_extra={"HOV_SESSION_ID": SID_A, "HOV_AGENTS_CMD": ""},
        ).stdout)
        self.assertEqual(me["session_id"], SID_A)
        self.assertEqual(me["name"], SID_A[:8])

    @unittest.skipUnless(NODE, "node required")
    def test_u9_hov_mail_defaults_to_per_session_name_and_sets_session_name(self):
        self.hov("send", "--as", "alpha", "--to", "omp-1111aaaa", "hello one")
        self.hov("send", "--as", "alpha", "--to", "omp-2222bbbb", "hello two")
        d = Path(tempfile.mkdtemp(prefix="hov-u9-", dir=self.tmp.name))
        (d / "hov-mail.mjs").write_text(HOV_MAIL_EXT.read_text())
        driver = """
import { spawnSync } from "node:child_process";
import ext from "./hov-mail.mjs";
const handlers = new Map();
const names = [];
let curName = "";
const pi = {
  on(ev, fn) { handlers.set(ev, fn); },
  getSessionName() { return curName; },
  setSessionName(n) { curName = n; names.push(n); },
  sendMessage() {},
  async exec(cmd, args, opts) {
    const r = spawnSync(cmd, args, { encoding: "utf8", timeout: opts && opts.timeout, env: process.env });
    return { stdout: r.stdout, stderr: r.stderr, code: r.status, killed: r.signal != null };
  },
};
ext(pi);
const ctx1 = { sessionManager: { getSessionId: () => "1111aaaa-0000-0000-0000-000000000000" } };
const ctx2 = { sessionManager: { getSessionId: () => "2222bbbb-0000-0000-0000-000000000000" } };
handlers.get("session_start")({}, ctx1);
const m1 = await handlers.get("before_agent_start")({}, ctx1);
curName = "";
handlers.get("session_switch")({}, ctx2);
const m2 = await handlers.get("before_agent_start")({}, ctx2);
process.stdout.write(JSON.stringify({ names, m1, m2 }));
"""
        (d / "driver.mjs").write_text(driver)
        env = dict(self.env)
        env["HOV_BIN"] = str(HOV)
        env.pop("HOV_AS", None)
        res = subprocess.run([NODE, str(d / "driver.mjs")], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        got = json.loads(res.stdout)
        self.assertEqual(got["names"], ["omp-1111aaaa", "omp-2222bbbb"])
        self.assertIn('to="omp-1111aaaa"', got["m1"]["message"]["content"])
        self.assertIn('to="omp-2222bbbb"', got["m2"]["message"]["content"])

    def test_u10_hov_agents_merges_omp_and_preserves_claude_rows_under_failures(self):
        tmp = Path(self.tmp.name)
        claude_rows = [{"sessionId": SID_A, "name": "alpha", "cwd": str(self.work), "state": "working", "status": "busy", "pid": os.getpid()}]
        claude_file = tmp / "claude.json"
        claude_file.write_text(json.dumps(claude_rows))
        fake_claude_agents = tmp / "fake_claude_agents.py"
        fake_claude_agents.write_text(f"import sys; sys.stdout.write(open({str(claude_file)!r}).read())\n")
        base_env = {
            **self.env,
            "HOV_CLAUDE_AGENTS_CMD": f"{sys.executable} -I {fake_claude_agents}",
            "HOV_OMP_LEASE_CMD": "",
        }

        # 1. No presence folder -> Claude output unchanged.
        r0 = subprocess.run([sys.executable, "-I", str(HOV_AGENTS)], capture_output=True, text=True, env=base_env)
        self.assertEqual(r0.returncode, 0, r0.stderr)
        self.assertEqual(json.loads(r0.stdout), claude_rows)

        # 2. Live omp row (live PID), stale dead-PID row, and corrupt JSON file -> only Claude + live omp returned.
        self.write_presence(OMP_LIVE_SID, {
            "sessionId": OMP_LIVE_SID, "name": "omp-worker", "state": "working",
            "status": "busy", "pid": os.getpid(), "cwd": str(self.work), "harness": "omp",
        })
        self.write_presence(OMP_DEAD_SID, {
            "sessionId": OMP_DEAD_SID, "name": "omp-dead", "state": "working",
            "status": "busy", "pid": 999999999, "cwd": str(self.work), "harness": "omp",
        })
        (self.state / "omp" / "corrupt.json").write_text("{not valid json")

        r1 = subprocess.run([sys.executable, "-I", str(HOV_AGENTS)], capture_output=True, text=True, env=base_env)
        self.assertEqual(r1.returncode, 0, r1.stderr)
        merged = json.loads(r1.stdout)
        self.assertEqual([r["sessionId"] for r in merged], [SID_A, OMP_LIVE_SID])
        self.assertEqual(merged[1]["harness"], "omp")

        # 3. Hanging lease probe times out safely without dropping Claude rows.
        hang_script = tmp / "hang_lease.py"
        hang_script.write_text("import time; time.sleep(10)\n")
        hang_env = {
            **base_env,
            "HOV_OMP_LEASE_CMD": f"{sys.executable} -I {hang_script}",
            "HOV_OMP_LEASE_TIMEOUT_S": "0.2",
        }
        r2 = subprocess.run([sys.executable, "-I", str(HOV_AGENTS)], capture_output=True, text=True, env=hang_env, timeout=5)
        self.assertEqual(r2.returncode, 0, r2.stderr)
        ids = [r["sessionId"] for r in json.loads(r2.stdout)]
        self.assertIn(SID_A, ids)
        self.assertIn(OMP_LIVE_SID, ids)

        # 4. `--all` includes finished omp session from session file header.
        self.write_omp_session(OMP_DONE_SID, "omp-finished-task", str(self.work))
        r3 = subprocess.run([sys.executable, "-I", str(HOV_AGENTS), "--all"], capture_output=True, text=True, env=base_env)
        self.assertEqual(r3.returncode, 0, r3.stderr)
        by_id = {r["sessionId"]: r for r in json.loads(r3.stdout)}
        self.assertIn(OMP_DONE_SID, by_id)
        self.assertEqual(by_id[OMP_DONE_SID]["state"], "done")
        self.assertEqual(by_id[OMP_DONE_SID]["harness"], "omp")
        self.assertNotIn("pid", by_id[OMP_DONE_SID])

    def test_u10_hov_ls_and_send_restart_for_omp(self):
        tmp = Path(self.tmp.name)
        claude_file = tmp / "claude.json"
        claude_file.write_text(json.dumps([
            {"sessionId": SID_A, "name": "alpha", "cwd": str(self.work), "state": "working", "status": "busy", "pid": os.getpid()},
        ]))
        self.write_presence(OMP_LIVE_SID, {
            "sessionId": OMP_LIVE_SID, "name": "omp-live", "state": "working",
            "status": "busy", "pid": os.getpid(), "cwd": str(self.work), "harness": "omp",
        })
        self.write_omp_session(OMP_DONE_SID, "omp-done", str(self.work))

        fake_claude_agents = tmp / "fake_claude_agents_ls.py"
        fake_claude_agents.write_text(f"import sys; sys.stdout.write(open({str(claude_file)!r}).read())\n")
        agents_cmd = f"{sys.executable} -I {HOV_AGENTS}"
        extra = {
            "HOV_AGENTS_CMD": agents_cmd,
            "HOV_AGENTS_ALL_CMD": f"{agents_cmd} --all",
            "HOV_CLAUDE_AGENTS_CMD": f"{sys.executable} -I {fake_claude_agents}",
            "HOV_OMP_LEASE_CMD": "",
        }
        ls_out = json.loads(self.hov("ls", "--all", "--json", env_extra=extra).stdout)
        by_sid = {r["session_id"]: r for r in ls_out if r.get("session_id")}
        self.assertEqual(by_sid[OMP_LIVE_SID]["harness"], "omp")
        self.assertEqual(by_sid[OMP_LIVE_SID]["send_to"], "omp-live")
        self.assertEqual(by_sid[OMP_DONE_SID]["harness"], "omp")
        self.assertEqual(by_sid[OMP_DONE_SID]["kind"], "finished")

        # Sending to the finished omp session invokes `hov-omp --session-id <sid> -p ...` in its cwd.
        send_res = json.loads(self.hov(
            "send", "--as", "alpha", "--to", "omp-done", "--json", "please continue",
            env_extra={**extra, "FAKE_OMP_MODE": "ok"},
        ).stdout)
        self.assertTrue(self.omp_log.exists(), f"expected omp restart call; send_res={send_res}")
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["cwd"], str(self.work))
        self.assertEqual(calls[0]["argv"][:5], ["--as", "omp-done", "--session-id", OMP_DONE_SID, "-p"])

    @unittest.skipUnless(NODE, "node required")
    def test_u9_generated_hov_as_follows_session_switch_and_title(self):
        self.hov("send", "--as", "alpha", "--to", "renamed-box", "hello renamed")
        d = Path(tempfile.mkdtemp(prefix="hov-u9-gen-", dir=self.tmp.name))
        (d / "hov-mail.mjs").write_text(HOV_MAIL_EXT.read_text())
        driver = """
import { spawnSync } from "node:child_process";
import ext from "./hov-mail.mjs";
const handlers = new Map();
let curName = "renamed-box";
const pi = {
  on(ev, fn) { handlers.set(ev, fn); },
  getSessionName() { return curName; },
  setSessionName(n) { curName = n; },
  sendMessage() {},
  async exec(cmd, args, opts) {
    const r = spawnSync(cmd, args, { encoding: "utf8", timeout: opts && opts.timeout, env: process.env });
    return { stdout: r.stdout, stderr: r.stderr, code: r.status, killed: r.signal != null };
  },
};
ext(pi);
const ctx = { sessionManager: { getSessionId: () => "9999eeee-0000-0000-0000-000000000000" } };
handlers.get("session_switch")({}, ctx);
const msg = await handlers.get("before_agent_start")({}, ctx);
process.stdout.write(JSON.stringify({ msg }));
"""
        (d / "driver.mjs").write_text(driver)
        env = dict(self.env)
        env["HOV_BIN"] = str(HOV)
        env["HOV_AS"] = "omp-deadbeef"
        env["HOV_AS_GENERATED"] = "1"
        res = subprocess.run([NODE, str(d / "driver.mjs")], capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(res.returncode, 0, res.stderr)
        got = json.loads(res.stdout)
        self.assertIn('to="renamed-box"', got["msg"]["message"]["content"])

    def test_u12_launch_omp_reports_result_and_passes_model(self):
        res = self.hov(
            "launch", "--harness", "omp", "--model", "google-ai-ultra/gemini-4-neon",
            "--as", "pool-worker", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--json", "do work",
            env_extra={"FAKE_OMP_MODE": "ok"},
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "result: ok")
        self.assertEqual(data["harness"], "omp")
        self.assertEqual(data["requested_model"], "google-ai-ultra/gemini-4-neon")
        self.assertEqual(data["actual_provider"], "google-ai-ultra")
        self.assertEqual(data["actual_model"], "gemini-4-neon")
        self.assertEqual(data["model"], "google-ai-ultra/gemini-4-neon")
        self.assertEqual(data["observed_models"], ["google-ai-ultra/gemini-4-neon"])
        self.assertFalse(data["fallback_used"])
        self.assertEqual(data["model_evidence_source"], "omp_session_jsonl")
        self.assertFalse(data["restarted"])
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(calls[0]["HOV_JOB"], "1")
        self.assertIn("--model", calls[0]["argv"])
        self.assertIn("google-ai-ultra/gemini-4-neon", calls[0]["argv"])

    def test_u12_launch_omp_reports_actual_provider_and_model_on_fallback(self):
        res = self.hov(
            "launch", "--harness", "omp", "--model", "google-ai-ultra/gemini-4-neon",
            "--as", "pool-worker", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--json", "do work",
            env_extra={"FAKE_OMP_MODE": "ok", "FAKE_OMP_SESSION_MODE": "fallback"},
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "result: ok")
        self.assertEqual(data["requested_model"], "google-ai-ultra/gemini-4-neon")
        self.assertEqual(data["actual_provider"], "hov-router")
        self.assertEqual(data["actual_model"], "claude-bccf-route-codex")
        self.assertEqual(data["model"], "hov-router/claude-bccf-route-codex")
        self.assertEqual(data["observed_models"], ["hov-router/claude-bccf-route-codex"])
        self.assertTrue(data["fallback_used"])
        self.assertEqual(data["model_evidence_source"], "omp_session_jsonl")

    def test_u12_launch_omp_never_echoes_requested_model_without_session_evidence(self):
        for mode in ("none", "corrupt"):
            sid = f"5555eeee-1111-2222-3333-44444444444{0 if mode == 'none' else 1}"
            res = self.hov(
                "launch", "--harness", "omp", "--model", "google-ai-ultra/gemini-4-neon",
                "--as", "pool-worker", "--cwd", str(self.work), "--session-id", sid,
                "--json", "do work",
                env_extra={"FAKE_OMP_MODE": "ok", "FAKE_OMP_SESSION_MODE": mode},
            )
            data = json.loads(res.stdout)
            self.assertEqual(data["outcome"], "result: ok")
            self.assertEqual(data["requested_model"], "google-ai-ultra/gemini-4-neon")
            self.assertIsNone(data["actual_provider"])
            self.assertIsNone(data["actual_model"])
            self.assertIsNone(data["model"])
            self.assertEqual(data["observed_models"], [])
            self.assertIsNone(data["fallback_used"])
            self.assertEqual(data["model_evidence_source"], "none")

    def test_launch_omp_reused_session_reports_only_new_evidence(self):
        def launch(model, mode):
            return json.loads(self.hov(
                "launch", "--harness", "omp", "--model", model, "--session-id", OMP_JOB_SID,
                "--cwd", str(self.work), "--json", "do work",
                env_extra={"FAKE_OMP_SESSION_MODE": mode},
            ).stdout)

        self.assertEqual(launch("test/previous", "auto")["model"], "test/previous")
        with self.subTest(transcript="unchanged"):
            data = launch("test/new", "none")
            self.assertEqual(data["requested_model"], "test/new")
            self.assertIsNone(data["model"])
            self.assertIsNone(data["actual_provider"])
            self.assertIsNone(data["actual_model"])
            self.assertEqual(data["observed_models"], [])
            self.assertIsNone(data["fallback_used"])
            self.assertEqual(data["model_evidence_source"], "none")
        for mode in ("rewrite", "in-place"):
            with self.subTest(transcript=mode):
                data = launch("test/new", mode)
                self.assertIsNone(data["model"])
                self.assertIsNone(data["fallback_used"])
        with self.subTest(transcript="appended"):
            data = launch("test/new", "append")
            self.assertEqual(data["model"], "test/new")
            self.assertEqual(data["observed_models"], ["test/new"])
            self.assertIs(data["fallback_used"], False)

    def test_launch_omp_skips_unreadable_sibling_project(self):
        sibling = self.omp_agent_dir / "sessions" / "other-project"
        sibling.mkdir(parents=True, mode=0o000)
        try:
            if os.access(sibling, os.R_OK):
                self.skipTest("process can read mode-000 directories")
            data = json.loads(self.hov(
                "launch", "--harness", "omp", "--model", "test/current", "--session-id", OMP_JOB_SID,
                "--cwd", str(self.work), "--json", "do work",
            ).stdout)
            self.assertEqual(data["model"], "test/current")
        finally:
            sibling.chmod(0o700)

    def test_u12_launch_omp_restarts_once_on_block_verdict_and_reports_second_outcome(self):
        res = self.hov(
            "launch", "--harness", "omp", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--json", "ship it",
            env_extra={"FAKE_OMP_MODE": "block-then-ok", "FAKE_OMP_SESSION_MODE": "retry"},
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "result: clean after lint fix")
        self.assertEqual(data["observed_models"], ["test/first", "test/second"])
        self.assertEqual(data["model"], "test/second")
        self.assertTrue(data["restarted"])
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 2)
        self.assertIn("lint failed", calls[1]["argv"][-1])

    def test_u12_launch_omp_reports_second_block_as_failed_without_looping(self):
        res = self.hov(
            "launch", "--harness", "omp", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--json", "ship it",
            env_extra={"FAKE_OMP_MODE": "double-block"},
            check=False,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "failed: still failing #2")
        self.assertTrue(data["restarted"])
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 2)

    def test_u12_launch_omp_missing_result_line_retries_once_then_fails(self):
        res = self.hov(
            "launch", "--harness", "omp", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--json", "do work",
            env_extra={"FAKE_OMP_MODE": "missing"},
            check=False,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "failed: missing result line")
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 2)

    def test_u12_launch_omp_timeout_kills_job_and_reports_timed_out(self):
        res = self.hov(
            "launch", "--harness", "omp", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--timeout", "0.5", "--json", "hang forever",
            env_extra={"FAKE_OMP_MODE": "hang"},
            check=False,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "failed: timed out")

    def test_u12_launch_omp_waits_through_null_worker_pid_handoff_to_block(self):
        res = self.hov(
            "launch", "--harness", "omp", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--timeout", "10", "--json", "ship it",
            env_extra={"FAKE_OMP_MODE": "null-handoff-then-ok"},
        )
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "result: clean after delayed block")
        self.assertTrue(data["restarted"])
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 2)
        self.assertIn("delayed detached lint failure", calls[1]["argv"][-1])

    def test_u12_launch_omp_missing_result_retry_checks_stop_verdict(self):
        res = self.hov(
            "launch", "--harness", "omp", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--json", "do work",
            env_extra={"FAKE_OMP_MODE": "missing-then-block"},
            check=False,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "failed: stop failed on retry")
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 2)

    def test_u12_launch_omp_block_then_missing_never_launches_third_time(self):
        res = self.hov(
            "launch", "--harness", "omp", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
            "--json", "ship it",
            env_extra={"FAKE_OMP_MODE": "block-then-missing"},
            check=False,
        )
        self.assertEqual(res.returncode, 1)
        data = json.loads(res.stdout)
        self.assertEqual(data["outcome"], "failed: missing result line")
        self.assertTrue(data["restarted"])
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 2)

    @unittest.skipUnless(NODE, "node required")
    def test_u12_idle_omp_wake_budget_refuses_13th_wake_and_leaves_mail_pending(self):
        """U12: idle OMP polls charge the shared wake budget, refuse the 13th wake in an hour,
        leave the 13th message undelivered/pending, and still deliver it during an active turn."""
        tmp = Path(self.tmp.name)
        (tmp / "hov-mail-wake.mjs").write_text(HOV_MAIL_EXT.read_text())
        driver = tmp / "wake-driver.mjs"
        driver.write_text("""
import { spawnSync } from "node:child_process";
import ext from "./hov-mail-wake.mjs";
const handlers = new Map(), timers = [];
let idle = true;
const sent = [];
const pi = {
  on(e, fn) { handlers.set(e, fn); },
  sendMessage(message, options) { sent.push({ message, options }); },
  getSessionName() { return "wake-box"; },
  setSessionName() {},
  async exec(cmd, args, opts) {
    const r = spawnSync(cmd, args, { encoding: "utf8", timeout: opts && opts.timeout, env: process.env });
    return { stdout: r.stdout, stderr: r.stderr, code: r.status, killed: r.signal != null };
  },
};
ext(pi);
const ctx = {
  sessionManager: { getSessionId: () => "omp-wake-sid-1" },
  isIdle: () => idle,
  setInterval: (fn) => { timers.push(fn); return timers.length; },
  clearTimer: () => {},
};
handlers.get("session_start")({}, ctx);
for (let i = 1; i <= 13; i++) {
  const s = spawnSync(process.env.HOV_BIN, ["send", "--as", "coach", "--to", "wake-box", `ping ${i}`], { encoding: "utf8", env: process.env });
  if (s.status !== 0) throw new Error(s.stderr);
  await timers[0]();
}
const idleSentCount = sent.length;
// Busy turn must still receive the pending 13th message even though idle wake budget is spent.
idle = false;
const busyTurn = await handlers.get("before_agent_start")({}, ctx);
// Busy poll must also deliver new mail without charging the wake budget.
const s14 = spawnSync(process.env.HOV_BIN, ["send", "--as", "coach", "--to", "wake-box", "ping 14 busy"], { encoding: "utf8", env: process.env });
if (s14.status !== 0) throw new Error(s14.stderr);
await timers[0]();
process.stdout.write(JSON.stringify({ idleSentCount, totalSent: sent.length, busyTurn }));
""")
        env = dict(self.env)
        env["HOV_BIN"] = str(HOV)
        env["HOV_AS"] = "wake-box"
        env["HOV_WAKE_COOLDOWN_S"] = "0"
        res = subprocess.run([NODE, str(driver)], capture_output=True, text=True, env=env, timeout=60, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        got = json.loads(res.stdout)
        self.assertEqual(got["idleSentCount"], 12, "wake budget must allow 12 wakes/hour and refuse the 13th")
        self.assertIsNotNone(got["busyTurn"], "13th message must remain pending and deliver on next active turn")
        self.assertIn('to="wake-box"', got["busyTurn"]["message"]["content"])
        self.assertEqual(got["totalSent"], 13, "busy-turn poll must still deliver 14th message despite spent wake budget")

    def test_u12_launch_omp_rpc_keeps_stdin_open_and_wakes_on_mail(self):
        """U12: `--mode rpc` sends the prompt over JSONL stdin, stays idle after turn 1,
        wakes when mail arrives, and closes stdin cleanly once the woken turn emits `result:`."""
        import threading, time
        env = dict(self.env)
        env["FAKE_OMP_MODE"] = "rpc-wait-mail"
        env["HOV_BIN"] = str(HOV)
        env["HOV_WAKE_COOLDOWN_S"] = "0"
        proc = subprocess.Popen(
            [sys.executable, "-I", str(HOV), "launch", "--harness", "omp", "--mode", "rpc",
             "--as", "rpc-box", "--cwd", str(self.work), "--session-id", OMP_JOB_SID,
             "--timeout", "10", "--json", "wait for mail then report"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        def send_later():
            time.sleep(0.35)
            self.hov("send", "--as", "coach", "--to", "rpc-box", "wake up rpc job")
        t = threading.Thread(target=send_later, daemon=True)
        t.start()
        out, err = proc.communicate(timeout=15)
        t.join(timeout=5)
        self.assertEqual(proc.returncode, 0, err)
        data = json.loads(out)
        self.assertEqual(data["outcome"], "result: woke on mail")
        self.assertFalse(data["restarted"])
        calls = [json.loads(line) for line in self.omp_log.read_text().splitlines()]
        self.assertEqual(len(calls), 1)
        self.assertIn("--mode", calls[0]["argv"])
        self.assertIn("rpc", calls[0]["argv"])
        self.assertNotIn("wait for mail then report", calls[0]["argv"], "RPC prompt must travel via stdin JSONL, not argv")


    def test_u17_launch_respects_hov_default_harness_and_rejects_unknown(self):
        """U17: HOV_DEFAULT_HARNESS=omp selects omp without --harness; unset selects claude; unknown errors."""
        res_omp = self.hov(
            "launch", "--cwd", str(self.work), "--session-id", OMP_JOB_SID, "--json", "do work",
            env_extra={"HOV_DEFAULT_HARNESS": "omp", "FAKE_OMP_MODE": "ok"},
        )
        data_omp = json.loads(res_omp.stdout)
        self.assertEqual(data_omp["harness"], "omp")
        self.assertEqual(data_omp["outcome"], "result: ok")

        fake_claude = Path(self.tmp.name) / "fake_claude.py"
        fake_claude.write_text("#!/usr/bin/env python3\nprint('result: claude-default')\n")
        fake_claude.chmod(0o755)
        res_claude = self.hov(
            "launch", "--cwd", str(self.work), "--session-id", OMP_JOB_SID, "--json", "do work",
            env_extra={"HOV_DEFAULT_HARNESS": "", "HOV_CLAUDE_CMD": str(fake_claude)},
        )
        data_claude = json.loads(res_claude.stdout)
        self.assertEqual(data_claude["harness"], "claude")
        self.assertEqual(data_claude["outcome"], "result: claude-default")

        res_bad = self.hov(
            "launch", "--cwd", str(self.work), "--json", "do work",
            env_extra={"HOV_DEFAULT_HARNESS": "bogus"},
            check=False,
        )
        self.assertEqual(res_bad.returncode, 2)
        self.assertIn("claude", res_bad.stderr)
        self.assertIn("omp", res_bad.stderr)

    def test_u17_launch_reads_overlay_env_file_and_explicit_flag_wins(self):
        """U17: HOV_DEFAULT_HARNESS absent from env is read from HOV_STACK_OVERLAY/env; --harness overrides it."""
        overlay = Path(self.tmp.name) / "overlay"
        overlay.mkdir()
        (overlay / "env").write_text("# comment\nexport HOV_DEFAULT_HARNESS='omp'\n", encoding="utf-8")

        # Ensure HOV_DEFAULT_HARNESS is absent from the child process env.
        clean_env = dict(self.env)
        clean_env.pop("HOV_DEFAULT_HARNESS", None)
        clean_env["HOV_STACK_OVERLAY"] = str(overlay)
        clean_env["FAKE_OMP_MODE"] = "ok"
        res_overlay = subprocess.run(
            [sys.executable, "-I", str(HOV), "launch", "--cwd", str(self.work), "--session-id", OMP_JOB_SID, "--json", "do work"],
            capture_output=True, text=True, env=clean_env, timeout=30, check=False,
        )
        self.assertEqual(res_overlay.returncode, 0, res_overlay.stderr)
        self.assertEqual(json.loads(res_overlay.stdout)["harness"], "omp")

        # Explicit --harness claude overrides HOV_DEFAULT_HARNESS=omp in overlay/env.
        fake_claude = Path(self.tmp.name) / "fake_claude_override.py"
        fake_claude.write_text("#!/usr/bin/env python3\nprint('result: explicit-claude')\n")
        fake_claude.chmod(0o755)
        clean_env["HOV_CLAUDE_CMD"] = str(fake_claude)
        res_explicit = subprocess.run(
            [sys.executable, "-I", str(HOV), "launch", "--harness", "claude", "--cwd", str(self.work), "--session-id", OMP_JOB_SID, "--json", "do work"],
            capture_output=True, text=True, env=clean_env, timeout=30, check=False,
        )
        self.assertEqual(res_explicit.returncode, 0, res_explicit.stderr)
        data_exp = json.loads(res_explicit.stdout)
        self.assertEqual(data_exp["harness"], "claude")
        self.assertEqual(data_exp["outcome"], "result: explicit-claude")

if __name__ == "__main__":
    unittest.main()
