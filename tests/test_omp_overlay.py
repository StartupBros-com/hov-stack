"""omp/hov-omp.yml and omp/models.example.yml hold the settings the omp plan pins (plan U2, KTD9).

WHY: hov-omp.yml is the public overlay every omp session started by bin/hov-omp reads first, and
models.example.yml is the template for the private router lane. A key lost in an edit fails
silently: omp keeps its own default, so the session still starts, but without the guard or lane
setting this file pins. Each test names the defect it catches.

The last test runs only where omp is on PATH: it asks omp itself, started by bin/hov-omp, for the merged settings of the
two overlays, which shows that omp reads the file and combines lists across overlays.
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
OVERLAY = ROOT / "omp" / "hov-omp.yml"
MODELS_EXAMPLE = ROOT / "omp" / "models.example.yml"


def load(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def dig(d, dotted):
    for key in dotted.split("."):
        assert isinstance(d, dict) and key in d, f"{dotted} is missing"
        d = d[key]
    return d


def longest_shipped_pretooluse_timeout():
    """Seconds: the longest PreToolUse hook timeout in settings.json and each plugin's hooks.json."""
    files = [ROOT / "settings.json", *sorted(ROOT.glob("plugins/*/hooks/hooks.json"))]
    longest = 60  # Claude Code's default for a command hook with no timeout
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        for group in (data.get("hooks") or {}).get("PreToolUse") or []:
            for hook in group.get("hooks") or []:
                longest = max(longest, int(hook.get("timeout", 60)))
    return longest


class PublicOverlay(unittest.TestCase):
    def setUp(self):
        self.cfg = load(OVERLAY)

    def test_antigravity_and_agents_sources_stay_off(self):
        # antigravity-cli is Google's pilot client path the operator keeps off; the agents source
        # reads the Windows home's .agents/skills under WSL, older copies of hov skills.
        disabled = self.cfg.get("disabledProviders") or []
        self.assertIn("antigravity-cli", disabled)
        self.assertIn("agents", disabled)

    def test_tools_outside_the_guards_are_off(self):
        # ast_edit and debug act outside the hooks; the tool map also refuses them.
        self.assertIs(dig(self.cfg, "astEdit.enabled"), False)
        self.assertIs(dig(self.cfg, "debug.enabled"), False)

    def test_isolation_and_clone_worktrees_are_off(self):
        # An isolated subagent starts without the trusted guard extension.
        self.assertIs(dig(self.cfg, "task.isolation.enabled"), False)
        self.assertIs(dig(self.cfg, "worktree.clone"), False)

    def test_pool_is_the_default_lane_and_approval_is_yolo(self):
        self.assertTrue(str(dig(self.cfg, "modelRoles.default")).startswith("google-ai-ultra/"))
        self.assertEqual(dig(self.cfg, "tools.approvalMode"), "yolo")

    def test_skills_come_from_claude_codes_folder(self):
        self.assertIn("~/.claude/skills", dig(self.cfg, "skills.customDirectories"))

    def test_tool_call_budget_outlasts_every_shipped_hook(self):
        # omp fails a tool_call handler that runs past this budget; a hook still running then
        # would lose its verdict.
        budget_ms = int(dig(self.cfg, "extensionHandlers.toolCallTimeoutMs"))
        self.assertGreater(budget_ms, longest_shipped_pretooluse_timeout() * 1000)

    def test_self_update_is_off(self):
        # scripts/omp-update.sh installs the pinned release; omp must not move itself off it.
        self.assertIs(dig(self.cfg, "startup.checkUpdate"), False)
        self.assertIs(dig(self.cfg, "update.auto"), False)

    def test_no_providers_or_host_values(self):
        # Providers live only in models.yml; host values belong in the private overlay.
        self.assertNotIn("providers", self.cfg)
        self.assertNotIn("enabledModels", self.cfg)
        self.assertNotIn("http", OVERLAY.read_text(encoding="utf-8").replace("https://", ""))


