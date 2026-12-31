#!/usr/bin/env python3
"""Compare marketplace pins, pending version bumps and unprepared plugin changes.

Read only committed objects. A bump is evidence of release intent, not of a
successful check, published release or install. A later fix may be outside
that bump even while the marketplace is still waiting for the new pin.

Exit 0: current or a successful history query; 1: ahead; 2: unknown (wins).
Each ahead/unknown card prints one WARN. No merge gate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path, PurePosixPath

MANIFEST = ".claude-plugin/marketplace.json"
NOT_SHIPPED_DIRS = frozenset({"tests", "test", "docs", "fixtures"})
NOT_SHIPPED_FILES = frozenset({"README.md", "CHANGELOG.md"})
FULL_SHA = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
RELEASE_CHANGE = re.compile(r"(?:feat|fix|perf)(?:\([^)]*\))?!?:")
COMMITS_SHOWN = 8


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "--literal-pathspecs", "-C", str(repo), *args],
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_ALLOW_PROTOCOL": ""},
                          capture_output=True, text=True, errors="surrogateescape", check=False)


def read(repo: Path, *args: str) -> str:
    r = git(repo, *args)
    if r.returncode:
        raise ValueError(r.stderr.strip() or f"git {args[0]} failed")
    return r.stdout


def resolve(repo: Path, ref: str) -> str:
    rev = git(repo, "rev-parse", "-q", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    if rev.returncode:
        raise ValueError(f"{ref} does not resolve in {repo}")
    return rev.stdout.strip()


def ancestor(repo: Path, start: str, end: str) -> bool:
    check = git(repo, "merge-base", "--is-ancestor", start, end)
    if check.returncode not in (0, 1):
        raise ValueError(check.stderr.strip() or "cannot establish ancestry")
    return not check.returncode


def printable(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


def repo_key(url: str) -> str:
    """host/owner/name, lowercased, for an https, ssh or scp-style git URL."""
    u = url.strip().lower()
    u = re.sub(r"^[a-z+]+://", "", u)
    u = re.sub(r"^[^@/]+@", "", u)
    u = re.sub(r"^([^/:]+):(?!\d+/)", r"\1/", u)
    u = re.sub(r"^([^/:]+):\d+/", r"\1/", u)
    return u.rstrip("/").removesuffix(".git")


def shipped(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    return bool(parts) and parts[-1] not in NOT_SHIPPED_FILES and not NOT_SHIPPED_DIRS.intersection(parts[:-1])


def default_ref(repo: Path) -> str:
    return "origin/main" if git(repo, "rev-parse", "-q", "--verify", "origin/main^{commit}").returncode == 0 else "HEAD"


def marketplace(repo: Path, tip: str, plugin: str | None) -> tuple[str, list]:
    try:
        cards = json.loads(read(repo, "cat-file", "blob", f"{tip}:{MANIFEST}"))["plugins"]
        if not isinstance(cards, list) or not cards:
            raise ValueError
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"cannot read a plugins list from {MANIFEST} at {tip}") from exc
    if plugin:
        cards = [c for c in cards if isinstance(c, dict) and c.get("name") == plugin]
        if len(cards) != 1:
            raise ValueError(f"expected one card for {plugin} at {tip}")
    origin = git(repo, "remote", "get-url", "origin")
    if origin.returncode or not origin.stdout.strip():
        raise ValueError("this checkout has no origin remote, so it cannot tell which cards pin it")
    here = repo_key(origin.stdout)
    pinned = {repo_key(c["source"]["url"]) for c in cards
              if isinstance(c, dict) and isinstance(c.get("source"), dict)
              and isinstance(c["source"].get("url"), str)}
    if pinned and here not in pinned:
        raise ValueError(f"this checkout's origin is {here} and no card pins it (they pin {', '.join(sorted(pinned))})")
    return here, cards


def pin(repo: Path, here: str, card, tip: str, ref: str) -> tuple[str, str]:
    if not isinstance(card, dict):
        raise TypeError("the card is not an object")
    src = card.get("source")
    if not isinstance(src, dict) or src.get("source") != "git-subdir":
        raise ValueError("the card is not a git-subdir pin, so this checkout cannot answer for it")
    url, path, sha = src.get("url"), src.get("path"), src.get("sha")
    if not isinstance(url, str) or repo_key(url) != here:
        raise ValueError("the card pins another repository, so this checkout cannot answer for it")
    if (not isinstance(path, str) or path.startswith("/") or "\0" in path
            or any(p in ("", ".", "..") for p in path.split("/"))):
        raise ValueError(f"the card's path {path!r} is not a relative path inside this repository")
    if not isinstance(sha, str) or not FULL_SHA.fullmatch(sha):
        raise ValueError(f"the card's sha {sha!r} is not a full commit id")
    if git(repo, "cat-file", "-t", sha).stdout.strip() != "commit":
        raise ValueError(f"the pin {sha[:8]} is not in this checkout (fetch it, or check the card)")
    if not ancestor(repo, sha, tip):
        raise ValueError(f"the pin {sha[:8]} is not an ancestor of {ref}, so there is no forward diff to read")
    if git(repo, "cat-file", "-t", f"{sha}:{path}").stdout.strip() != "tree":
        raise ValueError(f"{path} does not exist at the pin {sha[:8]}")
    return sha, path


def changes(repo: Path, start: str, end: str, path: str) -> list[str]:
    diff = read(repo, "diff", "--no-renames", "--name-only", "-z", start, end, "--", path + "/")
    return sorted(f[len(path)+1:] for f in diff.split("\0") if f.startswith(path + "/") and shipped(f[len(path)+1:]))


def commits(repo: Path, start: str, end: str, *paths: str, first_parent: bool = True,
            full_history: bool = False) -> list[dict]:
    walk = ['--first-parent'] if first_parent else ['--topo-order']
    if full_history:
        walk.append('--full-history')
    raw = read(repo, 'log', *walk, '-z', '--format=%H%x00%ct%x00%s', f'{start}..{end}', '--', *paths)
    fields = raw.removesuffix("\0").split("\0") if raw else []
    if len(fields) % 3:
        raise ValueError("incomplete commit history")
    return [{"sha": fields[i], "time": int(fields[i + 1]), "subject": printable(fields[i + 2])}
            for i in range(0, len(fields), 3)]


def history(repo: Path, old: str, new: str, plugin: str | None) -> dict:
    start, end = resolve(repo, old), resolve(repo, new)
    if not ancestor(repo, start, end):
        raise ValueError(f"{old} is not an ancestor of {new}")
    if plugin:
        here, before = marketplace(repo, start, plugin)
        start, path = pin(repo, here, before[0], start, old)
        here, after = marketplace(repo, end, plugin)
        end, target = pin(repo, here, after[0], end, new)
        if path != target or not ancestor(repo, start, end):
            raise ValueError(f"no forward pin range for {plugin}")
        log = commits(repo, start, end, path + "/")
    else:
        log = [c for c in commits(repo, start, end)
               if not c["subject"].startswith("chore(marketplace): repin ")
               or read(repo, "diff", "--name-only", c["sha"] + "^1", c["sha"]).strip() != MANIFEST]
    return {"from": start, "to": end, "plugin": plugin, "commits": log}


def version(repo: Path, rev: str, path: str) -> str:
    return read(repo, "cat-file", "blob", f"{rev}:{path}/VERSION").strip()


def pending_bump(repo: Path, path: str, sha: str, tip: str, current: str) -> str | None:
    previous = version(repo, sha, path)
    if current == previous:
        return None
    if not all(VERSION.fullmatch(v) for v in (previous, current)):
        raise ValueError("cannot compare VERSION values")
    if tuple(map(int, current.split("."))) <= tuple(map(int, previous.split("."))):
        raise ValueError("VERSION did not advance beyond the pin")
    for item in commits(repo, sha, tip, path + "/VERSION"):
        bump = item["sha"]
        if version(repo, bump + "^1", path) == current:
            continue
        raw = git(repo, "cat-file", "blob", f"{bump}:{path}/.claude-plugin/plugin.json")
        meta = json.loads(raw.stdout) if not raw.returncode else None
        if not isinstance(meta, dict) or meta.get("name") != path.split("/")[-1] or meta.get("version") != current:
            raise ValueError(f"plugin manifest does not match VERSION at {bump[:8]}")
        return bump
    raise ValueError("cannot locate the VERSION bump on the first-parent line")


def candidate_changes(repo: Path, base: str, tip: str, path: str, files: list[str], log: list[dict]) -> list[dict]:
    """Follow each file backwards until it matches its distributed or prepared state."""
    graph = [line.split() for line in read(repo, 'rev-list', '--topo-order', '--parents', f'{base}..{tip}').splitlines()]
    if any(len(node) > 2 for node in graph):
        # The display log may hide one side of a merge that matches a parent.
        log = commits(repo, base, tip, *(path + '/' + f for f in files), first_parent=False, full_history=True)
    by_sha = {item['sha']: item for item in log}
    pending = {tip: set(files)}
    result = []
    for sha, *parents in graph:
        active = pending.pop(sha, None)
        if not active:
            continue
        item = by_sha.get(sha)
        if sha != tip and (item or len(parents) > 1):
            active.intersection_update(changes(repo, base, sha, path))
        if not active:
            continue
        qualifying = item if item is not None and RELEASE_CHANGE.match(item['subject']) else None
        if len(parents) == 1:
            if qualifying and (len(files) == 1 or active.intersection(changes(repo, parents[0], sha, path))):
                result.append(qualifying)
            pending.setdefault(parents[0], set()).update(active)
        elif parents:
            # Inherited files follow the parent whose content survived (first
            # parent breaks ties). A new resolution can draw from every parent.
            novel = active.copy()
            for parent in parents:
                inherited = novel.difference(changes(repo, parent, sha, path))
                pending.setdefault(parent, set()).update(inherited)
                novel.difference_update(inherited)
                if not novel:
                    break
            if novel:
                if qualifying:
                    result.append(qualifying)
                for parent in parents:
                    pending.setdefault(parent, set()).update(novel)
    return result


def compare_card(repo: Path, tip: str, ref: str, here: str, card, change: str | None, cutoff: float) -> dict:
    sha, path = pin(repo, here, card, tip, ref)
    files = changes(repo, sha, tip, path)
    row: dict = {"state": "ahead" if files else "current", "pin": sha, "files": files,
                 "pending": None, "candidate": None, "unprepared": files, "commits": []}
    if change:
        row["includes_change"] = ancestor(repo, change, sha)
    folder = path + '/docs/release-notes/pending/'
    queued = read(repo, 'ls-tree', '-r', '--name-only', '-z', tip, '--', folder).split('\0')[:-1]
    if queued:
        row.update(state='ahead', queued=queued, missing_notes=[])
    if not files:
        return row
    row["commits"] = commits(repo, sha, tip, *(path + "/" + f for f in files), first_parent=False)
    raw = git(repo, "cat-file", "blob", f"{tip}:{path}/VERSION")
    current = raw.stdout.strip()
    if "VERSION" in files and (bump := pending_bump(repo, path, sha, tip, current)):
        row["pending"] = bump
        row["unprepared"] = changes(repo, bump, tip, path)
    if row["unprepared"] and VERSION.fullmatch(current) and path == f"plugins/{card.get('name')}":
        tail = row["commits"] if not row["pending"] else commits(
            repo, row["pending"], tip, *(path + "/" + f for f in row["unprepared"]), first_parent=False)
        relevant = candidate_changes(repo, row['pending'] or sha, tip, path, row['unprepared'], tail)
        if queued:
            # An older fix must not silently ride somebody else's notes. A later
            # editorial backfill uses the missing commit's full ID as its slug.
            for item in relevant:
                commit = item['sha']
                added = read(repo, 'diff', '--no-renames', '--diff-filter=A', '--name-only', '-z',
                             commit + '^1', commit, '--', folder).split('\0')
                if not set(queued).intersection(added) and not any(
                        f'{folder}{commit}.{kind}.md' in queued for kind in ('patch', 'minor')):
                    row['missing_notes'].append(commit)
        elif relevant and min(c["time"] for c in relevant) <= cutoff:
            major, minor, patch = current.split(".")
            row["candidate"] = {"version": f"{major}.{minor}.{int(patch)+1}",
                                "changes": [c["sha"] for c in relevant]}
    return row


def delivery(repo: Path, ref: str, plugin: str | None, change: str | None, hours: int) -> dict:
    tip = resolve(repo, ref)
    targets = None
    if change:
        change = resolve(repo, change)
        if not ancestor(repo, change, tip):
            raise ValueError(f"{change} is not an ancestor of {ref}")
        names = read(repo, "diff", "--no-renames", "--name-only", "-z", change + "^1", change, "--", "plugins/")
        targets = {parts[1] for name in names.split("\0") if len(parts := name.split("/", 2)) == 3 and shipped(parts[2])}
        if plugin:
            targets.intersection_update([plugin])
    result: dict = {"ref": ref, "tip": tip, "change": change, "cards": []}
    if targets == set():
        return result
    here, cards = marketplace(repo, tip, plugin)
    cutoff = time.time() - hours * 3600
    for i, card in enumerate(cards):
        name = card.get("name") if isinstance(card, dict) else None
        label = name if isinstance(name, str) and name else f"card {i + 1}"
        if targets is not None and label not in targets:
            continue
        url = card.get("source", {}).get("url") if isinstance(card, dict) and isinstance(card.get("source"), dict) else None
        if isinstance(url, str) and repo_key(url) != here:
            # Its own repository releases it, so nothing here can be ahead of the pin.
            result["cards"].append({"name": label, "state": "elsewhere", "url": url, "candidate": None})
            continue
        try:
            row = compare_card(repo, tip, ref, here, card, change, cutoff)
        except (ValueError, TypeError) as exc:
            row = {"state": "unknown", "reason": str(exc)}
        result["cards"].append({"name": label, **row})
    if targets:
        for name in sorted(targets.difference(c["name"] for c in result["cards"])):
            result["cards"].append({"name": name, "state": "unknown", "reason": "no marketplace card"})
    return result


def show_delivery(data: dict, out) -> None:
    cards, change = data["cards"], data["change"]
    if not change:
        print(f"plugin delivery: {len(cards)} cards against {data['ref']} ({data['tip'][:8]})", file=out)
    counts = {"current": 0, "ahead": 0, "unknown": 0, "elsewhere": 0}
    for row in cards:
        label = printable(row["name"])
        state = row["state"]
        counts[state] += 1
        if state == "elsewhere":
            if change:
                print(f"plugin delivery: {label}: released from {printable(row['url'])}, not from here", file=out)
            continue
        if state == "unknown":
            print(f"WARN plugin delivery: UNKNOWN for {label}: {printable(row['reason'])}", file=out)
            continue
        status = []
        if row["pending"]:
            status.append(f"VERSION bump {row['pending'][:8]} pending pin")
        if row.get('queued'):
            count = len(row['queued'])
            status.append(f"{count} queued note{'s' if count != 1 else ''} for automatic release")
        if row["unprepared"]:
            status.append(f"{len(row['unprepared'])} file(s) outside a bump")
        if change:
            relation = "includes" if row["includes_change"] else "excludes"
            print(f"plugin delivery: {label}: pin {relation} {change[:8]} (pin {row['pin'][:8]}; "
                  f"{'; '.join(status) or 'matching shipped files'})", file=out)
        elif state == "ahead":
            print(f"WARN plugin delivery: {label} ships files that changed since its pin {row['pin'][:8]} "
                  f"({'; '.join(status)}):", file=out)
            for path in row["files"]:
                print(f"  {printable(path)}", file=out)
            log = row["commits"]
            for item in log[:COMMITS_SHOWN]:
                print(f"    {item['sha'][:7]} {item['subject']}", file=out)
            if len(log) > COMMITS_SHOWN:
                print(f"    and {len(log) - COMMITS_SHOWN} more", file=out)
        for commit in row.get('missing_notes', []):
            print(f"  Missing release note: plugins/{label}/docs/release-notes/pending/{commit}.patch.md", file=out)
        if row["candidate"] and re.fullmatch(r"[a-z0-9][a-z0-9-]*", label):
            if change:
                base = row['pending'] or row['pin']
                print(f"  Review unprepared changes: git diff {base}..{data['tip']} -- plugins/{label}/", file=out)
            print(f"  Review patch candidate: python3 -IB tools/hov-guard/prepare_release.py {label} "
                  f"{row['candidate']['version']} --base {data['tip']} --notes-file NOTES.md", file=out)
    if not change:
        print(f"plugin delivery: {counts['current']} current, {counts['ahead']} ahead of their pin, "
              f"{counts['unknown']} could not be compared"
              + (f", {counts['elsewhere']} released from another repository" if counts["elsewhere"] else ""), file=out)


def report(repo: Path, ref: str, out=sys.stdout, *, plugin=None, change=None, hours=24,
           span=None, as_json=False) -> int:
    try:
        data = history(repo, span[0], span[1], plugin) if span else delivery(repo, ref, plugin, change, hours)
    except (ValueError, TypeError) as exc:
        error = printable(str(exc))
        print(json.dumps({"error": error}) if as_json else f"WARN plugin delivery: UNKNOWN for every card: {error}", file=out)
        return 2
    if as_json:
        print(json.dumps(data), file=out)
    elif span:
        print(f"{plugin or 'checkout'}: {data['from'][:8]}..{data['to'][:8]}", file=out)
        for item in data["commits"]:
            print(f"  {item['sha'][:8]} {item['subject']}", file=out)
    else:
        show_delivery(data, out)
    states = {r["state"] for r in data.get("cards", [])}
    return 2 if "unknown" in states else int("ahead" in states)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--ref", help="compare at this revision (default: origin/main, else HEAD)")
    ap.add_argument("--plugin", help="one card; with --history, compare its two distributed source pins")
    ap.add_argument("--json", action="store_true", help="include every matching commit")
    ap.add_argument("--age-hours", type=int, default=24, help="review feat/fix/perf changes this old (default: 24)")
    view = ap.add_mutually_exclusive_group()
    view.add_argument("--change", help="show only plugins whose shipped files changed at this merge")
    view.add_argument("--history", nargs=2, metavar=("OLD", "NEW"), help="first-parent history between two revisions")
    args = ap.parse_args(argv)
    if args.age_hours < 0 or (args.history and args.ref):
        ap.error("use nonnegative hours and specify either --ref or --history")
    return report(args.repo, args.ref or default_ref(args.repo), plugin=args.plugin, change=args.change,
                  hours=args.age_hours, span=args.history, as_json=args.json)


if __name__ == "__main__":
    sys.exit(main())
