#!/usr/bin/env python3
"""telemetry-archive: keep the usage records other tools delete after a while.

    telemetry-archive.py capture             save what is new (the timer runs this)
    telemetry-archive.py pr-cost OWNER/REPO#N [...]
                                             sessions behind a pull request, and their list price

`capture` writes under ~/.local/share/telemetry-archive (TELEMETRY_ARCHIVE_DIR):

  router/requests-DAY.jsonl.zst          every hov-router request of one UTC day, all columns
  router/routing_attempts-DAY.jsonl.zst  the provider attempts behind them
  github/DAY.json                        views, clones, referrers and paths of your public repositories
  pr-sessions.jsonl                      which agent session opened or landed which pull request

hov-router deletes requests after its retention (35 days here, 90 by default) and GitHub deletes
traffic after 14 days. A day is saved once, when it is over, and is never rewritten. This script
deletes nothing. Read a file with `zstd -dc FILE`.
"""

import argparse
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

ROUTER_DB = Path(os.environ.get("HOV_ROUTER_DB") or Path.home() / ".config/hov-router/hov-router.db")
ARCHIVE = Path(os.environ.get("TELEMETRY_ARCHIVE_DIR") or Path.home() / ".local/share/telemetry-archive")
TRANSCRIPTS = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
TABLES = ("requests", "routing_attempts")
DAY_MS = 86_400_000
# A request is recorded when it ends, and a long one can end after midnight.
SETTLE_MS = 2 * 3_600_000
TRAFFIC = ("views", "clones", "popular/referrers", "popular/paths")
PR_LINK = '"type":"pr-link"'


def day_name(day):
    return datetime.fromtimestamp(day * DAY_MS / 1000, UTC).strftime("%Y-%m-%d")


def publish(path, write):
    """Create path from what write(partial) leaves behind, whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    partial = path.with_name(path.name + ".partial")
    write(partial)
    with partial.open("rb") as f:
        os.fsync(f.fileno())
    partial.rename(path)


def zstd_lines(path):
    with subprocess.Popen(["zstd", "-dcq", str(path)], stdout=subprocess.PIPE, text=True) as p:
        yield from p.stdout
    if p.returncode:
        raise RuntimeError(f"{path}: zstd exit {p.returncode}")


def open_router():
    # Resolved first: a missing database is an error, never an empty archive.
    db = sqlite3.connect(ROUTER_DB.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def save_day(db, table, day, path):
    rows = 0

    def write(partial):
        nonlocal rows
        with subprocess.Popen(["zstd", "-q", "-6", "-f", "-o", str(partial)], stdin=subprocess.PIPE) as z:
            for row in db.execute(f"SELECT * FROM {table} WHERE timestamp >= ? AND timestamp < ?",
                                  (day * DAY_MS, (day + 1) * DAY_MS)):
                kept = {k: v for k, v in zip(row.keys(), row, strict=True) if v is not None}
                z.stdin.write(json.dumps(kept, separators=(",", ":")).encode() + b"\n")
                rows += 1
        if z.returncode:
            raise RuntimeError(f"zstd exit {z.returncode}")
        stored = sum(1 for _ in zstd_lines(partial))
        if stored != rows:
            raise RuntimeError(f"{path.name}: read {rows} rows but stored {stored}")

    publish(path, write)
    return rows


def capture_router(now_ms):
    ended = (now_ms - SETTLE_MS) // DAY_MS
    said = []
    with closing(open_router()) as db:
        for table in TABLES:
            first = db.execute(f"SELECT min(timestamp) FROM {table}").fetchone()[0]
            for day in range(first // DAY_MS if first is not None else ended, ended):
                path = ARCHIVE / "router" / f"{table}-{day_name(day)}.jsonl.zst"
                if not path.exists():
                    said.append(f"{path.name}: {save_day(db, table, day, path)} rows")
    return said


def gh(path):
    r = subprocess.run(["gh", "api", path], text=True, capture_output=True, check=False)
    if r.returncode:
        raise RuntimeError(f"gh api {path}: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def capture_github(now_ms):
    path = ARCHIVE / "github" / f"{day_name(now_ms // DAY_MS)}.json"
    if path.exists():
        return []
    names, page = [], 1
    while True:
        found = gh(f"user/repos?visibility=public&affiliation=owner,organization_member&per_page=100&page={page}")
        names += [r["full_name"] for r in found
                  if not r["fork"] and not r["archived"] and (r.get("permissions") or {}).get("push")]
        if len(found) < 100:
            break
        page += 1
    if not names:
        raise RuntimeError("gh lists no public repository you can push to")
    traffic, failed = {}, []
    for name in sorted(names):
        try:
            traffic[name] = {kind: gh(f"repos/{name}/traffic/{kind}") for kind in TRAFFIC}
        except (OSError, RuntimeError, ValueError) as e:
            failed.append(f"{name}: {e}")
    if not traffic:
        raise RuntimeError("; ".join(failed))
    publish(path, lambda partial: partial.write_text(json.dumps(traffic, separators=(",", ":")) + "\n"))
    if failed:
        raise RuntimeError(f"{len(traffic)} repositories saved, {len(failed)} not: {'; '.join(failed)}")
    return [f"github/{path.name}: {len(names)} repositories"]


def pr_key(text):
    m = re.fullmatch(r"(?:https://github\.com/)?([\w.-]+/[\w.-]+)(?:#|/pull/)(\d+)", text.strip())
    if not m:
        raise ValueError(f"not a pull request: {text}")
    return f"{m[1].lower()}#{m[2]}"


def read_pr_sessions():
    path = ARCHIVE / "pr-sessions.jsonl"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
            rows.append((pr_key(row["pr"]), row["session"], row.get("how")))
        except (ValueError, KeyError, TypeError):
            continue  # a line cut short by a full disk must not hide the rest
    return rows


def capture_prs():
    """Claude Code notes in a transcript which pull requests its session opened."""
    path = ARCHIVE / "pr-sessions.jsonl"
    seen = {(pr, session) for pr, session, how in read_pr_sessions() if how == "opened"}
    marker = ARCHIVE / ".pr-sessions-read"
    since = marker.stat().st_mtime if marker.exists() else 0
    started = time.time()
    files = [str(f) for f in TRANSCRIPTS.glob("*/*.jsonl") if f.stat().st_mtime >= since]
    new = []
    for i in range(0, len(files), 500):
        out = subprocess.run(["grep", "-hF", "--", PR_LINK, *files[i:i + 500]], capture_output=True, check=False)
        if out.returncode > 1:
            raise RuntimeError(f"grep: {out.stderr.decode(errors='replace').strip()[:200]}")
        for line in out.stdout.decode(errors="replace").splitlines():
            try:
                row = json.loads(line)
                if row.get("type") != "pr-link":
                    continue
                key = (pr_key(row["prUrl"]), row["sessionId"])
            except (ValueError, KeyError, TypeError, AttributeError):
                continue  # a message quoting the record
            if key not in seen:
                seen.add(key)
                new.append({"pr": key[0], "session": key[1], "how": "opened", "at": row.get("timestamp")})
    if new:
        with path.open("a+b") as f:
            # A full disk can leave a last line without its end; the next must not join it.
            if f.tell() and (f.seek(-1, os.SEEK_END), f.read(1))[1] != b"\n":
                f.write(b"\n")
            f.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in new).encode())
    marker.touch()
    os.utime(marker, (started, started))
    return [f"pr-sessions.jsonl: {len(new)} new"] if new else []


def capture(now_ms):
    os.umask(0o077)  # session ids and account names: the owner only
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    lock = (ARCHIVE / ".lock").open("w")  # held until exit: a run by hand and the timer's take turns
    fcntl.flock(lock, fcntl.LOCK_EX)
    failed = False
    for name, step in (("router", lambda: capture_router(now_ms)), ("github", lambda: capture_github(now_ms)),
                       ("prs", capture_prs)):
        # One source being down must not cost the others their day.
        try:
            for line in step():
                print(line)
        except (OSError, RuntimeError, sqlite3.Error, ValueError) as e:
            failed = True
            print(f"telemetry-archive: {name} not saved: {e}", file=sys.stderr)
    return 1 if failed else 0


SESSION = re.compile(r'"session_id":"([^"]+)"')


def session_of(stored):
    """hov-router stores Claude Code's id as JSON, cut off after the session id in rows before 2026-12-24."""
    m = SESSION.search(stored or "")
    return m[1] if m else stored


