#!/usr/bin/env python3
"""token-eater's deterministic half for the orchestrated (bare /token-eater) path.

It finds the spare-capacity worker route, reads that route's meter, lists the skills a worker
would have (with a session that sends no model request), makes push-disabled clones, freezes a
card's checks before any worker runs, runs one bounded headless worker session in one clone, runs
the frozen checks on the result, reads back what each session cost, and lands a judged patch as a
ready PR after re-running the checks on the current tip. The calling flagship session chooses and
judges what is worth keeping: nothing here decides that, worker clones have no push target, and
nothing here merges or posts anywhere but the PR.

Subcommands print one JSON object on stdout. Exit 0 means the object was produced (read its
fields); exit 2 means a refusal or unusable input, with the reason on stderr.
"""

import argparse
import difflib
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath

ROUTER_DB = Path.home() / ".config/hov-router/hov-router.db"
PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
WRAP_GATE = Path(__file__).resolve().parent / "wrap_gate.py"
# A scout is told to answer with what it has once it has used this share of its budget or its minutes,
# so the hard stop at the full amount stays a backstop rather than the usual end.
WRAP_SHARE = 0.8
PUSH_DISABLED = "token-eater-push-disabled"
COMMIT_REF = re.compile(r"[0-9a-f]{7,40}")
# How often a running worker's router spend is read. Claude Code cannot price the route's model
# ("unrecognized_model"), so its own --max-budget-usd undercounts: on 2026-12-07 a scout it put at
# $6.68 cost $19.02 at router list price. The router's figure is the one the budget is held to.
# On 2026-12-08 a scout spent about 0.5 USD a minute, and a 60-second poll let it end 1.35 USD past a
# 4 USD budget. Each read is bounded by the session's start time, which keeps it to milliseconds.
POLL_SECONDS = 20
METER_MAX_AGE_MS = 15 * 60 * 1000
ROLES = {
    # Scouts read and report. Workers edit inside their clone. Neither can push (see clone/run).
    "scout": {
        "allowed": "Bash,Read,Glob,Grep",
        "denied": "Edit,Write,NotebookEdit,Task,Agent,WebFetch,WebSearch",
    },
    "work": {"allowed": "Bash,Read,Edit,Write,Glob,Grep,Skill,Task", "denied": ""},
}
DISABLED_TOKEN = "disabled-by-token-eater"
# A session whose whole prompt is a local command prints its init event (skills, slash commands,
# plugins) and sends no model request. A session killed at init still logged one failed request.
PROBE_PROMPT = "/cost"
PROBE_SECONDS = 120
SKILL_NAME = r"[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)?"
MENU_LINE = re.compile(rf"- ({SKILL_NAME}): ")
CHECK_MINUTES = 20
# A push runs the repo's pre-push hook. One that cannot start (git: "cannot exec") left `git push`
# waiting forever on 2026-12-07, so the push gets a deadline and its whole process group is stopped.
PUSH_SECONDS = 900
# Files a worker may change beyond the card's paths: tests, but not the config that decides which
# tests run or how, which a worker could otherwise use to switch the checks off.
TEST_NAME = re.compile(r"test_[^/]*\.py|[^/]*_test\.[A-Za-z0-9]+|[^/]*\.(test|spec)\.[A-Za-z0-9]+")
TEST_DIRS = {"tests", "test", "__tests__", "spec"}
TEST_CONFIG = re.compile(
    r"conftest\.py|.*\.config\.[A-Za-z0-9]+|pytest\.ini|tox\.ini|setup\.(py|cfg)|package\.json|pyproject\.toml"
    r"|Cargo\.toml|tsconfig.*\.json|\..*"
)

# Columns a read may touch. A view or a changed schema cannot widen the read into credentials.
_COLUMNS = {
    "accounts": {"id", "provider", "name"},
    "usage_snapshots": {"account_id", "window_key", "append_order", "timestamp", "resets_at", "active", "utilization"},
    "route_profile_config": {"scope", "profiles_json"},
    "requests": {"client_session_id", "cost_usd", "routed_provider", "routed_model", "success", "timestamp"},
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


def contained_env(env):
    """Environment for worker sessions and check scripts. GitHub tokens get a dead value (gh's git
    credential helper then hands git that value), git's credential helpers are switched off, git
    over SSH fails and the SSH agent is withheld. On 2026-12-07 this host's SSH key authenticated to
    GitHub, so a clone whose push URL alone was disabled could still have pushed to an explicit
    git@github.com address. This stops accidental pushes. It is not a sandbox: a session that sets
    these variables back can still use whatever this user can."""
    child = {k: v for k, v in env.items() if k != "SSH_AUTH_SOCK"}
    count = child.get("GIT_CONFIG_COUNT", "")
    n = int(count) if count.isdigit() else 0
    child.update({
        "GH_TOKEN": DISABLED_TOKEN,
        "GITHUB_TOKEN": DISABLED_TOKEN,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_SSH_COMMAND": "false",
        # An empty credential.helper resets the helper list (git-config(1)), and command-line config
        # (which these variables are) is read after every config file, URL-scoped helpers included.
        f"GIT_CONFIG_KEY_{n}": "credential.helper",
        f"GIT_CONFIG_VALUE_{n}": "",
        "GIT_CONFIG_COUNT": str(n + 1),
        "TOKEN_EATER_DELEGATED": "1",
    })
    return child


def worker_cmd(model, session_id, role, budget_usd, schema=None, stream=False, settings=None):
    """The argv every worker session starts with. The skill probe uses it too, so it sees exactly
    the skills a worker would."""
    cmd = ["claude", "-p", "--model", model, "--session-id", session_id]
    cmd += ["--output-format", "stream-json", "--verbose"] if stream else ["--output-format", "json"]
    cmd += ["--permission-mode", "acceptEdits", "--allowedTools", ROLES[role]["allowed"],
            "--max-budget-usd", str(budget_usd)]
    if ROLES[role]["denied"]:
        cmd += ["--disallowedTools", ROLES[role]["denied"]]
    if schema:
        cmd += ["--json-schema", schema]
    if settings:
        cmd += ["--settings", settings]
    return cmd


def wrap_settings():
    """Session settings that put the wrap-up gate (scripts/wrap_gate.py) before every tool call. It
    runs in the scout's clone, so it is called by absolute path in isolated mode. Where a host allows
    only managed hooks, the gate never runs and the scout ends at the hard stop, as before 0.4.2."""
    hook = {"type": "command", "command": f"python3 -I {shlex.quote(str(WRAP_GATE))}"}
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}})


def stop_group(proc, grace=30):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def init_names(event, key):
    return sorted({s for s in event.get(key) or [] if isinstance(s, str)})


