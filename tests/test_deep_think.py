#!/usr/bin/env python3
"""Fixture-only tests for bin/deep-think (verified Gemini Deep Think DOM packets)."""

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

FAKE_ORACLE = textwrap.dedent(
    '''\
    #!/usr/bin/env python3
    import json, os, sys
    from pathlib import Path

    argv = sys.argv[1:]
    if argv == ["--version"]:
        print("0.23.1-fake")
        sys.exit(0)

    log_file = Path(os.environ["FAKE_ORACLE_LOG"])
    log_file.write_text(json.dumps({"argv": argv, "allow_cookie_err": os.environ.get("ORACLE_BROWSER_ALLOW_COOKIE_ERRORS")}), encoding="utf-8")

    # Never allow --file or image flags (would downgrade Deep Think DOM to HTTP).
    for forbidden in ("--file", "-f", "--generate-image", "--edit-image"):
        assert forbidden not in argv, f"forbidden attachment flag passed: {forbidden}"

    out_path = Path(argv[argv.index("--write-output") + 1])
    mode = os.environ.get("FAKE_ORACLE_MODE", "dom_ok")

    if mode == "dom_ok":
        print("[gemini-web] Starting Gemini web executor (TypeScript)")
        print("[gemini-web] Using browser DOM automation for Deep Think.")
        print("[gemini-web] Navigating to gemini.google.com...")
        ans = "## Counter-Analysis\\n\\nVerified finding citing the staged source.\\n"
        out_path.write_text(ans, encoding="utf-8")
        print(f"[gemini-web] Deep Think response received ({len(ans)} chars).")
        sys.exit(0)
    elif mode == "http_downgrade":
        print("[gemini-web] Deep Think DOM path skipped (attachments requested); using HTTP/header fallback path.")
        out_path.write_text("downgraded response\\n", encoding="utf-8")
        sys.exit(0)
    elif mode == "signin_blocked":
        print("[gemini-web] Using browser DOM automation for Deep Think.")
        print("Error: Gemini is showing a sign-in flow. Please sign in in Chrome and retry.", file=sys.stderr)
        sys.exit(1)
    elif mode == "missing_markers":
        out_path.write_text("unverified response\\n", encoding="utf-8")
        sys.exit(0)
    elif mode == "cli_parser_bug":
        print("Gemini Deep Think is browser-only today. Use --engine browser --model gemini-3-deep-think.", file=sys.stderr)
        sys.exit(1)
    else:
        print("unexpected error", file=sys.stderr)
        sys.exit(1)
    '''
)


class DeepThinkCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="deep-think-test-")
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.state_dir = self.d / "state"
        self.fake_oracle = self.d / "fake-oracle"
        self.fake_oracle.write_text(FAKE_ORACLE, encoding="utf-8")
        self.fake_oracle.chmod(0o755)
        self.oracle_log = self.d / "oracle-call.json"

        class FakeCDP(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path == "/json/version":
                    body = json.dumps({"Browser": "Chrome/159.0-fake", "Protocol-Version": "1.3"}).encode("utf-8")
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

    def run_cli(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = {
            **os.environ,
            "DEEP_THINK_STATE_DIR": str(self.state_dir),
            "DEEP_THINK_ORACLE_BIN": str(self.fake_oracle),
            "FAKE_ORACLE_LOG": str(self.oracle_log),
            "DEEP_THINK_CHROME": f"127.0.0.1:{self.port}",
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run([str(CLI), *args], capture_output=True, text=True, env=env, check=False)

    def test_check_reports_ready_with_live_fake_cdp(self):
        r = self.run_cli("check", "--json")
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        doc = json.loads(r.stdout)
        self.assertTrue(doc["ready"])
        self.assertEqual(doc["oracle_version"], "0.23.1-fake")
        self.assertEqual(doc["browser"], "Chrome/159.0-fake")

    def test_run_succeeds_inlines_sources_and_writes_provenance_packet(self):
        src = self.d / "design.md"
        src_text = "Invariant: never silently fall back from Deep Think DOM.\n"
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
        self.assertTrue(rec["verified_deep_think_dom"])
        self.assertEqual(rec["actual_mode"], "gemini_deep_think_dom")
        self.assertEqual(rec["billing_surface"], "google_ai_ultra_web")
        self.assertEqual(rec["release_status"], "private_capture")
        self.assertEqual(len(rec["sources"]), 1)
        self.assertEqual(rec["sources"][0]["sha256"], hashlib.sha256(src_text.encode()).hexdigest())

        packet = Path(rec["packet_path"]).read_text(encoding="utf-8")
        self.assertIn("# Architecture Audit", packet)
        self.assertIn("`private_capture`", packet)
        self.assertIn(rec["sources"][0]["sha256"][:16], packet)
        self.assertIn("Verified finding citing the staged source.", packet)

        call = json.loads(self.oracle_log.read_text(encoding="utf-8"))
        self.assertEqual(call["allow_cookie_err"], "1")
        self.assertIn("gemini-3-deep-think", call["argv"])
        prompt_sent = call["argv"][call["argv"].index("--prompt") + 1]
        self.assertIn("never silently fall back from Deep Think DOM", prompt_sent)

        # Reusing the same output dir refuses overwrite cleanly.
        r_dup = self.run_cli("run", "--run-id", "dt-test-1", "--prompt", "again", "--out-dir", str(out_dir))
        self.assertEqual(r_dup.returncode, 2)

    def test_http_downgrade_and_missing_markers_fail_closed(self):
        out1 = self.d / "downgraded"
        r1 = self.run_cli(
            "run", "--run-id", "dt-down", "--prompt", "test", "--out-dir", str(out1), "--json",
            extra_env={"FAKE_ORACLE_MODE": "http_downgrade"},
        )
        self.assertEqual(r1.returncode, 6, (r1.stdout, r1.stderr))
        rec1 = json.loads(r1.stdout)
        self.assertEqual(rec1["state"], "failed")
        self.assertFalse(rec1["verified_deep_think_dom"])
        self.assertIn("downgraded", rec1["reason"])
        self.assertFalse((out1 / "packet.md").exists())

        out2 = self.d / "unverified"
        r2 = self.run_cli(
            "run", "--run-id", "dt-unv", "--prompt", "test", "--out-dir", str(out2), "--json",
            extra_env={"FAKE_ORACLE_MODE": "missing_markers"},
        )
        self.assertEqual(r2.returncode, 6, (r2.stdout, r2.stderr))
        rec2 = json.loads(r2.stdout)
        self.assertEqual(rec2["state"], "failed")
        self.assertFalse(rec2["verified_deep_think_dom"])

    def test_signin_flow_is_classified_blocked_not_silently_rerouted(self):
        out = self.d / "blocked"
        r = self.run_cli(
            "run", "--run-id", "dt-block", "--prompt", "test", "--out-dir", str(out), "--json",
            extra_env={"FAKE_ORACLE_MODE": "signin_blocked"},
        )
        self.assertEqual(r.returncode, 4, (r.stdout, r.stderr))
        rec = json.loads(r.stdout)
        self.assertEqual(rec["state"], "blocked")
        self.assertEqual(rec["actual_mode"], "blocked")
        self.assertIn("sign_in_required", rec["reason"])

    def test_endpoint_lock_refuses_concurrent_collision_and_non_loopback_host(self):
        # Refuse non-loopback endpoint by default.
        r_bad = self.run_cli("check", "--remote-chrome", "10.0.0.5:9223", "--skip-probe")
        self.assertEqual(r_bad.returncode, 2)

        # Hold the per-endpoint flock externally and verify busy exit 5.
        locks = self.state_dir / "locks"
        locks.mkdir(parents=True, exist_ok=True)
        lock_file = locks / f"127.0.0.1_{self.port}.lock"
        with open(lock_file, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            r_busy = self.run_cli(
                "run", "--run-id", "dt-busy", "--prompt", "test",
                "--out-dir", str(self.d / "busy-out"), "--lock-wait", "0.2",
            )
            self.assertEqual(r_busy.returncode, 5, (r_busy.stdout, r_busy.stderr))

    def test_cli_parser_bug_uses_executor_workaround_and_still_verifies_dom(self):
        fake_exec = self.d / "fake_executor.mjs"
        fake_exec.write_text(
            textwrap.dedent(
                """\
                export function createGeminiWebExecutor() {
                  return async (opts) => {
                    opts.log("[gemini-web] Using browser DOM automation for Deep Think.");
                    const txt = "Workaround verified answer for " + opts.model + "\\n";
                    opts.log(`[gemini-web] Deep Think response received (${txt.length} chars).`);
                    return { answerText: txt, answerMarkdown: txt };
                  };
                }
                """
            ),
            encoding="utf-8",
        )
        out = self.d / "workaround-out"
        r = self.run_cli(
            "run", "--run-id", "dt-wa-1", "--prompt", "audit", "--out-dir", str(out), "--json",
            extra_env={
                "FAKE_ORACLE_MODE": "cli_parser_bug",
                "DEEP_THINK_ORACLE_EXECUTOR_JS": str(fake_exec),
            },
        )
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        rec = json.loads(r.stdout)
        self.assertEqual(rec["state"], "succeeded")
        self.assertEqual(rec["oracle_transport"], "executor_module_workaround")
        self.assertTrue(rec["verified_deep_think_dom"])
        self.assertIn("Workaround verified answer", Path(rec["packet_path"]).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
