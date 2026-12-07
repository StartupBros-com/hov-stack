#!/usr/bin/env python3
"""token-eater's deterministic half for the orchestrated (bare /token-eater) path.

It finds the spare-capacity worker route, reads that route's meter, makes push-disabled clones,
runs one bounded headless worker session in one clone, reads back what each session cost, and
lands a patch the flagship has already accepted as a ready PR. The calling flagship session
chooses, approves and judges: nothing here decides whether a change is worth keeping, worker
clones can never push, and nothing here merges or posts anywhere but the PR.

Subcommands print one JSON object on stdout. Exit 0 means the object was produced (read its
fields); exit 2 means a refusal or unusable input, with the reason on stderr.
"""

import argparse
import json
import math
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path

ROUTER_DB = Path.home() / ".config/hov-router/hov-router.db"
PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
PUSH_DISABLED = "token-eater-push-disabled"
COMMIT_REF = re.compile(r"[0-9a-f]{7,40}")
# How often a running worker's router spend is read. Claude Code cannot price the route's model
# ("unrecognized_model"), so its own --max-budget-usd undercounts: on 2026-12-07 a scout it put at
# $6.68 cost $19.02 at router list price. The router's figure is the one the budget is held to.
POLL_SECONDS = 60
METER_MAX_AGE_MS = 15 * 60 * 1000
ROLES = {
    # Scouts read and report. Workers edit inside their clone. Neither can push (see clone/run).
    "scout": {
        "allowed": "Bash,Read,Glob,Grep",
        "denied": "Edit,Write,NotebookEdit,Task,Agent,WebFetch,WebSearch",
    },
    "work": {"allowed": "Bash,Read,Edit,Write,Glob,Grep,Skill,Task", "denied": ""},
}

# Columns a read may touch. A view or a changed schema cannot widen the read into credentials.
_COLUMNS = {
    "accounts": {"id", "provider", "name"},
    "usage_snapshots": {"account_id", "window_key", "append_order", "timestamp", "resets_at", "active", "utilization"},
    "route_profile_config": {"scope", "profiles_json"},
    "requests": {"client_session_id", "cost_usd", "routed_provider", "routed_model", "success"},
}


def fail(message):
    print(f"token-eater: {message}", file=sys.stderr)
    return 2


def _authorizer(action, table, column, database, _source):
    if action == sqlite3.SQLITE_READ and (database != "main" or column not in _COLUMNS.get(table, ())):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def open_router(db):
    """Read-only connection to the router database, or None. Never creates WAL sidecars."""
    try:
        path = Path(db).resolve(strict=True)
        if not path.is_file():
            return None
        with path.open("rb") as source:
            header = source.read(20)
        if header[18:20] == b"\x02\x02" and not all(Path(f"{path}{s}").is_file() for s in ("-wal", "-shm")):
            return None
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.set_authorizer(_authorizer)
        return conn
    except (OSError, ValueError, sqlite3.Error):
        return None


def _profiles(raw):
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("profiles", [dict(v, id=k) for k, v in data.items() if isinstance(v, dict)])
    return [p for p in data if isinstance(p, dict)] if isinstance(data, list) else []


def find_route(provider, db, env):
    """The worker model for the first router route profile served by `provider`."""
    override = env.get("TOKEN_EATER_WORKER_MODEL", "").strip()
    if override:
        return {"status": "available", "model": override, "source": "TOKEN_EATER_WORKER_MODEL"}
    conn = open_router(db)
    if conn is None:
        return {"status": "unavailable", "reason": f"no readable hov-router database at {db}"}
    try:
        with closing(conn):
            row = conn.execute("SELECT profiles_json FROM route_profile_config WHERE scope='global'").fetchone()
    except sqlite3.Error as e:
        return {"status": "unavailable", "reason": f"router route profiles unreadable: {type(e).__name__}"}
    try:
        profiles = _profiles(row[0]) if row else []
    except (TypeError, ValueError):
        profiles = []
    for profile in profiles:
        pid = profile.get("id")
        if profile.get("expectedProvider") == provider and isinstance(pid, str) and re.fullmatch(r"[a-z0-9-]+", pid):
            return {
                "status": "available",
                "model": f"claude-bccf-route-{pid}",
                "profile": pid,
                "provider": provider,
                "account_id": profile.get("accountId"),
                "source": "hov-router route_profile_config",
            }
    return {"status": "unavailable", "reason": f"no hov-router route profile serves provider {provider!r}"}


