#!/usr/bin/env python3
"""Clear the local branches finished and abandoned work leaves behind, losing none of it.

wt-sweep.sh removes worktrees and keeps their branches; this decides about the branches, so
that work ends up in the default branch, in a pull request, or in one archive:

  a pull request into the default branch merged the tip, and GitHub still holds it (the
      default branch contains it, or refs/pull/<N>/head does) ...... delete the branch
  GitHub holds the tip on a live branch or as a pull request's head  leave it alone
  anything else: the work is only on this disk ..................... write a bundle and an
      index line; delete the branch on a later run, once the newest finished backup
      snapshot returns that bundle byte for byte

Never touched: the default branch, campaign/*, a branch checked out in any worktree, one a
Claude Code job record names, one that moved in the last --fresh-hours (24), and a repo
without a GitHub origin. Nothing is pushed: a sweep's archive commit holds every untracked
file, so it can hold a secret.

  branch-archive.py sweep REPO...               DRY_RUN=1 (default) plans, DRY_RUN=0 acts
  branch-archive.py find REPO NAME              archive entries whose branch resembles NAME
  branch-archive.py note REPO BRANCH WORKTREE   keep the session id before a worktree goes

A plan writes no ref, archive or index line; like a real run it may fetch objects.

The archive is ~/.claude/git-archive (WT_ARCHIVE_DIR): branches/<day>/*.bundle, INDEX.tsv.
HOV_BACKUP_READ names a program that takes an absolute directory and writes, as a tar
stream, what the newest finished backup snapshot holds there. Without it archives are
written and no archived branch is ever deleted.
"""
import argparse
import collections
import concurrent.futures
import functools
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

HOME = os.path.expanduser("~")
CLAUDE = os.environ.get("WT_CLAUDE_HOME") or os.path.join(HOME, ".claude")
ARCHIVE = os.environ.get("WT_ARCHIVE_DIR") or os.path.join(HOME, ".claude", "git-archive")
INDEX = os.path.join(ARCHIVE, "INDEX.tsv")
FIELDS = ("date", "repo", "branch", "tip", "session", "sha256", "bundle", "commits", "subject")
Entry = collections.namedtuple("Entry", FIELDS)
SWEEP_SUBJECT = re.compile(r"^wip: archived? (before|by) wt-sweep")
# Shared by most branch names, so sharing one says nothing.
COMMON = frozenset(("feat", "fix", "chore", "docs", "worktree", "agent", "wip", "recovered", "stash", "sweep",
                    "perf", "test", "tests", "the", "and", "for", "with", "from", "add", "new", "update", "into"))


INDEX_LOCK = threading.Lock()


class Failed(Exception):
    """This repo or branch cannot be decided; leave it as it is."""


def git(repo, *args, ok=(0,)):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    p = subprocess.run(["git", "-C", repo, *args], env=env, capture_output=True, text=True,
                       errors="replace", timeout=600, check=False)
    if p.returncode not in ok:
        raise Failed(f"git {args[0]}: {(p.stderr.strip().splitlines() or [f'exit {p.returncode}'])[-1]}")
    return p


def contains(repo, tip, commit):
    return git(repo, "merge-base", "--is-ancestor", tip, commit, ok=(0, 1)).returncode == 0


def has(repo, oid):
    return git(repo, "cat-file", "-e", oid + "^{commit}", ok=(0, 1, 128)).returncode == 0


def sha256(stream):
    h = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        h.update(block)
    return h.hexdigest()


def sha256_file(path):
    with open(path, "rb") as fh:
        return sha256(fh)


def intact(entry):
    try:
        return sha256_file(os.path.join(ARCHIVE, entry.bundle)) == entry.sha256
    except OSError:
        return False


def read_index():
    try:
        with open(INDEX, encoding="utf-8", errors="replace") as fh:
            rows = [line.rstrip("\n").split("\t") for line in fh]
    except FileNotFoundError:
        return []
    return [Entry(*r) for r in rows if len(r) == len(FIELDS) and r[0] != "date"]