def session_costs(wanted):
    cost = {s: [0, 0.0] for s in wanted}

    def add(stored, usd):
        session = session_of(stored)
        if session in cost:
            cost[session][0] += 1
            cost[session][1] += usd or 0

    # Days are saved in order, so the database is needed only after the last saved one.
    saved = sorted((ARCHIVE / "router").glob("requests-*.jsonl.zst"))
    names = [arg for s in wanted for arg in ("-e", s)]
    for path in saved:
        with subprocess.Popen(["zstd", "-dcq", str(path)], stdout=subprocess.PIPE) as z:
            hits = subprocess.run(["grep", "-F", *names], stdin=z.stdout, capture_output=True, check=False)
        if z.returncode or hits.returncode > 1:
            raise RuntimeError(f"{path}: unreadable")
        for line in hits.stdout.splitlines():
            row = json.loads(line)
            add(row.get("client_session_id"), row.get("cost_usd"))
    since = 0
    if saved:
        last = datetime.strptime(saved[-1].name[len("requests-"):-len(".jsonl.zst")], "%Y-%m-%d")
        since = int(last.replace(tzinfo=UTC).timestamp() * 1000) + DAY_MS
    with closing(open_router()) as db:
        for stored, usd in db.execute("SELECT client_session_id, cost_usd FROM requests WHERE timestamp >= ?", (since,)):
            add(stored, usd)
    return cost


def pr_cost(prs):
    keys = [pr_key(p) for p in prs]
    links = {(pr, session) for pr, session, _ in read_pr_sessions()}
    sessions = {s for pr, s in links if pr in keys}
    cost = session_costs(sessions) if sessions else {}
    result = []
    for key in keys:
        found = sorted(s for pr, s in links if pr == key)
        result.append({"pr": key, "sessions": [
            {"session": s, "requests": cost[s][0], "list_price_usd": round(cost[s][1], 2),
             "prs_in_session": len({pr for pr, other in links if other == s})} for s in found]})
    print(json.dumps({"note": "list price of the whole session, not money spent; "
                              "a session with several pull requests is not split between them",
                      "prs": result}, indent=1))
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="verb", required=True)
    sub.add_parser("capture", help="save what is new")
    cost = sub.add_parser("pr-cost", help="sessions behind a pull request, and their list price")
    cost.add_argument("prs", nargs="+", metavar="OWNER/REPO#N")
    a = p.parse_args(argv)
    if a.verb == "capture":
        return capture(time.time_ns() // 1_000_000)
    try:
        return pr_cost(a.prs)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as e:
        print(f"telemetry-archive: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