def read_meter(provider, db, now_ms):
    """Latest fresh usage window per account of `provider`, as the router last sampled it."""
    conn = open_router(db)
    if conn is None:
        return {"status": "unavailable", "reason": f"no readable hov-router database at {db}"}
    sql = """
        SELECT a.name, s.window_key, s.utilization, s.timestamp, s.resets_at
        FROM usage_snapshots AS s JOIN accounts AS a ON a.id = s.account_id
        WHERE a.provider = ? AND s.active = 1 AND s.append_order IN (
            SELECT max(append_order) FROM usage_snapshots GROUP BY account_id, window_key)
        ORDER BY a.name, s.window_key"""
    try:
        with closing(conn):
            rows = conn.execute(sql, (provider,)).fetchall()
    except sqlite3.Error as e:
        return {"status": "unavailable", "reason": f"router usage unreadable: {type(e).__name__}"}
    windows = []
    for name, window, pct, stamp, reset in rows:
        if not (isinstance(pct, (int, float)) and math.isfinite(pct) and 0 <= pct <= 100):
            continue
        if not (isinstance(stamp, int) and isinstance(reset, int)):
            continue
        age = now_ms - stamp
        if 0 <= age <= METER_MAX_AGE_MS and reset > now_ms:
            windows.append(
                {
                    "account": name,
                    "window": window,
                    "utilization": pct,
                    "remaining_percent": round(100 - pct, 1),
                    "sample_age_s": age // 1000,
                    "resets_at_ms": reset,
                    "hours_to_reset": round((reset - now_ms) / 3_600_000, 1),
                }
            )
    if not windows:
        return {"status": "unavailable", "reason": f"no fresh {provider} usage sample in the last 15 minutes"}
    return {"status": "available", "provider": provider, "windows": windows}


def git(*args, cwd=None):
    run = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True, check=False)
    if run.returncode:
        raise RuntimeError(f"git {args[0]} failed: {run.stderr.strip()[:300]}")
    return run.stdout.strip()


def clone_source(source):
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", source) and not Path(source).exists():
        return f"https://github.com/{source}.git", True
    return source, "://" in source or source.startswith("git@")


def make_clone(source, dest, ref):
    dest = Path(dest)
    if dest.exists():
        raise RuntimeError(f"{dest} already exists")
    url, remote = clone_source(source)
    commit = COMMIT_REF.fullmatch(ref) is not None
    args = ["clone", "--quiet", "--no-checkout"] if commit else ["clone", "--quiet", "--single-branch", "--branch", ref]
    if remote:
        args.append("--filter=blob:none")
    git(*args, url, str(dest))
    if commit:
        # A scout's base_sha: the worker starts on the exact tree the card and accept rule describe.
        have = subprocess.run(["git", "cat-file", "-e", f"{ref}^{{commit}}"], cwd=dest, capture_output=True, check=False)
        if have.returncode:
            git("fetch", "--quiet", "origin", ref, cwd=dest)
        git("checkout", "--quiet", "--detach", ref, cwd=dest)
    git("remote", "set-url", "--push", "origin", PUSH_DISABLED, cwd=dest)
    return {"dest": str(dest.resolve()), "source": url, "ref": ref, "base_sha": git("rev-parse", "HEAD", cwd=dest)}


def push_targets(clone):
    lines = git("remote", "-v", cwd=clone).splitlines()
    return sorted({line.split()[1] for line in lines if line.endswith("(push)")})