def github(repo, tips):
    """(default branch, {tip: [pull requests]}); raises Failed unless GitHub answered for every tip."""
    url = git(repo, "remote", "get-url", "origin").stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+)/([^/\s]+?)(?:\.git)?/?$", url)
    if not m:
        raise Failed("origin is not on GitHub")
    default, prs = None, {}
    for i in range(0, max(len(tips), 1), 40):
        part = tips[i:i + 40]
        ask = " ".join(f'o{k}: object(oid: "{t}") {{ ... on Commit {{ associatedPullRequests(first: 20) '
                       "{ nodes { number state headRefOid baseRefName } } } }" for k, t in enumerate(part))
        query = f'query {{ repository(owner: "{m[1]}", name: "{m[2]}") {{ defaultBranchRef {{ name }} {ask} }} }}'
        p = subprocess.run(["gh", "api", "graphql", "-f", "query=" + query],
                           capture_output=True, text=True, timeout=120, check=False)
        try:
            answer = json.loads(p.stdout)
            node = answer["data"]["repository"]
            default = node["defaultBranchRef"]["name"]
            if p.returncode or answer.get("errors"):
                raise ValueError
            for k, t in enumerate(part):
                prs[t] = ((node[f"o{k}"] or {}).get("associatedPullRequests") or {}).get("nodes") or []
        except (ValueError, KeyError, TypeError):
            raise Failed("GitHub did not answer") from None
    return default, prs


def server_refs(repo):
    """({branch: tip}, {pull request number: head}) as origin lists them now."""
    heads, pulls = {}, {}
    for line in git(repo, "ls-remote", "origin", "refs/heads/*", "refs/pull/*/head").stdout.splitlines():
        oid, _, ref = line.partition("\t")
        if ref.startswith("refs/heads/"):
            heads[ref[11:]] = oid
        elif ref.startswith("refs/pull/"):
            pulls[int(ref.split("/")[2])] = oid
    return heads, pulls


def last_move(repo, branch, committed):
    """When the branch last moved: its reflog's last entry, or its tip's commit time."""
    path = os.path.join(repo, git(repo, "rev-parse", "--git-path", "logs/refs/heads/" + branch).stdout.strip())
    try:
        with open(path, "rb") as fh:
            stamps = re.findall(rb"> (\d{9,11}) [+-]\d{4}", fh.read())
    except OSError:
        stamps = []
    return max([committed] + [int(s) for s in stamps[-1:]])