def probe_skills(clone, model, env, timeout=PROBE_SECONDS):
    """Skills and slash commands a worker started in `clone` would have, read from the init event of
    a session whose whole prompt is a local command. That session sends no model request: on
    2026-12-07 the router logged 0 requests for /cost and /context sessions on the worker route."""
    session_id = str(uuid.uuid4())
    proc = subprocess.Popen(
        worker_cmd(model, session_id, "work", 1.0, stream=True), cwd=clone, env=contained_env(env),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(PROBE_PROMPT, timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_group(proc, grace=5)
        return {"status": "unavailable", "reason": f"no answer within {timeout} s", "session_id": session_id}
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "system" and event.get("subtype") == "init":
            plugins = [{"name": p.get("name"), "path": p.get("path")}
                       for p in event.get("plugins") or [] if isinstance(p, dict)]
            return {"status": "available", "session_id": session_id, "skills": init_names(event, "skills"),
                    "slash_commands": init_names(event, "slash_commands"), "plugins": plugins,
                    "sandbox_enabled": event.get("sandbox_enabled")}
    tail = " ".join(err.split())[-300:]
    return {"status": "unavailable", "session_id": session_id,
            "reason": f"the probe printed no init event (exit {proc.returncode}){': ' + tail if tail else ''}"}


def installed(probe):
    return set(probe["skills"]) | set(probe["slash_commands"])


def load_menu(path):
    menu = Path(path or PROMPTS / "skills.md").read_text(encoding="utf-8").strip()
    if not menu:
        raise ValueError("the skill menu is empty")
    return menu


def filter_menu(text, names):
    """Menu lines whose skill a worker has, and the names it lacks. Only '- name: ...' lines count."""
    kept, dropped = [], []
    for line in text.splitlines():
        match = MENU_LINE.match(line)
        if match:
            (kept if match.group(1) in names else dropped).append(line if match.group(1) in names else match.group(1))
    return kept, dropped


def menu_names(lines):
    return [MENU_LINE.match(line).group(1) for line in lines]


def trial_line(name, inventory, menu, proof):
    """The menu line for one skill outside the menu, from its own description, or why it cannot be offered."""
    if name in menu:
        raise RuntimeError(f"{name} is already on the menu; a trial is a skill outside it")
    row = next((r for r in inventory if r["name"] == name), None)
    if row is None:
        raise RuntimeError(f"a worker here does not have the skill {name}; pick a trial from `eat.py skills` candidates")
    if not row["model_invocable"]:
        raise RuntimeError(f"{name} turns off model invocation, so a worker could not run it; pick another trial")
    if not row["description"]:
        raise RuntimeError(f"{name} has no description for a scout to read; pick another trial")
    return f"- {name}: (trial) {row['description']} Proof: {' '.join(proof.split())}"


def trial_candidates(inventory, menu, record):
    """Skills a trial could offer: a worker can run them, they say what they do, and they are not on the menu.
    Untried first, so each run learns about a skill no run has tried. A verdict caused by the run breaking
    (infra) says nothing about the skill, so it does not count as a try (2026-12-08: two trials killed by a
    shell limit went to the back of 153 candidates)."""
    names = [r["name"] for r in inventory if r["model_invocable"] and r["description"] and r["name"] not in menu
             and r["name"].split(":")[-1] != "token-eater"]

    def tries(name):
        return sum(n for label, n in record.get(name, {}).items() if not label.endswith("(infra)"))

    return sorted(names, key=lambda n: (tries(n), n))


def frontmatter(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text.startswith("---"):
        return {}
    meta, key = {}, None
    for line in text.split("---", 2)[1].splitlines():
        if line and not line[0].isspace() and ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            meta[key] = value.strip().strip(">-|").strip().strip('"')
        elif key and line.strip():
            meta[key] = (meta[key] + " " + line.strip()).strip()
    return meta


def skill_file(name, plugins, clone, env):
    home = Path(env.get("HOME") or Path.home())
    config = Path(env.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    if ":" in name:
        plugin, skill = name.split(":", 1)
        roots = [Path(p["path"]) for p in plugins if p.get("name") == plugin and p.get("path")]
        roots.append(config / "skills" / plugin)
        candidates = [c for r in roots for c in (r / "skills" / skill / "SKILL.md", r / "commands" / f"{skill}.md")]
    else:
        roots = (Path(clone) / ".claude/skills", config / "skills", home / ".agents/skills")
        candidates = [r / name / "SKILL.md" for r in roots]
        candidates += [r / f"{name}.md" for r in (Path(clone) / ".claude/commands", config / "commands")]
    return next((c for c in candidates if c.is_file()), None)


def skill_inventory(probe, clone, env):
    """Every installed skill with the file that defines it and its description. Built-in skills
    have no file here, so they come back without one."""
    rows = []
    for name in probe["skills"]:
        path = skill_file(name, probe["plugins"], clone, env)
        meta = frontmatter(path) if path else {}
        rows.append({
            "name": name,
            "file": str(path) if path else None,
            "description": " ".join((meta.get("description") or "").split())[:300] or None,
            "model_invocable": meta.get("disable-model-invocation", "").lower() != "true",
        })
    return rows


def track_record(env, days=180):
    """Verdicts per skill across every repo, split by cause where one was recorded."""
    counts = {}
    for entry in read_history(None, days, env):
        skill = str(entry.get("skill") or "").lstrip("/")
        label = str(entry.get("verdict")) + (f" ({entry['cause']})" if entry.get("cause") else "")
        counts.setdefault(skill, {})
        counts[skill][label] = counts[skill].get(label, 0) + 1
    return counts


def skills(args, env):
    """Probe the skills a worker would have, write the inventory, and say which menu lines survive."""
    model = args.model or find_route(args.provider, args.db, env).get("model")
    if not model:
        raise RuntimeError(f"no worker route for provider {args.provider}; set TOKEN_EATER_WORKER_MODEL or pass --model")
    out = Path(args.out) if args.out else history_path(env).parent / "skills.json"
    if args.dir:
        clone = Path(args.dir).resolve()
        if not (clone / ".git").exists() or any(t != PUSH_DISABLED for t in push_targets(clone)):
            raise RuntimeError(f"{clone} is not a push-disabled clone; make one with `eat.py clone`")
        probe = probe_skills(clone, model, env)
    else:
        # No repo: an empty directory shows the user's and plugins' skills, which is what a trial picks from.
        with tempfile.TemporaryDirectory(prefix="token-eater-skills-") as empty:
            clone = Path(empty)
            probe = probe_skills(clone, model, env)
    if probe["status"] != "available":
        return {"status": "unavailable", "reason": probe["reason"]}
    menu = load_menu(args.menu)
    kept, dropped = filter_menu(menu, installed(probe))
    inventory, record = skill_inventory(probe, clone, env), track_record(env)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"probe_session": probe["session_id"], "skills": inventory,
                               "slash_commands": probe["slash_commands"]}, indent=1) + "\n", encoding="utf-8")
    on_menu = set(menu_names([line for line in menu.splitlines() if MENU_LINE.match(line)]))
    return {"status": "available", "installed": len(probe["skills"]), "menu": menu_names(kept), "menu_dropped": dropped,
            "candidates": trial_candidates(inventory, on_menu, record), "inventory_file": str(out),
            "sandbox_enabled": probe["sandbox_enabled"], "track_record": record}


def is_test_file(path):
    """A file a worker may add or change beyond the card's paths: a test, never test config."""
    parts = path.split("/")
    if TEST_CONFIG.fullmatch(parts[-1]):
        return False
    return bool(TEST_NAME.fullmatch(parts[-1])) or any(p in TEST_DIRS for p in parts[:-1])


def unused_additions(clone, changes):
    """Added non-test files whose name no other non-test file mentions: a helper the change never
    calls, with only its own test behind it. Route files, scripts and migrations are legitimately
    unnamed, so this is a note for the reader of the patch, never a failure."""
    found = []
    for status, path in changes:
        if status != "A" or is_test_file(path):
            continue
        name = PurePosixPath(path)
        stem = name.parent.name if name.stem == "index" else name.stem
        if len(stem) < 3:
            continue
        try:
            hits = git("grep", "-l", "-F", "-e", stem, cwd=clone).splitlines()
        except RuntimeError:  # git grep exits 1 when nothing matches
            hits = []
        if not any(h != path and not is_test_file(h) for h in hits):
            found.append(path)
    return found


def on_card(path, card_paths):
    roots = [p.strip("/") for p in card_paths if p.strip("/")]
    return any(path == r or path.startswith(r + "/") for r in roots)


def file_hashes(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return {}
    return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def drop_tree(clone, dest):
    dest = Path(dest)
    if dest.exists():
        subprocess.run(["git", "worktree", "remove", "--force", "--force", str(dest)], cwd=clone,
                       capture_output=True, check=False)
        shutil.rmtree(dest, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], cwd=clone, capture_output=True, check=False)


def add_tree(clone, dest, sha):
    drop_tree(clone, dest)
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    git("worktree", "add", "--quiet", "--detach", str(dest), sha, cwd=clone)


def run_check(name, tree, checks, env, minutes):
    """Run one check script with the tree as its working directory and the contained environment.
    `$CHECKS` names the checks folder, so a script can call its helpers there."""
    tree = Path(tree).resolve()
    child = contained_env(env)
    child["CHECKS"] = str(Path(checks).resolve())
    started = time.monotonic()
    proc = subprocess.Popen(["bash", str(Path(checks).resolve() / name)], cwd=tree, env=child,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, errors="replace", start_new_session=True)
    try:
        out, err = proc.communicate(timeout=minutes * 60)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        stop_group(proc, grace=5)
        try:
            out, err = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            out, err = "", ""
        code = None
    out = out.replace(str(tree), "<tree>")
    return {"script": name, "exit": code, "timed_out": code is None, "seconds": round(time.monotonic() - started),
            "out": out, "tail": (err + out)[-1500:]}


def same_result(a, b):
    return a["exit"] == b["exit"] and a["out"] == b["out"]


def output_diff(a, b, label_a, label_b, lines=30):
    diff = difflib.unified_diff(a["out"].splitlines(), b["out"].splitlines(), label_a, label_b, lineterm="", n=1)
    text = list(diff)[:lines]
    if a["exit"] != b["exit"]:
        text.insert(0, f"exit {a['exit']} -> {b['exit']}")
    return "\n".join(text)


def brief(result):
    return {k: v for k, v in result.items() if k != "out"} | {"out_sha256": hashlib.sha256(result["out"].encode()).hexdigest()}


def read_lock(card_dir):
    lock_file = Path(card_dir) / "check.json"
    if not lock_file.is_file():
        raise RuntimeError(f"no check.json in {card_dir}: write the checks and run `eat.py check` before any worker runs")
    lock = json.loads(lock_file.read_text(encoding="utf-8"))
    if not lock.get("ready"):
        raise RuntimeError(f"the checks in {card_dir} are not ready: {'; '.join(lock.get('problems') or [])}")
    if file_hashes(Path(card_dir) / "checks") != lock.get("files"):
        raise RuntimeError(f"{Path(card_dir) / 'checks'} changed after `eat.py check` froze it; "
                           "a check rewritten after the work exists cannot judge that work")
    return lock


def check(args, env):
    """Run the card's checks on the base tree and freeze them. pass.sh passes on base. `same` (a
    refactor): a planted break.patch changes what same.sh prints. `fix` (a bug): repro.sh fails on
    base; a same.sh and break.patch beside it are proven the same way."""
    card_dir = Path(args.card_dir).resolve()
    checks = card_dir / "checks"
    if not (card_dir / "card.json").is_file():
        raise RuntimeError(f"no card.json in {card_dir}")
    if (card_dir / "clone").exists():
        raise RuntimeError(f"a worker already ran on {card_dir}; its checks stay as they were frozen")
    needed = ["pass.sh"] + (["same.sh", "break.patch"] if args.kind == "same" else ["repro.sh"])
    missing = [n for n in needed if not (checks / n).is_file()]
    if missing:
        raise RuntimeError(f"{checks} lacks {', '.join(missing)}")
    source = Path(args.clone).resolve() if args.clone else card_dir.parent / "scout" / "clone"
    if not (source / ".git").exists():
        raise RuntimeError(f"{source} is not a clone; pass --clone with the scout's clone")
    base = git("rev-parse", "--verify", f"{args.base or 'HEAD'}^{{commit}}", cwd=source)
    hashes = file_hashes(checks)
    trees = card_dir / "check"
    results, problems = {}, []
    try:
        add_tree(source, trees / "base", base)
        results["pass"] = run_check("pass.sh", trees / "base", checks, env, args.minutes)
        if (checks / "same.sh").is_file():
            results["same"] = run_check("same.sh", trees / "base", checks, env, args.minutes)
        if results["pass"]["exit"] != 0:
            problems.append("pass.sh fails on base, so it cannot show that the work broke nothing")
        if (checks / "break.patch").is_file() and "same" not in results:
            problems.append("break.patch has no same.sh to break")
        elif (checks / "break.patch").is_file():
            add_tree(source, trees / "broken", base)
            try:
                git("apply", str(checks / "break.patch"), cwd=trees / "broken")
            except RuntimeError as e:
                problems.append(f"break.patch does not apply to base: {e}")
            else:
                results["broken"] = run_check("same.sh", trees / "broken", checks, env, args.minutes)
                if same_result(results["broken"], results["same"]):
                    problems.append("same.sh prints the same with break.patch applied, so it would not notice a change")
        if args.kind == "fix":
            results["repro"] = run_check("repro.sh", trees / "base", checks, env, args.minutes)
            if results["repro"]["exit"] == 0:
                problems.append("repro.sh passes on base, so it does not reproduce the bug")
    finally:
        for name in ("base", "broken"):
            drop_tree(source, trees / name)
    trees.mkdir(parents=True, exist_ok=True)
    if "same" in results:
        (trees / "base-same.out").write_text(results["same"]["out"], encoding="utf-8")
    lock = {"kind": args.kind, "base_sha": base, "source": str(source), "files": hashes, "ready": not problems,
            "problems": problems, "results": {k: brief(v) for k, v in results.items()}}
    (card_dir / "check.json").write_text(json.dumps(lock, indent=1) + "\n", encoding="utf-8")
    return lock


def judge(args, env):
    """Run the frozen checks on the worker's result. Mechanical only: whether the change is worth
    keeping stays the calling session's call."""
    card_dir = Path(args.card_dir).resolve()
    lock = read_lock(card_dir)
    checks, clone = card_dir / "checks", card_dir / "clone"
    card = json.loads((card_dir / "card.json").read_text(encoding="utf-8"))
    summary_file = card_dir / "out" / "summary.json"
    if not summary_file.is_file():
        raise RuntimeError(f"no worker result in {card_dir / 'out'}; run `eat.py work` first")
    base = lock["base_sha"]
    problems, notes, results = [], [], {}
    if git("rev-parse", "HEAD", cwd=clone) != base and json.loads(summary_file.read_text()).get("commits_added") == 0:
        problems.append(f"the worker clone is not on the frozen base {base[:12]}")
    git("add", "--all", "--intent-to-add", cwd=clone)
    patch = git("diff", "--binary", base, cwd=clone) + "\n"
    (card_dir / "judged.patch").write_text(patch, encoding="utf-8")
    changes = [line.split("\t", 1) for line in git("diff", "--name-status", "--no-renames", base, cwd=clone).splitlines()]
    verdict = {"card": card.get("title"), "skill": card.get("skill"), "kind": lock["kind"], "base_sha": base,
               "changed": [f"{s} {p}" for s, p in changes], "patch": str(card_dir / "judged.patch"),
               "patch_sha256": hashlib.sha256(patch.encode()).hexdigest(), "checks_files": lock["files"]}
    if not changes:
        verdict.update(passed=False, null=True, problems=["the worker changed nothing"], notes=[], results={})
    else:
        for status, path in changes:
            if on_card(path, card.get("paths") or []):
                continue
            if status == "D":
                problems.append(f"deletes {path}, which is not on the card")
            elif not is_test_file(path):
                problems.append(f"changes {path}, which is neither on the card nor a test file")
        if push_targets(clone) != [PUSH_DISABLED]:
            problems.append(f"the worker clone gained push targets: {push_targets(clone)}")
        for path in unused_additions(clone, changes):
            notes.append(f"adds {path}, which no file outside tests names: if the change is meant to use it, nothing does yet")
        results["pass"] = run_check("pass.sh", clone, checks, env, args.minutes)
        if results["pass"]["exit"] != 0:
            problems.append("pass.sh fails on the result")
        if (checks / "same.sh").is_file():
            # The worker's shell can reach the card folder, so the saved base output is checked
            # against the hash frozen with the lock before anything is compared with it.
            saved = (card_dir / "check" / "base-same.out").read_text(encoding="utf-8")
            if hashlib.sha256(saved.encode()).hexdigest() != lock["results"]["same"]["out_sha256"]:
                raise RuntimeError(f"{card_dir / 'check' / 'base-same.out'} changed after `eat.py check`; judge cannot trust it")
            base_same = {"exit": lock["results"]["same"]["exit"], "out": saved}
            results["same"] = run_check("same.sh", clone, checks, env, args.minutes)
            if not same_result(base_same, results["same"]):
                problems.append("same.sh prints something different after the work:\n"
                                + output_diff(base_same, results["same"], "base", "after"))
        trees = card_dir / "check"
        if "broken" in lock["results"]:
            # The break was caught on base; catch it on the result too, or the work made the check blind.
            add_tree(clone, trees / "after-broken", base)
            try:
                git("apply", "--binary", str(card_dir / "judged.patch"), cwd=trees / "after-broken")
                git("apply", str(checks / "break.patch"), cwd=trees / "after-broken")
            except RuntimeError:
                notes.append("break.patch does not apply to the result, so same.sh's sensitivity was not re-proven there")
            else:
                results["after_broken"] = run_check("same.sh", trees / "after-broken", checks, env, args.minutes)
                if same_result(results["after_broken"], results["same"]):
                    problems.append("same.sh no longer notices break.patch on the result")
            finally:
                drop_tree(clone, trees / "after-broken")
        if lock["kind"] == "fix":
            results["repro"] = run_check("repro.sh", clone, checks, env, args.minutes)
            if results["repro"]["exit"] != 0:
                problems.append("repro.sh still fails after the work")
            tests = [p for s, p in changes if s != "D" and is_test_file(p)]
            if tests:
                # Secondary evidence: the worker's own tests on base code should fail.
                add_tree(clone, trees / "red", base)
                try:
                    for path in tests:
                        target = trees / "red" / path
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(clone / path, target)
                    results["red"] = run_check("pass.sh", trees / "red", checks, env, args.minutes)
                finally:
                    drop_tree(clone, trees / "red")
                if results["red"]["exit"] == 0:
                    notes.append("pass.sh with the worker's tests passes on base code: those tests do not catch the bug")
                else:
                    notes.append("the worker's tests fail on base code, as they should; see results.red.tail for why")
            else:
                notes.append("the worker added or changed no test file")
        verdict.update(passed=not problems, null=False, problems=problems, notes=notes,
                       results={k: brief(v) for k, v in results.items()})
    (card_dir / "judge.json").write_text(json.dumps(verdict, indent=1) + "\n", encoding="utf-8")
    return verdict


def status(args, env):
    """Where each card of a run stands, so a later session can pick the run up from disk."""
    recorded = {(e.get("repo"), e.get("title")): e for e in read_history(None, 3650, env)}
    cards = []
    for card_file in sorted(Path(args.run_dir).glob("*/*/card.json")):
        d = card_file.parent
        card = json.loads(card_file.read_text(encoding="utf-8"))
        state, extra = "proposed", {}
        for name, label in (("check.json", "checked"), ("out/summary.json", "worked"),
                            ("judge.json", "judged"), ("landed.json", "landed")):
            f = d / name
            if not f.is_file():
                continue
            data = json.loads(f.read_text(encoding="utf-8"))
            state = label
            if name == "check.json" and not data.get("ready"):
                state = "checks not ready"
            if name == "judge.json":
                state = "judged: " + ("null" if data.get("null") else "passed" if data.get("passed") else "failed")
            if name == "landed.json":
                extra["pr"] = data.get("pr")
        repo = d.parent.name.replace("__", "/", 1)
        entry = recorded.get((repo, card.get("title")))
        if entry:
            extra["recorded"] = entry.get("verdict") + (f" ({entry['cause']})" if entry.get("cause") else "")
            if state in ("proposed", "checks not ready", "checked"):
                state = "recorded: " + extra["recorded"]
        cards.append({"dir": str(d), "repo": repo, "skill": card.get("skill"),
                      "title": card.get("title"), "state": state, **extra})
    return {"run": str(Path(args.run_dir).resolve()), "cards": cards}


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
    skill_check = None
    slash = re.match(rf"/({SKILL_NAME})(?:\s|$)", prompt) if args.role == "work" else None
    if slash:
        # A missing skill fails quietly: on 2026-12-07 `claude -p "/no-such-skill ..."` exited
        # "success" with a note that the command was not installed. Check first, for free.
        probe = probe_skills(clone, model, env)
        if probe["status"] == "available" and slash.group(1) not in installed(probe):
            return fail(f"refusing before any spend: a worker in {clone} has no skill or command "
                        f"/{slash.group(1)} (probe session {probe['session_id']} sent no model request)")
        skill_check = "installed" if probe["status"] == "available" else f"not checked: {probe['reason']}"
    session_id = str(uuid.uuid4())
    schema = Path(args.schema).read_text(encoding="utf-8") if args.schema else None
    child_env = contained_env(env)
    out.mkdir(parents=True, exist_ok=True)
    wrap_file = None
    if args.role == "scout":
        wrap_file = (out / "wrap-up").resolve()
        wrap_file.unlink(missing_ok=True)
        child_env["TOKEN_EATER_WRAP_FILE"] = str(wrap_file)
    cmd = worker_cmd(model, session_id, args.role, args.budget_usd, schema,
                     settings=wrap_settings() if wrap_file else None)
    base = git("rev-parse", "HEAD", cwd=clone)
    # Written before the session starts: a caller killed mid-run (2026-12-08: a 10-minute shell limit)
    # leaves no summary, and this is then the only record of which router session was whose.
    since_ms = time.time_ns() // 1_000_000 - 60_000
    (out / "session.json").write_text(json.dumps({"session_id": session_id, "role": args.role, "model": model,
                                                  "started": datetime.now().astimezone().isoformat(timespec="seconds"),
                                                  "pid": os.getpid()}) + "\n", encoding="utf-8")
    started = time.monotonic()
    deadline = started + args.minutes * 60
    stopped = wrapped = None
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
                spent = session_price(session_id, args.db, since_ms)
                if spent is not None and spent >= args.budget_usd:
                    stopped = "router_budget"
                    break
                if wrap_file and not wrapped:
                    if spent is not None and spent >= WRAP_SHARE * args.budget_usd:
                        wrapped = "budget"
                    elif time.monotonic() - started >= WRAP_SHARE * args.minutes * 60:
                        wrapped = "time"
                    if wrapped:
                        wrap_file.write_text(wrapped + "\n", encoding="utf-8")
        if stopped:
            stop_group(proc)
    summary = {
        "role": args.role,
        "model": model,
        "dir": str(clone),
        "base_sha": base,
        "session_id": session_id,
        "exit": proc.returncode,
        "timed_out": stopped == "deadline",
        "stopped": stopped,
        "wrapped_up": wrapped,
        "skill_check": skill_check,
        "duration_s": round(time.monotonic() - started),
    }
    try:
        envelope = json.loads((out / "envelope.json").read_text(encoding="utf-8"))
    except ValueError:
        envelope = {}
    if isinstance(envelope, dict):
        summary.update(
            session_id=envelope.get("session_id") or session_id,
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
    summary["router_list_price_usd"] = session_price(session_id, args.db, since_ms)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if not quiet:
        print(json.dumps(summary))
    return 0


def land(args, env):
    """Open a ready PR for a judged card from a fresh, push-capable clone outside every checkout,
    after re-running the frozen checks on the current tip of the base branch with the patch applied."""
    card_dir = Path(args.card_dir).resolve()
    lock = read_lock(card_dir)
    verdict_file = card_dir / "judge.json"
    if not verdict_file.is_file():
        raise RuntimeError(f"no judge.json in {card_dir}; run `eat.py judge` first")
    verdict = json.loads(verdict_file.read_text(encoding="utf-8"))
    if not verdict.get("passed"):
        raise RuntimeError(f"the judged result did not pass: {'; '.join(verdict.get('problems') or [])}")
    patch = card_dir / "judged.patch"
    text = patch.read_text(encoding="utf-8")
    if hashlib.sha256(text.encode()).hexdigest() != verdict.get("patch_sha256") or verdict.get("checks_files") != lock["files"]:
        raise RuntimeError("judged.patch or the checks changed after `eat.py judge`; judge again")
    checks = card_dir / "checks"
    dest = Path(args.dest) if args.dest else card_dir / "land"
    if dest.exists():
        raise RuntimeError(f"{dest} already exists")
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
    tip = git("rev-parse", "HEAD", cwd=dest)
    recheck, problems = {}, []
    if (checks / "same.sh").is_file():
        # Compare against the tip as it is now, not the scout's base: main may have moved.
        tip_tree = card_dir / "check" / "tip"
        add_tree(dest, tip_tree, tip)
        try:
            recheck["same_tip"] = run_check("same.sh", tip_tree, checks, env, args.minutes)
        finally:
            drop_tree(dest, tip_tree)
    git("apply", "--3way", "--index", str(patch), cwd=dest)
    recheck["pass"] = run_check("pass.sh", dest, checks, env, args.minutes)
    if recheck["pass"]["exit"] != 0:
        problems.append("pass.sh fails")
    if "same_tip" in recheck:
        recheck["same"] = run_check("same.sh", dest, checks, env, args.minutes)
        if not same_result(recheck["same_tip"], recheck["same"]):
            problems.append("same.sh differs:\n" + output_diff(recheck["same_tip"], recheck["same"], "tip", "tip+patch"))
    if lock["kind"] == "fix":
        recheck["repro"] = run_check("repro.sh", dest, checks, env, args.minutes)
        if recheck["repro"]["exit"] != 0:
            problems.append("repro.sh fails")
    if problems:
        raise RuntimeError(f"re-check on {args.base} at {tip[:12]} with the patch failed, so nothing was committed or "
                           f"pushed ({dest}): {'; '.join(problems)}\n{recheck['pass']['tail'][-600:]}")
    files = git("diff", "--cached", "--name-only", cwd=dest).splitlines()
    body = Path(args.body_file).read_text(encoding="utf-8").strip()
    message = dest / ".git" / "TOKEN_EATER_MSG"
    message.write_text(f"{args.title}\n\n{body}\n", encoding="utf-8")
    git("commit", "--quiet", "-F", str(message), cwd=dest)
    result = {"dest": str(dest.resolve()), "branch": args.branch, "tip": tip, "commit": git("rev-parse", "HEAD", cwd=dest),
              "files": files, "recheck": {k: v["exit"] for k, v in recheck.items()}}
    push = subprocess.Popen(["git", "push", "--quiet", "-u", "origin", args.branch], cwd=dest, text=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        _, err = push.communicate(timeout=PUSH_SECONDS)
    except subprocess.TimeoutExpired:
        stop_group(push, grace=5)
        raise RuntimeError(f"git push did not finish in {PUSH_SECONDS} s (a pre-push hook that never returns?); "
                           f"the commit stays in {dest}") from None
    if push.returncode:
        raise RuntimeError(f"git push failed: {err.strip()[:300]}")
    gh_repo = args.gh_repo or args.repo
    pr = subprocess.run(
        ["gh", "pr", "create", "--repo", gh_repo, "--base", args.base, "--head", args.branch,
         "--title", args.title, "--body-file", args.body_file],
        text=True, capture_output=True, check=False,
    )
    if pr.returncode:
        raise RuntimeError(f"branch pushed, but gh pr create failed: {pr.stderr.strip()[:300]}")
    result["pr"] = pr.stdout.strip().splitlines()[-1] if pr.stdout.strip() else ""
    (card_dir / "landed.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    return result


def session_price(session_id, db, since_ms=None):
    """Router list price so far for one session, or None when the router cannot be read."""
    spend = read_spend([session_id], db, since_ms)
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


def read_spend(sessions, db, since_ms=None):
    """Router list price per session. With since_ms (epoch milliseconds), only rows from then on are
    read: the session id sits inside a JSON header, so an unbounded read parses every row (on
    2026-12-08, 1.3 million rows: 0.9 s warm and 17 s cold, against 2 ms bounded)."""
    conn = open_router(db)
    if conn is None:
        return {"status": "unavailable", "reason": f"no readable hov-router database at {db}"}
    marks = ",".join("?" * len(sessions))
    # Claude Code sends a JSON session header ({"device_id":..., "session_id":...}); older rows hold the bare id.
    # Rows the router wrote before 2026-12-24 hold the JSON cut off after the session id, so it is read as text.
    mark = """instr(client_session_id, '"session_id":"')"""
    rest = f"substr(client_session_id, {mark} + 14)"
    sid = f"""CASE WHEN json_valid(client_session_id) THEN json_extract(client_session_id, '$.session_id')
                   WHEN {mark} THEN substr({rest}, 1, instr({rest} || '"', '"') - 1)
                   ELSE client_session_id END"""

    def query(bounded):
        sql = f"""
            SELECT {sid} AS sid, count(*), sum(coalesce(cost_usd, 0)), sum(CASE WHEN success THEN 0 ELSE 1 END),
                   group_concat(DISTINCT routed_provider), group_concat(DISTINCT routed_model)
            FROM requests WHERE {'timestamp >= ? AND ' if bounded else ''}{sid} IN ({marks}) GROUP BY sid"""
        return conn.execute(sql, ([since_ms] if bounded else []) + list(sessions)).fetchall()

    try:
        with closing(conn):
            try:
                rows = query(since_ms is not None)
            except sqlite3.DatabaseError:
                if since_ms is None:
                    raise
                # A router whose requests have no readable timestamp still answers unbounded: a budget
                # stop that reads nothing would never fire.
                rows = query(False)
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
            f"- {e.get('verdict')}{' (' + e['cause'] + ')' if e.get('cause') else ''}: {e.get('title')} ({e.get('skill')})"
            f"{' - ' + e['reason'] if e.get('reason') else ''}"
            for e in read_history(args.repo, args.days, env)
        ]
        menu = load_menu(getattr(args, "skills", None))
        values = {"REPO": args.repo, "OPEN_PR_FILES": files or "(none)", "HISTORY": "\n".join(lines) or "(none)",
                  "SKILLS": menu}
        template = (PROMPTS / "scout.md").read_text(encoding="utf-8")
    else:
        card = json.loads(Path(args.card).read_text(encoding="utf-8"))
        missing = [f for f in CARD_FIELDS if not card.get(f)]
        if missing:
            raise ValueError(f"card lacks {', '.join(missing)}")
        if not re.fullmatch(SKILL_NAME, card["skill"].lstrip("/")):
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
    if args.trial and not (args.trial_proof or "").strip():
        raise RuntimeError("--trial needs --trial-proof: what a check can prove about that skill's result")
    if not (args.trial or args.no_trial or args.skills):
        raise RuntimeError("say which skill outside the menu this scout tries: --trial NAME --trial-proof TEXT, "
                           "or why none: --no-trial REASON (candidates: `eat.py skills`)")
    root = Path(args.run_dir) / args.repo.replace("/", "__")
    here = root / "scout"
    if here.exists():
        raise RuntimeError(f"{here} already exists; use a new run directory")
    here.mkdir(parents=True)
    base = make_clone(args.repo, here / "clone", args.ref)["base_sha"]
    model = args.model or find_route(args.provider, args.db, env).get("model")
    if not model:
        raise RuntimeError(f"no worker route for provider {args.provider}; set TOKEN_EATER_WORKER_MODEL or pass --model")
    # Offer the scout only skills a worker in this repo has; a card naming a missing one is wasted.
    menu, dropped, probe = load_menu(args.skills), [], probe_skills(here / "clone", model, env)
    if probe["status"] == "available":
        kept, dropped = filter_menu(menu, installed(probe))
        inventory = skill_inventory(probe, here / "clone", env)
        (here / "skills.json").write_text(json.dumps({"probe_session": probe["session_id"], "skills": inventory,
                                                     "slash_commands": probe["slash_commands"]}, indent=1) + "\n",
                                          encoding="utf-8")
        if args.trial:
            kept.append(trial_line(args.trial, inventory, set(menu_names(kept)) | set(dropped), args.trial_proof))
        if not kept:
            raise RuntimeError(f"a worker in {args.repo} has none of the menu's skills ({', '.join(dropped)}); install one, "
                               f"or offer an installed skill as --trial (inventory: {here / 'skills.json'})")
        menu = "\n".join(kept)
    elif args.trial:
        raise RuntimeError(f"a trial needs the skills a worker has, and the probe got none ({probe['reason']}); "
                           "scout with --no-trial")
    (here / "menu.md").write_text(menu + "\n", encoding="utf-8")
    files = here / "open-pr-files.txt"
    files.write_text(open_pr_files(args.repo), encoding="utf-8")
    prompt = here / "prompt.md"
    spec = argparse.Namespace(kind="scout", repo=args.repo, open_pr_files=str(files), days=args.days,
                              skills=str(here / "menu.md"))
    prompt.write_text(render(spec, env), encoding="utf-8")
    run = argparse.Namespace(role="scout", dir=str(here / "clone"), prompt_file=str(prompt), out=str(here / "out"),
                             schema=str(PROMPTS / "card.schema.json"), minutes=args.minutes,
                             budget_usd=args.budget_usd, model=model, provider=args.provider, db=args.db)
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
    outcome = {
        "repo": args.repo, "base_sha": base, "scout_clone": str(here / "clone"),
        "session_id": summary.get("session_id"), "exit": summary.get("exit"), "subtype": summary.get("subtype"),
        "timed_out": summary.get("timed_out"), "stopped": summary.get("stopped"),
        "wrapped_up": summary.get("wrapped_up"), "skip_reason": result.get("skip_reason"),
        "examined": result.get("examined"), "cards": cards,
        "menu": menu_names([line for line in menu.splitlines() if MENU_LINE.match(line)]), "menu_dropped": dropped,
        "skills_probe": "installed skills read" if probe["status"] == "available" else f"menu not filtered: {probe['reason']}",
        "trial": None,
    }
    if args.trial:
        jobs = sum(1 for c in cards if str(c.get("skill") or "").lstrip("/") == args.trial)
        outcome["trial"] = {"skill": args.trial, "jobs": jobs}
        short = args.trial.split(":")[-1].lower()
        notes = [str(e) for e in result.get("examined") or [] if short in str(e).lower()]
        # A scout told to wrap up early may never have looked for the trial's job: keep its miss only
        # when it says what it checked for the trial.
        finished = summary.get("subtype") == "success" and not summary.get("timed_out") and result
        if not jobs and finished and (notes or not summary.get("wrapped_up")):
            # Keep a finished scout's miss, so the next run's candidates put untried skills first and this repo's
            # next scout sees the trial. No cause: a scout cannot tell a skill that does not fit from code it
            # could not run (it installs nothing).
            reason = " ".join((" ".join(notes) or str(result.get("skip_reason") or "") or "no job proposed for it").split())
            write_history(env, {"repo": args.repo, "skill": args.trial, "title": f"trial: {args.trial}",
                                "verdict": "skipped", "cause": "", "reason": reason[:400], "pr": None})
            outcome["trial"]["recorded"] = "skipped"
    elif args.no_trial:
        outcome["trial"] = {"skill": None, "reason": args.no_trial}
    (here / "result.json").write_text(json.dumps(outcome, indent=1) + "\n", encoding="utf-8")
    return code, outcome


def work(args, env):
    """Run one approved card in a fresh clone at the base its frozen checks ran on; refuses until
    `eat.py check` froze ready checks, and if they changed since."""
    card_dir = Path(args.card_dir)
    lock = read_lock(card_dir)
    if args.ref and not lock["base_sha"].startswith(args.ref):
        raise RuntimeError(f"the checks were frozen on {lock['base_sha'][:12]}; the worker starts there, not on {args.ref}")
    if (card_dir / "clone").exists():
        raise RuntimeError(f"{card_dir / 'clone'} already exists; each worker gets a fresh clone")
    base = make_clone(args.repo, card_dir / "clone", lock["base_sha"])["base_sha"]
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


def write_history(env, fields):
    path = history_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **fields}
    with path.open("a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\n")
    return entry


def record(args, env):
    entry = write_history(env, {"repo": args.repo, "skill": args.skill, "title": args.title, "verdict": args.verdict,
                                "cause": args.cause, "reason": args.reason, "pr": args.pr})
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
            if isinstance(entry, dict) and repo in (None, entry.get("repo")) and str(entry.get("at", "")) >= cutoff:
                entries.append(entry)
    return entries


def history(args, env):
    print(json.dumps({"repo": args.repo, "days": args.days, "entries": read_history(args.repo, args.days, env)}))
    return 0


# Claude Code 2.1.339 stops a background Bash command after 10 minutes unless the call carries a longer
# timeout, and the stop reaches the processes the command started: on 2026-12-08 two scouts' sessions died
# with eat.py, though each ran in its own process group. A long command therefore runs in a process forked
# twice, outside the caller's process tree, while the caller only waits for it. If the caller is stopped,
# the run keeps its budget stop, deadline and summary; the same command run again waits for that run and
# prints its output, and another scout or worker for the same target is refused while one runs.
LONG_COMMANDS = ("scout", "work", "run")
RUNNER = "TOKEN_EATER_RUNNER"
WAIT_SECONDS = 1
REPLAY_SECONDS = 12 * 3600
KEEP_JOB_DAYS = 7


def jobs_root(env):
    return history_path(env).parent / "jobs"


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # A runner whose new parent never reaps it stays a zombie: dead all the same.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def job_state(job):
    """done, running, dead, or None before the runner has written its pid."""
    if (job / "exit").is_file():
        return "done"
    try:
        pid = int((job / "pid").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return "running" if pid_alive(pid) else "dead"


def job_target(a):
    if a.cmd == "scout":
        return a.repo
    return str(Path(a.card_dir if a.cmd == "work" else a.dir).resolve())


def replay(job):
    sys.stderr.write((job / "stderr").read_text(encoding="utf-8", errors="replace"))
    sys.stdout.write((job / "stdout").read_text(encoding="utf-8", errors="replace"))
    return int((job / "exit").read_text(encoding="utf-8").strip() or 70)


def wait_job(job, start_grace=30):
    begun = time.monotonic()
    while True:
        state = job_state(job)
        if state == "done":
            return replay(job)
        if state == "dead" or (state is None and time.monotonic() - begun > start_grace):
            sys.stderr.write((job / "stderr").read_text(encoding="utf-8", errors="replace")
                             if (job / "stderr").is_file() else "")
            return fail(f"the run in {job} stopped before it finished")
        time.sleep(WAIT_SECONDS)


def run_job(job, argv, env):
    """The detached side: run the command with its output in the job folder, then write its exit code."""
    for fd, name in ((1, "stdout"), (2, "stderr")):
        target = os.open(job / name, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        os.dup2(target, fd)
        os.close(target)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    # The interpreter's own streams write to descriptors 1 and 2, which now point at the job files.
    sys.stdout, sys.stderr = sys.__stdout__ or sys.stdout, sys.__stderr__ or sys.stderr
    (job / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
    code = 70
    try:
        code = main(argv, {**env, RUNNER: str(job)})
    except BaseException as e:  # noqa: BLE001 - whatever stops the run, the waiter must learn it ended
        sys.stderr.write(f"token-eater: the run failed: {e!r}\n")
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        (job / "exit.tmp").write_text(f"{code}\n", encoding="utf-8")
        (job / "exit.tmp").replace(job / "exit")
    return code


def run_detached(argv, env, a):
    root = jobs_root(env)
    job = root / hashlib.sha256(json.dumps([os.getcwd(), argv]).encode()).hexdigest()[:16]
    state = job_state(job)
    # Only a finished session is replayed: a refusal before any spend runs again once its cause is fixed.
    if (state == "done" and (job / "exit").read_text(encoding="utf-8").strip() == "0"
            and time.time() - (job / "exit").stat().st_mtime < REPLAY_SECONDS):
        print(f"token-eater: this exact command already ran ({job}); its output follows", file=sys.stderr)
        return replay(job)
    starting = state is None and (job / "meta.json").is_file() and time.time() - (job / "meta.json").stat().st_mtime < 60
    if state == "running" or starting:
        print(f"token-eater: this exact command is already running ({job}); waiting for it", file=sys.stderr)
        return wait_job(job)
    target = job_target(a)
    for meta_file in sorted(root.glob("*/meta.json")):
        other = meta_file.parent
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        other_state = job_state(other)
        if other_state == "done" and time.time() - (other / "exit").stat().st_mtime > KEEP_JOB_DAYS * 86400:
            shutil.rmtree(other, ignore_errors=True)
        elif other != job and meta.get("cmd") == a.cmd and meta.get("target") == target and (
                other_state == "running" or (other_state is None and time.time() - meta_file.stat().st_mtime < 60)):
            return fail(f"a {a.cmd} for {target} is already running ({other}); to wait for it, run its "
                        f"command again from {meta.get('cwd')}: eat.py {shlex.join(meta.get('argv') or [])}")
    shutil.rmtree(job, ignore_errors=True)
    job.mkdir(parents=True)
    (job / "meta.json").write_text(json.dumps({
        "cmd": a.cmd, "target": target, "argv": argv, "cwd": os.getcwd(),
        "started": datetime.now().astimezone().isoformat(timespec="seconds")}) + "\n", encoding="utf-8")
    sys.stdout.flush()
    sys.stderr.flush()
    child = os.fork()
    if child == 0:
        code = 70
        try:
            os.setsid()
            if os.fork() == 0:
                code = run_job(job, argv, env)
            else:
                code = 0
        finally:
            os._exit(code)
    os.waitpid(child, 0)
    print(f"token-eater: running in a process of its own ({job}): if this command is stopped, the run goes on; "
          "run the same command again to wait for it", file=sys.stderr)
    return wait_job(job)


def main(argv=None, env=None):
    env = dict(os.environ if env is None else env)
    argv = list(sys.argv[1:] if argv is None else argv)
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
    h = sub.add_parser("history", help="earlier token-eater verdicts, for one repo or all")
    h.add_argument("--repo", help="owner/name; every repo when left out")
    h.add_argument("--days", type=int, default=60)
    k = sub.add_parser("record", help="append one verdict to the history")
    k.add_argument("--repo", required=True)
    k.add_argument("--skill", required=True)
    k.add_argument("--title", required=True)
    k.add_argument("--verdict", choices=["accepted", "rejected", "null", "skipped"], required=True)
    k.add_argument("--cause", choices=["skill", "plan", "rule", "infra"], default="",
                   help="why: the skill's work fell short, the planner dropped it, a rule set before the work said "
                        "no, or the run broke (deadline, budget, missing skill)")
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
    g = sub.add_parser("land", help="re-check a judged card on the current tip, then push a branch and open a ready PR")
    g.add_argument("--repo", required=True, help="owner/repo (or a clone URL or path, with --gh-repo)")
    g.add_argument("--gh-repo", help="owner/repo for gh when --repo is a URL or path")
    g.add_argument("--card-dir", required=True, help="the judged card; its judged.patch is what lands")
    g.add_argument("--branch", required=True)
    g.add_argument("--title", required=True, help="commit subject and PR title")
    g.add_argument("--body-file", required=True, help="commit body and PR body")
    g.add_argument("--dest", help="new directory for the landing clone (default <card-dir>/land)")
    g.add_argument("--base", default="main")
    g.add_argument("--hooks-path", help="repo-relative hooks directory the repo's checkouts use (core.hooksPath)")
    g.add_argument("--minutes", type=int, default=CHECK_MINUTES, help="per check script")
    y = sub.add_parser("repos", help="the user's repos ranked by most recent push, for a bare /token-eater")
    y.add_argument("--days", type=int, default=14)
    y.add_argument("--limit", type=int, default=8)
    o = sub.add_parser("scout", help="clone a repo and run one scout; writes one folder per proposed card")
    o.add_argument("repo", help="owner/repo")
    o.add_argument("run_dir")
    o.add_argument("--ref", default="main")
    o.add_argument("--days", type=int, default=60, help="history window shown to the scout")
    o.add_argument("--skills", help="skill menu file (default prompts/skills.md); filtered to what a worker has")
    trial = o.add_mutually_exclusive_group()
    trial.add_argument("--trial", metavar="NAME", help="one installed skill outside the menu to offer this scout")
    trial.add_argument("--no-trial", metavar="REASON", help="why this scout gets no trial skill")
    o.add_argument("--trial-proof", metavar="TEXT", help="with --trial: what a check can prove about its result")
    o.add_argument("--minutes", type=int, default=25)
    o.add_argument("--budget-usd", type=float, default=8.0)
    o.add_argument("--model")
    o.add_argument("--provider", default="xai")
    q = sub.add_parser("work", help="run one approved card in a fresh clone; needs ready frozen checks")
    q.add_argument("repo", help="owner/repo")
    q.add_argument("card_dir")
    q.add_argument("--ref", help="must match the base the checks were frozen on (the default)")
    q.add_argument("--minutes", type=int, default=45)
    q.add_argument("--budget-usd", type=float, default=12.0)
    q.add_argument("--model")
    q.add_argument("--provider", default="xai")
    e = sub.add_parser("check", help="run a card's checks on base and freeze them (checks/pass.sh and more)")
    e.add_argument("card_dir")
    e.add_argument("--kind", choices=["same", "fix"], required=True,
                   help="same: a refactor (same.sh, break.patch); fix: a bug (repro.sh fails on base)")
    e.add_argument("--clone", help="clone at the card's base (default <card-dir>/../scout/clone)")
    e.add_argument("--base", help="commit in that clone (default its HEAD)")
    e.add_argument("--minutes", type=int, default=CHECK_MINUTES, help="per check script")
    j = sub.add_parser("judge", help="run the frozen checks on the worker's result and write judge.json")
    j.add_argument("card_dir")
    j.add_argument("--minutes", type=int, default=CHECK_MINUTES, help="per check script")
    t = sub.add_parser("status", help="where each card of a run stands")
    t.add_argument("run_dir")
    v = sub.add_parser("skills", help="skills a worker would have, the menu lines that survive, and an inventory file")
    v.add_argument("--dir", help="a push-disabled clone to probe in (default: an empty directory)")
    v.add_argument("--menu", help="menu file to filter (default prompts/skills.md)")
    v.add_argument("--out", help="inventory file (default <state>/token-eater/skills.json)")
    v.add_argument("--model")
    v.add_argument("--provider", default="xai")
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
    if a.cmd in LONG_COMMANDS:
        if not 1 <= a.minutes <= 180 or not (math.isfinite(a.budget_usd) and a.budget_usd > 0):
            return fail("--minutes must be 1..180 and --budget-usd positive")
        if not env.get(RUNNER) and env.get("TOKEN_EATER_DETACH", "1") != "0":
            try:
                return run_detached(argv, env, a)
            except OSError as e:
                return fail(f"could not start the run in a process of its own: {e}")
    if a.cmd == "run":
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
    if a.cmd in ("land", "check", "judge", "skills"):
        if a.cmd != "skills" and not 1 <= a.minutes <= 180:
            return fail("--minutes must be 1..180")
        try:
            print(json.dumps({"land": land, "check": check, "judge": judge, "skills": skills}[a.cmd](a, env), indent=1))
        except (OSError, RuntimeError, ValueError, KeyError) as e:
            return fail(str(e))
        return 0
    if a.cmd == "status":
        print(json.dumps(status(a, env), indent=1))
        return 0
    if a.cmd in ("scout", "work"):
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
