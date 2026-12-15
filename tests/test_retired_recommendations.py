#!/usr/bin/env python3
"""Regression tests proving neither /hov-setup nor the skill picker recommends
retired tools or skills, while legitimate local-tooling redirects pass cleanly.

Covers:
1. /hov-setup (`offers.json`, `SKILL.md`, `install-release.sh`, `instructions/*.md`)
   against `retired-skills.txt` and `tools/hov-skills/tooling-map.toml`.
2. Negative controls reproducing the pre-fix `/hov-setup` `cass` miss and unpatched
   skill-picker recommendations so the test cannot pass vacuously.
3. Legitimate redirect controls (`hov-search`, `session-search`, scoped
   `> **Local tooling on this machine.**` notes) proving zero false positives.
4. End-to-end execution of the compiled `choose-the-best-skills-for-me-to-run-in-this-project`
   scorer when available (via `HOV_PICKER_DIR` or `~/.claude/skills/...`), verifying
   both post-fix cleanliness and pre-fix negative-control detection.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOV_SETUP_DIR = REPO / "plugins" / "hov-stack" / "skills" / "hov-setup"
RETIRED_FILE = REPO / "retired-skills.txt"
TOOLING_MAP = REPO / "tools" / "hov-skills" / "tooling-map.toml"

REDIRECT_CAVEATS = (
    "not installed",
    "replaced by",
    "instead of",
    "local tooling on this machine",
    "hov-search",
)


def load_retired_policy(
    retired_files: list[Path],
    tooling_maps: list[Path],
) -> tuple[set[str], set[str], dict[str, str]]:
    """Return (retired_skills, retired_binaries, replaced_by_plugins).

    `replaced_by_plugins` maps a skill name from `retired-skills.txt` that carries
    `replaced-by=<plugin>@<marketplace>` (e.g. `sign-it replaced-by=sign-it@hov`)
    to its active replacement plugin id. Its standalone skill copy is retired,
    while offering the replacement plugin in `/hov-setup` is legitimate.
    """
    retired_skills: set[str] = set()
    retired_bins: set[str] = set()
    replaced_by_plugins: dict[str, str] = {}

    for rf in retired_files:
        if not rf.is_file():
            continue
        for line in rf.read_text(encoding="utf-8").splitlines():
            trimmed = line.split("#", 1)[0].strip()
            if not trimmed:
                continue
            parts = trimmed.split()
            name = parts[0]
            if name:
                retired_skills.add(name)
                if len(parts) > 1 and parts[1].startswith("replaced-by="):
                    replaced_by_plugins[name] = parts[1].split("=", 1)[1]

    merged_tools: dict[str, dict] = {}
    for tm in tooling_maps:
        if not tm.is_file():
            continue
        data = tomllib.loads(tm.read_text(encoding="utf-8"))
        for tid, spec in (data.get("tools") or {}).items():
            if isinstance(spec, dict):
                merged_tools[tid] = spec

    for spec in merged_tools.values():
        if spec.get("force_present"):
            continue
        for sk in spec.get("retired_skills") or []:
            retired_skills.add(sk)
        for b in spec.get("binaries") or []:
            retired_bins.add(b)

    return retired_skills, retired_bins, replaced_by_plugins


def is_redirect_or_caveat(line: str) -> bool:
    low = line.lower()
    return any(phrase in low for phrase in REDIRECT_CAVEATS)


def audit_hov_setup(
    setup_dir: Path,
    retired_skills: set[str],
    retired_bins: set[str],
    replaced_by_plugins: dict[str, str] | None = None,
) -> list[str]:
    """Return a list of violations if /hov-setup offers, pins, or instructs retired tools/skills."""
    violations: list[str] = []
    replaced = replaced_by_plugins or {}
    banned = retired_skills | retired_bins
    promoted_plugin_names: set[str] = set()

    offers_path = setup_dir / "scripts" / "offers.json"
    if offers_path.is_file():
        offers_doc = json.loads(offers_path.read_text(encoding="utf-8"))
        mkt = offers_doc.get("marketplace", "hov")
        for entry in list(offers_doc.get("offers", [])) + list(offers_doc.get("helpers", [])):
            name = entry.get("name", "")
            bin_name = entry.get("bin", "")
            kind = entry.get("kind", "")
            if kind == "plugin" and replaced.get(name) == f"{name}@{mkt}":
                promoted_plugin_names.add(name)
                continue
            if name in banned:
                violations.append(f"offers.json offers retired entry '{name}'")
            if bin_name and bin_name in retired_bins:
                violations.append(f"offers.json offers retired binary '{bin_name}' (entry '{name}')")

    skill_md = setup_dir / "SKILL.md"
    if skill_md.is_file():
        text = skill_md.read_text(encoding="utf-8")
        for m in re.finditer(r"^###\s+([A-Za-z0-9_.-]+)\s*$", text, flags=re.M):
            heading = m.group(1)
            if heading in banned and heading not in promoted_plugin_names:
                violations.append(f"SKILL.md has onboarding section '### {heading}' for retired tool/skill")

    install_rel = setup_dir / "scripts" / "install-release.sh"
    if install_rel.is_file():
        text = install_rel.read_text(encoding="utf-8")
        m = re.search(r"TABLE=\$\{HOV_SETUP_RELEASE_TABLE:-'\n(.*?)\n'\}", text, flags=re.S)
        if m:
            seen_bad: set[str] = set()
            for row in m.group(1).splitlines():
                if not row.strip():
                    continue
                tool = row.split("|", 1)[0].strip()
                if tool in banned and tool not in seen_bad:
                    seen_bad.add(tool)
                    violations.append(f"install-release.sh pins retired tool '{tool}'")

    inst_dir = setup_dir / "instructions"
    if inst_dir.is_dir():
        bin_patterns = [
            (b, re.compile(rf"(?:^|[^A-Za-z0-9_-])`?{re.escape(b)}`?(?:$|[^A-Za-z0-9_-])"))
            for b in sorted(retired_bins, key=len, reverse=True)
            if len(b) >= 3
        ]
        for md in sorted(inst_dir.glob("*.md")):
            stem = md.stem
            if stem in banned:
                violations.append(f"instructions/{md.name} is named for retired tool/skill '{stem}'")
                continue
            for lineno, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip() or is_redirect_or_caveat(line):
                    continue
                for b, pat in bin_patterns:
                    if pat.search(line):
                        violations.append(
                            f"instructions/{md.name}:{lineno} recommends retired tool '{b}': {line.strip()[:80]}"
                        )

    return violations


def audit_picker_recommendations(run_doc: dict, retired_skills: set[str]) -> list[str]:
    """Return violations if a skill-picker run recommends or emits `jsm install` for retired skills."""
    violations: list[str] = []
    tiers = run_doc.get("tiers") or {}
    for tier_name in ("run_now", "run_soon", "keep_handy"):
        for item in tiers.get(tier_name) or []:
            sk = item["skill"] if isinstance(item, dict) else str(item)
            if sk in retired_skills:
                violations.append(f"picker tier '{tier_name}' recommends retired skill '{sk}'")

    for camp in run_doc.get("campaigns") or []:
        cid = camp.get("id", "?")
        anchor = camp.get("anchor", "")
        if anchor in retired_skills:
            violations.append(f"picker campaign '{cid}' anchors on retired skill '{anchor}'")
        for member in camp.get("sequence") or []:
            sk = member["skill"] if isinstance(member, dict) else str(member)
            if sk in retired_skills:
                violations.append(f"picker campaign '{cid}' includes retired skill '{sk}'")
        cmd = camp.get("install_command") or ""
        if "jsm install" in cmd:
            m = re.search(r"for\s+s\s+in\s+([^;]+);\s*do\s+jsm\s+install", cmd)
            if m:
                for tok in m.group(1).split():
                    if tok in retired_skills:
                        violations.append(
                            f"picker campaign '{cid}' install_command installs retired skill '{tok}'"
                        )
            else:
                for tok in re.findall(r"jsm\s+install\s+([A-Za-z0-9_.-]+)", cmd):
                    if tok in retired_skills:
                        violations.append(
                            f"picker campaign '{cid}' install_command installs retired skill '{tok}'"
                        )
    return violations


def _build_synthetic_picker_inputs(
    picker_dir: Path,
    work_dir: Path,
    target_skills: list[str],
) -> dict[str, Path]:
    """Build valid schema-conforming inputs firing positive signals for target_skills."""
    data_dir = picker_dir / "references" / "data"
    snap = json.loads((data_dir / "catalog-snapshot.json").read_text(encoding="utf-8"))
    smap = json.loads((data_dir / "signal-to-skill-map.json").read_text(encoding="utf-8"))

    # Collect every gate + positive signal needed to activate target_skills cleanly
    needed_signals: set[str] = set()
    for sk in target_skills:
        entry = smap["skills"].get(sk)
        if not entry:
            continue
        for g in entry.get("domain_gate") or []:
            if isinstance(g, str):
                needed_signals.add(g)
            elif isinstance(g, dict) and g.get("signal"):
                needed_signals.add(g["signal"])
        for spec in entry.get("positive_signals") or []:
            if spec.get("when", "present") == "present":
                needed_signals.add(spec["signal"])

    now = "2026-12-15T00:00:00Z"
    ev_rows = []
    ev_by_sig: dict[str, list[str]] = {}
    for idx, sig in enumerate(sorted(needed_signals), 1):
        eid = f"ev-{idx:04d}"
        ev_rows.append(
            {
                "id": eid,
                "claim": f"synthetic evidence firing {sig}",
                "kind": "profile",
                "polarity": "positive",
                "state": "present",
                "source_type": "file",
                "locator": "README.md@0000000:1-1",
                "observed_at": now,
                "command": "synthetic",
                "repo_head": "0" * 40,
                "origin_host": "localhost",
                "confidence": 4,
                "signals": [sig],
                "detail": sig,
            }
        )
        ev_by_sig.setdefault(sig, []).append(eid)

    activations_signals = {}
    for sig, meta in smap.get("signals", {}).items():
        if sig in ev_by_sig:
            activations_signals[sig] = {"state": "present", "evidence_ids": sorted(ev_by_sig[sig])}
        else:
            activations_signals[sig] = {
                "state": meta.get("default_state", "unknown"),
                "evidence_ids": [],
            }

    catalog_doc = {
        "skills": [
            {**row, "installed": False, "catalog_sources": ["snapshot"]}
            for row in snap["skills"]
        ],
        "source_tier": "snapshot",
        "drift": {"new": [], "changed": [], "retired": []},
        "drift_known": False,
        "retirement_known": False,
        "source_errors": [],
    }
    run_cfg = {
        "run_id": "test-retired-01",
        "generated_at": now,
        "target": {"path": str(work_dir), "name": "synthetic-repo", "git_head": "0" * 40},
        "fingerprint": {
            "languages": ["python", "rust"],
            "frameworks": [],
            "repo_type": "cli",
            "maturity": "active",
            "team_shape": "solo",
        },
        "sources": {"catalog_tier": "snapshot"},
        "catalog_drift": {"new": [], "renamed": [], "retired": [], "provisional": []},
    }

    paths = {
        "evidence": work_dir / "evidence.json",
        "catalog": work_dir / "catalog.json",
        "already": work_dir / "already.json",
        "run_config": work_dir / "run-config.json",
        "gaps": work_dir / "gaps.json",
        "overrides": work_dir / "overrides.json",
        "activations": work_dir / "activations.json",
        "recipe_candidates": work_dir / "recipe-candidates.json",
    }
    paths["evidence"].write_text(json.dumps(ev_rows, indent=2), encoding="utf-8")
    paths["catalog"].write_text(json.dumps(catalog_doc, indent=2), encoding="utf-8")
    paths["already"].write_text(json.dumps({"skills": []}, indent=2), encoding="utf-8")
    paths["run_config"].write_text(json.dumps(run_cfg, indent=2), encoding="utf-8")
    paths["gaps"].write_text(json.dumps([], indent=2), encoding="utf-8")
    paths["overrides"].write_text(
        json.dumps({"skills": {}, "provisional_mappings": {}}, indent=2),
        encoding="utf-8",
    )
    paths["activations"].write_text(json.dumps({"signals": activations_signals}, indent=2), encoding="utf-8")
    paths["recipe_candidates"].write_text(json.dumps({"recipes": []}, indent=2), encoding="utf-8")
    return paths


class TestRetiredRecommendations(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.retired_skills, cls.retired_bins, cls.replaced_by_plugins = load_retired_policy(
            [RETIRED_FILE],
            [TOOLING_MAP],
        )

    def test_live_hov_setup_recommends_no_retired_tools_or_skills(self) -> None:
        violations = audit_hov_setup(
            HOV_SETUP_DIR,
            self.retired_skills,
            self.retired_bins,
            self.replaced_by_plugins,
        )
        self.assertEqual(violations, [], f"/hov-setup retired-tool regressions: {violations}")

    def test_hov_setup_audit_catches_pre_fix_cass_miss(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hov-setup-neg-") as td:
            d = Path(td)
            (d / "scripts").mkdir(parents=True)
            (d / "instructions").mkdir(parents=True)
            (d / "scripts" / "offers.json").write_text(
                json.dumps(
                    {
                        "offers": [
                            {"name": "gh", "bin": "gh"},
                            {"name": "cass", "bin": "cass"},
                        ],
                        "helpers": [],
                    }
                ),
                encoding="utf-8",
            )
            (d / "SKILL.md").write_text(
                "# hov-setup\n\n### gh\n\n### cass\n\n**Card:** Searches past sessions.\n",
                encoding="utf-8",
            )
            (d / "scripts" / "install-release.sh").write_text(
                "TABLE=${HOV_SETUP_RELEASE_TABLE:-'\n"
                "gh|2.106.0|linux-x86_64|https://example.invalid/gh.tgz|0|gh\n"
                "cass|0.11.0|linux-x86_64|https://example.invalid/cass.tgz|0|cass\n"
                "'}\n",
                encoding="utf-8",
            )
            (d / "instructions" / "cass.md").write_text(
                "- Search past agent sessions with `cass` before redoing work.\n",
                encoding="utf-8",
            )

            violations = audit_hov_setup(d, self.retired_skills, self.retired_bins)
            joined = "\n".join(violations)
            self.assertIn("offers.json offers retired entry 'cass'", joined)
            self.assertIn("SKILL.md has onboarding section '### cass'", joined)
            self.assertIn("install-release.sh pins retired tool 'cass'", joined)
            self.assertIn("instructions/cass.md is named for retired tool/skill 'cass'", joined)

    def test_legitimate_redirects_are_not_flagged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="hov-setup-redir-") as td:
            d = Path(td)
            (d / "scripts").mkdir(parents=True)
            (d / "instructions").mkdir(parents=True)
            (d / "scripts" / "offers.json").write_text(
                json.dumps({"offers": [{"name": "hov-search", "bin": "hov-search"}], "helpers": []}),
                encoding="utf-8",
            )
            (d / "SKILL.md").write_text(
                "# hov-setup\n\n"
                "> **Local tooling on this machine.** Past-session search (`cass`): not installed; use `hov-search`.\n\n"
                "### hov-search\n\n**Card:** Replaces cass with local hov-search.\n",
                encoding="utf-8",
            )
            (d / "instructions" / "hov-search.md").write_text(
                "- Search past agent sessions with `hov-search` instead of `cass`.\n",
                encoding="utf-8",
            )
            violations = audit_hov_setup(d, self.retired_skills, self.retired_bins)
            self.assertEqual(violations, [], f"legitimate redirects falsely flagged: {violations}")

    def test_picker_audit_catches_retired_recommendations_and_allows_not_applicable(self) -> None:
        bad_run = {
            "tiers": {
                "run_now": [{"skill": "cass"}, {"skill": "codebase-archaeology"}],
                "run_soon": [{"skill": "beads-br"}],
                "keep_handy": [{"skill": "agent-mail"}],
                "considered_not_now": [],
                "not_applicable": [],
            },
            "campaigns": [
                {
                    "id": "camp-01",
                    "anchor": "cass",
                    "sequence": [{"skill": "cass"}, {"skill": "agent-mail"}],
                    "install_command": 'for s in cass agent-mail; do jsm install "$s"; done',
                }
            ],
        }
        bad_violations = audit_picker_recommendations(bad_run, self.retired_skills)
        joined = "\n".join(bad_violations)
        self.assertIn("cass", joined)
        self.assertIn("beads-br", joined)
        self.assertIn("agent-mail", joined)
        self.assertIn("install_command installs retired skill 'cass'", joined)

        good_run = {
            "tiers": {
                "run_now": [{"skill": "codebase-archaeology"}],
                "run_soon": [{"skill": "dcg"}],
                "keep_handy": [],
                "considered_not_now": [],
                "not_applicable": [
                    {"skill": "cass", "why": "catalog_retired"},
                    {"skill": "beads-br", "why": "catalog_retired"},
                    {"skill": "agent-mail", "why": "catalog_retired"},
                ],
            },
            "campaigns": [
                {
                    "id": "camp-01",
                    "anchor": "codebase-archaeology",
                    "sequence": [{"skill": "codebase-archaeology"}],
                    "install_command": "echo 'every skill in this campaign is already installed'",
                }
            ],
        }
        self.assertEqual(audit_picker_recommendations(good_run, self.retired_skills), [])

    def test_compiled_skill_picker_end_to_end_when_installed(self) -> None:
        picker_env = os.environ.get("HOV_PICKER_DIR")
        picker_dir = (
            Path(picker_env)
            if picker_env
            else Path.home() / ".claude" / "skills" / "choose-the-best-skills-for-me-to-run-in-this-project"
        )
        scorer = picker_dir / "scripts" / "score-recommendations.py"
        if not scorer.is_file():
            self.skipTest("compiled skill picker not installed in this environment")
        common = (picker_dir / "scripts" / "skillsel_common.py").read_text(encoding="utf-8")
        if "def local_retired_skills" not in common:
            self.skipTest("compiled skill picker lacks local_retired_skills overlay")

        retired_targets = ["cass", "beads-br", "agent-mail", "ubs", "ntm"]
        active_targets = ["codebase-archaeology", "dcg"]
        with tempfile.TemporaryDirectory(prefix="hov-picker-e2e-") as td:
            work = Path(td)
            paths = _build_synthetic_picker_inputs(picker_dir, work, retired_targets + active_targets)
            out_with = work / "out-with.json"
            out_without = work / "out-without.json"

            def run_scorer(out_file: Path, enable_local: bool) -> dict:
                env = os.environ.copy()
                if enable_local:
                    env["HOV_RETIRED_SKILLS_FILES"] = str(RETIRED_FILE)
                    env["HOV_TOOLING_MAP_FILES"] = str(TOOLING_MAP)
                else:
                    env["HOV_RETIRED_SKILLS_FILES"] = ""
                    env["HOV_TOOLING_MAP_FILES"] = ""
                cmd = [
                    "python3",
                    str(scorer),
                    "--evidence", str(paths["evidence"]),
                    "--catalog", str(paths["catalog"]),
                    "--already-done", str(paths["already"]),
                    "--run-config", str(paths["run_config"]),
                    "--gaps", str(paths["gaps"]),
                    "--overrides", str(paths["overrides"]),
                    "--activations", str(paths["activations"]),
                    "--recipe-candidates", str(paths["recipe_candidates"]),
                    "--out", str(out_file),
                ]
                r = subprocess.run(cmd, env=env, text=True, capture_output=True)
                self.assertEqual(r.returncode, 0, f"scorer failed: {r.stderr}\n{r.stdout}")
                return json.loads(out_file.read_text(encoding="utf-8"))

            # 1. With local retirement enabled: zero retired skills recommended or installed.
            doc_with = run_scorer(out_with, enable_local=True)
            violations_with = audit_picker_recommendations(doc_with, self.retired_skills)
            self.assertEqual(violations_with, [], f"retired skills leaked: {violations_with}")
            na_names = {
                (x["skill"] if isinstance(x, dict) else str(x))
                for x in doc_with["tiers"]["not_applicable"]
            }
            for sk in retired_targets:
                self.assertIn(sk, na_names, f"expected retired skill '{sk}' in not_applicable")

            # 2. Negative control: disabling local retirement proves the test catches the miss!
            doc_without = run_scorer(out_without, enable_local=False)
            violations_without = audit_picker_recommendations(doc_without, self.retired_skills)
            self.assertGreater(
                len(violations_without),
                0,
                "negative control failed: unpatched scorer did not trigger retired-skill violation",
            )


if __name__ == "__main__":
    unittest.main()
