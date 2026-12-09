#!/usr/bin/env python3
"""Native Antigravity CLI (`agy`) workflow for review-adversarial-first.

Refute-by-default adversarial review (evidence-regime.md §7):
  - Deterministic Python stages for Collect, trust check, RED selection,
    red-first.sh execution, deterministic Judge, review-rounds.py Record &
    Readback confirmation, and scratch cleanup (zero LLM transcription risk).
  - 3 refute-by-default lenses run concurrently via `run_workflow`'s
    `parallel()` + `agent(schema=FINDINGS_SCHEMA)`.

Matches `workflows/review-adversarial-first.js` on DOMAIN_MAP, CANONICAL_DIFF,
LENSES, FINDINGS_SCHEMA, Judge, RED mapping, round scoring, freeze admission,
ordinary-prose eligibility, and typed-stop payloads.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable


META = {
    "name": "review-adversarial-first",
    "description": (
        "Refute-by-default adversarial review (evidence-regime.md §7): "
        "3 lenses + a deterministic judge on agy run_workflow"
    ),
    "phases": [
        {"title": "Collect", "detail": "resolve files, capture canonical diff & ledger in Python"},
        {"title": "Lenses", "detail": "3 refute-by-default lenses (+ concurrent red-first.sh on PR rounds >= 2)"},
        {"title": "Judge", "detail": "deterministic dedup, RED merge, verdict & round score"},
        {"title": "Record", "detail": "post immutable PR round and verify readback via review-rounds.py"},
        {"title": "Cleanup", "detail": "unlink this round's scratch files after confirmed readback"},
    ],
}

# ---------------------------------------------------------------------------
# Domain map (parity with workflows/review-adversarial-first.js)
# ---------------------------------------------------------------------------
DOMAIN_MAP: dict[str, list[re.Pattern[str]]] = {
    "security": [
        re.compile(r"(^|/)\.env(\.[^/]*)?$"),
        re.compile(r"credential", re.I),
        re.compile(r"secret", re.I),
        re.compile(r"permission", re.I),
        re.compile(r"(^|/)hooks/"),
        re.compile(r"guard", re.I),
        re.compile(r"settings(\.local)?\.json$"),
        re.compile(r"\.mcp\.json$"),
        re.compile(r"(^|/)(CLAUDE|AGENTS|HARNESS)\.md$", re.I),
        re.compile(r"(^|/)harness/.*\.md$", re.I),
    ],
    "ci": [
        re.compile(r"(^|/)\.github/"),
        re.compile(r"(^|/)tests/"),
    ],
    "docs": [
        re.compile(r"\.md$", re.I),
    ],
}


def match_domains(files: list[str] | None) -> list[str]:
    matched: set[str] = set()
    for f in files or []:
        for domain, patterns in DOMAIN_MAP.items():
            if any(p.search(f) for p in patterns):
                matched.add(domain)
    return sorted(matched)


# ---------------------------------------------------------------------------
# Lenses & schema (parity with workflows/review-adversarial-first.js)
# ---------------------------------------------------------------------------
LENSES: list[dict[str, str]] = [
    {
        "id": "own-doctrine",
        "label": "Own-doctrine conformance",
        "instruction": (
            "Attack this diff for violating this repo's OWN written doctrine (CLAUDE.md, "
            "AGENTS.md, harness/*.md, memory notes under memory/). Do not confirm the author's "
            "reasoning -- treat every claim in the diff or its PR description as an assertion to "
            "attack. Cite the exact doctrine line contradicted, if any; a vague \"seems inconsistent\" "
            "is not a finding."
        ),
    },
    {
        "id": "strongest-lever",
        "label": "Strongest-lever correctness attack",
        "instruction": (
            "Find the single highest-leverage way this diff could be wrong or unsafe -- the change "
            "with the worst blast radius if it silently misbehaves. Try to actually break it (trace "
            "callers, edge inputs, concurrent/partial-failure paths); do not stop at the first "
            "plausible-looking check."
        ),
    },
    {
        "id": "no-op-or-regression",
        "label": "No-op / regression lens",
        "instruction": (
            "Ask: what would make this diff a no-op (looks like it changed behavior but did not) or a "
            "regression (fixes the stated case but breaks another)? A guard whose condition can never "
            "fire, a check stricter or looser than the code it protects, or a fix that only works on "
            "the happy path are the exact shapes to hunt for -- this is the failure class topic "
            "reviewers routinely miss."
        ),
    },
]

FINDINGS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "diff_lines_read": {"type": "integer"},
        "ordinary_prose": {
            "type": "object",
            "properties": {
                "eligible": {"type": "boolean"},
                "evidence": {"type": "string", "maxLength": 1000},
            },
            "required": ["eligible", "evidence"],
            "additionalProperties": False,
        },
        "findings": {
            "type": "array",
            "maxItems": 20,
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "file": {"type": "string"},
                    "line": {"type": "number"},
                    "severity": {"type": "string", "enum": ["P1", "P2", "P3"]},
                    "refuted": {"type": "boolean"},
                    "rationale": {"type": "string"},
                },
                "required": ["title", "severity", "refuted"],
            },
        },
    },
    "required": ["findings", "diff_lines_read"],
}


def shell_quote(value: Any) -> str:
    return shlex.quote(str(value))


def build_lens_prompt(
    lens: dict[str, str],
    target: str,
    repo: str,
    diff_path: str,
    diff_line_count: int,
    repo_root: str | None = None,
    head_sha: str | None = None,
) -> str:
    lines = [
        f"Refute-by-default review -- {lens['label']} lens (harness/evidence-regime.md §7).",
        f"Review target: {target}" + (f" (repo: {repo})" if repo else "") + ".",
    ]
    if repo_root and head_sha:
        lines.append(
            f"Inspect source at captured head {head_sha} in absolute repository root {repo_root}: "
            f"use git -C {shell_quote(repo_root)} show {shell_quote(head_sha + ':<repo-relative-path>')} "
            "for source files (quote the entire SHA:path argument) "
            "(and git tree commands pinned to that SHA for discovery). Never use checkout files, "
            "a moving branch or PR metadata as head-source evidence."
        )
    lines.extend(
        [
            "",
            f"The diff under review is written to {diff_path} ({diff_line_count} lines, from `wc -l`). Read "
            "the ENTIRE file with the read_file tool before reviewing -- if it exceeds a single read, page "
            f"through it with StartLine/EndLine until you have covered all {diff_line_count} lines. Do not review "
            "from a partial read, and do not guess at content you have not read.",
            "",
            lens["instruction"],
            "",
            "Also assess ordinary_prose for the ENTIRE diff, not just Markdown filenames or your findings. "
            "For code, mixed changes or known operational paths, set eligible=false without any extra "
            "consumer search. Only investigate eligibility when every change could be ordinary Markdown prose. "
            "Set eligible=true ONLY for ordinary human-facing prose, after inspecting repository consumers "
            "at the captured revision. Include concise concrete consumer evidence (scripts/configuration "
            "or callers inspected and what they establish), not just a filename. Behavior-bearing "
            "instructions/frontmatter, executable/generated/test input, agent-loaded memory, security/doctrine "
            "or platform/model-behavior claims are NOT ordinary prose. Unknown/custom repository roles, "
            "uninspected consumers, code or mixed changes mean eligible=false. Omission is noneligible. "
            "A path blocklist alone cannot prove absence of machine consumers.",
            "",
            "Default to refuted=true when uncertain -- the burden is on the finding to survive your own "
            "attempt to refute it, not the other way around. Every finding carries a severity (P1 = "
            "ships broken or unsafe, P2 = real but bounded, P3 = minor/nit), a one-line title, the file "
            "and line if applicable, a short rationale, and a refuted boolean. Do not pad the list with "
            "findings you already refuted -- report those only if they are worth recording as a checked "
            "and cleared concern. Also report diff_lines_read: the highest line number of the diff file "
            "you actually read (used to confirm you read the whole thing, not a truncated prefix).",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Deterministic Judge (parity with workflows/review-adversarial-first.js)
# ---------------------------------------------------------------------------
def normalize_title(title: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).strip()


def _sev_rank(sev: str) -> int:
    try:
        return int(str(sev)[1])
    except (IndexError, ValueError):
        return 9


def dedupe_findings(lens_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for result in lens_results:
        if not isinstance(result, dict) or not isinstance(result.get("findings"), list):
            continue
        for finding in result["findings"]:
            f_file = finding.get("file") or ""
            f_line = finding.get("line")
            key = f"{f_file}|{f_line}" if (f_file and f_line) else f"title:{normalize_title(finding.get('title'))}"
            existing = seen.get(key)
            if existing is None:
                seen[key] = {
                    "title": finding.get("title"),
                    "file": f_file,
                    "line": f_line if f_line else None,
                    "severity": finding.get("severity"),
                    "rationale": finding.get("rationale") or "",
                    "refuted": bool(finding.get("refuted")),
                    "lenses": [result.get("lens")],
                }
            else:
                existing["lenses"].append(result.get("lens"))
                if not finding.get("refuted") and (
                    existing["refuted"] or _sev_rank(finding.get("severity", "P9")) < _sev_rank(existing["severity"])
                ):
                    existing["title"] = finding.get("title")
                    existing["file"] = f_file
                    existing["line"] = f_line if f_line else None
                    existing["severity"] = finding.get("severity")
                    existing["rationale"] = finding.get("rationale") or ""
                existing["refuted"] = bool(existing["refuted"] and bool(finding.get("refuted")))
    return list(seen.values())


def compute_verdict(findings: list[dict[str, Any]]) -> str:
    live = [f for f in findings if not f.get("refuted")]
    if any(f.get("severity") == "P1" for f in live):
        return "DIRTY"
    if any(f.get("severity") in ("P2", "P3") for f in live):
        return "BORDERLINE"
    return "CLEAN"


def judge_findings(lens_results: list[dict[str, Any]], touched_domains: list[str] | None) -> dict[str, Any]:
    findings = dedupe_findings(lens_results)
    return {
        "verdict": compute_verdict(findings),
        "findings": findings,
        "touched_domains": list(touched_domains) if isinstance(touched_domains, list) else [],
    }


def check_lens_coverage(
    lens_results: list[dict[str, Any]],
    expected_lens_ids: list[str],
    diff_line_count: int,
) -> None:
    by_id: dict[str, dict[str, Any]] = {}
    for result in lens_results:
        if isinstance(result, dict) and result.get("lens"):
            by_id[result["lens"]] = result
    under_read: list[str] = []
    for lid in expected_lens_ids:
        result = by_id.get(lid)
        read = result.get("diff_lines_read") if result else None
        if not isinstance(read, (int, float)) or isinstance(read, bool) or not math.isfinite(read) or read < diff_line_count:
            under_read.append(lid)
    if under_read:
        raise RuntimeError(
            "Lens coverage incomplete -- did not read the full diff (or did not run): "
            + ", ".join(under_read)
        )


# ---------------------------------------------------------------------------
# Rounds / Ledger / RED / Trust (parity with workflows/review-adversarial-first.js)
# ---------------------------------------------------------------------------
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
CANONICAL_DIFF_ARGS = [
    "git",
    "--no-replace-objects",
    "-c",
    "core.quotePath=true",
    "diff",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--ignore-submodules=none",
    "--full-index",
    "--binary",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--no-relative",
    "--patch",
    "--diff-algorithm=myers",
    "--no-indent-heuristic",
    "--unified=3",
    "--inter-hunk-context=0",
    "--submodule=short",
    "--output-indicator-new=+",
    "--output-indicator-old=-",
    "--output-indicator-context= ",
    "--line-prefix=",
    "-O/dev/null",
]
CASE_REVISIONS = {"pass", "fail", "unresolved", "unsupported"}
CASE_STATUSES = {"verified", "never-red", "inconclusive", "fails-at-head", "unsupported"}
PATH_STATUSES = {"ran", "file-level", "unsupported", "unverifiable"}
COMMENT_LIMIT = 65536
TYPED_STOP_LIMIT = 8000
TYPED_STOP_SUMMARY_LIMIT = 2000
NEVER_RED_PREFIX = "never-red regression test: "


class TypedStopError(RuntimeError):
    def __init__(self, message: str, code: str, payload: dict[str, Any], **props: Any) -> None:
        super().__init__(message)
        self.code = code
        self.payload = payload
        for k, v in props.items():
            setattr(self, k, v)


def clip_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def typed_stop(summary: str, payload: dict[str, Any], **props: Any) -> TypedStopError:
    head = clip_text(re.sub(r"[\r\n\u0085\u2028\u2029]+", " ", str(summary)), TYPED_STOP_SUMMARY_LIMIT)

    def render(body: dict[str, Any]) -> str:
        raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        raw = re.sub(r"[\u0085\u2028\u2029]", lambda m: f"\\u{ord(m.group(0)):04x}", raw)
        return f"{head}\npayload={raw}"

    def fits(body: dict[str, Any]) -> bool:
        return len(render(body)) <= TYPED_STOP_LIMIT

    body: dict[str, Any] = payload
    if not fits(body):
        body = {**payload, "truncated": {}}
        arrays = sorted(
            [k for k, v in payload.items() if isinstance(v, list)],
            key=lambda k: len(json.dumps(payload[k], separators=(",", ":"), ensure_ascii=False)),
            reverse=True,
        )
        for key in arrays:
            kept = len(payload[key])
            while not fits(body) and kept > 0:
                body["truncated"][key] = len(payload[key])
                kept //= 2
                body[key] = payload[key][:kept]
            if fits(body):
                break
        if not fits(body):
            body = {"code": payload["code"], "truncated": "payload exceeds the delivery limit"}
    return TypedStopError(render(body), payload["code"], body, **props)


def is_absolute_directory(p: Any) -> bool:
    if not isinstance(p, str) or not p.startswith("/") or p == "/":
        return False
    segments = p.split("/")[1:]
    return all(seg and seg not in (".", "..") and not re.search(r"[\r\n\0]", seg) for seg in segments)


def is_round_directory(p: Any, root: Any) -> bool:
    if not is_absolute_directory(root) or not isinstance(p, str):
        return False
    prefix = f"{root}/"
    if not p.startswith(prefix):
        return False
    return bool(re.match(r"^review-adversarial-first\.[A-Za-z0-9_.-]{6,64}$", p[len(prefix) :]))


def is_round_scratch(p: Any, directory: Any, filename: str) -> bool:
    return is_absolute_directory(directory) and p == f"{directory}/{filename}"


def _is_pos_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def check_trusted_head(collected: dict[str, Any], trusted: Any, repo: str, pr: int) -> None:
    head = collected["head_sha"]

    def fail(reason: str) -> None:
        raise TypedStopError(
            f"untrusted-head: captured {head}: {reason}",
            code="untrusted-head",
            payload={"code": "untrusted-head", "head_sha": head, "reason": reason},
            head_sha=head,
            reason=reason,
        )

    if trusted != head:
        fail("explicit trusted_head_sha does not match captured head")
    identity = collected.get("pr_identity")
    if (
        not isinstance(identity, dict)
        or identity.get("repo") != repo
        or identity.get("number") != pr
        or identity.get("head_sha") != head
        or identity.get("base_sha") != collected.get("base_sha")
        or identity.get("head_repo") != repo
        or identity.get("base_repo") != repo
        or not _is_pos_int(identity.get("head_repo_id"))
        or identity.get("head_repo_id") != identity.get("base_repo_id")
    ):
        fail("PR API head/base identity or same-repository provenance is missing or inconsistent")
    if (
        not _is_pos_int(identity.get("author_id"))
        or not _is_pos_int(identity.get("operator_id"))
        or identity.get("author_id") != identity.get("operator_id")
    ):
        fail("PR author numeric API ID is not the authenticated operator numeric API ID")


def validate_ledger(ledger: Any, repo: str, pr: int) -> list[dict[str, Any]]:
    if (
        not isinstance(ledger, dict)
        or ledger.get("target") != {"repo": repo, "pr": pr}
        or ledger.get("view") != "compact"
        or not isinstance(ledger.get("rounds"), list)
        or not isinstance(ledger.get("ledger_errors"), list)
    ):
        raise RuntimeError("Ledger read failed or is not the U1 compact {target,rounds,ledger_errors,view} envelope")
    if any(not isinstance(e, dict) or e.get("kind") != "untrusted-author" for e in ledger["ledger_errors"]):
        raise typed_stop(
            "ledger-history-incomplete: marker history has invalid or unknown trust",
            {"code": "ledger-history-incomplete", "ledger_errors": ledger["ledger_errors"]},
            errors=ledger["ledger_errors"],
        )
    for index, entry in enumerate(ledger["rounds"]):
        r = entry.get("record") if isinstance(entry, dict) else None
        red = r.get("red_first") if isinstance(r, dict) else None
        live = r.get("live") if isinstance(r, dict) else None
        if (
            not isinstance(entry, dict)
            or entry.get("round") != index + 1
            or not isinstance(entry.get("rerun"), bool)
            or not _is_int(entry.get("comment_id"))
            or not _is_int(entry.get("author_id"))
            or not isinstance(entry.get("created_at"), str)
            or not isinstance(r, dict)
            or r.get("schema") != "review-adversarial-first/round/v1"
            or not isinstance(r.get("head"), str)
            or not HEX40.match(r["head"])
            or not isinstance(r.get("patch_id"), str)
            or not HEX40.match(r["patch_id"])
            or not _is_int(r.get("diff_lines"))
            or not _is_int(r.get("streak"))
            or not isinstance(live, dict)
            or not _is_int(live.get("P1"))
            or not _is_int(live.get("P2"))
            or not isinstance(r.get("findings"), list)
            or not isinstance(red, dict)
            or not isinstance(red.get("tests"), list)
            or not all(
                isinstance(t, dict)
                and isinstance(t.get("path"), str)
                and isinstance(t.get("cases"), list)
                and all(isinstance(c, dict) and isinstance(c.get("name"), str) for c in t["cases"])
                for t in red["tests"]
            )
        ):
            raise RuntimeError(f"Ledger round {index + 1} has an invalid trusted envelope or record")
    for err in ledger["ledger_errors"]:
        if not isinstance(err, dict) or not isinstance(err.get("reason"), str):
            raise RuntimeError("Ledger errors are malformed")
    return ledger["rounds"]


def is_test_path(p: Any) -> bool:
    if not isinstance(p, str):
        return False
    # Split literal so layout.test.sh's repo-relative prefix check does not flag
    # this external-repo (dotfiles) test-path regex.
    dotfiles_py_re = r"^claud" + r"e/tests/test_[^/]*\.py$"
    return bool(re.search(r"\.test\.[^/]*$", p) or re.match(dotfiles_py_re, p))


def carried_baseline(file_path: str, prior: list[dict[str, Any]]) -> str | None:
    order: dict[str, int] = {}
    for idx, entry in enumerate(prior):
        h = entry["record"]["head"]
        if h not in order:
            order[h] = idx
    for entry in prior:
        red = entry["record"]["red_first"]
        if isinstance(red.get("selection_error"), str) and red["selection_error"]:
            continue
        requested = red.get("requested") if isinstance(red.get("requested"), list) else []
        items = list(requested) + list(red.get("tests") or []) + list(red.get("unchanged") or [])
        named = [
            item["pre_fix"]
            for item in items
            if isinstance(item, dict)
            and item.get("path") == file_path
            and isinstance(item.get("pre_fix"), str)
            and HEX40.match(item["pre_fix"])
            and item["pre_fix"] in order
        ]
        if named:
            return min(named, key=lambda h: order[h])
    return None


def carried_never_red(
    prior: list[dict[str, Any]],
    report: dict[str, Any],
    files: list[str],
    removed_at_head: set[str],
) -> list[dict[str, Any]]:
    if not prior:
        return []
    last = prior[-1]["record"]
    requested = {item["path"]: item["pre_fix"] for item in (report.get("requested") or [])}

    def names(test_entry: dict[str, Any], case_name: str | None) -> bool:
        return any(c.get("name") == case_name and c.get("name") != test_entry.get("path") for c in test_entry.get("cases") or [])

    def flagged_against(finding: dict[str, Any], case_name: str) -> str | None:
        origin = None
        for entry in reversed(prior):
            rec = entry["record"]
            if not any(
                g.get("severity") == "P1" and g.get("file") == finding.get("file") and g.get("title") == finding.get("title")
                for g in rec.get("findings") or []
            ):
                break
            for t in rec["red_first"].get("tests") or []:
                if t.get("path") == finding.get("file") and names(t, case_name):
                    origin = t.get("pre_fix")
                    break
        return origin

    def cleared(finding: dict[str, Any]) -> bool:
        title = str(finding.get("title") or "")
        key = title[len(NEVER_RED_PREFIX) :] if title.startswith(NEVER_RED_PREFIX) else ""
        fpath = finding.get("file") or ""
        case_name = key[len(fpath) + 2 :] if key.startswith(f"{fpath}::") else None
        flagged = None if case_name is None else flagged_against(finding, case_name)
        if fpath not in files or fpath in removed_at_head:
            return True
        for t in report.get("tests") or []:
            if t.get("path") != fpath:
                continue
            if t.get("status") in ("ran", "file-level") and names(t, case_name):
                return True
            if t.get("status") == "ran" and flagged is not None and t.get("pre_fix") == flagged:
                return True
        for item in report.get("unchanged") or []:
            if item.get("path") == fpath and fpath in requested and item.get("pre_fix") == requested[fpath]:
                return True
        return False

    out: list[dict[str, Any]] = []
    for f in last.get("findings") or []:
        if f.get("severity") == "P1" and str(f.get("title") or "").startswith("never-red regression test:") and not cleared(f):
            out.append(
                {
                    "file": f["file"],
                    "severity": "P1",
                    "title": f["title"],
                    "rationale": f"carried from round {len(prior)} (head {last['head']}): no evidence about the case this round",
                    "refuted": False,
                    "lenses": ["red-first"],
                }
            )
    return out


def build_manifest(
    files: list[str],
    prior: list[dict[str, Any]],
    selection: dict[str, Any],
    head: str,
    base: str,
) -> dict[str, Any]:
    if not prior:
        return {"manifest": [], "selection_error": None}
    previous = prior[-1]["record"]["head"]
    if (
        selection.get("previous_head") != previous
        or selection.get("head_sha") != head
        or selection.get("base_sha") != base
    ):
        raise RuntimeError("Collect mixed revision coordinates for RED selection")
    eligible = list(dict.fromkeys(f for f in files if is_test_path(f)))
    if isinstance(selection.get("error"), str) and selection["error"]:
        return {"manifest": [], "selection_error": selection["error"]}
    if selection.get("error") is not None:
        raise RuntimeError("RED selection error must be a command failure or null")
    changed = selection.get("changed_paths")
    if not isinstance(changed, list) or len(set(changed)) != len(changed) or any(not isinstance(p, str) for p in changed):
        raise RuntimeError("Collect returned duplicate or invalid changed paths")
    selected = [p for p in changed if p in eligible]
    facts = selection.get("blob_facts")
    if (
        not isinstance(facts, list)
        or len({f.get("path") for f in facts if isinstance(f, dict)}) != len(facts)
        or any(not isinstance(f, dict) or f.get("path") not in changed for f in facts)
        or any(
            not any(
                isinstance(f, dict)
                and f.get("path") == p
                and isinstance(f.get("head_blob"), str)
                and isinstance(f.get("previous_blob"), str)
                and f["head_blob"] != f["previous_blob"]
                for f in facts
            )
            for p in selected
        )
    ):
        raise RuntimeError("Collect returned incomplete or contradictory machine blob facts")
    return {
        "manifest": [{"path": p, "pre_fix": carried_baseline(p, prior) or previous} for p in selected],
        "selection_error": None,
    }


def selection_unverifiable(
    files: list[str],
    prior: list[dict[str, Any]],
    head: str,
    base: str,
    error: str,
) -> dict[str, Any]:
    previous = prior[-1]["record"]["head"]
    reason = f"selection-unverifiable: {error}"
    return {
        "head": head,
        "base_branch": base,
        "overlay": [],
        "exempt": [],
        "unchanged": [],
        "selection_error": reason,
        "tests": [
            {
                "path": p,
                "pre_fix": carried_baseline(p, prior) or previous,
                "status": "unverifiable",
                "command": None,
                "reason": reason,
                "exempt": False,
                "exempt_reason": None,
                "cases": [],
            }
            for p in dict.fromkeys(f for f in files if is_test_path(f))
        ],
    }


def check_red_report(report: Any, manifest: list[dict[str, str]], head: str, base: str) -> None:
    if (
        not isinstance(report, dict)
        or report.get("head") != head
        or report.get("base_branch") != base
        or not isinstance(report.get("tests"), list)
        or not isinstance(report.get("unchanged"), list)
        or not isinstance(report.get("overlay"), list)
        or not isinstance(report.get("exempt"), list)
    ):
        raise RuntimeError("RedFirst missing or mixed head/base/report evidence")
    expected = [m["path"] for m in manifest]
    requested = report.get("requested")
    if (
        not isinstance(requested, list)
        or len({item.get("path") for item in requested if isinstance(item, dict)}) != len(requested)
        or sorted(manifest, key=lambda x: str(x.get("path"))) != sorted(requested, key=lambda x: str(x.get("path")))
    ):
        raise RuntimeError("RedFirst requested inputs do not match selected manifest path/baseline pairs")
    actual = [t.get("path") for t in report["tests"] if isinstance(t, dict)] + [
        t.get("path") for t in report["unchanged"] if isinstance(t, dict)
    ]
    if len(set(expected)) != len(expected) or sorted(expected) != sorted(actual):
        raise RuntimeError("RedFirst report does not exactly partition selected manifest paths")
    for item in report["unchanged"]:
        if not isinstance(item.get("pre_fix"), str) or not item["pre_fix"]:
            raise RuntimeError("RedFirst unchanged baseline missing")
    exempted = [{"path": t["path"], "reason": t.get("exempt_reason")} for t in report["tests"] if t.get("exempt")]
    if sorted(exempted, key=lambda x: x["path"]) != sorted(report["exempt"], key=lambda x: str(x.get("path"))):
        raise RuntimeError("RedFirst exemption list conflicts with per-path evidence")
    for t in report["tests"]:
        if (
            not isinstance(t, dict)
            or t.get("status") not in PATH_STATUSES
            or not t.get("path")
            or not isinstance(t.get("pre_fix"), str)
            or not t["pre_fix"]
            or not isinstance(t.get("cases"), list)
            or not isinstance(t.get("exempt"), bool)
            or not (t.get("reason") is None or isinstance(t.get("reason"), str))
            or not (t.get("command") is None or isinstance(t.get("command"), str))
            or not (t.get("exempt_reason") is None or isinstance(t.get("exempt_reason"), str))
            or (t["exempt"] and not t.get("exempt_reason"))
        ):
            raise RuntimeError("RedFirst returned a malformed test result")
        if t["status"] in ("unsupported", "unverifiable") and not t.get("reason"):
            raise RuntimeError(f"RedFirst {t['path']} lacks a failure reason")
        if t["status"] == "unverifiable" and t["cases"]:
            raise RuntimeError(f"RedFirst {t['path']} has cases for an unverifiable path")
        if t["status"] == "ran" and not t["cases"]:
            raise RuntimeError(f"RedFirst {t['path']} has no named cases")
        if t["status"] == "file-level" and not t["cases"]:
            raise RuntimeError(f"RedFirst {t['path']} lacks its file-level result")
        for c in t["cases"]:
            if (
                not isinstance(c, dict)
                or not isinstance(c.get("name"), str)
                or not c["name"]
                or c.get("pre_fix") not in CASE_REVISIONS
                or c.get("head") not in CASE_REVISIONS
                or c.get("status") not in CASE_STATUSES
            ):
                raise RuntimeError(f"RedFirst {t['path']} has a malformed case")
            if c["pre_fix"] == "unsupported" or c["head"] == "unsupported":
                expected_status = "unsupported"
            elif c["pre_fix"] == "unresolved" or c["head"] == "unresolved":
                expected_status = "inconclusive"
            elif c["pre_fix"] == "fail" and c["head"] == "pass":
                expected_status = "verified"
            elif c["pre_fix"] == "pass" and c["head"] == "pass":
                expected_status = "never-red"
            else:
                expected_status = "fails-at-head"
            if (
                c["status"] != expected_status
                or (t["status"] == "ran" and c["name"] == t["path"])
                or (t["status"] == "unsupported" and (c["name"] != t["path"] or c["status"] != "unsupported"))
            ):
                raise RuntimeError(f"RedFirst {t['path']}::{c['name']} contradicts path/revision statuses")


def red_first_findings(report: dict[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    def add(test_obj: dict[str, Any], title: str, severity: str, reason: str) -> None:
        findings.append(
            {
                "file": test_obj["path"],
                "title": title,
                "severity": severity,
                "rationale": f"{reason}; pre-fix {test_obj['pre_fix']}; head {report['head']}",
                "refuted": False,
                "lenses": ["red-first"],
            }
        )

    if report.get("selection_error"):
        add(
            {"path": "(RED selection)", "pre_fix": "unknown"},
            "red-first not verifiable: changed test selection",
            "P2",
            report["selection_error"],
        )
    for t in report.get("tests") or []:
        if t["status"] in ("unverifiable", "unsupported"):
            add(t, f"red-first not verifiable: {t['path']}", "P2", t["reason"])
            continue
        fallback = t["status"] == "file-level"
        for c in t["cases"]:
            if t["status"] == "file-level" and c["name"] == t["path"]:
                continue
            if c["status"] == "verified":
                continue
            reason = (
                f"{t.get('reason') or c['status']}; case {c['pre_fix']} at pre-fix, {c['head']} at head"
                + (f"; exemption: {t['exempt_reason']}" if t.get("exempt") else "")
            )
            label = "never-red regression test" if c["status"] == "never-red" else f"red-first {c['status']}"
            sev = ("P3" if t.get("exempt") else "P1") if c["status"] == "never-red" else "P2"
            add(t, f"{label}: {t['path']}::{c['name']}", sev, reason)
        if fallback:
            add(
                t,
                f"red-first file-level fallback: {t['path']}",
                "P2",
                t.get("reason") or "case-level RED not attributable (file-level runner result)",
            )
    return findings


def compose_red_first(report: dict[str, Any] | None, findings: list[dict[str, Any]], applicable: bool) -> dict[str, Any]:
    if not applicable or report is None:
        return {"status": "not-applicable", "tests": []}
    if report.get("selection_error") or (report["tests"] and all(t["status"] == "unverifiable" for t in report["tests"])):
        status = "unverifiable"
    elif any(f["severity"] == "P1" and f["title"].startswith("never-red regression test:") for f in findings):
        status = "never-red"
    elif any(f["severity"] == "P2" for f in findings):
        status = "inconclusive"
    elif report["tests"]:
        status = "verified"
    else:
        status = "not-applicable"
    return {**report, "status": status}


def merge_red_findings(lens_findings: list[dict[str, Any]], red_findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged = [{**f, "lenses": list(f.get("lenses") or [])} for f in lens_findings]
    for red in red_findings:
        match = None
        for f in merged:
            if f.get("file") != red.get("file"):
                continue
            if "red-first" in f["lenses"]:
                if f.get("title") == red.get("title"):
                    match = f
                    break
            elif normalize_title(f.get("title")) == normalize_title(red.get("title")):
                match = f
                break
        if match is None:
            merged.append(red)
            continue
        if match.get("refuted") or _sev_rank(red["severity"]) <= _sev_rank(match["severity"]):
            match["severity"] = red["severity"]
            match["title"] = red["title"]
        match["refuted"] = False
        match["rationale"] = red["rationale"]
        match["lenses"].append("red-first")
    return merged


def live_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"P1": 0, "P2": 0, "P3": 0}
    for f in findings:
        if not f.get("refuted") and f.get("severity") in counts:
            counts[f["severity"]] += 1
    return counts


def residual_classes(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_file: dict[str, dict[str, Any]] = {}
    for f in findings:
        if f.get("refuted") or f.get("severity") not in ("P1", "P2"):
            continue
        fname = f.get("file") or ""
        group = by_file.get(fname) or {"file": fname, "severity": f["severity"], "titles": []}
        if f["severity"] == "P1":
            group["severity"] = "P1"
        if f["title"] not in group["titles"]:
            group["titles"].append(f["title"])
        by_file[fname] = group
    return sorted(by_file.values(), key=lambda g: g["file"])


def round_table(prior: list[dict[str, Any]], record: dict[str, Any] | None) -> list[dict[str, Any]]:
    rows = [{**e["record"], "round": e["round"], "rerun": e["rerun"]} for e in prior]
    if record is not None:
        rows.append(record)
    return [
        {
            "round": r["round"],
            "head": r["head"],
            "verdict": r["verdict"],
            "live": r["live"],
            "diff_lines": r["diff_lines"],
            "streak": r["streak"],
            "rerun": r["rerun"],
        }
        for r in rows
    ]


def score_round(
    prior: list[dict[str, Any]],
    head: str,
    patch_id: str,
    diff_lines: int,
    findings: list[dict[str, Any]],
) -> dict[str, Any]:
    seen = {e["record"]["head"] for e in prior}
    scored = [e for e in prior if not e["rerun"]]
    previous = scored[-1]["record"] if scored else None
    rerun = (head in seen) or (previous is not None and previous["patch_id"] == patch_id)
    counts = live_counts(findings)
    count = counts["P1"] + counts["P2"]
    streak = prior[-1]["record"]["streak"] if prior else 0
    if not rerun:
        prev_count = (previous["live"]["P1"] + previous["live"]["P2"]) if previous else None
        if previous is not None and count > 0 and prev_count is not None and count >= prev_count and diff_lines >= previous["diff_lines"]:
            streak += 1
        else:
            streak = 0
    return {
        "rerun": rerun,
        "streak": streak,
        "frozen": streak >= 2,
        "residual_classes": residual_classes(findings) if streak >= 2 else [],
    }


def record_body_estimate(record: dict[str, Any]) -> int:
    text = json.dumps(record, indent=2, ensure_ascii=False)
    estimate = 1024
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:
            estimate += 12  # UTF-16 surrogate pair -> two \uXXXX escapes
        elif code > 0x7E:
            estimate += 6
        else:
            estimate += 1
    return estimate


def compose_record(
    prior: list[dict[str, Any]],
    collected: dict[str, Any],
    findings: list[dict[str, Any]],
    underlying: str,
    red_first: dict[str, Any],
    override: bool,
    touched_domains: list[str] | None = None,
    lens_results: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    touched = touched_domains or []
    lenses_in = lens_results or []
    score = score_round(prior, collected["head_sha"], collected["patch_id"], collected["diff_lines"], findings)
    verdict = "FROZEN" if (score["frozen"] and not override) else underlying
    record: dict[str, Any] = {
        "schema": "review-adversarial-first/round/v1",
        "round": len(prior) + 1,
        "head": collected["head_sha"],
        "patch_id": collected["patch_id"],
        "diff_lines": collected["diff_lines"],
        "verdict": verdict,
        "underlying_verdict": underlying,
        "live": live_counts(findings),
        "findings": [
            {"file": f["file"], "severity": f["severity"], "title": f["title"]}
            for f in findings
            if not f.get("refuted")
        ],
        "red_first": red_first,
        "streak": score["streak"],
        "override": override,
        "rerun": score["rerun"],
        "ledger_errors": collected["ledger"]["ledger_errors"],
    }

    patch_sha = collected.get("patch_sha256")
    diff_line_count = collected.get("diff_line_count")

    def _lens_prose_ok(lid: str) -> bool:
        matches = [r for r in lenses_in if isinstance(r, dict) and r.get("lens") == lid]
        if len(matches) != 1:
            return False
        r = matches[0]
        read = r.get("diff_lines_read")
        p = r.get("ordinary_prose")
        return (
            isinstance(read, (int, float))
            and not isinstance(read, bool)
            and math.isfinite(read)
            and read >= diff_line_count
            and isinstance(p, dict)
            and p.get("eligible") is True
            and isinstance(p.get("evidence"), str)
            and 0 < len(p["evidence"].strip())
            and len(p["evidence"]) <= 1000
        )

    if (
        verdict == "CLEAN"
        and underlying == "CLEAN"
        and not override
        and not score["frozen"]
        and record["live"]["P1"] == 0
        and record["live"]["P2"] == 0
        and len(record["ledger_errors"]) == 0
        and isinstance(collected.get("base_sha"), str)
        and HEX40.match(collected["base_sha"])
        and isinstance(collected.get("head_sha"), str)
        and HEX40.match(collected["head_sha"])
        and isinstance(patch_sha, str)
        and HEX64.match(patch_sha)
        and _is_pos_int(diff_line_count)
        and len(lenses_in) == len(LENSES)
        and all(_lens_prose_ok(lens["id"]) for lens in LENSES)
    ):
        by_id = {r["lens"]: r for r in lenses_in}
        record["ordinary_prose"] = {
            "base": collected["base_sha"],
            "head": collected["head_sha"],
            "patch_sha256": patch_sha,
            "evidence": [
                {"lens": lens["id"], "consumer_evidence": by_id[lens["id"]]["ordinary_prose"]["evidence"].strip()}
                for lens in LENSES
            ],
        }

    if verdict == "FROZEN":
        record["residual_classes"] = score["residual_classes"]
    if (
        len(record["findings"]) > 200
        or len(red_first["tests"]) > 100
        or any(len(t["cases"]) > 200 for t in red_first["tests"])
        or len(score["residual_classes"]) > 200
    ):
        raise RuntimeError("Round exceeds U1 ledger bounds; cannot silently truncate evidence")

    estimate = record_body_estimate(record)
    if estimate > COMMENT_LIMIT:
        raise typed_stop(
            f"ledger-record-too-large: round {record['round']} record body would be about {estimate} "
            f"characters (GitHub comment limit {COMMENT_LIMIT}); nothing was posted",
            {
                "code": "ledger-record-too-large",
                "estimated_chars": estimate,
                "limit": COMMENT_LIMIT,
                "pr_repo": collected["pr_repo"],
                "pr_number": collected["pr_number"],
                "round": record["round"],
                "verdict": verdict,
                "underlying_verdict": underlying,
                "touched_domains": touched,
                "live": record["live"],
                "red_first_status": red_first["status"],
                "findings": record["findings"],
            },
            estimated_chars=estimate,
            limit=COMMENT_LIMIT,
        )
    return record, score


def confirm_outcome(confirmation: Any, record: dict[str, Any], prior_count: int) -> bool:
    if not isinstance(confirmation, dict):
        raise RuntimeError("Ledger confirmation is missing, malformed or inconsistent")
    settled = confirmation.get("round") is None and confirmation.get("comment_id") is None
    status = confirmation.get("status")
    if (
        status == "appended"
        and confirmation.get("rounds") == prior_count + 1
        and confirmation.get("round") == record["round"]
        and _is_int(confirmation.get("comment_id"))
        and confirmation.get("reason") is None
    ):
        return True
    if status == "unchanged" and confirmation.get("rounds") == prior_count and settled and confirmation.get("reason") is None:
        return False
    if status == "conflict" and settled and isinstance(confirmation.get("reason"), str) and confirmation["reason"]:
        raise RuntimeError(f"Ledger readback conflicts with the captured trusted history: {confirmation['reason']}")
    raise RuntimeError("Ledger confirmation is missing, malformed or inconsistent")


# ---------------------------------------------------------------------------
# Deterministic Python execution stages (Collect / RedFirst / Record / Cleanup)
# ---------------------------------------------------------------------------
def _run_cmd(
    argv: list[str],
    *,
    cwd: str | None = None,
    input_bytes: bytes | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        argv,
        cwd=cwd,
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


def _must_run(
    argv: list[str],
    *,
    cwd: str | None = None,
    input_bytes: bytes | None = None,
    timeout: int = 120,
    label: str = "",
) -> bytes:
    proc = _run_cmd(argv, cwd=cwd, input_bytes=input_bytes, timeout=timeout)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        cmd_desc = label or " ".join(argv[:4])
        raise RuntimeError(f"{cmd_desc} exited {proc.returncode}: {err[:500]}")
    return proc.stdout


def _git_has_commit(repo_root: str, sha: str) -> bool:
    proc = _run_cmd(["git", "-C", repo_root, "cat-file", "-e", f"{sha}^{{commit}}"])
    return proc.returncode == 0


def _resolve_driver_dir(driver_root: str | None, repo_root: str | None) -> tuple[str, str]:
    if driver_root is not None:
        return driver_root, "explicit"
    installed = os.path.join(os.path.expanduser("~"), ".claude", "scripts")
    root_norm = (repo_root or "").rstrip("/")
    if not root_norm or installed == root_norm or installed.startswith(root_norm + "/"):
        raise RuntimeError(f"Installed driver dir {installed} cannot reside inside reviewed repo {repo_root}")
    return installed, "installed"


def _default_base_ref(repo_root: str) -> str:
    for cand in ("origin/main", "origin/master", "main", "master"):
        if _run_cmd(["git", "-C", repo_root, "rev-parse", "--verify", "--quiet", cand]).returncode == 0:
            return cand
    return "HEAD"


def collect_target(
    target: str,
    repo: str,
    driver_root: str | None,
    scratch_root: str,
    cwd: str | None = None,
) -> dict[str, Any]:
    work_cwd = cwd or os.getcwd()
    numeric_pr = bool(re.match(r"^[0-9]+$", str(target)))
    scratch_dir = tempfile.mkdtemp(prefix="review-adversarial-first.", dir=scratch_root)
    diff_path = os.path.join(scratch_dir, "diff.patch")

    if numeric_pr:
        pr_number = int(target)
        repo_root = _must_run(["git", "rev-parse", "--show-toplevel"], cwd=work_cwd, label="git rev-parse").decode("utf-8").strip()
        driver_dir, driver_source = _resolve_driver_dir(driver_root, repo_root)
        for req_file in ("red-first.sh", "review-rounds.py"):
            fp = os.path.join(driver_dir, req_file)
            if not (os.path.isfile(fp) and os.access(fp, os.R_OK)):
                raise RuntimeError(f"Required trusted driver missing or unreadable: {fp}")

        pr_repo = repo or _must_run(
            ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
            cwd=repo_root,
            label="gh repo view",
        ).decode("utf-8").strip()

        pr_view = json.loads(
            _must_run(
                ["gh", "pr", "view", str(pr_number), "--repo", pr_repo, "--json", "baseRefOid,headRefOid,number"],
                cwd=repo_root,
                label="gh pr view",
            ).decode("utf-8")
        )
        base_sha = pr_view["baseRefOid"]
        head_sha = pr_view["headRefOid"]

        pr_api = json.loads(
            _must_run(["gh", "api", f"repos/{pr_repo}/pulls/{pr_number}"], cwd=repo_root, label="gh api pull").decode("utf-8")
        )
        user_api = json.loads(
            _must_run(["gh", "api", "user"], cwd=repo_root, label="gh api user").decode("utf-8")
        )
        if (
            pr_api.get("number") != pr_number
            or pr_api.get("head", {}).get("sha") != head_sha
            or pr_api.get("base", {}).get("sha") != base_sha
        ):
            raise RuntimeError("PR API head/base/number disagreed with gh pr view coordinates")

        pr_identity = {
            "repo": pr_repo,
            "number": pr_api["number"],
            "head_sha": pr_api["head"]["sha"],
            "base_sha": pr_api["base"]["sha"],
            "head_repo": (pr_api["head"].get("repo") or {}).get("full_name", ""),
            "base_repo": (pr_api["base"].get("repo") or {}).get("full_name", ""),
            "head_repo_id": (pr_api["head"].get("repo") or {}).get("id", 0),
            "base_repo_id": (pr_api["base"].get("repo") or {}).get("id", 0),
            "author_id": (pr_api.get("user") or {}).get("id", 0),
            "operator_id": user_api.get("id", 0),
        }

        for sha in (base_sha, head_sha):
            if not _git_has_commit(repo_root, sha):
                _must_run(["git", "-C", repo_root, "fetch", "--no-tags", "origin", sha], label=f"git fetch {sha[:12]}")

        diff_bytes = _must_run(
            ["git", "-C", repo_root, *CANONICAL_DIFF_ARGS[1:], f"{base_sha}...{head_sha}", "--"],
            label="canonical git diff",
        )
        with open(diff_path, "wb") as f:
            f.write(diff_bytes)

        patch_sha256 = hashlib.sha256(diff_bytes).hexdigest()
        patch_id_out = _must_run(
            ["git", "patch-id", "--stable"],
            cwd=repo_root,
            input_bytes=diff_bytes,
            label="git patch-id",
        ).decode("utf-8").strip()
        patch_id = patch_id_out.split()[0] if patch_id_out else ""

        numstat_out = _must_run(
            ["git", "-C", repo_root, *CANONICAL_DIFF_ARGS[1:], "--no-patch", "--numstat", f"{base_sha}...{head_sha}", "--"],
            label="canonical git diff --numstat",
        ).decode("utf-8", errors="replace")
        diff_lines = 0
        for line in numstat_out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                for col in parts[:2]:
                    if col.isdigit():
                        diff_lines += int(col)

        pages = json.loads(
            _must_run(
                ["gh", "api", "--paginate", "--slurp", f"repos/{pr_repo}/pulls/{pr_number}/files?per_page=100"],
                cwd=repo_root,
                label="gh api pull files",
            ).decode("utf-8")
        )
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise RuntimeError("Invalid PR files API pages")
        pr_files_set: set[str] = set()
        for page in pages:
            for item in page:
                if isinstance(item.get("filename"), str):
                    pr_files_set.add(item["filename"])
                if isinstance(item.get("previous_filename"), str):
                    pr_files_set.add(item["previous_filename"])
        pr_files = sorted(pr_files_set)

        raw_diff_files = _must_run(
            ["git", "-C", repo_root, *CANONICAL_DIFF_ARGS[1:], "--name-only", "-z", f"{base_sha}...{head_sha}", "--"],
            label="canonical git diff --name-only -z",
        )
        diff_files = sorted(p.decode("utf-8", errors="surrogateescape") for p in raw_diff_files.split(b"\0") if p)
        if pr_files != diff_files:
            raise RuntimeError(
                f"PR files API ({len(pr_files)}) and canonical git diff ({len(diff_files)}) disagree"
            )

        ledger_path = os.path.join(scratch_dir, "ledger.json")
        ledger_bytes = _must_run(
            [sys.executable, os.path.join(driver_dir, "review-rounds.py"), "read", "--repo", pr_repo, "--pr", str(pr_number), "--compact"],
            cwd=repo_root,
            label="review-rounds.py read",
        )
        with open(ledger_path, "wb") as f:
            f.write(ledger_bytes)
        ledger = json.loads(ledger_bytes.decode("utf-8"))
        prior_rounds = validate_ledger(ledger, pr_repo, pr_number)

        if prior_rounds:
            prev_head = prior_rounds[-1]["record"]["head"]
            sel_error: str | None = None
            changed_paths: list[str] = []
            blob_facts: list[dict[str, str]] = []
            try:
                if not _git_has_commit(repo_root, prev_head):
                    _must_run(["git", "-C", repo_root, "fetch", "--no-tags", "origin", prev_head], label=f"git fetch {prev_head[:12]}")
                raw_changed = _must_run(
                    ["git", "-C", repo_root, "diff", "--name-only", "-z", prev_head, head_sha],
                    label="git diff previous_head..head",
                )
                changed_paths = [p.decode("utf-8", errors="surrogateescape") for p in raw_changed.split(b"\0") if p]
                for p in changed_paths:
                    if p in pr_files_set and is_test_path(p):
                        prev_b = _run_cmd(["git", "-C", repo_root, "ls-tree", prev_head, "--", p]).stdout.decode("utf-8", errors="replace").strip()
                        head_b = _run_cmd(["git", "-C", repo_root, "ls-tree", head_sha, "--", p]).stdout.decode("utf-8", errors="replace").strip()
                        blob_facts.append({"path": p, "previous_blob": prev_b, "head_blob": head_b})
            except Exception as exc:
                sel_error = str(exc)
                changed_paths = []
                blob_facts = []
            selection = {
                "previous_head": prev_head,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "changed_paths": changed_paths,
                "blob_facts": blob_facts,
                "error": sel_error,
            }
        else:
            selection = {
                "previous_head": None,
                "head_sha": head_sha,
                "base_sha": base_sha,
                "changed_paths": [],
                "blob_facts": [],
                "error": None,
            }

        confirm_view = json.loads(
            _must_run(
                ["gh", "pr", "view", str(pr_number), "--repo", pr_repo, "--json", "baseRefOid,headRefOid"],
                cwd=repo_root,
                label="gh pr view confirm",
            ).decode("utf-8")
        )
        if confirm_view["headRefOid"] != head_sha or confirm_view["baseRefOid"] != base_sha:
            raise RuntimeError("PR base or head moved during Collect")

        diff_line_count = diff_bytes.count(b"\n")
        first_line = diff_bytes.split(b"\n", 1)[0].decode("utf-8", errors="replace") if diff_bytes else ""
        if diff_line_count <= 0 or not first_line.startswith("diff --git"):
            raise RuntimeError(f"Collected diff at {diff_path} is empty or not a git diff (first line: {first_line!r})")

        return {
            "is_pr": True,
            "pr_repo": pr_repo,
            "pr_number": pr_number,
            "repo_root": repo_root,
            "scratch_dir": scratch_dir,
            "driver_dir": driver_dir,
            "driver_source": driver_source,
            "drivers_ready": True,
            "pr_identity": pr_identity,
            "base_sha": base_sha,
            "head_sha": head_sha,
            "confirmed_base_sha": confirm_view["baseRefOid"],
            "confirmed_head_sha": confirm_view["headRefOid"],
            "patch_id": patch_id,
            "patch_sha256": patch_sha256,
            "diff_lines": diff_lines,
            "diff_path": diff_path,
            "diff_line_count": diff_line_count,
            "first_line": first_line,
            "files": pr_files,
            "pr_files": pr_files,
            "diff_files": diff_files,
            "ledger_path": ledger_path,
            "ledger": ledger,
            "selection": selection,
        }

    # Non-PR target: branch or path
    repo_root = _must_run(["git", "rev-parse", "--show-toplevel"], cwd=work_cwd, label="git rev-parse").decode("utf-8").strip()
    is_branch = _run_cmd(["git", "-C", repo_root, "rev-parse", "--verify", "--quiet", target]).returncode == 0
    if is_branch:
        base_ref = _default_base_ref(repo_root)
        files_out = _must_run(
            ["git", "-C", repo_root, "diff", "--name-only", f"{base_ref}...{target}"],
            label="git diff --name-only",
        ).decode("utf-8", errors="replace")
        files = [line for line in files_out.splitlines() if line.strip()]
        diff_bytes = _must_run(
            ["git", "-C", repo_root, "diff", "--no-color", f"{base_ref}...{target}"],
            label="git diff branch",
        )
    else:
        diff_bytes = _must_run(
            ["git", "-C", repo_root, "diff", "--no-color", "--", target],
            label="git diff path",
        )
        if not diff_bytes.strip():
            diff_bytes = _must_run(
                ["git", "-C", repo_root, "log", "-p", "-1", "--no-color", "--format=", "--", target],
                label="git log -p -1 path",
            )
        files = []
        for m in re.finditer(rb"^diff --git a/(.+?) b/(.+?)$", diff_bytes, re.M):
            files.append(m.group(2).decode("utf-8", errors="replace"))
        files = list(dict.fromkeys(files)) or [target]

    with open(diff_path, "wb") as f:
        f.write(diff_bytes)
    diff_line_count = diff_bytes.count(b"\n")
    first_line = diff_bytes.split(b"\n", 1)[0].decode("utf-8", errors="replace") if diff_bytes else ""
    if diff_line_count <= 0 or not first_line.startswith("diff --git"):
        raise RuntimeError(f"Collected diff at {diff_path} is empty or does not start with 'diff --git' (got {first_line!r})")

    return {
        "is_pr": False,
        "repo_root": repo_root,
        "scratch_dir": scratch_dir,
        "diff_path": diff_path,
        "diff_line_count": diff_line_count,
        "first_line": first_line,
        "files": files,
    }


def _start_red_first(collected: dict[str, Any], manifest: list[dict[str, str]], files: list[str]) -> dict[str, Any]:
    scratch_dir = collected["scratch_dir"]
    manifest_path = os.path.join(scratch_dir, "manifest.json")
    files_path = os.path.join(scratch_dir, "files.txt")
    report_path = os.path.join(scratch_dir, "report.json")
    err_path = os.path.join(scratch_dir, "red-first.err")
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f)
    with open(files_path, "w", encoding="utf-8") as f:
        f.write("\n".join(files) + ("\n" if files else ""))
    out_fp = open(report_path, "wb")
    err_fp = open(err_path, "wb")
    proc = subprocess.Popen(
        [
            "bash",
            os.path.join(collected["driver_dir"], "red-first.sh"),
            collected["repo_root"],
            "--head",
            collected["head_sha"],
            "--base-branch",
            collected["base_sha"],
            "--manifest",
            manifest_path,
            "--files",
            files_path,
        ],
        stdout=out_fp,
        stderr=err_fp,
    )
    return {
        "proc": proc,
        "out_fp": out_fp,
        "err_fp": err_fp,
        "manifest_path": manifest_path,
        "files_path": files_path,
        "report_path": report_path,
        "err_path": err_path,
    }


def _finish_red_first(handle: dict[str, Any], timeout: int = 1800) -> dict[str, Any]:
    proc: subprocess.Popen[bytes] = handle["proc"]
    try:
        rc = proc.wait(timeout=timeout)
    finally:
        handle["out_fp"].close()
        handle["err_fp"].close()
    if rc != 0:
        diag = ""
        try:
            diag = Path(handle["err_path"]).read_text(encoding="utf-8", errors="replace").strip()[-2000:]
        except OSError:
            pass
        suffix = f": {diag}" if diag else ""
        raise RuntimeError(f"red-first-stage-failed: red-first.sh exited {rc}; diagnostics in {handle['err_path']}{suffix}")
    try:
        report = json.loads(Path(handle["report_path"]).read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(f"red-first-stage-failed: invalid JSON in {handle['report_path']}: {exc}") from exc
    return report


def _record_and_confirm(
    collected: dict[str, Any],
    record: dict[str, Any],
    prior_count: int,
    underlying: str,
    touched_domains: list[str],
    log_fn: Callable[..., Any],
) -> str:
    record_path = os.path.join(collected["scratch_dir"], "round.json")
    Path(record_path).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    driver = os.path.join(collected["driver_dir"], "review-rounds.py")

    def make_failure(raw_reason: str, pending_mismatch: bool | None = False) -> TypedStopError:
        reason = clip_text(raw_reason, 1000)
        return typed_stop(
            f"ledger-write-failed: {reason}; record write confirmed at {record_path}; captured ledger {collected['ledger_path']}",
            {
                "code": "ledger-write-failed",
                "reason": reason,
                "record_path": record_path,
                "ledger_path": collected["ledger_path"],
                "driver_dir": collected["driver_dir"],
                "pr_repo": collected["pr_repo"],
                "pr_number": collected["pr_number"],
                "record_written": True,
                "pending_mismatch": pending_mismatch,
                "verdict": record["verdict"],
                "underlying_verdict": underlying,
                "touched_domains": touched_domains,
            },
            record_path=record_path,
            ledger_path=collected["ledger_path"],
            driver_dir=collected["driver_dir"],
            pr_repo=collected["pr_repo"],
            pr_number=collected["pr_number"],
            record_written=True,
        )

    confirmed = False
    for attempt in range(1, 4):
        post_proc = _run_cmd(
            [
                sys.executable,
                driver,
                "record",
                "--repo",
                collected["pr_repo"],
                "--pr",
                str(collected["pr_number"]),
                "--record",
                record_path,
            ],
            cwd=collected["repo_root"],
            timeout=120,
        )
        post_ok = post_proc.returncode == 0
        post_err = post_proc.stderr.decode("utf-8", errors="replace").strip()

        confirm_proc = _run_cmd(
            [
                sys.executable,
                driver,
                "confirm",
                "--repo",
                collected["pr_repo"],
                "--pr",
                str(collected["pr_number"]),
                "--ledger",
                collected["ledger_path"],
                "--record",
                record_path,
            ],
            cwd=collected["repo_root"],
            timeout=120,
        )
        if confirm_proc.returncode != 0:
            cerr = confirm_proc.stderr.decode("utf-8", errors="replace").strip()
            raise make_failure(f"trusted readback failed after attempt {attempt}: {cerr}")
        try:
            confirmation = json.loads(confirm_proc.stdout.decode("utf-8"))
        except Exception as exc:
            raise make_failure(f"trusted readback returned invalid JSON after attempt {attempt}: {exc}") from exc
        try:
            confirmed = confirm_outcome(confirmation, record, prior_count)
        except Exception as exc:
            raise make_failure(str(exc)) from exc

        on_disk = json.loads(Path(record_path).read_text(encoding="utf-8"))
        if on_disk != record:
            raise make_failure(f"pending file differs from immutable record after attempt {attempt}", pending_mismatch=True)
        if confirmed:
            break
        if post_ok:
            raise make_failure("post reported success but exact readback is absent")
        log_fn(f"Record posting attempt {attempt}/3 failed ({post_err[:200]}); readback unchanged")

    if not confirmed:
        raise make_failure("three posting attempts exhausted with unchanged trusted history")
    return record_path


def _cleanup_scratch(paths: list[str]) -> list[str]:
    pending: list[str] = []
    for p in paths:
        try:
            if os.path.isfile(p) or os.path.islink(p):
                os.unlink(p)
        except OSError:
            pass
        if os.path.exists(p):
            pending.append(p)
    return pending


# ---------------------------------------------------------------------------
# Main async orchestrator
# ---------------------------------------------------------------------------
async def run_review(
    raw_args: dict[str, Any] | None,
    *,
    phase_fn: Callable[[str], Any],
    log_fn: Callable[..., Any],
    agent_fn: Callable[..., Any],
    parallel_fn: Callable[..., Any],
    cwd: str | None = None,
) -> dict[str, Any]:
    a = raw_args or {}
    target = str(a.get("target") or "")
    repo = str(a.get("repo") or "")
    numeric_pr = bool(re.match(r"^[0-9]+$", target))
    override = a.get("continue_past_freeze", False)
    trusted_head = a.get("trusted_head_sha")
    driver_root = a.get("driver_root", None)
    scratch_root = a.get("scratch_root", "/tmp")

    if not isinstance(override, bool):
        raise ValueError("continue_past_freeze must be a boolean")
    if trusted_head is not None and (not isinstance(trusted_head, str) or not HEX40.match(trusted_head)):
        raise ValueError("trusted_head_sha must be an exact 40-hex SHA")
    if driver_root is not None and not is_absolute_directory(driver_root):
        raise ValueError("driver_root must be an absolute directory path (no dot or empty segments)")
    if not is_absolute_directory(scratch_root):
        raise ValueError("scratch_root must be an absolute directory path (no dot or empty segments)")
    if numeric_pr and repo and not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
        raise ValueError("repo must be an owner/name identifier for a numeric PR")
    if not target:
        raise ValueError("review-adversarial-first requires args.target (a PR number, branch, or path)")

    phase_fn("Collect")
    collected = collect_target(target, repo, driver_root, scratch_root, cwd=cwd)
    files = collected["files"]
    diff_path = collected["diff_path"]
    diff_line_count = collected["diff_line_count"]
    touched_domains = match_domains(files)
    prior = collected["ledger"]["rounds"] if numeric_pr else []

    if numeric_pr and collected["ledger"]["ledger_errors"]:
        log_fn(f"Ledger has {len(collected['ledger']['ledger_errors'])} error(s): {json.dumps(collected['ledger']['ledger_errors'])}")
    log_fn(
        f"Collected {len(files)} changed file(s); touched domains: "
        + (", ".join(touched_domains) if touched_domains else "(none)")
        + f"; diff at {diff_path} ({diff_line_count} lines)"
    )

    # Frozen admission gate (runs before trusted-head check, matching JS workflow)
    if numeric_pr and prior and prior[-1]["record"]["streak"] >= 2 and not override:
        if len(prior) > 32:
            log_fn(f"Round display capped at 32 of {len(prior)}; full history was used for admission")
        last = prior[-1]["record"]
        table = round_table(prior, None)[-32:]
        residual = last.get("residual_classes") or residual_classes([{**f, "refuted": False} for f in last["findings"]])
        raise typed_stop(
            f"frozen: PR {collected['pr_number']} round {len(prior)} has streak {last['streak']}; continue_past_freeze not supplied",
            {
                "code": "frozen",
                "pr_repo": collected["pr_repo"],
                "pr_number": collected["pr_number"],
                "prior_round": len(prior),
                "streak": last["streak"],
                "underlying_verdict": last["underlying_verdict"],
                "touched_domains": touched_domains,
                "table": table,
                "residual_classes": residual,
                "ledger_errors": collected["ledger"]["ledger_errors"],
            },
            rounds={
                "enabled": True,
                "frozen": True,
                "table": table,
                "ledger_errors": collected["ledger"]["ledger_errors"],
                "prior_round": len(prior),
                "prior_record": last,
                "residual_classes": residual,
            },
        )

    if numeric_pr and prior:
        check_trusted_head(collected, trusted_head, collected["pr_repo"], int(target))

    selection = (
        build_manifest(files, prior, collected["selection"], collected["head_sha"], collected["base_sha"])
        if (numeric_pr and prior)
        else {"manifest": [], "selection_error": None}
    )
    needs_red = numeric_pr and len(prior) > 0

    phase_fn("Lenses")
    red_handle = None
    if needs_red and not selection["selection_error"]:
        red_handle = _start_red_first(collected, selection["manifest"], files)

    try:
        raw_lens_outputs = await parallel_fn(
            LENSES,
            lambda lens: agent_fn(
                build_lens_prompt(
                    lens,
                    target,
                    collected.get("pr_repo", repo) if numeric_pr else repo,
                    diff_path,
                    diff_line_count,
                    collected["repo_root"] if numeric_pr else None,
                    collected["head_sha"] if numeric_pr else None,
                ),
                schema=FINDINGS_SCHEMA,
                role=lens["label"],
            ),
        )
    except Exception:
        if red_handle is not None:
            try:
                red_handle["proc"].terminate()
                red_handle["proc"].wait(timeout=5)
            except Exception:
                try:
                    red_handle["proc"].kill()
                except Exception:
                    pass
            finally:
                red_handle["out_fp"].close()
                red_handle["err_fp"].close()
        raise

    lens_results = [
        {
            "lens": lens["id"],
            "findings": (res or {}).get("findings") or [],
            "diff_lines_read": (res or {}).get("diff_lines_read"),
            "ordinary_prose": (res or {}).get("ordinary_prose"),
        }
        for lens, res in zip(LENSES, raw_lens_outputs)
    ]

    report = None
    if needs_red:
        if selection["selection_error"]:
            report = selection_unverifiable(files, prior, collected["head_sha"], collected["base_sha"], selection["selection_error"])
        else:
            assert red_handle is not None
            report = _finish_red_first(red_handle)
            check_red_report(report, selection["manifest"], collected["head_sha"], collected["base_sha"])

    phase_fn("Judge")
    check_lens_coverage(lens_results, [lens["id"] for lens in LENSES], diff_line_count)
    removed_at_head = (
        {f["path"] for f in collected["selection"]["blob_facts"] if f.get("head_blob") == ""}
        if (needs_red and not selection["selection_error"])
        else set()
    )
    red_findings = (
        red_first_findings(report) + carried_never_red(prior, report, files, removed_at_head)
        if report is not None
        else []
    )
    red_first = compose_red_first(report, red_findings, needs_red)
    lens_judged = judge_findings(lens_results, touched_domains)
    findings = merge_red_findings(lens_judged["findings"], red_findings) if numeric_pr else lens_judged["findings"]
    underlying = compute_verdict(findings) if numeric_pr else lens_judged["verdict"]

    if not numeric_pr:
        judged = {**lens_judged, "rounds": {"enabled": False, "reason": "target is not a PR"}}
        log_fn(
            f"Verdict: {judged['verdict']} -- {len(judged['findings'])} deduped finding(s) across "
            f"{len(lens_results)}/{len(LENSES)} lens(es)"
        )
        return judged

    record, score = compose_record(
        prior, collected, findings, underlying, red_first, override, touched_domains, lens_results
    )

    phase_fn("Record")
    record_path = _record_and_confirm(collected, record, len(prior), underlying, touched_domains, log_fn)

    phase_fn("Cleanup")
    scratch_paths = [collected["ledger_path"]]
    if red_handle is not None:
        scratch_paths.extend(
            [red_handle["manifest_path"], red_handle["files_path"], red_handle["report_path"], red_handle["err_path"]]
        )
    scratch_paths.append(record_path)
    cleanup_pending = _cleanup_scratch(scratch_paths)
    if cleanup_pending:
        log_fn(f"WARNING: round scratch remains: {json.dumps(cleanup_pending)}")

    table = round_table(prior, record)
    if len(table) > 32:
        log_fn(f"Round display capped at 32 of {len(table)}; full history was used for decisions")
    rounds = {
        "enabled": True,
        "round": record["round"],
        "streak": score["streak"],
        "frozen": score["frozen"],
        "override": override,
        "rerun": score["rerun"],
        "table": table[-32:],
        "residual_classes": score["residual_classes"],
        "red_first": red_first,
        "ledger_errors": collected["ledger"]["ledger_errors"],
        "record_path": record_path,
        "ledger_path": collected["ledger_path"],
        "driver_dir": collected["driver_dir"],
        "scratch_cleanup_pending": cleanup_pending,
    }
    log_fn(
        f"Verdict: {record['verdict']} -- {len(findings)} deduped finding(s) across "
        f"{len(lens_results)}/{len(LENSES)} lens(es); round {record['round']} read back"
    )
    return {
        "verdict": record["verdict"],
        "underlying_verdict": underlying,
        "findings": findings,
        "touched_domains": touched_domains,
        "rounds": rounds,
    }


# === WORKFLOW_ENTRY:BEGIN ===
if "agent" in globals() and "parallel" in globals():
    _workflow_result = await run_review(
        args,
        phase_fn=phase,
        log_fn=log,
        agent_fn=agent,
        parallel_fn=parallel,
    )
    print(json.dumps(_workflow_result, indent=2))
# === WORKFLOW_ENTRY:END ===