def run_worker(args, env, quiet=False):
    clone = Path(args.dir).resolve()
    out = Path(args.out)
    if not (clone / ".git").exists():
        return fail(f"{clone} is not a clone")
    targets = push_targets(clone)
    if any(t != PUSH_DISABLED for t in targets):
        return fail(f"refusing: {clone} can push to {targets}; make it with `eat.py clone`")
    prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    if not prompt.strip():
        return fail("empty prompt")
    model = args.model or find_route(args.provider, args.db, env).get("model")
    if not model:
        return fail(f"no worker route for provider {args.provider}; set TOKEN_EATER_WORKER_MODEL or pass --model")
    role = ROLES[args.role]
    session_id = str(uuid.uuid4())
    cmd = ["claude", "-p", "--model", model, "--session-id", session_id, "--output-format", "json",
           "--permission-mode", "acceptEdits"]
    cmd += ["--allowedTools", role["allowed"], "--max-budget-usd", str(args.budget_usd)]
    if role["denied"]:
        cmd += ["--disallowedTools", role["denied"]]
    if args.schema:
        cmd += ["--json-schema", Path(args.schema).read_text(encoding="utf-8")]
    child_env = dict(env)
    child_env.update(
        GH_TOKEN="disabled-by-token-eater",
        GITHUB_TOKEN="disabled-by-token-eater",
        GIT_TERMINAL_PROMPT="0",
        TOKEN_EATER_DELEGATED="1",
    )
    out.mkdir(parents=True, exist_ok=True)
    base = git("rev-parse", "HEAD", cwd=clone)
    started = time.monotonic()
    deadline = started + args.minutes * 60
    stopped = None
    with open(out / "envelope.json", "w") as stdout, open(out / "stderr.log", "w") as stderr:
        proc = subprocess.Popen(
            cmd, cwd=clone, env=child_env, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
            text=True, start_new_session=True,
        )
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        while proc.poll() is None:
            left = deadline - time.monotonic()
            if left <= 0:
                stopped = "deadline"
                break
            try:
                proc.wait(timeout=min(POLL_SECONDS, left))
            except subprocess.TimeoutExpired:
                spent = session_price(session_id, args.db)
                if spent is not None and spent >= args.budget_usd:
                    stopped = "router_budget"
                    break
        if stopped:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
    summary = {
        "role": args.role,
        "model": model,
        "dir": str(clone),
        "base_sha": base,
        "exit": proc.returncode,
        "timed_out": stopped == "deadline",
        "stopped": stopped,
        "duration_s": round(time.monotonic() - started),
    }
    try:
        envelope = json.loads((out / "envelope.json").read_text(encoding="utf-8"))
    except ValueError:
        envelope = {}
    if isinstance(envelope, dict):
        summary.update(
            session_id=envelope.get("session_id"),
            is_error=envelope.get("is_error"),
            subtype=envelope.get("subtype"),
            num_turns=envelope.get("num_turns"),
            client_cost_usd=envelope.get("total_cost_usd"),
            result=(envelope.get("result") or "")[:4000],
            structured_output=envelope.get("structured_output"),
        )
    git("add", "--all", "--intent-to-add", cwd=clone)
    summary["commits_added"] = int(git("rev-list", "--count", f"{base}..HEAD", cwd=clone))
    # After --intent-to-add, new files show in a diff against base along with edits and commits.
    summary["changed_files"] = sorted(git("diff", "--name-only", base, cwd=clone).splitlines())
    summary["diffstat"] = git("diff", "--shortstat", base, cwd=clone)
    (out / "diff.patch").write_text(git("diff", "--binary", base, cwd=clone) + "\n", encoding="utf-8")
    summary["push_targets_after"] = push_targets(clone)
    summary["router_list_price_usd"] = session_price(session_id, args.db)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if not quiet:
        print(json.dumps(summary))
    return 0


def land(args):
    """Open a ready PR for a judged patch from a fresh, push-capable clone outside every checkout."""
    dest = Path(args.dest)
    if dest.exists():
        raise RuntimeError(f"{dest} already exists")
    patch = Path(args.patch).resolve(strict=True)
    if not patch.read_text(encoding="utf-8").strip():
        raise RuntimeError("the patch is empty")
    url, remote = clone_source(args.repo)
    clone_args = ["clone", "--quiet", "--single-branch", "--branch", args.base]
    if remote:
        clone_args.append("--filter=blob:none")
    git(*clone_args, url, str(dest))
    git("checkout", "--quiet", "-b", args.branch, cwd=dest)
    if args.hooks_path:
        if not (dest / args.hooks_path).is_dir():
            raise RuntimeError(f"--hooks-path {args.hooks_path} is not a directory in {args.repo}")
        git("config", "core.hooksPath", args.hooks_path, cwd=dest)
    git("apply", "--3way", "--index", str(patch), cwd=dest)
    files = git("diff", "--cached", "--name-only", cwd=dest).splitlines()
    body = Path(args.body_file).read_text(encoding="utf-8").strip()
    message = dest / ".git" / "TOKEN_EATER_MSG"
    message.write_text(f"{args.title}\n\n{body}\n", encoding="utf-8")
    git("commit", "--quiet", "-F", str(message), cwd=dest)
    result = {"dest": str(dest.resolve()), "branch": args.branch, "commit": git("rev-parse", "HEAD", cwd=dest), "files": files}
    git("push", "--quiet", "-u", "origin", args.branch, cwd=dest)
    gh_repo = args.gh_repo or args.repo
    pr = subprocess.run(
        ["gh", "pr", "create", "--repo", gh_repo, "--base", args.base, "--head", args.branch,
         "--title", args.title, "--body-file", args.body_file],
        text=True, capture_output=True, check=False,
    )
    if pr.returncode:
        raise RuntimeError(f"branch pushed, but gh pr create failed: {pr.stderr.strip()[:300]}")
    result["pr"] = pr.stdout.strip().splitlines()[-1] if pr.stdout.strip() else ""
    return result


