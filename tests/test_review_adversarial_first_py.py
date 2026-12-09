#!/usr/bin/env python3
"""Parity and end-to-end unit tests for workflows/review-adversarial-first.py.

Verifies:
  1. Top-level-await compilation of the full shipped workflow script.
  2. Exact parity with workflows/review-adversarial-first.js across DOMAIN_MAP,
     Judge (dedup, verdict, coverage gate), RED mapping/carry, round scoring,
     freeze admission, ordinary_prose eligibility, confirm_outcome, and typed_stop.
  3. End-to-end deterministic Collect + async run_review() against a real temp
     git repository for both branch and path targets.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PY_WORKFLOW = REPO / "workflows" / "review-adversarial-first.py"
JS_WORKFLOW = REPO / "workflows" / "review-adversarial-first.js"


def load_workflow_module() -> types.ModuleType:
    src = PY_WORKFLOW.read_text(encoding="utf-8")
    # Confirm full file compiles under top-level-await (as agy run_workflow executes it).
    compile(src, str(PY_WORKFLOW), "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    # Strip only the 6-line WORKFLOW_ENTRY guard so the module loads synchronously.
    stripped = re.sub(
        r"# === WORKFLOW_ENTRY:BEGIN ===.*?# === WORKFLOW_ENTRY:END ===",
        "",
        src,
        flags=re.S,
    )
    assert stripped != src, "WORKFLOW_ENTRY markers missing from review-adversarial-first.py"
    mod = types.ModuleType("review_adversarial_first_py")
    mod.__file__ = str(PY_WORKFLOW)
    exec(compile(stripped, str(PY_WORKFLOW), "exec"), mod.__dict__)
    return mod


def run_js_snippet(snippet: str, payload: dict) -> dict:
    js_src = JS_WORKFLOW.read_text(encoding="utf-8")
    blocks = []
    for name in ("DOMAIN_MAP", "LENS_PROMPTS", "FINDINGS_SCHEMA", "JUDGE", "ROUNDS"):
        m = re.search(rf"// === {name}:BEGIN ===(.*?)// === {name}:END ===", js_src, re.S)
        assert m, f"Missing JS marker {name}"
        blocks.append(m.group(1))
    code = "\n".join(blocks) + "\nconst INPUT = JSON.parse(process.argv[1]);\n" + snippet
    proc = subprocess.run(
        ["node", "-e", code, json.dumps(payload)],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return json.loads(proc.stdout)


def sha(n: int) -> str:
    return f"{n:040x}"


class TestReviewAdversarialFirstPy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.wf = load_workflow_module()

    def test_domain_map_matches_js_verbatim(self) -> None:
        cases = [
            ["README.md"],
            ["CLAUDE.md"],
            ["sub/AGENTS.md"],
            ["harness/evidence-regime.md"],
            ["hooks/PreToolUse/git-guard.js"],
            [".github/workflows/ci.yml", "src/app.ts"],
            ["tests/foo.test.sh", "docs/notes.md"],
            [".env.local", "src/secret_store.py"],
            ["src/plain.ts"],
        ]
        js_out = run_js_snippet(
            "console.log(JSON.stringify(INPUT.cases.map(c => matchDomains(c))));",
            {"cases": cases},
        )
        py_out = [self.wf.match_domains(c) for c in cases]
        self.assertEqual(py_out, js_out)

    def test_judge_dedup_severity_and_refuted_parity_with_js(self) -> None:
        lens_results = [
            {
                "lens": "own-doctrine",
                "diff_lines_read": 50,
                "findings": [
                    {"title": "inert guard", "file": "a.js", "line": 10, "severity": "P3", "refuted": False, "rationale": "r1"},
                    {"title": "cleared concern", "file": "b.js", "line": 20, "severity": "P1", "refuted": True, "rationale": "ok"},
                ],
            },
            {
                "lens": "strongest-lever",
                "diff_lines_read": 50,
                "findings": [
                    {"title": "Guard can never fire", "file": "a.js", "line": 10, "severity": "P1", "refuted": False, "rationale": "r2"},
                    {"title": "cleared concern", "file": "b.js", "line": 20, "severity": "P2", "refuted": False, "rationale": "real"},
                ],
            },
            {
                "lens": "no-op-or-regression",
                "diff_lines_read": 50,
                "findings": [
                    {"title": "Guard can never fire!", "file": "a.js", "line": 10, "severity": "P2", "refuted": True, "rationale": "maybe"},
                ],
            },
        ]
        js_out = run_js_snippet(
            "console.log(JSON.stringify(judgeFindings(INPUT.lens_results, INPUT.domains)));",
            {"lens_results": lens_results, "domains": ["security"]},
        )
        py_out = self.wf.judge_findings(lens_results, ["security"])
        self.assertEqual(py_out, js_out)
        self.assertEqual(py_out["verdict"], "DIRTY")

    def test_coverage_gate_rejects_under_read_lens(self) -> None:
        lenses = [
            {"lens": "own-doctrine", "diff_lines_read": 100, "findings": []},
            {"lens": "strongest-lever", "diff_lines_read": 99, "findings": []},
            {"lens": "no-op-or-regression", "diff_lines_read": 100, "findings": []},
        ]
        with self.assertRaisesRegex(RuntimeError, "strongest-lever"):
            self.wf.check_lens_coverage(lenses, [l["id"] for l in self.wf.LENSES], 100)

    def test_score_round_and_compose_record_parity_with_js(self) -> None:
        prior = [
            {
                "round": 1,
                "rerun": False,
                "comment_id": 10,
                "author_id": 7,
                "created_at": "2026-12-09T00:00:00Z",
                "record": {
                    "schema": "review-adversarial-first/round/v1",
                    "round": 1,
                    "head": sha(1),
                    "patch_id": sha(11),
                    "diff_lines": 40,
                    "verdict": "DIRTY",
                    "underlying_verdict": "DIRTY",
                    "live": {"P1": 1, "P2": 0, "P3": 0},
                    "findings": [{"file": "x.js", "severity": "P1", "title": "bug"}],
                    "red_first": {"status": "not-applicable", "tests": []},
                    "streak": 0,
                    "override": False,
                    "rerun": False,
                    "ledger_errors": [],
                },
            },
            {
                "round": 2,
                "rerun": False,
                "comment_id": 11,
                "author_id": 7,
                "created_at": "2026-12-09T00:05:00Z",
                "record": {
                    "schema": "review-adversarial-first/round/v1",
                    "round": 2,
                    "head": sha(2),
                    "patch_id": sha(12),
                    "diff_lines": 50,
                    "verdict": "DIRTY",
                    "underlying_verdict": "DIRTY",
                    "live": {"P1": 1, "P2": 0, "P3": 0},
                    "findings": [{"file": "x.js", "severity": "P1", "title": "bug"}],
                    "red_first": {"status": "not-applicable", "tests": []},
                    "streak": 1,
                    "override": False,
                    "rerun": False,
                    "ledger_errors": [],
                },
            },
        ]
        collected = {
            "pr_repo": "org/repo",
            "pr_number": 99,
            "base_sha": sha(9),
            "head_sha": sha(3),
            "patch_id": sha(13),
            "patch_sha256": "a" * 64,
            "diff_lines": 60,
            "diff_line_count": 80,
            "ledger": {"ledger_errors": []},
        }
        findings = [{"file": "x.js", "severity": "P1", "title": "bug", "refuted": False, "lenses": ["strongest-lever"]}]
        red_first = {"status": "not-applicable", "tests": []}

        js_out = run_js_snippet(
            "const r = composeRecord(INPUT.prior, INPUT.collected, INPUT.findings, 'DIRTY', INPUT.red_first, false, ['ci'], []); console.log(JSON.stringify(r));",
            {"prior": prior, "collected": collected, "findings": findings, "red_first": red_first},
        )
        py_record, py_score = self.wf.compose_record(prior, collected, findings, "DIRTY", red_first, False, ["ci"], [])
        self.assertEqual({"record": py_record, "score": py_score}, js_out)
        self.assertEqual(py_record["verdict"], "FROZEN")
        self.assertEqual(py_score["streak"], 2)

    def test_ordinary_prose_eligibility_recorded_only_when_all_three_lenses_prove_it(self) -> None:
        collected = {
            "pr_repo": "org/repo",
            "pr_number": 12,
            "base_sha": sha(1),
            "head_sha": sha(2),
            "patch_id": sha(3),
            "patch_sha256": "b" * 64,
            "diff_lines": 10,
            "diff_line_count": 15,
            "ledger": {"ledger_errors": []},
        }
        lenses = [
            {
                "lens": l["id"],
                "diff_lines_read": 15,
                "findings": [],
                "ordinary_prose": {"eligible": True, "evidence": f"checked consumers in {l['id']}"},
            }
            for l in self.wf.LENSES
        ]
        rec, _ = self.wf.compose_record([], collected, [], "CLEAN", {"status": "not-applicable", "tests": []}, False, ["docs"], lenses)
        self.assertIn("ordinary_prose", rec)
        self.assertEqual(len(rec["ordinary_prose"]["evidence"]), 3)

        # Flip one lens to eligible=False -> ordinary_prose omitted
        lenses[1]["ordinary_prose"]["eligible"] = False
        rec2, _ = self.wf.compose_record([], collected, [], "CLEAN", {"status": "not-applicable", "tests": []}, False, ["docs"], lenses)
        self.assertNotIn("ordinary_prose", rec2)

    def test_typed_stop_enforces_size_limit_and_payload_line(self) -> None:
        big = ["item-" + "x" * 200 for _ in range(100)]
        err = self.wf.typed_stop("frozen: too many items", {"code": "frozen", "findings": big, "touched_domains": ["ci"]})
        self.assertLessEqual(len(str(err)), self.wf.TYPED_STOP_LIMIT)
        payload_lines = [l for l in str(err).splitlines() if l.startswith("payload=")]
        self.assertEqual(len(payload_lines), 1)
        parsed = json.loads(payload_lines[0][len("payload=") :])
        self.assertEqual(parsed["code"], "frozen")
        self.assertIn("truncated", parsed)

    def test_confirm_outcome_and_trusted_head(self) -> None:
        rec = {"round": 2}
        self.assertTrue(self.wf.confirm_outcome({"status": "appended", "rounds": 2, "round": 2, "comment_id": 55, "reason": None}, rec, 1))
        self.assertFalse(self.wf.confirm_outcome({"status": "unchanged", "rounds": 1, "round": None, "comment_id": None, "reason": None}, rec, 1))
        with self.assertRaisesRegex(RuntimeError, "conflicts"):
            self.wf.confirm_outcome({"status": "conflict", "rounds": 1, "round": None, "comment_id": None, "reason": "edited"}, rec, 1)

        collected = {
            "head_sha": sha(2),
            "base_sha": sha(1),
            "pr_identity": {
                "repo": "org/repo",
                "number": 5,
                "head_sha": sha(2),
                "base_sha": sha(1),
                "head_repo": "org/repo",
                "base_repo": "org/repo",
                "head_repo_id": 100,
                "base_repo_id": 100,
                "author_id": 42,
                "operator_id": 42,
            },
        }
        self.wf.check_trusted_head(collected, sha(2), "org/repo", 5)
        with self.assertRaises(self.wf.TypedStopError) as ctx:
            self.wf.check_trusted_head(collected, sha(9), "org/repo", 5)
        self.assertEqual(ctx.exception.code, "untrusted-head")

    def test_end_to_end_run_review_on_real_git_repo_branch_and_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="raf-py-e2e-") as td:
            repo_dir = Path(td) / "repo"
            repo_dir.mkdir()
            scratch_root = Path(td) / "scratch"
            scratch_root.mkdir()

            def git(*args: str) -> None:
                subprocess.run(["git", "-C", str(repo_dir), *args], check=True, capture_output=True)

            git("init", "-q", "-b", "main")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            (repo_dir / "hooks").mkdir()
            (repo_dir / "hooks" / "guard.js").write_text("export const ok = true;\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "init")

            git("checkout", "-q", "-b", "feat-x")
            (repo_dir / "hooks" / "guard.js").write_text("export const ok = false;\n", encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "change guard")

            phases: list[str] = []
            logs: list[str] = []

            async def fake_agent(prompt: str, *, schema: dict, role: str) -> dict:
                # Verify prompt references read_file and StartLine/EndLine for agy.
                self.assertIn("read_file", prompt)
                self.assertIn("StartLine/EndLine", prompt)
                self.assertEqual(schema, self.wf.FINDINGS_SCHEMA)
                m = re.search(r"written to (\S+) \((\d+) lines", prompt)
                assert m is not None
                diff_lines = int(m.group(2))
                return {
                    "diff_lines_read": diff_lines,
                    "ordinary_prose": {"eligible": False, "evidence": "JS hook"},
                    "findings": (
                        [{"title": "guard inverted", "file": "hooks/guard.js", "line": 1, "severity": "P1", "refuted": False, "rationale": "flips default"}]
                        if "Strongest-lever" in role
                        else []
                    ),
                }

            async def fake_parallel(items, fn):
                return [await fn(item) for item in items]

            res = asyncio.run(
                self.wf.run_review(
                    {"target": "feat-x", "scratch_root": str(scratch_root)},
                    phase_fn=phases.append,
                    log_fn=logs.append,
                    agent_fn=fake_agent,
                    parallel_fn=fake_parallel,
                    cwd=str(repo_dir),
                )
            )
            self.assertEqual(res["verdict"], "DIRTY")
            self.assertEqual(res["touched_domains"], ["security"])
            self.assertEqual(res["rounds"], {"enabled": False, "reason": "target is not a PR"})
            self.assertEqual(len(res["findings"]), 1)
            self.assertEqual(phases, ["Collect", "Lenses", "Judge"])

            # Path target on clean working tree (falls back to git log -p -1)
            res_path = asyncio.run(
                self.wf.run_review(
                    {"target": "hooks/guard.js", "scratch_root": str(scratch_root)},
                    phase_fn=lambda _: None,
                    log_fn=lambda *_: None,
                    agent_fn=fake_agent,
                    parallel_fn=fake_parallel,
                    cwd=str(repo_dir),
                )
            )
            self.assertEqual(res_path["verdict"], "DIRTY")
            self.assertEqual(res_path["touched_domains"], ["security"])


if __name__ == "__main__":
    unittest.main()
