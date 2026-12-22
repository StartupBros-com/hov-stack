#!/usr/bin/env python3
"""work-copies: a copy of uncommitted and unpushed work, taken every ten minutes.

Checkouts shared by many agents lose work: a folder wiped, a worktree removed,
a reset. `save` copies what only the local disk holds into a private store;
`list` and `restore` get it back.
"""

import argparse
import concurrent.futures
import fcntl
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zlib

HELP = """\
get back what was in a checkout ten minutes ago:
  work-copies.py list --worktree <part of its path>   # newest first; pick an ID
  work-copies.py restore <ID> <new empty folder>
After a reset the newest copy can be empty: take the last one that has files.

`list` shows two kinds of copy:
  files    one per worktree: files git sees as modified, staged or untracked.
           restore writes them under <folder>/files/, a staged version that
           differs from the working file under <folder>/staged/, and
           <folder>/MANIFEST.txt names what was deleted or left out. Needs only
           the store: the source repository may be gone.
  commits  one per repository: branch tips, detached worktree HEADs and stashes
           that are on no remote. restore makes <folder>/repo.git with them
           under refs/restored/. Only the commits no remote has are stored, so
           the history below them comes from the source repository if it is
           still there, else from --from <clone or URL of its remote>.

Not held: ignored files, databases, files outside repositories, submodule
contents, repositories nested inside a worktree, edits hidden by
assume-unchanged or skip-worktree, tags, commits no branch, HEAD or stash
reaches, and files over 5 MB (named in the copy, not stored).

Repositories are the ones scripts/lib/wt-roots.sh finds (ROOT= limits them to
one folder) and every worktree of each. `save` changes nothing in them.

Settings, each read from the environment, else <overlay>/env
(~/.config/hov-stack/env):
  WORK_COPIES_DIR        the store (default ~/.local/state/work-copies)
  WORK_COPIES_KEEP_DAYS  copies not current for this long are deleted (default 7)
"""

HERE = os.path.dirname(os.path.realpath(__file__))
MARKER = "WORK-COPIES-STORE"
MAX_FILE = 5 * 1024 * 1024
GIT_TIMEOUT = 120
PRUNE_EVERY = 6 * 3600
# A repository's commit copies share packs. Start over after this many, so a
# chain never grows without end.
MAX_CHAIN = 300
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
RECORD = re.compile(r"\d{8}T\d{12}Z\.json\Z")
COPY_ID = re.compile(r"([0-9a-f]{16})\.(\d{8}T\d{12}Z)\Z")


class Failed(Exception):
    pass


def git_env():
    keep = ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM", "GIT_EXEC_PATH")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in keep}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    return env