def session_price(session_id, db):
    """Router list price so far for one session, or None when the router cannot be read."""
    spend = read_spend([session_id], db)
    if spend.get("status") != "available":
        return None
    return spend["sessions"][session_id].get("list_price_usd", 0.0)


def active_repos(days, limit, now_s):
    """Repos the signed-in user administers, most recently pushed first. Membership alone is not
    ownership: an organisation can share a vendor's private repo with its members, and that code is
    not ours to send to a worker's provider."""
    r = subprocess.run(
        ["gh", "api", "user/repos?sort=pushed&direction=desc&per_page=100&affiliation=owner,organization_member",
         "--jq", ".[] | [.full_name, .pushed_at, .private, .fork, .archived, (.permissions.admin // false)] | @json"],
        text=True, capture_output=True, check=False,
    )
    if r.returncode:
        raise RuntimeError(f"gh api user/repos failed: {r.stderr.strip()[:300]}")
    cutoff = now_s - days * 86400
    picked = []
    for line in r.stdout.splitlines():
        name, pushed, private, fork, archived, admin = json.loads(line)
        when = datetime.fromisoformat(pushed).timestamp() if pushed else 0
        if fork or archived or not admin or when < cutoff:
            continue
        picked.append({"repo": name, "pushed_at": pushed, "private": private})
    return picked[:limit]


def read_spend(sessions, db):
    conn = open_router(db)
    if conn is None:
        return {"status": "unavailable", "reason": f"no readable hov-router database at {db}"}
    marks = ",".join("?" * len(sessions))
    # Claude Code sends a JSON session header ({"device_id":..., "session_id":...}); older rows hold the bare id.
    sid = """CASE WHEN json_valid(client_session_id) THEN json_extract(client_session_id, '$.session_id')
                  ELSE client_session_id END"""
    sql = f"""
        SELECT {sid} AS sid, count(*), sum(coalesce(cost_usd, 0)), sum(CASE WHEN success THEN 0 ELSE 1 END),
               group_concat(DISTINCT routed_provider), group_concat(DISTINCT routed_model)
        FROM requests WHERE {sid} IN ({marks}) GROUP BY sid"""
    try:
        with closing(conn):
            rows = conn.execute(sql, sessions).fetchall()
    except sqlite3.Error as e:
        return {"status": "unavailable", "reason": f"router requests unreadable: {type(e).__name__}"}
    found = {
        sid: {"requests": n, "list_price_usd": round(cost or 0, 4), "failed": bad, "providers": prov, "models": models}
        for sid, n, cost, bad, prov, models in rows
    }
    return {
        "status": "available",
        "note": "router list price; plan traffic is not an invoice",
        "sessions": {sid: found.get(sid, {"requests": 0}) for sid in sessions},
        "total_list_price_usd": round(sum(v["list_price_usd"] for v in found.values()), 4),
    }


CARD_FIELDS = ("skill", "title", "paths", "observation", "evidence_cmd", "evidence_expected", "acceptance")


def fill(template, values):
    text = template
    for key, value in values.items():
        text = text.replace(f"@@{key}@@", value)
    left = sorted(set(re.findall(r"@@[A-Z_]+@@", text)))
    if left:
        raise ValueError(f"unfilled placeholders: {', '.join(left)}")
    return text