def fetch(repo, *refs):
    """Get objects only: no tracking ref, tag or FETCH_HEAD moves."""
    if refs:
        git(repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", "origin", *refs)


def merged_proof(repo, tip, prs, base):
    """Which pull request merged this tip, when GitHub keeps the tip for good; else None."""
    for pr in prs:
        if tip == pr["headRefOid"] or contains(repo, tip, base) or (
                has(repo, pr["headRefOid"]) and contains(repo, tip, pr["headRefOid"])):
            return f"PR #{pr['number']} merged"
    return None


def delete(repo, branch, tip, why, dry):
    where = f"{os.path.basename(repo)}:{branch} ({why}, was {tip})"
    if dry:
        print("  would delete " + where)
        return True
    try:
        if git(repo, "rev-parse", "--verify", "refs/heads/" + branch).stdout.strip() != tip:
            raise Failed("it moved")
        # Not update-ref: `branch -D` refuses a branch any worktree has checked out or is rebasing.
        git(repo, "branch", "-D", "--", branch)
    except Failed as e:
        print(f"  kept {where}: {e}")
        return False
    print("  deleted " + where)
    return True


# --- the archive -------------------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def driven():
    """{directory: (when, session id)} from the index wt_session_hold.py keeps of every transcript."""
    cache = os.environ.get("WT_HOLD_CACHE_DIR") or os.path.join(HOME, ".cache", "hov-stack-wt-session-hold")
    newest = {}
    for path in glob.glob(os.path.join(glob.escape(cache), "*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                for e in json.load(fh)["entries"].values():
                    for tree, when in dict(e["paths"]).items():
                        said = (float(when or 0), str(e["owner"]))
                        # Only a worktree is ever looked up; most recorded paths lie in none.
                        m = re.match(r".*?/\.claude/worktrees/[^/]+", tree)
                        if m:
                            newest[m[0]] = max(newest.get(m[0], said), said)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return newest


def session_of(repo, branch, worktree=None):
    """Id of the session that drove this branch's worktree, or '-'. Only a lead, so best effort."""
    noted = git(repo, "config", "--get", f"branch.{branch}.wtsession", ok=(0, 1)).stdout.strip()
    if noted:
        return noted
    names = {branch.replace("/", "-"), branch.replace("/", "+"), branch.split("/")[-1]}
    names |= {n[9:] for n in names if n.startswith("worktree-")}
    trees = [worktree] if worktree else [os.path.join(repo, ".claude", "worktrees", n) for n in names]
    found = [(os.path.getmtime(p), os.path.basename(p)[:-6]) for tree in trees for p in glob.glob(
        os.path.join(glob.escape(CLAUDE), "projects", re.sub(r"[^A-Za-z0-9]", "-", tree), "*.jsonl"))]
    found = found or [driven()[tree] for tree in trees if tree in driven()]
    return max(found)[1] if found else "-"


def write_archive(repo, branch, tip, base):
    if git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        raise Failed("a shallow clone cannot say what the branch builds on (git fetch --unshallow)")
    if shutil.disk_usage(HOME).free < 5 << 30:
        raise Failed("under 5 GiB free, no archive written")
    ref = "refs/heads/" + branch
    name = f"{os.path.basename(repo)}--{re.sub(r'[^A-Za-z0-9._-]', '-', branch)[:100]}--{tip[:12]}.bundle"
    folder = os.path.join("branches", time.strftime("%Y%m%d"))
    os.makedirs(os.path.join(ARCHIVE, folder), exist_ok=True)
    final = os.path.join(ARCHIVE, folder, name)
    with tempfile.TemporaryDirectory(prefix=".writing-", dir=os.path.join(ARCHIVE, "branches")) as tmp:
        bundle = os.path.join(tmp, "b")
        git(repo, "bundle", "create", "--quiet", bundle, ref, "--not", base)
        # Prove it: the bundle names this tip, and unpacked on its own it holds every object
        # the default branch lacks. The scratch repo borrows the checkout's objects only to
        # resolve what the bundle builds on, so look for the objects in the new pack.
        if git(repo, "bundle", "list-heads", bundle).stdout.split() != [tip, ref]:
            raise Failed("the bundle names another tip")
        scratch = os.path.join(tmp, "scratch")
        git(tmp, "init", "--quiet", "--bare", scratch)
        objects = os.path.join(repo, git(repo, "rev-parse", "--git-path", "objects").stdout.strip())
        with open(os.path.join(scratch, "objects", "info", "alternates"), "w", encoding="utf-8") as fh:
            fh.write(objects + "\n")
        git(scratch, "bundle", "unbundle", bundle)
        packed = set()
        for idx in glob.glob(os.path.join(glob.escape(scratch), "objects", "pack", "*.idx")):
            with open(idx, "rb") as fh:
                listing = subprocess.run(["git", "show-index"], stdin=fh, capture_output=True, text=True, check=True)
            packed |= {line.split()[1] for line in listing.stdout.splitlines()}
        want = {line.split(" ", 1)[0] for line in
                git(repo, "rev-list", "--objects", tip, "--not", base).stdout.splitlines()}
        if not want or want - packed:
            raise Failed(f"the bundle lacks {len(want - packed)} of {len(want)} objects")
        with open(bundle, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(bundle, final)
    subjects = git(repo, "log", "--format=%s", tip, "--not", base).stdout.splitlines()
    told = [s for s in subjects if not SWEEP_SUBJECT.match(s)] or subjects or [""]
    row = Entry(time.strftime("%Y-%m-%d"), os.path.basename(repo), branch, tip, session_of(repo, branch),
                sha256_file(final), os.path.join(folder, name), str(len(subjects)), told[0][:160])
    with INDEX_LOCK, open(INDEX, "a", encoding="utf-8") as fh:
        new = fh.tell() == 0
        fh.write(("\t".join(FIELDS) + "\n" if new else "") + "\t".join(re.sub(r"\s+", " ", c) for c in row) + "\n")
    return row


def backed_up(entries):
    """The entries whose bundle the newest finished backup snapshot returns byte for byte."""
    reader, good = os.environ.get("HOV_BACKUP_READ"), set()
    if not reader:
        return good
    days = collections.defaultdict(list)
    for e in entries:
        days[os.path.dirname(e.bundle)].append(e)
    for day, rows in sorted(days.items()):
        want = {os.path.join(ARCHIVE, e.bundle).lstrip("/"): e for e in rows}
        with tempfile.TemporaryFile() as err:
            p = subprocess.Popen([reader, os.path.join(ARCHIVE, day)], stdout=subprocess.PIPE, stderr=err)
            seen = {}
            try:
                with tarfile.open(fileobj=p.stdout, mode="r|") as tar:
                    for member in tar:
                        if member.isfile() and member.name.lstrip("/") in want:
                            seen[member.name.lstrip("/")] = sha256(tar.extractfile(member))
                while p.stdout.read(1 << 20):  # let the reader finish, or it dies of SIGPIPE
                    pass
            except (tarfile.TarError, OSError):
                seen = {}  # not in the snapshot yet, or an unreadable answer
            p.stdout.close()
            if p.wait() != 0:
                err.seek(0)
                said = err.read().decode("utf-8", "replace").strip().splitlines()
                print(f"  backup has no readable {day} yet: {said[-1][:200] if said else 'no reason given'}")
                continue
        for path, e in want.items():
            if seen.get(path) == e.sha256 and intact(e):
                good.add(e)
    return good


# --- commands ----------------------------------------------------------------------------

def job_branches():
    held = set()
    for path in glob.glob(os.path.join(glob.escape(CLAUDE), "jobs", "*", "state.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                held.add(json.load(fh).get("worktreeBranch"))
        except (OSError, ValueError, AttributeError):
            continue
    return held


def sweep_repo(repo, args, dry, jobs, index, count):
    """Decide every idle branch of one repo; returns [(branch, entry)] waiting for the backup."""
    branches = []
    for line in git(repo, "for-each-ref", "--format=%(objectname)%09%(committerdate:unix)%09%(worktreepath)%09%(refname)",
                    "refs/heads/").stdout.splitlines():
        tip, committed, tree, ref = line.split("\t", 3)
        name = ref[11:]
        if tree or name in jobs or name.startswith("campaign/"):
            continue
        idle = time.time() - last_move(repo, name, int(committed or 0))
        if idle >= args.fresh_hours * 3600:
            branches.append((name, tip, idle))
    if not branches:
        return []
    default, prs = github(repo, sorted({tip for _, tip, _ in branches}))
    heads, pulls = server_refs(repo)
    base = heads.get(default)
    if not base:
        raise Failed(f"origin lists no {default}")
    if not has(repo, base):
        fetch(repo, "refs/heads/" + default)
    # The API's record and the server's permanent ref have to name the same commit.
    merged = {tip: [p for p in found if p["state"] == "MERGED" and p["baseRefName"] == default
                    and pulls.get(p["number"]) == p["headRefOid"]] for tip, found in prs.items()}
    fetch(repo, *sorted({f"refs/pull/{p['number']}/head" for tip, found in merged.items() for p in found
                         if not has(repo, p["headRefOid"]) and not contains(repo, tip, base)}))
    live = [oid for oid in set(heads.values()) if has(repo, oid)]
    on_server = set(heads.values()) | set(pulls.values())
    waiting = []
    for name, tip, idle in branches:
        if name == default:
            continue
        try:
            is_open = any(pr["state"] == "OPEN" for pr in prs[tip])
            why = None if is_open else merged_proof(repo, tip, merged[tip], base)
            if why:
                count["merged"] += delete(repo, name, tip, why, dry)
                continue
            on_github = is_open or tip in on_server or not int(git(
                repo, "rev-list", "--count", "--max-count=1", tip, "--not", *live).stdout)
            if on_github or idle < args.idle_days * 86400:
                count["left"] += 1
                continue
            entry = index.get((os.path.basename(repo), name, tip))
            if entry and not intact(entry):
                entry = None  # gone or damaged: archive it again
            if not entry:
                count["archived"] += 1
                if dry:
                    print(f"  would archive {os.path.basename(repo)}:{name}")
                    continue
                entry = write_archive(repo, name, tip, base)
                print(f"  archived {entry.repo}:{name} to {entry.bundle}")
            waiting.append((name, entry))
        except Failed as e:
            count["failed"] += 1
            print(f"  kept {os.path.basename(repo)}:{name}: {e}")
    return waiting


def sweep(args):
    dry = os.environ.get("DRY_RUN", "1") != "0"
    os.umask(0o077)
    index = {(e.repo, e.branch, e.tip): e for e in read_index()}
    jobs, count, waiting = job_branches(), collections.Counter(), []

    def one(repo):
        mine = collections.Counter()
        try:
            return [(repo, *w) for w in sweep_repo(repo, args, dry, jobs, index, mine)], mine
        except (Failed, subprocess.TimeoutExpired) as e:
            mine["repos skipped"] += 1
            print(f"  skipped {os.path.basename(repo)}: {e}")
            return [], mine

    # Repos are independent and most of the time goes to waiting for git and GitHub.
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for rows, mine in pool.map(one, args.repos):
            waiting += rows
            count.update(mine)
    good = backed_up({e for _, _, e in waiting})
    for repo, name, entry in waiting:
        if entry in good and delete(repo, name, entry.tip, "archived in " + entry.bundle, dry):
            count["in backup"] += 1
        else:
            count["waiting"] += 1
    print(f"branches{' (plan)' if dry else ''}: merged, deleted:{count['merged']}  archived now:{count['archived']}  "
          f"archived and in the backup, deleted:{count['in backup']}  waiting for the backup:{count['waiting']}  "
          f"left alone:{count['left']}  undecided:{count['failed']}  repos skipped:{count['repos skipped']}")


def words(name):
    return {w for w in re.split(r"[^a-z0-9]+", name.lower())
            if len(w) > 2 and w not in COMMON and not re.fullmatch(r"\d+|[0-9a-f]{7,}", w)}


def find(args):
    """Two shared words: on 1,175 real branch names one word matched 392 times, two 15 times."""
    repo, mine = os.path.basename(os.path.realpath(args.repo)), words(args.name)
    hits = [e for e in read_index() if e.repo == repo and mine
            and (len(mine & words(e.branch)) >= 2 or mine == words(e.branch))]
    for e in sorted(hits, key=lambda e: (len(mine & words(e.branch)), e.date), reverse=True)[:3]:
        print(f"archived earlier, unfinished: {e.branch} ({e.date}, {e.commits} commits, session {e.session}): {e.subject}")
        print("  bring it back: git fetch", shlex.quote(os.path.join(ARCHIVE, e.bundle)),
              shlex.quote(f"{e.tip}:refs/heads/restored/{e.branch}"))


def note(args):
    session = session_of(args.repo, args.branch, args.worktree)
    if session != "-":
        git(args.repo, "config", f"branch.{args.branch}.wtsession", session)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sweep")
    p.add_argument("repos", nargs="*")
    p.add_argument("--fresh-hours", type=float, default=24)
    # Of 3,829 branches with a reflog on 2026-12-31, 204 moved again after a day idle, 34 after 7.
    p.add_argument("--idle-days", type=float, default=7)
    p.set_defaults(run=sweep)
    p = sub.add_parser("find")
    p.add_argument("repo")
    p.add_argument("name")
    p.set_defaults(run=find)
    p = sub.add_parser("note")
    p.add_argument("repo")
    p.add_argument("branch")
    p.add_argument("worktree")
    p.set_defaults(run=note)
    args = ap.parse_args()
    args.run(args)


if __name__ == "__main__":
    sys.exit(main())
