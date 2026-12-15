#!/usr/bin/env python3
"""Fixture-only tests for bin/deep-think (verified Gemini 4 Ultra CDP DOM packets)."""

from __future__ import annotations

import fcntl
import hashlib
import http.server
import json
import os
import subprocess
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/deep-think"

FAKE_CDP_DRIVER = textwrap.dedent(
    """\
    import fs from "node:fs";
    import process from "node:process";

    const args = process.argv.slice(2);
    const get = (flag) => {
      const idx = args.indexOf(flag);
      return idx >= 0 ? args[idx + 1] : null;
    };
    const promptFile = get("--prompt-file");
    const resultFile = get("--result-file");
    const model = get("--model");
    const thinking = get("--thinking");
    const promptText = fs.readFileSync(promptFile, "utf8");

    fs.writeFileSync(
      process.env.FAKE_DRIVER_CALL_LOG,
      JSON.stringify({ argv: args, prompt_len: promptText.length, prompt_text: promptText }),
      "utf8",
    );

    const mode = process.env.FAKE_DRIVER_MODE || "ok";
    const modelIds = {
      carbon: "gemini-4-carbon",
      neon: "gemini-4-neon",
      hydrogen: "gemini-4-hydrogen",
    };

    if (mode === "ok") {
      console.log("[gemini-cdp] verified mode DOM");
      fs.writeFileSync(
        resultFile,
        JSON.stringify({
          status: "succeeded",
          category: null,
          reason: null,
          account_index: 1,
          account_tier: "Ultra",
          gemini_url: "https://gemini.google.com/u/1/app",
          temporary_chat: args.includes("--temporary"),
          verified_mode_dom: true,
          actual_model: modelIds[model],
          actual_thinking_level: thinking,
          verified_model_label: "Code & complex work 4 Carbon",
          verified_thinking_label: "High Extra thorough",
          verified_picker_label: "Open mode picker, currently Carbon",
          answer_markdown: "## Counter-Analysis\\n\\nVerified finding citing the staged source.\\n",
          citations: [{ title: "ADR Ref", url: "https://example.com/adr" }],
        }),
        "utf8",
      );
      process.exit(0);
    }

    if (mode === "silent_model_downgrade") {
      fs.writeFileSync(
        resultFile,
        JSON.stringify({
          status: "succeeded",
          account_index: 1,
          account_tier: "Ultra",
          verified_mode_dom: true,
          actual_model: "gemini-4-hydrogen",
          actual_thinking_level: thinking,
          answer_markdown: "downgraded answer\\n",
        }),
        "utf8",
      );
      process.exit(0);
    }

    if (mode === "silent_thinking_downgrade") {
      fs.writeFileSync(
        resultFile,
        JSON.stringify({
          status: "succeeded",
          account_index: 1,
          account_tier: "Ultra",
          verified_mode_dom: true,
          actual_model: modelIds[model],
          actual_thinking_level: "low",
          answer_markdown: "shallow answer\\n",
        }),
        "utf8",
      );
      process.exit(0);
    }

    if (mode === "non_ultra_tier") {
      fs.writeFileSync(
        resultFile,
        JSON.stringify({
          status: "succeeded",
          account_index: 0,
          account_tier: "Standard",
          verified_mode_dom: true,
          actual_model: modelIds[model],
          actual_thinking_level: thinking,
          answer_markdown: "standard tier answer\\n",
        }),
        "utf8",
      );
      process.exit(0);
    }

    if (mode === "signin_blocked") {
      fs.writeFileSync(
        resultFile,
        JSON.stringify({
          status: "blocked",
          category: "sign_in_required",
          reason: "No signed-in Google AI Ultra session found on gemini.google.com",
          verified_mode_dom: false,
        }),
        "utf8",
      );
      process.exit(4);
    }

    if (mode === "unverified_dom") {
      fs.writeFileSync(
        resultFile,
        JSON.stringify({
          status: "succeeded",
          account_index: 1,
          account_tier: "Ultra",
          verified_mode_dom: false,
          actual_model: modelIds[model],
          actual_thinking_level: thinking,
          answer_markdown: "unverified\\n",
        }),
        "utf8",
      );
      process.exit(0);
    }

    console.error("unexpected mode");
    process.exit(6);
    """
)


class DeepThinkCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="deep-think-test-")
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.state_dir = self.d / "state"
        self.fake_driver = self.d / "fake_cdp_driver.mjs"
        self.fake_driver.write_text(FAKE_CDP_DRIVER, encoding="utf-8")
        self.driver_call_log = self.d / "driver-call.json"

        class FakeCDP(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path == "/json/version":
                    body = json.dumps(
                        {
                            "Browser": "Chrome/159.0-fake",
                            "Protocol-Version": "1.3",
                            "webSocketDebuggerUrl": "ws://127.0.0.1:0/devtools/browser/fake",
                        }
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCDP)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)

    def run_cli(
        self, *args: str, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "DEEP_THINK_STATE_DIR": str(self.state_dir),
            "DEEP_THINK_CDP_DRIVER": str(self.fake_driver),
            "FAKE_DRIVER_CALL_LOG": str(self.driver_call_log),
            "DEEP_THINK_CHROME": f"127.0.0.1:{self.port}",
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [str(CLI), *args], capture_output=True, text=True, env=env, check=False
        )

    def test_check_reports_ready_with_node_and_live_fake_cdp(self):
        r = self.run_cli("check", "--json")
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        doc = json.loads(r.stdout)
        self.assertTrue(doc["ready"])
        self.assertTrue(doc["cdp_driver_present"])
        self.assertEqual(doc["browser"], "Chrome/159.0-fake")

    def test_run_succeeds_inlines_sources_and_writes_provenance_packet(self):
        src = self.d / "design.md"
        src_text = "Invariant: never silently downgrade Gemini 4 Carbon High Thinking.\n"
        src.write_text(src_text, encoding="utf-8")
        out_dir = self.d / "packet-out"

        r = self.run_cli(
            "run",
            "--run-id", "dt-test-1",
            "--title", "Architecture Audit",
            "--project", "hov-stack",
            "--source", str(src),
            "--prompt", "Audit the streaming design for hidden failure modes.",
            "--out-dir", str(out_dir),
            "--json",
        )
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        rec = json.loads(r.stdout)
        self.assertEqual(rec["state"], "succeeded")
        self.assertEqual(rec["transport"], "native_cdp")
        self.assertTrue(rec["verified_mode_dom"])
        self.assertEqual(rec["actual_model"], "gemini-4-carbon")
        self.assertEqual(rec["actual_thinking_level"], "high")
        self.assertEqual(rec["actual_mode"], "gemini_4_web_dom")
        self.assertEqual(rec["account_index"], 1)
        self.assertEqual(rec["account_tier"], "Ultra")
        self.assertTrue(rec["temporary_chat"])
        self.assertEqual(rec["billing_surface"], "google_ai_ultra_web")
        self.assertEqual(rec["release_status"], "private_capture")
        self.assertEqual(len(rec["sources"]), 1)
        self.assertEqual(rec["sources"][0]["sha256"], hashlib.sha256(src_text.encode()).hexdigest())

        packet = Path(rec["packet_path"]).read_text(encoding="utf-8")
        self.assertIn("# Architecture Audit", packet)
        self.assertIn("`private_capture`", packet)
        self.assertIn("`gemini-4-carbon`", packet)
        self.assertIn(rec["sources"][0]["sha256"][:16], packet)
        self.assertIn("Verified finding citing the staged source.", packet)
        self.assertIn("[ADR Ref](https://example.com/adr)", packet)

        call = json.loads(self.driver_call_log.read_text(encoding="utf-8"))
        self.assertIn("--temporary", call["argv"])
        self.assertIn("--require-ultra", call["argv"])
        self.assertIn("never silently downgrade Gemini 4 Carbon High Thinking", call["prompt_text"])

        # Reusing the same output dir refuses overwrite cleanly.
        r_dup = self.run_cli(
            "run", "--run-id", "dt-test-1", "--prompt", "again", "--out-dir", str(out_dir)
        )
        self.assertEqual(r_dup.returncode, 2)

    def test_silent_model_and_thinking_downgrades_and_unverified_dom_fail_closed(self):
        for name, mode, needle in (
            ("model-down", "silent_model_downgrade", "model mismatch"),
            ("think-down", "silent_thinking_downgrade", "thinking level mismatch"),
            ("unv-dom", "unverified_dom", "DOM verification flag"),
        ):
            out = self.d / name
            r = self.run_cli(
                "run", "--run-id", f"dt-{name}", "--prompt", "test", "--out-dir", str(out), "--json",
                extra_env={"FAKE_DRIVER_MODE": mode},
            )
            self.assertEqual(r.returncode, 6, (mode, r.stdout, r.stderr))
            rec = json.loads(r.stdout)
            self.assertEqual(rec["state"], "failed")
            self.assertFalse(rec["verified_mode_dom"])
            self.assertIn(needle, rec["reason"])
            self.assertFalse((out / "packet.md").exists())

    def test_signin_and_non_ultra_tier_are_classified_blocked(self):
        out1 = self.d / "blocked-signin"
        r1 = self.run_cli(
            "run", "--run-id", "dt-block-1", "--prompt", "test", "--out-dir", str(out1), "--json",
            extra_env={"FAKE_DRIVER_MODE": "signin_blocked"},
        )
        self.assertEqual(r1.returncode, 4, (r1.stdout, r1.stderr))
        rec1 = json.loads(r1.stdout)
        self.assertEqual(rec1["state"], "blocked")
        self.assertEqual(rec1["actual_mode"], "blocked")
        self.assertIn("sign_in_required", rec1["reason"])

        out2 = self.d / "blocked-tier"
        r2 = self.run_cli(
            "run", "--run-id", "dt-block-2", "--prompt", "test", "--out-dir", str(out2), "--json",
            extra_env={"FAKE_DRIVER_MODE": "non_ultra_tier"},
        )
        self.assertEqual(r2.returncode, 4, (r2.stdout, r2.stderr))
        rec2 = json.loads(r2.stdout)
        self.assertEqual(rec2["state"], "blocked")
        self.assertIn("ultra_tier_required", rec2["reason"])

    def test_endpoint_lock_refuses_concurrent_collision_and_non_loopback_host(self):
        r_bad = self.run_cli("check", "--remote-chrome", "10.0.0.5:9223", "--skip-probe")
        self.assertEqual(r_bad.returncode, 2)

        locks = self.state_dir / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        lock_file = locks / f"127.0.0.1_{self.port}.lock"
        with open(lock_file, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            r_busy = self.run_cli(
                "run",
                "--run-id", "dt-busy",
                "--prompt", "test",
                "--out-dir", str(self.d / "busy-out"),
                "--lock-wait", "0.2",
            )
            self.assertEqual(r_busy.returncode, 5, (r_busy.stdout, r_busy.stderr))

    def test_real_driver_syntax_check(self):
        driver = ROOT / "bin/deep_think_cdp.mjs"
        self.assertTrue(driver.is_file())
        r = subprocess.run(["node", "--check", str(driver)], capture_output=True, text=True, check=False)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