def render(args, env):
    if args.kind == "scout":
        files = Path(args.open_pr_files).read_text(encoding="utf-8").strip() if args.open_pr_files else ""
        lines = [
            f"- {e.get('verdict')}: {e.get('title')} ({e.get('skill')}){' - ' + e['reason'] if e.get('reason') else ''}"
            for e in read_history(args.repo, args.days, env)
        ]
        menu = Path(getattr(args, "skills", None) or PROMPTS / "skills.md").read_text(encoding="utf-8").strip()
        if not menu:
            raise ValueError("the skill menu is empty")
        values = {"REPO": args.repo, "OPEN_PR_FILES": files or "(none)", "HISTORY": "\n".join(lines) or "(none)",
                  "SKILLS": menu}
        template = (PROMPTS / "scout.md").read_text(encoding="utf-8")
    else:
        card = json.loads(Path(args.card).read_text(encoding="utf-8"))
        missing = [f for f in CARD_FIELDS if not card.get(f)]
        if missing:
            raise ValueError(f"card lacks {', '.join(missing)}")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+(:[A-Za-z0-9_.-]+)?", card["skill"].lstrip("/")):
            raise ValueError(f"not a slash-skill name: {card['skill']!r}")
        if not (isinstance(card["paths"], list) and all(isinstance(x, str) for x in card["paths"])):
            raise ValueError("card paths must be a list of strings")
        values = {
            "SKILL": card["skill"].lstrip("/"),
            "REPO": args.repo,
            "BASE": args.base,
            "TITLE": card["title"],
            "PATHS": ", ".join(card["paths"]),
            "OBSERVATION": card["observation"],
            "EVIDENCE_CMD": card["evidence_cmd"],
            "EVIDENCE_EXPECTED": card["evidence_expected"],
            "ACCEPTANCE": card["acceptance"],
        }
        template = (PROMPTS / "work.md").read_text(encoding="utf-8")
    return fill(template, values)


def slug_of(text, limit=40):
    words = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return words[:limit].rstrip("-") or "card"


def open_pr_files(repo):
    """Paths touched by the repo's open PRs, so a scout does not propose a colliding job."""
    r = subprocess.run(
        ["gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", "200", "--json", "files",
         "--jq", ".[].files[].path"],
        text=True, capture_output=True, check=False,
    )
    if r.returncode:
        raise RuntimeError(f"gh pr list failed for {repo}: {r.stderr.strip()[:300]}")
    return "\n".join(sorted(set(r.stdout.split())))


def scout(args, env):
    """Clone, list open-PR files, render, run one scout, and split its cards into one folder each."""
    root = Path(args.run_dir) / args.repo.replace("/", "__")
    here = root / "scout"
    if here.exists():
        raise RuntimeError(f"{here} already exists; use a new run directory")
    here.mkdir(parents=True)
    base = make_clone(args.repo, here / "clone", args.ref)["base_sha"]
    files = here / "open-pr-files.txt"
    files.write_text(open_pr_files(args.repo), encoding="utf-8")
    prompt = here / "prompt.md"
    spec = argparse.Namespace(kind="scout", repo=args.repo, open_pr_files=str(files), days=args.days, skills=args.skills)
    prompt.write_text(render(spec, env), encoding="utf-8")
    run = argparse.Namespace(role="scout", dir=str(here / "clone"), prompt_file=str(prompt), out=str(here / "out"),
                             schema=str(PROMPTS / "card.schema.json"), minutes=args.minutes,
                             budget_usd=args.budget_usd, model=args.model, provider=args.provider, db=args.db)
    code = run_worker(run, env, quiet=True)
    summary_file = here / "out" / "summary.json"
    if not summary_file.is_file():
        raise RuntimeError(f"the scout did not run (exit {code})")
    summary = json.loads(summary_file.read_text(encoding="utf-8"))
    result = summary.get("structured_output") or {}
    cards = []
    for n, job in enumerate(result.get("jobs") or [], 1):
        card_dir = root / f"{n}-{slug_of(job.get('title') or '')}"
        card_dir.mkdir()
        (card_dir / "card.json").write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")
        cards.append({"dir": str(card_dir), "skill": job.get("skill"), "title": job.get("title")})
    return code, {
        "repo": args.repo, "base_sha": base, "scout_clone": str(here / "clone"),
        "session_id": summary.get("session_id"), "exit": summary.get("exit"), "subtype": summary.get("subtype"),
        "timed_out": summary.get("timed_out"), "skip_reason": result.get("skip_reason"),
        "examined": result.get("examined"), "cards": cards,
    }