class RouterLaneTemplate(unittest.TestCase):
    def setUp(self):
        self.cfg = load(MODELS_EXAMPLE)
        self.providers = self.cfg.get("providers") or {}

    def test_only_the_router_provider(self):
        # The pool is omp's built-in google-ai-ultra provider and is never proxied.
        self.assertEqual(list(self.providers), ["hov-router"])

    def test_plain_api_key_shaping(self):
        router = self.providers["hov-router"]
        self.assertEqual(router.get("api"), "anthropic-messages")
        self.assertEqual(router.get("auth"), "apiKey")
        self.assertEqual(router.get("apiKey"), "HOV_ROUTER_KEY")

    def test_claude_accounts_are_excluded_at_the_router(self):
        header = (self.providers["hov-router"].get("headers") or {}).get("x-hov-router-exclude-providers", "")
        self.assertEqual({p.strip() for p in header.split(",")}, {"anthropic", "anthropic-oauth"})

    def test_each_lane_is_a_route_id_with_adaptive_thinking(self):
        # Without anthropic-adaptive, omp sends budget thinking and the router runs every
        # thinking level at its default effort.
        models = self.providers["hov-router"].get("models") or []
        self.assertTrue(models)
        for m in models:
            with self.subTest(model=m.get("id")):
                self.assertTrue(str(m.get("id", "")).startswith("claude-bccf-route-"))
                self.assertEqual((m.get("thinking") or {}).get("mode"), "anthropic-adaptive")
                self.assertGreater(int(m.get("contextWindow", 0)), 0)
                self.assertGreater(int(m.get("maxTokens", 0)), 0)


@unittest.skipUnless(shutil.which("omp"), "omp is not on PATH")
class OmpReadsTheOverlays(unittest.TestCase):
    """omp's own reading of the overlays, as bin/hov-omp hands them over (PI_CONFIG_FILES)."""

    def get(self, key, *overlays):
        # Through bin/hov-omp, which puts omp/hov-omp.yml first and runs omp on the bun it picks
        # (omp/lib/bun.sh). An empty overlay folder and Claude config dir keep this host's private
        # overlay and router key out; the test's own overlays follow hov-omp.yml in PI_CONFIG_FILES.
        with tempfile.TemporaryDirectory(prefix="omp-overlay-") as tmp:
            files = []
            for i, text in enumerate(overlays):
                f = Path(tmp) / f"overlay{i}.yml"
                f.write_text(text, encoding="utf-8")
                files.append(str(f))
            env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_BASE_URL", "PI_CONFIG_FILES", "HOV_ROUTER_KEY")}
            if files:
                env["PI_CONFIG_FILES"] = ":".join(files)
            env["PI_CODING_AGENT_DIR"] = str(Path(tmp) / "agent")
            env["HOV_STACK_OVERLAY"] = str(Path(tmp) / "no-overlay")
            env["CLAUDE_CONFIG_DIR"] = str(Path(tmp) / "claude")
            launcher = ROOT / "bin" / "hov-omp"
            out = subprocess.run(
                ["bash", str(launcher), "config", "get", key], env=env, capture_output=True, text=True, timeout=120, check=False
            )
            self.assertEqual(out.returncode, 0, out.stderr)
            text = out.stdout.strip()
            # omp prints lists and records as JSON and a scalar as its bare value.
            return json.loads(text) if text[:1] in "[{" else text

    def test_the_public_overlay_alone(self):
        self.assertEqual(self.get("disabledProviders"), ["antigravity-cli", "agents"])
        self.assertEqual(self.get("tools.approvalMode"), "yolo")
        self.assertTrue(self.get("modelRoles")["default"].startswith("google-ai-ultra/"))

    def test_a_private_list_replaces_the_public_one(self):
        # omp combines overlay lists only for settings that declare a merge rule, and
        # disabledProviders declares none. This is why the private overlay repeats
        # antigravity-cli and agents, and why harness-doctor 10e3 checks the merged list.
        self.assertEqual(self.get("disabledProviders", "disabledProviders: [anthropic]\n"), ["anthropic"])
        merged = self.get("disabledProviders", "disabledProviders: [antigravity-cli, agents, anthropic]\n")
        self.assertEqual(sorted(merged), ["agents", "anthropic", "antigravity-cli"])

    def test_a_private_scalar_overrides_and_the_rest_stays(self):
        self.assertEqual(self.get("modelRoles", "modelRoles:\n  default: hov-router/x\n")["default"], "hov-router/x")
        self.assertEqual(self.get("tools.approvalMode", "models:\n  offline: true\n"), "yolo")


if __name__ == "__main__":
    unittest.main()