def read_env():
    """Git environment for reading a source repository: no lock, no transport."""
    # An empty GIT_ALLOW_PROTOCOL refuses every transport, so a partial clone
    # cannot fetch what it lacks, on a git too old for GIT_NO_LAZY_FETCH too.
    return dict(git_env(), GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")


QUIET = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0"]


def run(argv, env, data=None, out=None, timeout=GIT_TIMEOUT, ok=(0,)):
    proc = subprocess.Popen(argv, env=env, start_new_session=True,
                            stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                            stdout=out or subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        stdout, stderr = proc.communicate(data, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise Failed("%s: no answer in %ds" % (" ".join(argv[:6]), timeout))
    if proc.returncode not in ok:
        last = stderr.decode("utf-8", "replace").strip().splitlines()
        raise Failed("git exit %d: %s" % (proc.returncode, last[-1] if last else ""))
    return stdout or b""


def git(where, *args, config=(), **kw):
    kw.setdefault("env", read_env())
    return run(["git", "-C", where, *QUIET, *config, *args], **kw)


def lines(raw):
    return raw.decode("utf-8", "surrogateescape").splitlines()


def shell(script, lib, timeout):
    """Run a function of a scripts library; partial output survives a timeout."""
    proc = subprocess.Popen(["bash", "-c", '. "$1" || exit 1; ' + script, "_", lib],
                            env=git_env(), stdout=subprocess.PIPE, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        print("work-copies: %s timed out; using what it listed" % script, file=sys.stderr)
    return out.decode("utf-8", "surrogateescape")


def setting(name, default):
    value = os.environ.get(name)
    if not value:
        lib = os.path.join(HERE, "..", "lib", "overlay.sh")
        if os.path.isfile(lib):
            value = shell("overlay_env_get " + name, lib, 20)
    return value or default


def digest(text):
    return hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]


# ---- the store ---------------------------------------------------------------

class Store:
    def __init__(self, path):
        self.path = os.path.realpath(os.path.expanduser(path))

    def at(self, *parts):
        return os.path.join(self.path, *parts)

    def marked(self):
        return os.path.isfile(self.at(MARKER)) and not os.path.islink(self.at(MARKER))

    def create(self):
        os.makedirs(self.path, mode=0o700, exist_ok=True)
        if not self.marked():
            if os.listdir(self.path):
                raise Failed("%s is not empty and has no %s file: not a store, left alone"
                             % (self.path, MARKER))
            with open(self.at(MARKER), "x") as handle:
                handle.write("work-copies store v1\n")
        os.chmod(self.path, 0o700)
        for name in ("copies", "blobs", "packs", "tmp"):
            os.makedirs(self.at(name), mode=0o700, exist_ok=True)
            if os.path.islink(self.at(name)):
                raise Failed("%s is a symlink; a store holds real folders" % self.at(name))

    def temp(self):
        return tempfile.mkstemp(dir=self.at("tmp"))

    def publish(self, temp, *parts):
        """Rename a finished temp file into place, so a kill leaves no half file."""
        os.makedirs(os.path.dirname(self.at(*parts)), mode=0o700, exist_ok=True)
        os.replace(temp, self.at(*parts))

    def write(self, data, *parts):
        fd, temp = self.temp()
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        self.publish(temp, *parts)

    def blob(self, data):
        name = hashlib.sha256(data).hexdigest()
        if not self.has_blob(name):
            self.write(zlib.compress(data, 1), "blobs", name[:2], name)
        return name

    def has_blob(self, name):
        try:
            return os.path.getsize(self.at("blobs", name[:2], name)) > 0
        except OSError:
            return False

    def read_blob(self, name):
        with open(self.at("blobs", name[:2], name), "rb") as handle:
            data = zlib.decompress(handle.read())
        if hashlib.sha256(data).hexdigest() != name:
            raise Failed("blob %s is damaged" % name)
        return data

    def records(self, key):
        try:
            return sorted(n for n in os.listdir(self.at("copies", key)) if RECORD.match(n))
        except (FileNotFoundError, NotADirectoryError):
            return []

    def load(self, key, name):
        with open(self.at("copies", key, name), encoding="utf-8") as handle:
            return json.load(handle)

    def latest(self, key):
        """(file name, record) of the newest readable copy, or (None, None)."""
        for name in reversed(self.records(key)):
            try:
                return name, self.load(key, name)
            except (OSError, ValueError):
                continue
        return None, None

    def keep(self, key, record, same_as):
        """Store a record. An unchanged state only marks the last copy current.

        A copy's mtime is the last time it described the source, which is what
        pruning ages: a state that held for a month and was then reset is kept
        for the full age after the reset.
        """
        name, last = self.latest(key)
        if last is not None and same_as(last) == same_as(record):
            if last == dict(record, taken=last.get("taken")):
                os.utime(self.at("copies", key, name))
            else:  # only stat data moved: remember it, keep the time taken
                record["taken"] = last.get("taken")
                self.write(json.dumps(record).encode(), "copies", key, name)
            return False
        if last is None and not (record.get("entries") or record.get("tips")):
            return False  # nothing to lose, and nothing was lost
        stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(record["taken"]))
        stamp += "%06dZ" % int(record["taken"] % 1 * 1e6)
        self.write(json.dumps(record).encode(), "copies", key, stamp + ".json")
        return True


# ---- save --------------------------------------------------------------------

def quiet_filters(worktree):
    """-c options that stop status running a clean filter.

    A filter is a command from the repository's config; git-lfs's also writes
    objects into the repository. Without it a filtered file that was touched
    reads as modified, which only copies more.
    """
    out = git(worktree, "config", "-z", "--name-only", "--get-regexp",
              r"^filter\..*\.(clean|process|required)$", ok=(0, 1))
    config = []
    for key in out.decode("utf-8", "surrogateescape").split("\0"):
        if key:
            config += ["-c", key + ("=false" if key.endswith(".required") else "=")]
    return config


def stat_key(info):
    return [info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_size]


def copy_file(store, worktree, path, before, now):
    full = os.path.join(worktree, path)
    info = os.lstat(full)
    if stat.S_ISLNK(info.st_mode):
        return {"p": path, "t": "link", "target": os.readlink(full)}
    if stat.S_ISDIR(info.st_mode):
        return {"p": path, "t": "skipped", "why": "a directory or nested repository"}
    if not stat.S_ISREG(info.st_mode):
        return {"p": path, "t": "skipped", "why": "not a regular file"}
    if info.st_size > MAX_FILE:
        return {"p": path, "t": "skipped", "why": "%d bytes, over 5 MB" % info.st_size}
    key = stat_key(info)
    old = before.get(path)
    # A file written in the last two seconds can change again without its stat
    # data moving, so it is read again next time.
    if old and old.get("st") == key and now - info.st_mtime > 2 and store.has_blob(old["h"]):
        return old
    fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        return {"p": path, "t": "skipped", "why": "over 5 MB"}
    return {"p": path, "t": "file", "h": store.blob(data), "s": len(data),
            "x": bool(info.st_mode & 0o111), "st": key}


def linked_parent(worktree, path):
    """True where a folder of path is now a link: what lies behind it is not this file."""
    parts = path.rstrip("/").split("/")[:-1]
    return any(os.path.islink(os.path.join(worktree, *parts[:n + 1])) for n in range(len(parts)))


def staged_versions(store, worktree, paths, config):
    """The index's content of files whose working copy differs from it."""
    entries = []
    wanted = set(paths)
    raw = git(worktree, "ls-files", "-s", "-z", config=config)
    for item in raw.split(b"\0"):
        if not item:
            continue
        meta, path = item.split(b"\t", 1)
        mode, sha, stage = meta.decode().split()
        path = path.decode("utf-8", "surrogateescape")
        if path not in wanted or stage != "0" or mode == "160000":
            continue
        size = int(git(worktree, "cat-file", "-s", sha))
        if size > MAX_FILE:
            entries.append({"p": path, "t": "skipped", "staged": True,
                            "why": "%d bytes, over 5 MB" % size})
            continue
        data = git(worktree, "cat-file", "blob", sha)
        if mode == "120000":
            entries.append({"p": path, "t": "link", "staged": True,
                            "target": data.decode("utf-8", "surrogateescape")})
        else:
            entries.append({"p": path, "t": "file", "staged": True, "h": store.blob(data),
                            "s": size, "x": mode == "100755"})
    return entries


def comparable(record):
    entries = [{k: v for k, v in e.items() if k != "st"} for e in record.get("entries", ())]
    return [record.get("branch"), record.get("head"), entries]


def save_worktree(store, repo, tree, others):
    worktree = tree["worktree"]
    key = digest(worktree)
    now = time.time()
    config = quiet_filters(worktree)
    raw = git(worktree, "status", "--porcelain=v1", "-z", "--untracked-files=all",
              "--no-renames", "--ignore-submodules=all", config=config)
    _, last = store.latest(key)
    before = {e["p"]: e for e in (last or {}).get("entries", ())
              if e["t"] == "file" and "st" in e}
    present, deleted, staged = {}, [], []
    for item in raw.split(b"\0"):
        if not item:
            continue
        index, work = chr(item[0]), chr(item[1])
        path = item[3:].decode("utf-8", "surrogateescape")
        full = os.path.join(worktree, path)
        if path.endswith("/"):
            full = full.rstrip("/")
            if full in others:  # another worktree; it has its own copy
                continue
        if (full + "/").startswith(store.path + "/"):
            continue
        if index in "MAT" and work in "MDT":
            staged.append(path)
        try:
            # The disk decides what is deleted: an unmerged "UD" file is still there.
            if linked_parent(worktree, path) or (
                    "D" in (index, work) and os.path.isdir(os.path.join(worktree, path))):
                deleted.append(path)
                continue
            present[path] = copy_file(store, worktree, path.rstrip("/"), before, now)
        except (FileNotFoundError, NotADirectoryError):
            deleted.append(path)
        except OSError as error:
            present[path] = {"p": path, "t": "skipped", "why": error.strerror or str(error)}
    entries = [present[p] for p in sorted(present)]
    entries += [{"p": p, "t": "deleted"} for p in sorted(set(deleted) - set(present))]
    if staged:
        entries += staged_versions(store, worktree, staged, config)
    record = {"kind": "files", "path": worktree, "repo": repo, "taken": now,
              "branch": tree.get("branch", ""), "head": tree.get("HEAD", ""),
              "entries": entries}
    return store.keep(key, record, comparable)


def existing(repo, shas):
    out = lines(git(repo, "cat-file", "--batch-check", data="".join(s + "\n" for s in shas).encode()))
    return [s for s, line in zip(shas, out) if not line.endswith(" missing")]


def strip_credentials(url):
    return re.sub(r"^([a-z+]+://)[^/@]*@", r"\1", url)


def save_commits(store, repo, trees):
    """Branch tips, detached HEADs and stashes that are on no remote."""
    key = digest(repo + "\0commits")
    tips, remotes = {}, []
    refs = git(repo, "for-each-ref", "--format=%(objectname) %(refname)",
               "refs/heads", "refs/remotes", "refs/stash")
    for line in lines(refs):
        sha, ref = line.split(" ", 1)
        if ref.startswith("refs/remotes/"):
            remotes.append(sha)
        elif ref.startswith("refs/heads/"):
            tips["heads/" + ref[len("refs/heads/"):]] = sha
        else:
            stashes = lines(git(repo, "log", "-g", "--no-show-signature", "--format=%H", ref))
            tips.update(("stash/%d" % n, sha) for n, sha in enumerate(stashes))
    for tree in trees:
        head = tree.get("HEAD", "")
        if "detached" in tree and head.strip("0"):
            tips["worktree-head/" + digest(tree["worktree"])] = head
    _, last = store.latest(key)
    if last is not None and last.get("seen") == tips:
        return store.keep(key, last.copy(), lambda r: r.get("seen"))

    remotes = existing(repo, sorted(set(remotes)))
    unpushed = set()
    if tips:
        spec = sorted(set(tips.values())) + ["^" + s for s in remotes]
        unpushed = set(lines(git(repo, "rev-list", "--stdin", data="\n".join(spec).encode())))
    wanted = {name: sha for name, sha in tips.items() if sha in unpushed}

    packs, saved = [], []
    if last and len(last["packs"]) < MAX_CHAIN and all(
            os.path.isfile(store.at("packs", p)) for p in last["packs"]):
        packs, saved = list(last["packs"]), last["saved"]
    if not wanted:
        packs, saved = [], []
    else:
        spec = sorted(set(wanted.values()))
        spec += ["^" + s for s in remotes + existing(repo, saved)]
        data = ("\n".join(spec) + "\n").encode()
        if git(repo, "rev-list", "--stdin", "--count", data=data).strip() != b"0":
            fd, temp = store.temp()
            with os.fdopen(fd, "wb") as handle:
                git(repo, "pack-objects", "--revs", "--stdout", "-q", data=data, out=handle,
                    timeout=10 * GIT_TIMEOUT)
            sha = hashlib.sha256()
            with open(temp, "rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    sha.update(chunk)
            store.publish(temp, "packs", sha.hexdigest())
            packs.append(sha.hexdigest())
    urls = git(repo, "config", "--get-regexp", r"^remote\..*\.url$", ok=(0, 1))
    record = {"kind": "commits", "path": repo, "repo": repo, "taken": time.time(),
              "tips": wanted, "count": len(unpushed), "packs": packs,
              # what the chain already holds, so the next pack leaves it out
              "saved": sorted(set(wanted.values())), "seen": tips,
              "remotes": [strip_credentials(u.split(" ", 1)[1]) for u in lines(urls) if " " in u]}
    if last is not None and last["tips"] == wanted:
        record["taken"] = last["taken"]
    return store.keep(key, record, lambda r: r.get("tips"))


def worktrees(repo):
    trees, current = [], {}
    for field in git(repo, "worktree", "list", "--porcelain", "-z").split(b"\0"):
        if not field:
            if current:
                trees.append(current)
            current = {}
            continue
        name, _, value = field.decode("utf-8", "surrogateescape").partition(" ")
        current[name] = value
    return trees


def repositories():
    """Common git dir of every repository wt-roots.sh finds."""
    listed = shell("wt_repo_candidates", os.path.join(HERE, "lib", "wt-roots.sh"), 300)
    repos, errors = set(), []
    for directory in listed.splitlines():
        try:
            out = git(directory, "rev-parse", "--git-common-dir", timeout=30)
            common = out.decode("utf-8", "surrogateescape").rstrip("\n")
            repos.add(os.path.realpath(os.path.join(directory, common)))
        except (Failed, OSError) as error:
            errors.append("%s: %s" % (directory, error))
    return sorted(repos), errors


def save(store):
    store.create()
    lock = open(store.at("lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("work-copies: another run holds the store; nothing to do")
        return 0
    for name in os.listdir(store.at("tmp")):  # left by a killed run
        os.unlink(store.at("tmp", name))
    started = time.time()
    repos, errors = repositories()
    jobs, seen = [], 0
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for repo in repos:
            try:
                trees = worktrees(repo)
            except (Failed, OSError) as error:
                errors.append("%s: %s" % (repo, error))
                continue
            paths = {t["worktree"] for t in trees}
            jobs.append((repo, pool.submit(save_commits, store, repo, trees)))
            for tree in trees:
                # A removed or emptied worktree has no .git: its last copy stays.
                if "bare" in tree or not os.path.lexists(os.path.join(tree["worktree"], ".git")):
                    continue
                seen += 1
                jobs.append((tree["worktree"],
                             pool.submit(save_worktree, store, repo, tree, paths)))
        new = 0
        for path, job in jobs:
            try:
                new += job.result()
            except Exception as error:  # one bad repository never stops the rest
                errors.append("%s: %s" % (path, error))
    for error in errors:
        print("work-copies: not saved: %s" % error, file=sys.stderr)
    try:
        recent = time.time() - os.path.getmtime(store.at("pruned")) < PRUNE_EVERY
    except OSError:
        recent = False
    if not recent:
        prune(store)
    print("work-copies: %d repositories, %d worktrees, %d new copies, %d errors, %.1fs, store %s"
          % (len(repos), seen, new, len(errors), time.time() - started, store.path))
    return 1 if errors and len(errors) >= len(jobs) else 0


# ---- prune -------------------------------------------------------------------

def open_folder(name, parent=None):
    """A folder's descriptor, never through a symlink."""
    return os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)


def prune(store):
    """Delete expired copies, then the data no copy names.

    Every deletion is an unlink of a name this tool makes, relative to a folder
    opened from the marked store without following a symlink.
    """
    if not store.marked():
        raise Failed("%s has no %s file; nothing deleted" % (store.path, MARKER))
    cutoff = time.time() - float(setting("WORK_COPIES_KEEP_DAYS", "7")) * 86400
    root = open_folder(store.path)
    used, unreadable = set(), 0
    copies = open_folder("copies", root)
    for key in os.listdir(copies):
        try:
            folder = open_folder(key, copies)
        except OSError:
            unreadable += 1
            continue
        names = sorted(n for n in os.listdir(folder) if RECORD.match(n))
        for name in names:
            try:
                record = store.load(key, name)
                source = record["path"]
                if record["kind"] == "files":
                    source = os.path.join(source, ".git")
                expired = os.stat(name, dir_fd=folder).st_mtime < cutoff
                if expired and not (name == names[-1] and os.path.lexists(source)):
                    os.unlink(name, dir_fd=folder)
                    continue
                used.update(e["h"] for e in record.get("entries", ()) if "h" in e)
                used.update(record.get("packs", ()))
            except (OSError, ValueError, KeyError):
                unreadable += 1
        os.close(folder)
        try:
            os.rmdir(key, dir_fd=copies)  # only succeeds when empty
        except OSError:
            pass
    if unreadable:
        # What an unreadable copy names is unknown, so no data goes.
        print("work-copies: %d unreadable copies; stored data kept" % unreadable, file=sys.stderr)
    else:
        blobs = open_folder("blobs", root)
        folders = [open_folder("packs", root)]
        for name in os.listdir(blobs):
            if re.match(r"[0-9a-f]{2}\Z", name):
                try:
                    folders.append(open_folder(name, blobs))
                except OSError:
                    print("work-copies: blobs/%s is not a folder; skipped" % name, file=sys.stderr)
        for folder in folders:
            for name in os.listdir(folder):
                if HEX64.match(name) and name not in used:
                    os.unlink(name, dir_fd=folder)
            os.close(folder)
        os.close(blobs)
    os.close(copies)
    os.close(root)
    store.write(b"", "pruned")  # replaces the name; never writes through a link


# ---- list and restore --------------------------------------------------------

def show(store, match, limit):
    rows = []
    keys = os.listdir(store.at("copies")) if store.marked() else []
    for key in keys:
        for name in store.records(key):
            try:
                record = store.load(key, name)
            except (OSError, ValueError):
                continue
            if match and match not in record["path"]:
                continue
            if record["kind"] == "files":
                entries = [e for e in record["entries"] if not e.get("staged")]
                gone = sum(e["t"] == "deleted" for e in entries)
                left = sum(e["t"] == "skipped" for e in entries)
                what = "%d files, %d deleted, %d left out" % (len(entries) - gone - left, gone, left)
            else:
                what = "%d unpushed commits, %d tips" % (record["count"], len(record["tips"]))
            current = os.path.getmtime(store.at("copies", key, name))
            rows.append((record["taken"], current, "%s.%s" % (key, name[:-5]), record, what))
    rows.sort(key=lambda r: r[0], reverse=True)
    if not rows:
        print("no copies%s in %s" % (" matching " + match if match else "", store.path))
        return 0
    print("ID\tTAKEN\tLAST SEEN SO\tKIND\tCONTENT\tWORKTREE OR REPOSITORY")
    def when(seconds):
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))

    for taken, current, ident, record, what in rows[:limit or None]:
        print("\t".join((ident, when(taken), when(current), record["kind"], what,
                         json.dumps(record["path"])[1:-1])))
    if limit and len(rows) > limit:
        print("... %d older; --limit 0 shows all" % (len(rows) - limit))
    return 0


def new_folder(store, target):
    target = os.path.realpath(target)
    if os.path.lexists(target) and not (os.path.isdir(target) and not os.listdir(target)):
        raise Failed("%s exists and is not an empty folder" % target)
    above = target
    while True:
        if os.path.lexists(os.path.join(above, ".git")):
            raise Failed("%s is inside the checkout %s; name a folder outside it" % (target, above))
        if above == os.path.dirname(above):
            break
        above = os.path.dirname(above)
    if (target + "/").startswith(store.path + "/"):
        raise Failed("%s is inside the store" % target)
    os.makedirs(target, mode=0o700, exist_ok=True)
    return target


def inside(base, path):
    parts = path.rstrip("/").split("/")
    if path.startswith("/") or ".." in parts or "" in parts:
        raise Failed("refusing the stored path %r" % path)
    full = os.path.join(base, *parts)
    os.makedirs(os.path.dirname(full), mode=0o700, exist_ok=True)
    if not (os.path.realpath(os.path.dirname(full)) + "/").startswith(base + "/"):
        raise Failed("refusing %r: its folder leads outside the restore folder" % path)
    return full


def restore_files(store, record, target):
    notes = ["copy of %s, branch %s, HEAD %s" % (record["path"], record["branch"], record["head"])]
    count = 0
    # Links last, so no file is ever written through one.
    for entry in sorted(record["entries"], key=lambda e: e["t"] == "link"):
        side = "staged" if entry.get("staged") else "files"
        label = "%s/%s" % (side, json.dumps(entry["p"])[1:-1])
        if entry["t"] in ("deleted", "skipped"):
            notes.append("%s: %s" % (entry["t"] if entry["t"] == "deleted" else
                                     "left out (%s)" % entry["why"], label))
            continue
        full = inside(os.path.join(target, side), entry["p"])
        if entry["t"] == "link":
            os.symlink(entry["target"], full)
        else:
            mode = 0o700 if entry["x"] else 0o600
            with os.fdopen(os.open(full, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as out:
                out.write(store.read_blob(entry["h"]))
        count += 1
    with open(os.path.join(target, "MANIFEST.txt"), "x", errors="surrogateescape") as out:
        out.write("\n".join(notes) + "\n")
    print("\n".join(notes))
    print("restored %d files into %s" % (count, target))


def restore_commits(store, record, target, source):
    if not record["tips"]:
        print("this copy holds no commits: everything was on a remote")
        return
    source = source or (record["repo"] if os.path.isdir(record["repo"]) else None)
    repo = os.path.join(target, "repo.git")
    env = git_env()
    if source:
        run(["git", "clone", "-q", "--mirror", "--no-hardlinks", "--", source, repo], env,
            timeout=30 * GIT_TIMEOUT)
        # A mirror's remote would overwrite the source on a push.
        run(["git", "-C", repo, "config", "--remove-section", "remote.origin"], env)
    else:
        run(["git", "init", "-q", "--bare", "--", repo], env)
    for name in record["packs"]:
        with open(store.at("packs", name), "rb") as pack:
            subprocess.run(["git", "-C", repo, "index-pack", "--stdin"], stdin=pack, env=env,
                           check=True, stdout=subprocess.DEVNULL)
    for name, sha in sorted(record["tips"].items()):
        run(["git", "-C", repo, *QUIET, "update-ref", "refs/restored/" + name, sha], env)
        print("%s refs/restored/%s" % (sha, name))
    try:
        run(["git", "-C", repo, "rev-list", "--objects", "--quiet", *record["tips"].values()], env)
    except Failed:
        raise Failed("the commits are in %s but the history below them is missing; restore into "
                     "another empty folder with --from <clone or URL>; remotes were: %s"
                     % (repo, ", ".join(record["remotes"]) or "none"))
    print("restored into %s; take a branch with: git -C <your clone> fetch %s "
          "refs/restored/heads/<name>:<new branch>" % (repo, repo))


def restore(store, ident, target, source):
    match = COPY_ID.match(ident)
    if not match or not store.marked():
        raise Failed("no copy %s in %s; `list` shows the IDs" % (ident, store.path))
    try:
        record = store.load(match[1], match[2] + ".json")
    except FileNotFoundError:
        raise Failed("no copy %s in %s; `list` shows the IDs" % (ident, store.path))
    target = new_folder(store, target)
    if record["kind"] == "files":
        restore_files(store, record, target)
    else:
        restore_commits(store, record, target, source)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="work-copies.py", description=HELP,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("save", help="take a copy now (work-copies.timer runs this)")
    listing = sub.add_parser("list", help="copies, newest first: when, which worktree, how many files")
    listing.add_argument("--worktree", help="only paths holding this text")
    listing.add_argument("--limit", type=int, default=30, help="rows to show, 0 for all (default 30)")
    back = sub.add_parser("restore", help="write one copy into a new empty folder")
    back.add_argument("id")
    back.add_argument("folder", help="new or empty, outside every checkout")
    back.add_argument("--from", dest="source", help="commits only: clone or URL to take history from")
    sub.add_parser("prune", help="delete expired copies now (save does it every six hours)")
    args = parser.parse_args(argv)
    os.umask(0o077)  # untracked files can hold secrets
    try:
        store = Store(setting("WORK_COPIES_DIR", os.path.join(
            os.environ.get("XDG_STATE_HOME") or "~/.local/state", "work-copies")))
        if args.command == "save":
            return save(store)
        if args.command == "list":
            return show(store, args.worktree, args.limit)
        if args.command == "restore":
            restore(store, args.id, args.folder, args.source)
            return 0
        if not store.marked():
            raise Failed("%s has no %s file; nothing deleted" % (store.path, MARKER))
        with open(store.at("lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            prune(store)
        return 0
    except (Failed, OSError, ValueError, subprocess.CalledProcessError) as error:
        print("work-copies: %s" % error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