def work(args, env):
    """Run one approved card in a fresh clone; refuses until accept.md sits beside card.json."""
    card_dir = Path(args.card_dir)
    accept = card_dir / "accept.md"
    if not accept.is_file() or not accept.read_text(encoding="utf-8").strip():
        raise RuntimeError(f"no accept.md in {card_dir}: write the accept rule before any worker runs")
    if (card_dir / "clone").exists():
        raise RuntimeError(f"{card_dir / 'clone'} already exists; each worker gets a fresh clone")
    base = make_clone(args.repo, card_dir / "clone", args.ref)["base_sha"]
    prompt = card_dir / "prompt.md"
    spec = argparse.Namespace(kind="work", repo=args.repo, card=str(card_dir / "card.json"), base=base)
    prompt.write_text(render(spec, env), encoding="utf-8")
    run = argparse.Namespace(role="work", dir=str(card_dir / "clone"), prompt_file=str(prompt), out=str(card_dir / "out"),
                             schema=None, minutes=args.minutes, budget_usd=args.budget_usd, model=args.model,
                             provider=args.provider, db=args.db)
    return run_worker(run, env)


def history_path(env):
    state = env.get("XDG_STATE_HOME") or str(Path(env.get("HOME") or Path.home()) / ".local/state")
    return Path(state) / "token-eater/history.jsonl"


def record(args, env):
    path = history_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "repo": args.repo,
        "skill": args.skill,
        "title": args.title,
        "verdict": args.verdict,
        "reason": args.reason,
        "pr": args.pr,
    }
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\n")
    print(json.dumps(entry))
    return 0


def read_history(repo, days, env):
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * 86400))
    entries = []
    path = history_path(env)
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and entry.get("repo") == repo and str(entry.get("at", "")) >= cutoff:
                entries.append(entry)
    return entries


def history(args, env):
    print(json.dumps({"repo": args.repo, "days": args.days, "entries": read_history(args.repo, args.days, env)}))
    return 0


def main(argv=None, env=None):
    env = dict(os.environ if env is None else env)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", type=Path, default=ROUTER_DB, help="hov-router database (read-only)")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("route", help="worker model for the spare-capacity provider")
    r.add_argument("--provider", default="xai")
    m = sub.add_parser("meter", help="route plus that provider's latest fresh usage windows")
    m.add_argument("--provider", default="xai")
    c = sub.add_parser("clone", help="push-disabled clone of owner/repo, a URL or a local path")
    c.add_argument("source")
    c.add_argument("dest")
    c.add_argument("--ref", default="main")
    w = sub.add_parser("run", help="one bounded headless worker session inside a clone")
    w.add_argument("--role", choices=sorted(ROLES), required=True)
    w.add_argument("--dir", required=True)
    w.add_argument("--prompt-file", required=True)
    w.add_argument("--out", required=True)
    w.add_argument("--schema")
    w.add_argument("--minutes", type=int, default=30)
    w.add_argument("--budget-usd", type=float, default=5.0, help="stop once router list price reaches this")
    w.add_argument("--model", help="worker model; default: the route for --provider")
    w.add_argument("--provider", default="xai")
    s = sub.add_parser("spend", help="router requests and list price per worker session id")
    s.add_argument("sessions", nargs="+")
    h = sub.add_parser("history", help="earlier token-eater verdicts for a repo")
    h.add_argument("--repo", required=True)
    h.add_argument("--days", type=int, default=60)
    k = sub.add_parser("record", help="append one verdict to the history")
    k.add_argument("--repo", required=True)
    k.add_argument("--skill", required=True)
    k.add_argument("--title", required=True)
    k.add_argument("--verdict", choices=["accepted", "rejected", "null", "skipped"], required=True)
    k.add_argument("--reason", default="")
    k.add_argument("--pr", default="")
    n = sub.add_parser("render", help="fill a scout or work prompt template")
    n.add_argument("kind", choices=["scout", "work"])
    n.add_argument("--repo", required=True)
    n.add_argument("--open-pr-files", help="scout: file listing paths touched by open PRs")
    n.add_argument("--days", type=int, default=60, help="scout: history window")
    n.add_argument("--skills", help="scout: skill menu file, one '- name: when to use it. Proof: ...' line each")
    n.add_argument("--card", help="work: one approved card (JSON)")
    n.add_argument("--base", help="work: the clone's base commit")
    g = sub.add_parser("land", help="commit a judged patch on a new branch, push it and open a ready PR")
    g.add_argument("--repo", required=True, help="owner/repo (or a clone URL or path, with --gh-repo)")
    g.add_argument("--gh-repo", help="owner/repo for gh when --repo is a URL or path")
    g.add_argument("--patch", required=True)
    g.add_argument("--branch", required=True)
    g.add_argument("--title", required=True, help="commit subject and PR title")
    g.add_argument("--body-file", required=True, help="commit body and PR body")
    g.add_argument("--dest", required=True, help="new directory for the landing clone")
    g.add_argument("--base", default="main")
    g.add_argument("--hooks-path", help="repo-relative hooks directory the repo's checkouts use (core.hooksPath)")
    y = sub.add_parser("repos", help="the user's repos ranked by most recent push, for a bare /token-eater")
    y.add_argument("--days", type=int, default=14)
    y.add_argument("--limit", type=int, default=8)
    o = sub.add_parser("scout", help="clone a repo and run one scout; writes one folder per proposed card")
    o.add_argument("repo", help="owner/repo")
    o.add_argument("run_dir")
    o.add_argument("--ref", default="main")
    o.add_argument("--days", type=int, default=60, help="history window shown to the scout")
    o.add_argument("--skills", help="skill menu file (default prompts/skills.md)")
    o.add_argument("--minutes", type=int, default=25)
    o.add_argument("--budget-usd", type=float, default=8.0)
    o.add_argument("--model")
    o.add_argument("--provider", default="xai")
    q = sub.add_parser("work", help="run one approved card in a fresh clone; needs accept.md beside card.json")
    q.add_argument("repo", help="owner/repo")
    q.add_argument("card_dir")
    q.add_argument("--ref", default="main")
    q.add_argument("--minutes", type=int, default=45)
    q.add_argument("--budget-usd", type=float, default=12.0)
    q.add_argument("--model")
    q.add_argument("--provider", default="xai")
    a = p.parse_args(argv)

    if a.cmd == "route":
        print(json.dumps(find_route(a.provider, a.db, env)))
        return 0
    if a.cmd == "meter":
        now = time.time_ns() // 1_000_000
        print(json.dumps({"route": find_route(a.provider, a.db, env), "meter": read_meter(a.provider, a.db, now)}))
        return 0
    if a.cmd == "clone":
        try:
            print(json.dumps(make_clone(a.source, a.dest, a.ref)))
        except RuntimeError as e:
            return fail(str(e))
        return 0
    if a.cmd == "run":
        if not 1 <= a.minutes <= 180 or not (math.isfinite(a.budget_usd) and a.budget_usd > 0):
            return fail("--minutes must be 1..180 and --budget-usd positive")
        try:
            return run_worker(a, env)
        except (OSError, RuntimeError) as e:
            return fail(str(e))
    if a.cmd == "spend":
        print(json.dumps(read_spend(a.sessions, a.db)))
        return 0
    if a.cmd == "record":
        return record(a, env)
    if a.cmd == "repos":
        try:
            print(json.dumps({"days": a.days, "repos": active_repos(a.days, a.limit, time.time())}))
        except (RuntimeError, ValueError) as e:
            return fail(str(e))
        return 0
    if a.cmd == "land":
        try:
            print(json.dumps(land(a)))
        except (OSError, RuntimeError) as e:
            return fail(str(e))
        return 0
    if a.cmd in ("scout", "work"):
        if not 1 <= a.minutes <= 180 or not (math.isfinite(a.budget_usd) and a.budget_usd > 0):
            return fail("--minutes must be 1..180 and --budget-usd positive")
        try:
            if a.cmd == "work":
                return work(a, env)
            code, result = scout(a, env)
        except (OSError, RuntimeError, ValueError) as e:
            return fail(str(e))
        print(json.dumps(result, indent=1))
        return code
    if a.cmd == "render":
        if a.kind == "work" and not (a.card and a.base):
            return fail("render work needs --card and --base")
        try:
            sys.stdout.write(render(a, env))
        except (OSError, ValueError) as e:
            return fail(str(e))
        return 0
    return history(a, env)


if __name__ == "__main__":
    raise SystemExit(main())
